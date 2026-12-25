"""Check the names and terms a caller asks a speech-to-text vendor to expect.

The limits are the stricter of the two vendors', so a list that passes here is
accepted by either one.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import TYPE_CHECKING, Final

from audio_processor.core.exceptions import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable

MAX_KEYTERMS: Final = 100
MAX_KEYTERM_CHARS: Final = 50
MAX_KEYTERM_WORDS: Final = 5
# Deepgram rejects a request whose terms exceed this many tokens in total.
MAX_KEYTERM_TOKENS: Final = 500
# Far more than a list within the limits needs, and little enough to split at
# once.
MAX_KEYTERM_INPUT_CHARS: Final = 20_000
# ElevenLabs rejects these characters.
FORBIDDEN_CHARACTERS: Final = "<>{}[]\\"

# A comma inside one term is not an error at Deepgram: it silently boosts
# nothing. So commas and line breaks always separate terms.
_SEPARATORS: Final = re.compile(r"[,\r\n]+")


def parse_keyterms(value: str | Iterable[str] | None) -> tuple[str, ...]:
    """Split, clean and validate a list of key terms.

    Commas and line breaks separate terms, both in a single string and inside
    each item of a list. Runs of whitespace become one space, empty entries are
    dropped, and repeats (ignoring case) keep their first spelling.

    Args:
        value (str | Iterable[str] | None): One comma-separated string, several
            strings, or None.

    Returns:
        tuple[str, ...]: The terms in the order first given.

    Raises:
        ValidationError: If a term is too long, has too many words, is not valid
            text or holds a character a vendor rejects, or if the list as a
            whole is too large.
    """
    if value is None:
        return ()
    items = [value] if isinstance(value, str) else list(value)
    # #CRITICAL: timing: the API parses on its event loop, and an upload form
    # can carry hundreds of megabytes of key terms. Measure before splitting.
    # #VERIFY: tests/unit/test_asr_keyterms.py times a very large form.
    if sum(len(item) for item in items) > MAX_KEYTERM_INPUT_CHARS:
        msg = (
            "The key terms are too long: at most "
            f"{MAX_KEYTERM_INPUT_CHARS} characters in all"
        )
        raise ValidationError(msg, field="keyterms")

    terms: dict[str, str] = {}
    for item in items:
        for piece in _SEPARATORS.split(item):
            term = " ".join(piece.split())
            if not term:
                continue
            _check_term(term)
            _ = terms.setdefault(term.casefold(), term)

    result = tuple(terms.values())
    if len(result) > MAX_KEYTERMS:
        msg = f"At most {MAX_KEYTERMS} key terms are allowed, got {len(result)}"
        raise ValidationError(msg, field="keyterms")
    # #ASSUME: external-resources: Deepgram counts tokens with its own tokenizer,
    # which is not published; three characters per token overestimates English.
    # #VERIFY: a list this check accepts must not get a "Keyterm limit exceeded"
    # response from Deepgram.
    tokens = sum(math.ceil(len(word) / 3) for term in result for word in term.split())
    if tokens > MAX_KEYTERM_TOKENS:
        msg = (
            f"The key terms are too long together: about {tokens} tokens, "
            f"at most {MAX_KEYTERM_TOKENS}. Send fewer or shorter terms."
        )
        raise ValidationError(msg, field="keyterms")
    return result


def _check_term(term: str) -> None:
    """Reject a single term a vendor would not accept.

    Args:
        term (str): Term with whitespace already collapsed.

    Raises:
        ValidationError: If the term breaks a limit.
    """
    # An unpaired surrogate cannot be encoded for any request. The term is left
    # out of this error, which could not be encoded for a response either.
    if any(unicodedata.category(char) == "Cs" for char in term):
        msg = "A key term holds bytes that are not valid text"
        raise ValidationError(msg, field="keyterms")
    if len(term) > MAX_KEYTERM_CHARS:
        msg = f"A key term may have at most {MAX_KEYTERM_CHARS} characters"
    elif len(term.split()) > MAX_KEYTERM_WORDS:
        msg = f"A key term may have at most {MAX_KEYTERM_WORDS} words"
    elif any(char in FORBIDDEN_CHARACTERS for char in term):
        msg = f"A key term may not contain any of {FORBIDDEN_CHARACTERS}"
    elif any(unicodedata.category(char) == "Cc" for char in term):
        msg = "A key term may not contain control characters"
    else:
        return
    raise ValidationError(msg, field="keyterms", value=term)
