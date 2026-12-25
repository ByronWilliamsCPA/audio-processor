#!/usr/bin/env python3
"""Start a compose stack against a fake vendor, finish real jobs, tear it down.

Usage::

    python scripts/compose_e2e.py                  # both stacks, building the image
    python scripts/compose_e2e.py prod             # one stack
    python scripts/compose_e2e.py --no-build --image-tag mytag

For each stack it builds the image, starts the stack with the fake vendor of
``tests/e2e/compose.fake-vendor.yml``, uploads one recording of every accepted
file type, checks the results and output files, and checks what the stack
exposes. Nothing contacts a real vendor, and the keys and passwords are made up
for the run. It needs Docker with Compose 2.24.4 or later, and Python 3.12.

It only ever removes the compose project it started (``--project`` plus the
stack name), including that project's volumes, and refuses to start if that
project already has containers or volumes.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.e2e.fake_vendor_server import MARKER  # noqa: E402 - needs the path
from tests.fake_vendor import KEY  # noqa: E402 - needs the path

OVERRIDE = "tests/e2e/compose.fake-vendor.yml"
STACKS = {"dev": "docker-compose.yml", "prod": "docker-compose.prod.yml"}

ARTIFACTS = {
    "docling_dom",
    "review",
    "transcript_html",
    "transcript_metadata",
    "transcript_simple",
    "transcript_srt",
    "transcript_txt",
    "transcript_vtt",
}

# One three second recording of every file type the API accepts, made with the
# image's own FFmpeg, so that each decoder it needs is exercised.
MAKE_MEDIA = """
set -eu
mkdir -p /tmp/media && cd /tmp/media
make() { out=$1; shift; ffmpeg -v error -y -f lavfi -i sine=duration=3 "$@" "$out"; }
make tone.wav
make tone.flac
make tone.mp3
make tone.m4a
make tone.aac
make tone.ogg -c:a libvorbis
make tone.opus -c:a libopus
make tone.webm -c:a libopus
make tone.wma -c:a wmav2
video='-f lavfi -i testsrc=size=64x64:rate=10:duration=3 -c:v mpeg4 -shortest'
make tone.mp4 $video -c:a aac
make tone.mkv $video -c:a aac
make tone.mov $video -c:a aac
make tone.avi $video -c:a libmp3lame
"""

# Python distributions and Debian packages the image must not contain.
FORBIDDEN_DISTRIBUTIONS = (
    "cupy",
    "jax",
    "nemo",
    "nvidia",
    "onnx",
    "openai-whisper",
    "faster-whisper",
    "pyannote",
    "silero",
    "tensorflow",
    "torch",
    "transformers",
)
FORBIDDEN_DEBIAN = ("cuda", "libcuda", "libnvidia", "nvidia", "rocm", "libllvm")
FORBIDDEN_DEBIAN_EXACT = ("mesa-libgallium", "libgl1-mesa-dri")

INSPECT_IMAGE = """
import importlib, json, pkgutil
from importlib.metadata import distributions
import audio_processor

for module in pkgutil.walk_packages(audio_processor.__path__, "audio_processor."):
    importlib.import_module(module.name)
print(json.dumps(sorted(d.metadata["Name"].lower() for d in distributions())))
"""


TEARDOWN = ("down", "--volumes", "--remove-orphans", "--timeout", "30")


def passed(message: str) -> None:
    """Report one thing that was seen to work."""
    print(f"ok: {message}", flush=True)


def check(condition: object, message: str) -> None:
    """Stop the run with a message unless the condition holds."""
    if not condition:
        msg = f"FAILED: {message}"
        raise SystemExit(msg)
    passed(message)


def free_port() -> int:
    """Find a port nothing listens on."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class Stack:
    """One compose stack of this run."""

    def __init__(self, name: str, args: argparse.Namespace, env_file: Path) -> None:
        self.name = name
        self.project = f"{args.project}-{name}"
        self.port = free_port()
        self.api_key = secrets.token_hex(24)
        self.redis_password = secrets.token_hex(24)
        # Only what Docker needs comes from the caller's environment, so that
        # nothing configured there reaches the containers.
        keep = ("PATH", "HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR")
        self.env = {
            key: value
            for key, value in os.environ.items()
            if key in keep or key.startswith("DOCKER_")
        }
        self.env |= {
            "VERSION": args.image_tag,
            "APP_PORT": str(self.port),
            "APP_BIND_ADDRESS": "127.0.0.1",
            "DEEPGRAM_API_KEY": KEY,
            "ELEVENLABS_API_KEY": KEY,
        }
        if name == "dev":
            self.env["REDIS_PORT"] = str(free_port())
        else:
            self.env["API_KEYS"] = self.api_key
            self.env["REDIS_PASSWORD"] = self.redis_password
        files = [STACKS[name], OVERRIDE, *args.extra_file]
        self.command = ["docker", "compose", "--project-name", self.project]
        # An empty env file keeps a developer's .env out of the run.
        self.command += ["--env-file", str(env_file)]
        for file in files:
            self.command += ["--file", file]

    def compose(self, *arguments: str, timeout: int = 300, quiet: bool = True) -> str:
        """Run a docker compose command for this stack and return its output."""
        done = subprocess.run(
            [*self.command, *arguments],
            cwd=ROOT,
            env=self.env,
            timeout=timeout,
            capture_output=quiet,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            msg = (
                f"FAILED: docker compose {' '.join(arguments[:2])} "
                f"exited {done.returncode}\n{done.stdout or ''}{done.stderr or ''}"
            )
            raise SystemExit(msg)
        return done.stdout or ""

    def volumes(self) -> str:
        """List the volumes that already belong to this compose project."""
        label = f"label=com.docker.compose.project={self.project}"
        done = subprocess.run(
            ["docker", "volume", "ls", "--quiet", "--filter", label],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return done.stdout.strip()

    def inspect(self, service: str, template: str) -> str:
        """Format what "docker inspect" knows about a service's container."""
        container = self.compose("ps", "--quiet", service).split()[0]
        done = subprocess.run(
            ["docker", "inspect", "--format", template, container],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return done.stdout

    def port_bindings(self, service: str) -> dict[str, list[dict[str, str]]]:
        """Read which host ports Docker publishes for a service."""
        bindings = self.inspect(service, "{{json .HostConfig.PortBindings}}")
        return json.loads(bindings) or {}

    def command_lines(self, service: str) -> str:
        """Read every command line of a service: as configured and as running.

        The configured ones matter because Redis overwrites its own process
        title, which would hide a password given to it as an argument.
        """
        configured = self.inspect(
            service,
            "{{json .Config.Entrypoint}} {{json .Config.Cmd}} "
            "{{json .Config.Healthcheck}}",
        )
        # Every process of the container; one may end while the list is read.
        running = self.compose(
            "exec", "-T", service, "sh", "-c", "cat /proc/[0-9]*/cmdline; true"
        )
        return configured + running

    def request(
        self,
        path: str,
        *,
        key: str | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> tuple[int, bytes]:
        """Send one HTTP request to the API.

        http.client connects directly, whatever proxy the machine uses.
        """
        if key is None and self.name == "prod":
            key = self.api_key
        headers = {"X-API-Key": key} if key else {}
        if content_type:
            headers["Content-Type"] = content_type
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            method = "GET" if body is None else "POST"
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def submit(self, path: Path, fields: dict[str, str]) -> str:
        """Upload a recording and return the job id."""
        boundary = uuid.uuid4().hex
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
            f"\r\n\r\n{value}\r\n".encode()
            for name, value in fields.items()
        ]
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{path.name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode()
            + path.read_bytes()
            + f"\r\n--{boundary}--\r\n".encode()
        )
        status, body = self.request(
            "/api/v1/process",
            body=b"".join(parts),
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        if status != 202:
            msg = f"FAILED: upload of {path.name} answered {status}: {body!r}"
            raise SystemExit(msg)
        return json.loads(body)["job_id"]

    def wait_for(self, job_id: str, seconds: int = 240) -> dict[str, object]:
        """Poll a job until it ends and return its status body."""
        deadline = time.monotonic() + seconds
        while True:
            status, body = self.request(f"/api/v1/status/{job_id}")
            record = json.loads(body) if status == 200 else {}
            if record.get("status") in {"completed", "failed"}:
                return record
            if time.monotonic() > deadline:
                msg = f"FAILED: job {job_id} did not end: {status} {body!r}"
                raise SystemExit(msg)
            time.sleep(1)


def check_results(stack: Stack, label: str, job_id: str, provider: str) -> None:
    """Check the status, results and output files of one finished job."""
    record = stack.wait_for(job_id)
    if record["status"] != "completed":
        msg = f"FAILED: {label} ended {record}"
        raise SystemExit(msg)
    status, body = stack.request(f"/api/v1/results/{job_id}")
    results = json.loads(body)
    facts = results.get("transcription", {})
    if not (
        status == 200
        and facts.get("provider") == provider
        and facts.get("word_count", 0) > 0
        and facts.get("speaker_count", 0) > 0
        and facts.get("vendor_requests") == 1
        and set(results["artifacts"]) == ARTIFACTS
    ):
        msg = f"FAILED: {label} results are wrong: {status} {body!r}"
        raise SystemExit(msg)
    for name, url in results["artifacts"].items():
        status, content = stack.request(urlsplit(url).path)
        if status != 200 or not content:
            msg = f"FAILED: {label} artifact {name} answered {status}"
            raise SystemExit(msg)
    passed(f"{label}: completed, {facts['word_count']} words, all files served")


def check_media(stack: Stack, media: Path) -> None:
    """Check that there is a recording of every file type the image accepts."""
    accepted = stack.compose(
        "exec",
        "-T",
        "worker",
        "python",
        "-c",
        "from audio_processor.services.audio_converter import SUPPORTED_SUFFIXES;"
        "print(*SUPPORTED_SUFFIXES)",
    )
    made = {path.suffix for path in media.iterdir()}
    check(made == set(accepted.split()), "there is a recording of every accepted type")


def run_jobs(stack: Stack, media: Path) -> int:
    """Submit every recording and check every job; return the number of jobs."""
    jobs = [
        (path.name, stack.submit(path, {}), "deepgram")
        for path in sorted(media.iterdir())
    ]
    jobs.append(
        (
            "tone.wav with ElevenLabs",
            stack.submit(media / "tone.wav", {"provider": "elevenlabs"}),
            "elevenlabs",
        )
    )
    for label, job_id, provider in jobs:
        check_results(stack, label, job_id, provider)
    return len(jobs)


def check_vendor_log(stack: Stack, jobs: int) -> None:
    """Check what the fake vendor received."""
    log = stack.compose("logs", "--no-log-prefix", "fake-vendor")
    received = [
        json.loads(line.split(MARKER, 1)[1])
        for line in log.splitlines()
        if MARKER in line
    ]
    check(len(received) == jobs, f"the vendor got one request per job ({jobs})")
    check(all(r["key_ok"] for r in received), "every request carried the key")
    check(all(r["flac"] for r in received), "every request carried prepared FLAC")
    deepgram = [r["query"] for r in received if r["vendor"] == "deepgram"]
    check(
        all(query["model"] == ["nova-3"] for query in deepgram),
        "Deepgram was asked for nova-3",
    )


def check_image(stack: Stack) -> None:
    """Check that every module imports and no ML or GPU package is installed."""
    output = stack.compose("exec", "-T", "worker", "python", "-c", INSPECT_IMAGE)
    distributions = json.loads(output.splitlines()[-1])
    found = [n for n in distributions if n.startswith(FORBIDDEN_DISTRIBUTIONS)]
    check(not found, f"no machine-learning Python packages {found or ''}")
    packages = stack.compose(
        "exec", "-T", "worker", "dpkg-query", "-W", "-f=${Package}\n"
    ).split()
    found = [
        name
        for name in packages
        if name.startswith(FORBIDDEN_DEBIAN) or name in FORBIDDEN_DEBIAN_EXACT
    ]
    check(not found, f"no GPU system packages {found or ''}")


def check_exposure(stack: Stack) -> None:
    """Check published ports, authentication and what the logs hold."""
    redis_ports = stack.port_bindings("redis")
    if stack.name == "prod":
        check(not redis_ports, "Redis publishes no port")
        answer = stack.compose(
            "exec", "-T", "redis", "sh", "-c", "unset REDISCLI_AUTH; redis-cli ping"
        )
        check("NOAUTH" in answer, "Redis refuses a client without the password")
        shown = "".join(stack.command_lines(s) for s in ("redis", "app", "worker"))
        check(
            "requirepass" in shown
            and stack.redis_password not in shown
            and stack.api_key not in shown,
            "no password or key is in a command line or healthcheck",
        )
        status, _ = stack.request("/api/v1/status/x", key="not-a-key")
        check(status == 401, "the API refuses a wrong key")
    else:
        hosts = {b["HostIp"] for bs in redis_ports.values() for b in bs}
        check(hosts == {"127.0.0.1"}, "Redis is published on loopback only")
    logs = stack.compose("logs", "app", "worker")
    leaked = [s for s in (KEY, stack.api_key, stack.redis_password) if s in logs]
    check(not leaked, "no key or password appears in the app and worker logs")
    left = stack.compose("exec", "-T", "worker", "ls", "-A", "/app/temp")
    check(not left.strip(), "no temporary file is left after the jobs")


def clean_up(stack: Stack, *arguments: str) -> None:
    """Run a command after a failed check, reporting instead of raising.

    A second failure here would replace the message of the check that failed.
    """
    try:
        print(stack.compose(*arguments), file=sys.stderr)
    except (SystemExit, OSError, subprocess.SubprocessError) as error:
        print(f"could not run compose {arguments[0]}: {error}", file=sys.stderr)


def run(stack: Stack, args: argparse.Namespace) -> None:
    """Run one stack from start to teardown."""
    print(f"== {stack.name}: project {stack.project}, port {stack.port}", flush=True)
    # The teardown removes volumes, so they must all be ones this run made.
    if stack.compose("ps", "--all", "--quiet").strip() or stack.volumes():
        msg = f"FAILED: project {stack.project} already has containers or volumes"
        raise SystemExit(msg)
    try:
        if not args.no_build:
            stack.compose("build", "app", timeout=1800, quiet=False)
        stack.compose("up", "--detach", "--no-build", "--wait", "--wait-timeout", "240")
        passed("the API, the worker and Redis are healthy")
        status, _ = stack.request("/health")
        check(status == 200, "/health answers")
        check_image(stack)
        with tempfile.TemporaryDirectory() as directory:
            stack.compose("exec", "-T", "worker", "sh", "-c", MAKE_MEDIA)
            stack.compose("cp", "worker:/tmp/media/.", directory)
            check_media(stack, Path(directory))
            jobs = run_jobs(stack, Path(directory))
        check_vendor_log(stack, jobs)
        check_exposure(stack)
        # An idle worker stops at SIGTERM without waiting out its grace period.
        started = time.monotonic()
        stack.compose("stop", "worker", timeout=120)
        check(time.monotonic() - started < 30, "the idle worker stops promptly")
    except BaseException:
        clean_up(stack, "logs", "--tail", "80")
        clean_up(stack, *TEARDOWN)
        raise
    # After a passing run, a teardown that fails is itself a failure.
    stack.compose(*TEARDOWN)


def main() -> None:
    """Parse the command line and run the chosen stacks."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("stacks", nargs="*", metavar="stack", help="dev, prod or both")
    parser.add_argument("--project", default="audio-processor-e2e")
    parser.add_argument("--image-tag", default="e2e", help="tag of audio_processor")
    parser.add_argument("--no-build", action="store_true", help="use the built image")
    parser.add_argument(
        "--extra-file",
        action="append",
        default=[],
        help="another compose file, for a local build workaround",
    )
    args = parser.parse_args()
    if unknown := set(args.stacks) - set(STACKS):
        parser.error(f"unknown stack: {', '.join(sorted(unknown))}")
    with tempfile.NamedTemporaryFile(suffix=".env") as env_file:
        for name in args.stacks or list(STACKS):
            run(Stack(name, args, Path(env_file.name)), args)
    print("All checks passed.")


if __name__ == "__main__":
    main()
