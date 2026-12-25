"""The deployment files agree with each other and with the settings.

``.env.example``, the compose files and the Dockerfile are inputs of the
service. A setting added to ``Settings`` fails here until it is documented in
``.env.example`` and passed to the containers.
"""

from __future__ import annotations

import ast
import re
import shlex
import sys
import tomllib
from functools import cache
from importlib.metadata import packages_distributions
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import pytest
import yaml

from audio_processor.core.config import Settings

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = ROOT / ".env.example"
DOCKERFILE = ROOT / "Dockerfile"
STACKS = {"dev": "docker-compose.yml", "prod": "docker-compose.prod.yml"}
# The services that read Settings.
SERVICES = ("app", "worker")

FIELDS = {name.upper(): name for name in Settings.model_fields}

# Settings the containers are not given, and why.
NOT_PASSED = {
    "API_HOST": "the container command sets the address; nothing reads this",
    "API_PORT": "the container command sets the port; nothing reads this",
}

# Where a stack deliberately differs from the Settings default: the value as
# written in the compose file.
OVERRIDES = {
    "dev": {
        "AUDIO_TEMP_DIR": "/app/temp",
        "ARTIFACT_DIR": "/app/artifacts",
        "REDIS_URL": "redis://redis:6379/0",
        "JOB_STORE_BACKEND": "redis",
        "ENQUEUE_ENABLED": "true",
    },
    "prod": {
        "ENVIRONMENT": "production",
        "LOG_LEVEL": "${LOG_LEVEL:-WARNING}",
        "JSON_LOGS": "${JSON_LOGS:-true}",
        "AUDIO_TEMP_DIR": "/app/temp",
        "ARTIFACT_DIR": "/app/artifacts",
        "REDIS_URL": (
            "redis://:${REDIS_PASSWORD:?set REDIS_PASSWORD, for example "
            "openssl rand -hex 32}@redis:6379/0"
        ),
        "JOB_STORE_BACKEND": "redis",
        "ENQUEUE_ENABLED": "true",
        "AUTH_REQUIRED": "true",
        "API_KEYS": (
            "${API_KEYS:?set API_KEYS to the comma-separated keys your clients send}"
        ),
    },
}

# Names in .env.example that neither the service nor Compose reads, and the
# program that does.
TOOLING = {
    "GOOGLE_CLOUD_PROJECT": "scripts/validate_assuredoss.py",
    "GOOGLE_APPLICATION_CREDENTIALS": "scripts/validate_assuredoss.py",
    "GOOGLE_APPLICATION_CREDENTIALS_B64": "scripts/validate_assuredoss.py",
    "USE_ASSURED_OSS": "scripts/validate_assuredoss.py",
    "ASSURED_OSS_REGION": "scripts/validate_assuredoss.py",
    "ASSURED_OSS_REPOSITORY": "scripts/validate_assuredoss.py",
    "SONAR_TOKEN": "scripts/check_quality_gate.py",
    "SONAR_HOST_URL": "scripts/check_quality_gate.py",
    "SONAR_ORG": "scripts/check_quality_gate.py",
}

# What the image sets itself, where that differs from the Settings default.
IMAGE_ENVIRONMENT = {
    "ENVIRONMENT": "${BUILD_ENV}",
    "AUDIO_TEMP_DIR": "/app/temp",
    "ARTIFACT_DIR": "/app/artifacts",
}

# Defaults that depend on the machine, so .env.example cannot show them.
MACHINE_DEPENDENT = {"ARTIFACT_DIR", "AUDIO_TEMP_DIR"}

# Imports the image does not provide, and why the API and worker still start.
NOT_IN_IMAGE = {
    "sentry_sdk": "core/sentry.py is not imported by the API or the worker",
}

# Distributions that must never reach the image (ML frameworks, GPU runtimes).
ML_DISTRIBUTIONS = re.compile(
    r"^(torch|torch(audio|vision)|tensorflow.*|jax.*|nvidia-.*|cuda.*|cupy.*|"
    r"onnx.*|transformers|openai-whisper|faster-whisper|ctranslate2|nemo.*|"
    r"pyannote.*|silero.*|triton)$"
)

_INTERPOLATION = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)(:?[-?])?([^}]*)\}")
# Any spelling a dotenv reader or a person would take for an assignment, so that
# a stale line cannot escape the checks by its spacing.
_ENV_LINE = re.compile(
    r"^\s*(#[#\s]*)?(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$"
)


class Override(list[Any]):
    """A list that replaces the one below it when compose files are layered."""


class Reset(list[Any]):
    """A list that removes the one below it when compose files are layered."""


class _ComposeLoader(yaml.SafeLoader):
    """YAML loader that understands the compose merge tags."""


def _override(loader: _ComposeLoader, node: yaml.SequenceNode) -> Override:
    return Override(loader.construct_sequence(node, deep=True))


def _reset(loader: _ComposeLoader, node: yaml.SequenceNode) -> Reset:
    return Reset(loader.construct_sequence(node, deep=True))


_ComposeLoader.add_constructor("!override", _override)
_ComposeLoader.add_constructor("!reset", _reset)


@cache
def compose(stack: str) -> dict[str, Any]:
    """Load one compose file, with its anchors and merge keys applied."""
    text = (ROOT / STACKS[stack]).read_text(encoding="utf-8")
    # S506: the loader is a SafeLoader with two list tags added.
    return yaml.load(text, Loader=_ComposeLoader)  # noqa: S506


def env_example() -> list[tuple[str, str, bool]]:
    """Return (name, value, is commented) for every variable line."""
    matches = (
        _ENV_LINE.match(line)
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    )
    return [(m[2].upper(), m[3], bool(m[1])) for m in matches if m]


def dockerfile_instructions() -> list[str]:
    """Each instruction of the Dockerfile on one line, without the comments."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return "\n".join(kept).replace("\\\n", " ").splitlines()


def strings(node: object) -> Iterator[str]:
    """Walk every string of a parsed compose file."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in cast("dict[object, object]", node).values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in cast("list[object]", node):
            yield from strings(value)


def interpolations(stack: str) -> list[tuple[str, str, str]]:
    """Return (variable, operator, argument) of every ``${...}`` in a stack."""
    return [
        (m[1], m[2] or "", m[3])
        for text in strings(compose(stack))
        for m in _INTERPOLATION.finditer(text)
    ]


def resolve(text: str, environment: dict[str, str]) -> str:
    """Interpolate a compose string the way Compose does for these operators."""

    def substitute(match: re.Match[str]) -> str:
        name, operator, argument = match[1], match[2], match[3]
        if name in environment:
            return environment[name]
        assert operator != ":?", f"{name} is required"
        return argument if operator == ":-" else ""

    return _INTERPOLATION.sub(substitute, text)


@pytest.fixture(autouse=True)
def no_settings_in_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the machine's variables out of the Settings built here."""
    import os

    for name in list(os.environ):
        if name.upper() in FIELDS:
            monkeypatch.delenv(name)


def default_of(name: str) -> object:
    """Return the Settings default of an environment variable name."""
    return getattr(Settings(_env_file=None), FIELDS[name])


def parsed(name: str, value: str) -> object:
    """Return what Settings makes of one environment variable."""
    values: dict[str, Any] = {FIELDS[name]: value}
    if name == "AUTH_REQUIRED":
        values["api_keys"] = "a-key"  # pragma: allowlist secret
    if name == "ENQUEUE_ENABLED":
        values["job_store_backend"] = "redis"
    return getattr(Settings(_env_file=None, **values), FIELDS[name])


class TestEnvExample:
    """``.env.example`` documents the settings as they are."""

    def test_lists_every_setting_once(self) -> None:
        names = [name for name, _, _ in env_example()]

        assert sorted(set(FIELDS) - set(names)) == []
        assert sorted({n for n in names if names.count(n) > 1}) == []

    def test_has_no_variable_that_nothing_reads(self) -> None:
        used_by_compose = {v for stack in STACKS for v, _, _ in interpolations(stack)}
        unknown = {
            name
            for name, _, _ in env_example()
            if name not in FIELDS and name not in used_by_compose
        }

        assert sorted(unknown - set(TOOLING)) == []
        for name in unknown:
            reader = (ROOT / TOOLING[name]).read_text(encoding="utf-8")
            assert f'"{name}"' in reader, f"{TOOLING[name]} does not read {name}"

    @pytest.mark.parametrize(
        ("name", "value"),
        [(n, v) for n, v, _ in env_example() if n in FIELDS],
    )
    def test_shows_the_default(self, name: str, value: str) -> None:
        if value:
            assert parsed(name, value) == default_of(name)
        elif name not in MACHINE_DEPENDENT:
            default = default_of(name)
            secret = getattr(default, "get_secret_value", None)
            assert (secret() if secret else default) in (None, "")

    def test_copying_it_changes_nothing(self) -> None:
        as_env_file = Settings(_env_file=ENV_EXAMPLE)

        assert as_env_file.model_dump() == Settings(_env_file=None).model_dump()
        # Compose reads .env too, so an active value would override a stack.
        assert [n for n, v, commented in env_example() if v and not commented] == []

    def test_documents_every_compose_variable(self) -> None:
        documented = {name for name, _, _ in env_example()}

        for stack in STACKS:
            used = {name for name, _, _ in interpolations(stack)}
            assert sorted(used - documented) == [], stack


@pytest.mark.parametrize("stack", STACKS)
class TestCompose:
    """Both stacks pass the settings on and can finish a job."""

    @pytest.mark.parametrize("service", SERVICES)
    def test_passes_every_setting(self, stack: str, service: str) -> None:
        definition = compose(stack)["services"][service]
        environment = definition["environment"]

        assert sorted(set(FIELDS) - set(NOT_PASSED) - set(environment)) == []
        assert sorted(set(environment) - set(FIELDS)) == []
        # Values read from another file would escape the checks here.
        assert "env_file" not in definition

    def test_api_and_worker_are_configured_alike(self, stack: str) -> None:
        services = compose(stack)["services"]

        assert services["app"]["environment"] == services["worker"]["environment"]

    def test_values_are_the_settings_defaults(self, stack: str) -> None:
        for name, value in compose(stack)["services"]["app"]["environment"].items():
            if value is None or value == OVERRIDES[stack].get(name):
                continue
            match = _INTERPOLATION.fullmatch(value)
            if match:
                assert (match[1], match[2]) == (name, ":-"), f"{name}: {value}"
                value = match[3]
            assert parsed(name, value) == default_of(name), name

    def test_other_interpolated_defaults_match(self, stack: str) -> None:
        for name, operator, argument in interpolations(stack):
            written = f"${{{name}{operator}{argument}}}"
            if name not in FIELDS or written == OVERRIDES[stack].get(name):
                continue
            if operator == ":-":
                assert parsed(name, argument) == default_of(name), written

    def test_overrides_are_all_in_use(self, stack: str) -> None:
        environment = compose(stack)["services"]["app"]["environment"]

        stale = {k for k, v in OVERRIDES[stack].items() if environment.get(k) != v}
        assert sorted(stale) == []

    def test_configuration_queues_jobs_for_the_worker(self, stack: str) -> None:
        made_up = {
            "REDIS_PASSWORD": "a-password",  # pragma: allowlist secret
            "API_KEYS": "a-key",  # pragma: allowlist secret
        }
        environment = compose(stack)["services"]["worker"]["environment"]
        values = {
            FIELDS[name]: resolve(value, made_up)
            for name, value in environment.items()
            if value is not None
        }

        configured = Settings(_env_file=None, **cast("dict[str, Any]", values))

        assert configured.enqueue_enabled
        assert configured.job_store_backend == "redis"
        assert urlsplit(configured.redis_url).hostname == "redis"
        if stack == "prod":
            assert configured.auth_required
            assert configured.api_key_set == {made_up["API_KEYS"]}
            password = urlsplit(configured.redis_url).password
            assert password == made_up["REDIS_PASSWORD"]

    def test_api_and_worker_share_the_job_files(self, stack: str) -> None:
        document = compose(stack)
        image = DOCKERFILE.read_text(encoding="utf-8")
        for name in ("AUDIO_TEMP_DIR", "ARTIFACT_DIR"):
            path = document["services"]["app"]["environment"][name]
            sources = [
                volume.split(":")[0]
                for service in SERVICES
                for volume in document["services"][service]["volumes"]
                if volume.split(":")[1] == path
            ]

            assert len(sources) == 2
            assert len(set(sources)) == 1
            assert sources[0] in document["volumes"]
            # A new volume takes its owner from the directory in the image.
            assert f"{name}={path}" in image
            assert re.search(rf"mkdir -p [^&\n]*{path}\b", image)

    def test_worker_is_given_time_to_finish_its_jobs(self, stack: str) -> None:
        grace = compose(stack)["services"]["worker"]["stop_grace_period"]
        budget = default_of("JOB_TIMEOUT_SECONDS")

        assert grace == f"${{JOB_TIMEOUT_SECONDS:-{budget}}}s1m"

    def test_services_wait_for_redis(self, stack: str) -> None:
        services = compose(stack)["services"]

        for service in SERVICES:
            assert services[service]["depends_on"] == {
                "redis": {"condition": "service_healthy"}
            }
            assert services[service]["healthcheck"]["test"]
        assert services["redis"]["healthcheck"]["test"]


class TestExposure:
    """What each stack opens to the network and mounts."""

    def test_development_publishes_on_loopback_only_by_default(self) -> None:
        for name, service in compose("dev")["services"].items():
            for port in service.get("ports", []):
                assert resolve(port, {}).startswith("127.0.0.1:"), name

    def test_production_publishes_only_the_api(self) -> None:
        services = compose("prod")["services"]

        assert [n for n, s in services.items() if s.get("ports")] == ["app"]

    def test_production_redis_requires_a_password(self) -> None:
        redis = compose("prod")["services"]["redis"]

        assert "requirepass $$REDIS_PASSWORD" in redis["command"][-1]
        assert redis["environment"]["REDIS_PASSWORD"].startswith("${REDIS_PASSWORD:?")

    def test_production_mounts_no_source(self) -> None:
        document = compose("prod")

        for name, service in document["services"].items():
            for volume in service.get("volumes", []):
                assert volume.split(":")[0] in document["volumes"], name

    def test_production_layered_over_development_replaces_lists(self) -> None:
        # Compose appends lists unless tagged: without the tags the source
        # mounts and the Redis port of the development file would remain.
        development = compose("dev")["services"]

        for name, service in compose("prod")["services"].items():
            for key in ("ports", "volumes"):
                below = development[name].get(key, [])
                above = service.get(key, [])
                if set(below) - set(above):
                    assert isinstance(above, Override | Reset), f"{name}.{key}"

    def test_redis_image_is_pinned_and_the_same(self) -> None:
        images = {compose(s)["services"]["redis"]["image"] for s in STACKS}

        assert len(images) == 1
        assert "@sha256:" in images.pop()


def image_extras() -> set[str]:
    """Extras the Dockerfile installs.

    ``uv sync`` removes what it is not asked for, so the last one decides.
    """
    syncs = [line for line in dockerfile_instructions() if "uv sync" in line]
    return set(re.findall(r"--extra[ =](\S+)", syncs[-1]))


def image_distributions() -> set[str]:
    """Distributions the image installs, by the lock file.

    Markers are ignored, so this is never smaller than what gets installed.
    """
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages: dict[str, list[dict[str, Any]]] = {}
    for package in lock["package"]:
        packages.setdefault(package["name"], []).append(package)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    wanted = [(project["project"]["name"].replace("_", "-"), e) for e in image_extras()]
    seen: set[tuple[str, str]] = set()
    while wanted:
        name, extra = wanted.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        for package in packages[name]:
            found = list(package.get("dependencies", []))
            if extra:
                found += package.get("optional-dependencies", {}).get(extra, [])
            for dependency in found:
                wanted.append((dependency["name"], ""))
                wanted += [(dependency["name"], e) for e in dependency.get("extra", [])]
    return {name for name, _ in seen}


def runtime_imports(tree: ast.AST) -> Iterator[str]:
    """Top-level names a module imports, leaving out type-checking blocks."""
    # The FIPS checker reports this line as a DES cipher. It is a false match on
    # the letters "des" in "nodes"; nothing here encrypts anything.
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test):
            continue
        if isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]
        yield from runtime_imports(node)


class TestImage:
    """The image holds what the service imports and no more than that."""

    def test_extras_provide_every_import(self) -> None:
        imported: dict[str, str] = {}
        for path in sorted((ROOT / "src").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for name in runtime_imports(tree):
                imported.setdefault(name, str(path.relative_to(ROOT)))
        own = {"audio_processor"}
        third_party = set(imported) - set(sys.stdlib_module_names) - own
        installed = image_distributions()
        providers = packages_distributions()

        missing = {
            name: imported[name]
            for name in third_party - set(NOT_IN_IMAGE)
            if not {d.lower().replace("_", "-") for d in providers.get(name, [])}
            & installed
        }

        assert "fastapi" in third_party
        assert missing == {}

    def test_has_no_machine_learning_packages(self) -> None:
        dockerfile = DOCKERFILE.read_text(encoding="utf-8")

        assert "--all-extras" not in dockerfile
        assert sorted(filter(ML_DISTRIBUTIONS.match, image_distributions())) == []

    def test_environment_agrees_with_the_settings(self) -> None:
        environment = {
            name.upper(): value
            for line in dockerfile_instructions()
            if line.startswith("ENV ")
            for name, value in (t.split("=", 1) for t in shlex.split(line[4:]))
        }

        assert IMAGE_ENVIRONMENT.items() <= environment.items()
        for name in set(environment) & set(FIELDS) - set(IMAGE_ENVIRONMENT):
            assert parsed(name, environment[name]) == default_of(name), name

    def test_code_is_readable_whatever_the_build_umask(self) -> None:
        # COPY keeps the modes of the build host, so the runtime stage must not
        # copy from the build context, and the builder must set the modes.
        instructions = dockerfile_instructions()
        stages = [i for i, line in enumerate(instructions) if line.startswith("FROM ")]
        builder, runtime = instructions[: stages[-1]], instructions[stages[-1] :]
        copies = [line for line in runtime if line.startswith(("COPY ", "ADD "))]

        assert copies
        assert [line for line in copies if "--from=" not in line] == []
        assert any("chmod -R u=rwX,go=rX src " in line for line in builder)

    def test_installs_ffmpeg(self) -> None:
        dockerfile = DOCKERFILE.read_text(encoding="utf-8")

        assert re.search(r"apt-get install [^&]*\bffmpeg\b", dockerfile)
