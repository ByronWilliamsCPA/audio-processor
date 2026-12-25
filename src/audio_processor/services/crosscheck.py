"""Compare two transcripts of the same audio, word by word.

Ported from the cross-check of the asr-transcription study. The comparison is
pure: it reads two ``TranscriptionResult`` objects and changes neither. A
difference says where a person should listen. It does not say which vendor is
right, and two vendors can agree on a wrong word.

Both transcripts are first reduced to comparison tokens, so that formatting
("four point seven" and "4.7") is not reported as a difference. Number,
contraction and filler rules are English only.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from decimal import Decimal
from difflib import SequenceMatcher
from itertools import pairwise
from typing import TYPE_CHECKING, Final, Literal

from audio_processor.services.turns import speech_words

if TYPE_CHECKING:
    from collections.abc import Sequence

    from audio_processor.core.models import TranscriptionResult
    from audio_processor.services.turns import SpokenWord

DifferenceKind = Literal[
    "number", "proper_name", "word_substitution", "insertion_deletion"
]

FILLERS: Final = frozenset(
    {"uh", "um", "er", "ah", "hmm", "mm", "uhm", "umm", "erm", "mhm"}
)
_WORD_EXPANSIONS: Final = {
    "gonna": "going to",
    "wanna": "want to",
    "gotta": "got to",
    "kinda": "kind of",
    "sorta": "sort of",
    "lemme": "let me",
    "gimme": "give me",
    "cuz": "because",
    "alright": "all right",
    "ok": "okay",
}
_CONTRACTION_WORDS: Final = {
    "can't": "can not",
    "won't": "will not",
    "shan't": "shall not",
    "ain't": "is not",
    "y'all": "you all",
    "'cause": "because",
    "let's": "let us",
}


def _word_set(*lines: str) -> frozenset[str]:
    """Build a set from space-separated words.

    Args:
        *lines (str): The words.

    Returns:
        frozenset[str]: One entry per word.
    """
    return frozenset(" ".join(lines).split())


_IS_BASES: Final = _word_set(
    "it that there what he she here who where how when why everything something ",
    "nothing one this",
)
_SUFFIX_WORDS: Final = {
    "re": "are",
    "ve": "have",
    "ll": "will",
    "m": "am",
    "d": "would",
}
_ROMAN: Final = {
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "xi": 11,
    "xii": 12,
}


def _numbered(*lines: str, start: int = 0, step: int = 1) -> dict[str, int]:
    """Map space-separated number words to evenly spaced values.

    Args:
        *lines (str): The words in ascending order.
        start (int): Value of the first word.
        step (int): Difference between neighbours.

    Returns:
        dict[str, int]: Word to value.
    """
    words = " ".join(lines).split()
    return {word: start + i * step for i, word in enumerate(words)}


_UNITS: Final = _numbered("zero one two three four five six seven eight nine")
_TEENS: Final = _numbered(
    "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen",
    start=10,
)
_TENS: Final = _numbered(
    "twenty thirty forty fifty sixty seventy eighty ninety", start=20, step=10
)
_SCALES: Final = {
    "thousand": 10**3,
    "million": 10**6,
    "billion": 10**9,
    "trillion": 10**12,
}
_ORDINALS: Final = {
    **_numbered(
        "first second third fourth fifth sixth seventh eighth ninth tenth eleventh ",
        "twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth ",
        "nineteenth twentieth",
        start=1,
    ),
    "thirtieth": 30,
    "fortieth": 40,
    "fiftieth": 50,
}
_DECADES: Final = {
    word: f"{value}s"
    for word, value in _numbered(
        "twenties thirties forties fifties sixties seventies eighties nineties",
        start=20,
        step=10,
    ).items()
}
# Which kind of number word may follow which: unit, teen, tens ("D"), hundred, scale.
_ALLOWED_AFTER: Final = {
    "": "UTD",
    "U": "HS",
    "T": "HS",
    "D": "US",
    "H": "UTDS",
    "S": "UTDH",
}
# Capitalised discourse words that are not names even in mid-sentence.
STOP_CAPS: Final = _word_set(
    "i right yeah yes no sure okay so and but the well now thanks thank all any if we ",
    "it that this there what how you why when also can could would do did is are or",
)
_SUFFIX_SCALE: Final = {"k": 10**3, "m": 10**6, "b": 10**9, "bn": 10**9}
_NUMBER: Final = re.compile(r"(\d+(?:\.\d+)?)(st|nd|rd|th|bn|k|m|b|s)?")
# Grouped thousands, an optional decimal part, then an optional whole-word suffix.
# A suffix counts only when no letter follows, so "10km" is 10 and the word "km".
_PIECE: Final = re.compile(
    "|".join(
        (
            r"\$|%",
            # A minus sign: it starts a word and a number follows. A hyphen
            # inside a word or a range does neither.
            r"(?<![^\s(\[])[-\u2212](?=\$?\d)",
            r"\d+(?:,\d{3})*(?:\.\d+)?(?:(?:st|nd|rd|th|bn|k|m|b|s)(?![^\W\d_]))?",
            r"[^\W\d_]+(?:['\u2019][^\W\d_]+)*",
        )
    )
)
_PLAIN_NUMBER: Final = re.compile(r"\d+(\.\d+)?(st|nd|rd|th|s)?")
# "401k" names a retirement plan, so it stays 401 and the word k.
_PLAN_NUMBERS: Final = frozenset({"401"})
# Largest differing block, in table cells, that is paired exactly.
_MAX_DP_CELLS: Final = 4000
# A long transcript is aligned in pieces of at least this many tokens, cut where
# a run of _ANCHOR_TOKENS occurs once in each transcript.
_SEGMENT_TOKENS: Final = 300
_ANCHOR_TOKENS: Final = 4
# Two words further apart than this are never paired as one substitution.
_MAX_PAIR_GAP_SECONDS: Final = 5.0


# =============================================================================
# Normalisation
# =============================================================================


@dataclass(frozen=True, slots=True)
class Token:
    """One comparison token and the words it came from.

    Attributes:
        text (str): Normalised text.
        start (float): Start in seconds.
        end (float): End in seconds.
        confidence (float | None): Lowest confidence of its words.
        raw (str): The vendor's own words.
        first (int): Index of its first word in the word list.
        last (int): Index of its last word.
        capitalised (bool): Capitalised in mid-sentence, so probably a name.
    """

    text: str
    start: float
    end: float
    confidence: float | None
    raw: str
    first: int
    last: int
    capitalised: bool = False


@dataclass(frozen=True, slots=True)
class _Part:
    """A piece of one word before number words are merged.

    Attributes:
        text (str): Normalised text.
        first (int): First source word.
        last (int): Last source word.
        kind (str): ``word``, ``num`` or ``marker`` (a currency sign).
        value (Decimal | None): Value of a number that has one.
        lead (bool): Whether it starts the source word.
    """

    text: str
    first: int
    last: int
    kind: str
    value: Decimal | None = None
    lead: bool = True


def _canon(value: Decimal) -> str:
    """Write a number plainly, without trailing zeros.

    Args:
        value (Decimal): The number.

    Returns:
        str: For example ``4.7`` or ``1000``.
    """
    return format(value.normalize(), "f")


def _ordinal_text(number: int) -> str:
    """Write a number as an English ordinal.

    Args:
        number (int): The number.

    Returns:
        str: For example ``21st``.
    """
    suffix = (
        "th"
        if 10 <= number % 100 <= 20
        else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    )
    return f"{number}{suffix}"


def _expand_contraction(piece: str) -> list[str]:
    """Split a word with an apostrophe into the words it stands for.

    Args:
        piece (str): One lower-case word.

    Returns:
        list[str]: The expanded words.
    """
    piece = piece.replace("\u2019", "'")
    if piece in _CONTRACTION_WORDS:
        return _CONTRACTION_WORDS[piece].split()
    base, _, suffix = piece.partition("'")
    if piece.endswith("n't") and len(piece) > 3:
        return [piece[:-3], "not"]
    if suffix in _SUFFIX_WORDS:
        return [base, _SUFFIX_WORDS[suffix]]
    if suffix == "s":
        return [base, "is"] if base in _IS_BASES else [base + "s"]
    return [piece.replace("'", "")]


def _number_parts(digits: str, index: int, *, lead: bool, money: bool) -> list[_Part]:
    """Read one digit piece as a number, an ordinal or a number plus a unit.

    A bare "m" is minutes or metres as often as million, so it scales a number
    only after a currency sign.

    Args:
        digits (str): Digit piece without thousands commas.
        index (int): Source word.
        lead (bool): Whether the piece starts the source word.
        money (bool): Whether a currency sign came before it.

    Returns:
        list[_Part]: One number, or a number and a unit word.
    """
    match = _NUMBER.fullmatch(digits)
    if match is None:  # pragma: no cover - the tokeniser only yields this shape
        return [_Part(digits, index, index, "word", lead=lead)]
    number, suffix = match.group(1), match.group(2)
    if suffix in {"st", "nd", "rd", "th", "s"}:
        return [_Part(digits, index, index, "num", lead=lead)]
    if suffix is None:
        value = Decimal(number)
    elif (suffix == "k" and number in _PLAN_NUMBERS) or (suffix == "m" and not money):
        return [
            _Part(number, index, index, "num", Decimal(number), lead),
            _Part(suffix, index, index, "word", lead=False),
        ]
    else:
        value = Decimal(number) * _SUFFIX_SCALE[suffix]
    return [_Part(_canon(value), index, index, "num", value, lead)]


def _word_parts(piece: str, index: int, *, lead: bool) -> list[_Part]:
    """Read one alphabetic piece by the English rules.

    Args:
        piece (str): Lower-case piece.
        index (int): Source word.
        lead (bool): Whether the piece starts the source word.

    Returns:
        list[_Part]: No parts for a filler, otherwise one or more.
    """
    if piece in FILLERS:
        return []
    if piece in _DECADES:
        return [_Part(_DECADES[piece], index, index, "num", lead=lead)]
    if piece in _ROMAN:
        value = Decimal(_ROMAN[piece])
        return [_Part(str(_ROMAN[piece]), index, index, "num", value, lead)]
    if piece in _WORD_EXPANSIONS:
        words = _WORD_EXPANSIONS[piece].split()
    elif "'" in piece or "\u2019" in piece:
        words = _expand_contraction(piece)
    else:
        words = [piece]
    return [
        _Part(word, index, index, "word", lead=lead and position == 0)
        for position, word in enumerate(words)
    ]


def _bare_words(text: str) -> list[str]:
    """Split text at everything that is not a letter, a digit or a mark.

    A regular expression's word characters leave out combining marks, which
    carry the vowels of Hindi, Thai and other scripts. Invisible format
    characters, such as joiners, are dropped without splitting the word.

    Args:
        text (str): Lower-case text.

    Returns:
        list[str]: The words.
    """
    kept: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category[0] in "LMN":
            kept.append(char)
        elif category != "Cf":
            kept.append(" ")
    return "".join(kept).split()


def _parts(text: str, index: int, *, english: bool) -> list[_Part]:
    """Split one vendor word into normalised parts.

    Args:
        text (str): The word, or for a transcript without words, many words.
        index (int): Position of the word.
        english (bool): Whether to apply the English rules.

    Returns:
        list[_Part]: Parts in reading order.
    """
    lowered = unicodedata.normalize("NFKC", text).lower()
    if not english:
        return [
            _Part(piece, index, index, "word", lead=position == 0)
            for position, piece in enumerate(_bare_words(lowered))
        ]
    parts: list[_Part] = []
    for match in _PIECE.finditer(lowered.replace("&", " and ")):
        piece = match.group(0)
        lead = not parts
        if piece in {"-", "\u2212"}:
            parts.append(_Part("minus", index, index, "word", lead=lead))
        elif piece == "$":
            parts.append(_Part("$", index, index, "marker", lead=lead))
        elif piece == "%":
            parts.append(_Part("percent", index, index, "word", lead=lead))
        elif piece[0].isdigit():
            money = any(p.text == "$" for p in parts)
            digits = piece.replace(",", "")
            parts.extend(_number_parts(digits, index, lead=lead, money=money))
        else:
            parts.extend(_word_parts(piece, index, lead=lead))
    return parts


def _word_at(parts: Sequence[_Part], position: int) -> str:
    """Text of a part when it is a plain word.

    Args:
        parts (Sequence[_Part]): All parts.
        position (int): Index, possibly past the end.

    Returns:
        str: The text, or an empty string.
    """
    if position < len(parts) and parts[position].kind == "word":
        return parts[position].text
    return ""


def _number(
    parts: Sequence[_Part], first: int, stop: int, value: Decimal
) -> tuple[_Part, int]:
    """Make one number part out of ``parts[first:stop]``.

    Args:
        parts (Sequence[_Part]): All parts.
        first (int): First part used.
        stop (int): One past the last part used.
        value (Decimal): Value of the number.

    Returns:
        tuple[_Part, int]: The number and the next unused position.
    """
    merged = _Part(
        _canon(value), parts[first].first, parts[stop - 1].last, "num", value
    )
    return merged, stop


def _scaled(
    parts: Sequence[_Part], first: int, stop: int, value: Decimal
) -> tuple[_Part, int]:
    """Apply any scale words ("million") that follow a number.

    Args:
        parts (Sequence[_Part]): All parts.
        first (int): First part of the number.
        stop (int): One past the number so far.
        value (Decimal): Value so far.

    Returns:
        tuple[_Part, int]: The number and the next unused position.
    """
    while _word_at(parts, stop) in _SCALES:
        value *= _SCALES[_word_at(parts, stop)]
        stop += 1
    return _number(parts, first, stop, value)


def _year(parts: Sequence[_Part], first: int) -> tuple[_Part, int] | None:
    """Read a spoken year such as "twenty twenty four".

    Args:
        parts (Sequence[_Part]): All parts.
        first (int): Position of the century word.

    Returns:
        tuple[_Part, int] | None: The year, or None when this is not one.
    """
    century, second = _word_at(parts, first), _word_at(parts, first + 1)
    if century not in {"nineteen", "twenty"}:
        return None
    if second not in _TENS and second not in _TEENS:
        return None
    base = 19 if century == "nineteen" else 20
    year = base * 100 + (_TENS.get(second) or _TEENS[second])
    stop = first + 2
    if second in _TENS and _UNITS.get(_word_at(parts, stop), 0) > 0:
        year += _UNITS[_word_at(parts, stop)]
        stop += 1
    return _number(parts, first, stop, Decimal(year))


def _number_word(piece: str, state: str) -> tuple[str, int] | None:
    """Kind and value of a number word.

    Args:
        piece (str): Word.
        state (str): Kind of the previous number word.

    Returns:
        tuple[str, int] | None: The kind and value, or None.
    """
    if piece == "zero" and state:
        return None
    for kind, table in (("U", _UNITS), ("T", _TEENS), ("D", _TENS), ("S", _SCALES)):
        if piece in table:
            return kind, table[piece]
    return ("H", 100) if piece == "hundred" else None


def _cardinal(parts: Sequence[_Part], first: int) -> tuple[int, int, int | None]:
    """Read a run of number words.

    Args:
        parts (Sequence[_Part]): All parts.
        first (int): Where the run may start.

    Returns:
        tuple[int, int, int | None]: Value, next unused position and, for
        "twenty first", the ordinal unit that ends it.
    """
    total, current, state, stop = 0, 0, "", first
    while True:
        piece = _word_at(parts, stop)
        following = _word_at(parts, stop + 1)
        if (
            piece == "and"
            and state in {"H", "S"}
            and (following in _UNITS or following in _TEENS or following in _TENS)
        ):
            stop += 1
            continue
        if state == "D" and _ORDINALS.get(piece, 10) < 10:
            return total + current, stop + 1, _ORDINALS[piece]
        found = _number_word(piece, state)
        if found is None or found[0] not in _ALLOWED_AFTER[state]:
            break
        kind, value = found
        if kind in "UTD":
            current += value
        elif current == 0:
            break
        elif kind == "H":
            current *= 100
        else:
            total, current = total + current * value, 0
        state, stop = kind, stop + 1
        if piece == "zero":
            break
    return total + current, stop, None


def _cardinal_number(parts: Sequence[_Part], first: int) -> tuple[_Part, int] | None:
    """Read a number written as words, with any decimal part and scale words.

    Args:
        parts (Sequence[_Part]): All parts.
        first (int): Position to read from.

    Returns:
        tuple[_Part, int] | None: The merged number and the next position.
    """
    head = parts[first]
    total, stop, ordinal = _cardinal(parts, first)
    if stop == first:
        return None
    if ordinal is not None:
        text = _ordinal_text(total + ordinal)
        return _Part(text, head.first, parts[stop - 1].last, "num"), stop
    value = Decimal(total)
    if _word_at(parts, stop) == "point" and _word_at(parts, stop + 1) in _UNITS:
        stop += 1
        digits = ""
        while _word_at(parts, stop) in _UNITS:
            digits += str(_UNITS[_word_at(parts, stop)])
            stop += 1
        return _scaled(parts, first, stop, value + Decimal(f"0.{digits}"))
    return _number(parts, first, stop, value)


def _spoken_number(parts: Sequence[_Part], first: int) -> tuple[_Part, int] | None:
    """Read the number that starts at a position, if any.

    Args:
        parts (Sequence[_Part]): All parts.
        first (int): Position to read from.

    Returns:
        tuple[_Part, int] | None: The merged number and the next position.
    """
    head = parts[first]
    if head.kind == "num" and head.value is not None:
        return _scaled(parts, first, first + 1, head.value)
    word = _word_at(parts, first)
    if word in _ORDINALS:
        text = _ordinal_text(_ORDINALS[word])
        return _Part(text, head.first, head.last, "num"), first + 1
    year = _year(parts, first)
    if year is None and (word in _UNITS or word in _TEENS or word in _TENS):
        return _cardinal_number(parts, first)
    return year


def _merge_numbers(parts: Sequence[_Part]) -> list[_Part]:
    """Replace each run of parts that spells one number with one part.

    Args:
        parts (Sequence[_Part]): All parts in order.

    Returns:
        list[_Part]: Parts with numbers merged.
    """
    merged: list[_Part] = []
    position = 0
    while position < len(parts):
        found = (
            None
            if parts[position].kind == "marker"
            else _spoken_number(parts, position)
        )
        if found is None:
            merged.append(parts[position])
            position += 1
        else:
            merged.append(found[0])
            position = found[1]
    return merged


def is_capitalised(words: Sequence[SpokenWord], index: int) -> bool:
    """Tell whether a word looks like a name.

    A whole utterance standing in for its words is never counted: its first
    capital only starts a sentence.

    Args:
        words (Sequence[SpokenWord]): The transcript's words.
        index (int): Word to test.

    Returns:
        bool: True for a capital letter in mid-sentence.
    """
    letters = [c for c in words[index].text if c.isalpha()]
    if index == 0 or not letters or not letters[0].isupper():
        return False
    if words[index].word_index is None:
        return False
    if words[index].text.strip(".,!?;:\"'").lower() in STOP_CAPS:
        return False
    previous = words[index - 1].text.rstrip("\"')]\u201d\u2019")
    return not previous.endswith((".", "?", "!"))


def normalize_words(
    words: Sequence[SpokenWord], *, english: bool = True
) -> list[Token]:
    """Turn words into comparison tokens.

    Case, punctuation and hyphens are ignored. For English, number words and
    digits merge into one number, currency words are dropped, contractions and
    colloquial forms expand and fillers are dropped.

    Args:
        words (Sequence[SpokenWord]): Words in time order.
        english (bool): Whether to apply the English rules.

    Returns:
        list[Token]: Tokens in order.
    """
    parts: list[_Part] = []
    for index, word in enumerate(words):
        parts.extend(_parts(word.text, index, english=english))
    if english:
        parts = _merge_numbers(parts)
    tokens: list[Token] = []
    for part in parts:
        if part.kind == "marker" or (english and part.text in {"dollar", "dollars"}):
            continue
        span = words[part.first : part.last + 1]
        tokens.append(
            Token(
                text=part.text,
                start=span[0].start,
                end=max(w.end for w in span),
                confidence=min(
                    (w.confidence for w in span if w.confidence is not None),
                    default=None,
                ),
                raw=" ".join(w.text for w in span),
                first=part.first,
                last=part.last,
                capitalised=(
                    part.kind == "word"
                    and part.lead
                    and part.text not in STOP_CAPS
                    and is_capitalised(words, part.first)
                ),
            )
        )
    return tokens


# =============================================================================
# Alignment
# =============================================================================


@dataclass(frozen=True, slots=True)
class Position:
    """One aligned place: the tokens each side has there.

    Attributes:
        a (tuple[Token, ...]): Primary tokens, empty for an insertion.
        b (tuple[Token, ...]): Secondary tokens, empty for a deletion.
        kind (Literal["match", "sub", "a_only", "b_only"]): How they pair.
        repeat (bool): A one-sided word that repeats its neighbour.
    """

    a: tuple[Token, ...]
    b: tuple[Token, ...]
    kind: Literal["match", "sub", "a_only", "b_only"]
    repeat: bool = False


def _moves(
    a: Sequence[Token], b: Sequence[Token], i: int, j: int
) -> list[tuple[int, int, float]]:
    """Ways to advance the pairing table from one cell.

    Args:
        a (Sequence[Token]): Primary block.
        b (Sequence[Token]): Secondary block.
        i (int): Position in ``a``.
        j (int): Position in ``b``.

    Returns:
        list[tuple[int, int, float]]: Steps in each side and their cost.
    """
    moves: list[tuple[int, int, float]] = []
    if i < len(a):
        moves.append((1, 0, 1.0))
    if j < len(b):
        moves.append((0, 1, 1.0))
    if i >= len(a) or j >= len(b):
        return moves
    if abs(a[i].start - b[j].start) <= _MAX_PAIR_GAP_SECONDS:
        x, y = a[i].text, b[j].text
        alike = SequenceMatcher(None, x, y).ratio()
        moves.append((1, 1, 0.0 if x == y else 0.4 + 1.1 * (1.0 - alike)))
    # "non core" against "noncore", either way round.
    if i + 1 < len(a) and a[i].text + a[i + 1].text == b[j].text:
        moves.append((2, 1, 0.01))
    if j + 1 < len(b) and a[i].text == b[j].text + b[j + 1].text:
        moves.append((1, 2, 0.01))
    return moves


def _step(a: tuple[Token, ...], b: tuple[Token, ...]) -> Position:
    """Describe the tokens taken by one step of the pairing.

    Args:
        a (tuple[Token, ...]): Primary tokens.
        b (tuple[Token, ...]): Secondary tokens.

    Returns:
        Position: A match, substitution or one-sided position.
    """
    if a and b:
        same = "".join(t.text for t in a) == "".join(t.text for t in b)
        return Position(a, b, "match" if same else "sub")
    return Position(a, b, "a_only" if a else "b_only")


def _pair_block(a: Sequence[Token], b: Sequence[Token]) -> list[Position]:
    """Pair the words of one differing block by edit distance.

    Args:
        a (Sequence[Token]): Primary tokens.
        b (Sequence[Token]): Secondary tokens.

    Returns:
        list[Position]: Positions in order.
    """
    n, m = len(a), len(b)
    cost = [[float("inf")] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int]]] = [[(0, 0)] * (m + 1) for _ in range(n + 1)]
    cost[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            for di, dj, step_cost in _moves(a, b, i, j):
                total = cost[i][j] + step_cost
                if total < cost[i + di][j + dj] - 1e-12:
                    cost[i + di][j + dj] = total
                    back[i + di][j + dj] = (di, dj)
    positions: list[Position] = []
    i, j = n, m
    while i or j:
        di, dj = back[i][j]
        positions.append(_step(tuple(a[i - di : i]), tuple(b[j - dj : j])))
        i, j = i - di, j - dj
    positions.reverse()
    return positions


def _pair_by_index(a: Sequence[Token], b: Sequence[Token]) -> list[Position]:
    """Pair a block too large for edit distance, one word against one.

    This can only add differences, never hide one.

    Args:
        a (Sequence[Token]): Primary tokens.
        b (Sequence[Token]): Secondary tokens.

    Returns:
        list[Position]: Substitutions, then the leftover words of one side.
    """
    common = min(len(a), len(b))
    positions = [_step((a[i],), (b[i],)) for i in range(common)]
    positions += [_step((token,), ()) for token in a[common:]]
    return positions + [_step((), (token,)) for token in b[common:]]


def _mark_repeats(positions: list[Position]) -> list[Position]:
    """Mark one-sided words that repeat the neighbouring word of their side.

    Args:
        positions (list[Position]): Aligned positions.

    Returns:
        list[Position]: The same positions with stutters marked.
    """
    marked = list(positions)
    for k, position in enumerate(positions):
        if position.kind not in {"a_only", "b_only"}:
            continue
        side = 0 if position.kind == "a_only" else 1
        token = (position.a, position.b)[side][0].text
        before = (positions[k - 1].a, positions[k - 1].b)[side] if k else ()
        after = (
            (positions[k + 1].a, positions[k + 1].b)[side]
            if k + 1 < len(positions)
            else ()
        )
        if token in {t.text for t in (*before[-1:], *after[:1])}:
            marked[k] = replace(position, repeat=True)
    return marked


def _blocks(a: Sequence[Token], b: Sequence[Token]) -> list[tuple[int, ...]]:
    """Split two token lists into agreeing runs and differing blocks.

    A lone equal word between two differences is too weak to anchor on, so it
    joins them and the pairing decides.

    Args:
        a (Sequence[Token]): Primary tokens.
        b (Sequence[Token]): Secondary tokens.

    Returns:
        list[tuple[int, ...]]: ``(i1, i2, j1, j2, anchored)`` per block.
    """
    matcher = SequenceMatcher(
        None, [t.text for t in a], [t.text for t in b], autojunk=False
    )
    opcodes = matcher.get_opcodes()
    blocks: list[tuple[int, ...]] = []
    for n, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        weak = tag == "equal" and i2 - i1 == 1 and 0 < n < len(opcodes) - 1
        anchored = tag == "equal" and not weak
        if blocks and not anchored and not blocks[-1][4]:
            blocks[-1] = (blocks[-1][0], i2, blocks[-1][2], j2, 0)
        else:
            blocks.append((i1, i2, j1, j2, int(anchored)))
    return blocks


def _unique_runs(tokens: Sequence[Token]) -> dict[tuple[str, ...], int]:
    """Find the short runs of words that occur exactly once.

    Args:
        tokens (Sequence[Token]): One transcript.

    Returns:
        dict[tuple[str, ...], int]: Run to its position, in order of position.
    """
    first: dict[tuple[str, ...], int] = {}
    repeated: set[tuple[str, ...]] = set()
    for index in range(len(tokens) - _ANCHOR_TOKENS + 1):
        run = tuple(t.text for t in tokens[index : index + _ANCHOR_TOKENS])
        if first.setdefault(run, index) != index:
            repeated.add(run)
    return {run: index for run, index in first.items() if run not in repeated}


def _segments(a: Sequence[Token], b: Sequence[Token]) -> list[tuple[int, ...]]:
    """Cut two long transcripts where both clearly say the same thing.

    difflib takes minutes on the words of a two hour meeting. A cut is made
    only at a run that occurs once in each transcript at about the same time,
    which any alignment would match anyway.

    Args:
        a (Sequence[Token]): Primary tokens.
        b (Sequence[Token]): Secondary tokens.

    Returns:
        list[tuple[int, ...]]: ``(i1, i2, j1, j2)`` per piece, covering both.
    """
    cuts = [(0, 0)]
    if max(len(a), len(b)) > _SEGMENT_TOKENS:
        others = _unique_runs(b)
        for run, i in _unique_runs(a).items():
            j = others.get(run)
            last_i, last_j = cuts[-1]
            if (
                j is not None
                and i - last_i >= _SEGMENT_TOKENS
                and j > last_j
                and abs(a[i].start - b[j].start) <= _MAX_PAIR_GAP_SECONDS
            ):
                cuts.append((i, j))
    cuts.append((len(a), len(b)))
    return [(i1, i2, j1, j2) for (i1, j1), (i2, j2) in pairwise(cuts)]


def align(a: Sequence[Token], b: Sequence[Token]) -> tuple[list[Position], int]:
    """Align two token lists.

    Args:
        a (Sequence[Token]): Primary tokens.
        b (Sequence[Token]): Secondary tokens.

    Returns:
        tuple[list[Position], int]: Positions in order, and how many differing
        blocks were too large to pair exactly.
    """
    positions: list[Position] = []
    unpaired = 0
    blocks = [
        (i1 + a0, i2 + a0, j1 + b0, j2 + b0, anchored)
        for a0, a1, b0, b1 in _segments(a, b)
        for i1, i2, j1, j2, anchored in _blocks(a[a0:a1], b[b0:b1])
    ]
    for i1, i2, j1, j2, anchored in blocks:
        left, right = a[i1:i2], b[j1:j2]
        if anchored:
            positions += [
                Position((x,), (y,), "match") for x, y in zip(left, right, strict=True)
            ]
        elif not left or not right:
            positions += _pair_by_index(left, right)
        elif len(left) * len(right) > _MAX_DP_CELLS:
            unpaired += 1
            positions += _pair_by_index(left, right)
        else:
            positions += _pair_block(left, right)
    return _mark_repeats(positions), unpaired


# =============================================================================
# Comparison of two transcripts
# =============================================================================


@dataclass(frozen=True, slots=True)
class Difference:
    """One place where the two transcripts disagree.

    Attributes:
        position (int): Index of the aligned position, used to find runs.
        kind (DifferenceKind): What sort of disagreement this is.
        side (Literal["both", "primary", "secondary"]): Who has words here.
        primary_words (tuple[int, ...]): Indices into ``speech_words(primary)``.
        primary_text (str): The primary vendor's words.
        secondary_text (str): The second vendor's words.
        start (float): Start in seconds.
        end (float): End in seconds.
        confidence (float | None): Lowest primary confidence here.
        repeat (bool): A one-sided stutter.
    """

    position: int
    kind: DifferenceKind
    side: Literal["both", "primary", "secondary"]
    primary_words: tuple[int, ...]
    primary_text: str
    secondary_text: str
    start: float
    end: float
    confidence: float | None
    repeat: bool


@dataclass(frozen=True, slots=True)
class CrossCheck:
    """The result of comparing two transcripts.

    Attributes:
        positions (int): Aligned positions.
        agreed (int): Positions where the normalised words are the same.
        differences (tuple[Difference, ...]): The other positions, in order.
        unpaired_blocks (int): Differing blocks paired by index only.
    """

    positions: int
    agreed: int
    differences: tuple[Difference, ...]
    unpaired_blocks: int


def _kind(position: Position) -> DifferenceKind:
    """Classify a disagreement.

    Args:
        position (Position): A position that is not a match.

    Returns:
        DifferenceKind: One-sided words are insertions or deletions; paired
        words are a number, a name or a plain substitution.
    """
    if position.kind in {"a_only", "b_only"}:
        return "insertion_deletion"
    tokens = (*position.a, *position.b)
    if any(_PLAIN_NUMBER.fullmatch(t.text) for t in tokens):
        return "number"
    if any(t.capitalised for t in tokens):
        return "proper_name"
    return "word_substitution"


def _difference(number: int, position: Position) -> Difference:
    """Record one disagreement.

    Args:
        number (int): Index of the position.
        position (Position): The disagreement.

    Returns:
        Difference: What differs and when.
    """
    both = (*position.a, *position.b)
    words = sorted({i for t in position.a for i in range(t.first, t.last + 1)})
    side: Literal["both", "primary", "secondary"] = "both"
    if not position.a or not position.b:
        side = "primary" if position.a else "secondary"
    return Difference(
        position=number,
        kind=_kind(position),
        side=side,
        primary_words=tuple(words),
        primary_text=" ".join(dict.fromkeys(t.raw for t in position.a)),
        secondary_text=" ".join(dict.fromkeys(t.raw for t in position.b)),
        start=min(t.start for t in both),
        end=max(t.end for t in both),
        confidence=min(
            (t.confidence for t in position.a if t.confidence is not None),
            default=None,
        ),
        repeat=position.repeat,
    )


def compare_transcripts(
    primary: TranscriptionResult, secondary: TranscriptionResult
) -> CrossCheck:
    """Compare the words of two transcripts of the same audio.

    Args:
        primary (TranscriptionResult): The transcript being reviewed.
        secondary (TranscriptionResult): The second opinion.

    Returns:
        CrossCheck: Where they differ. Neither input is changed.
    """
    english = primary.metadata.language.lower().startswith("en")
    a = normalize_words(speech_words(primary), english=english)
    b = normalize_words(speech_words(secondary), english=english)
    positions, unpaired = align(a, b)
    differences = tuple(
        _difference(number, position)
        for number, position in enumerate(positions)
        if position.kind != "match"
    )
    return CrossCheck(
        positions=len(positions),
        agreed=len(positions) - len(differences),
        differences=differences,
        unpaired_blocks=unpaired,
    )
