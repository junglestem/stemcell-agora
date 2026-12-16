"""One normalisation for every name the semantics app compares: lowercase Unicode letter-and-digit tokens.

"junglestem.com", "junglestem-com" and "Junglestem COM" are the same token sequence, so a hostname, its slug and the way a viewer
types it all match one key. Punctuation never matters; a plural is not guessed (a key is declared in the forms it is used in).

Tokens are Unicode words, not ASCII words: a question written (in part) in any script keeps those words, so a name the resolver does not
know stays in the question as an unmatched word instead of vanishing from it. (An ASCII-only tokenizer dropped `東京` and `Москва` outright,
which let the remainder of the question look like an enumerated roster shape.) Text is NFKC-normalised first, so full-width and compatibility
forms compare equal to their plain spellings, and the straight and curly apostrophes are both dropped (`What's`, `What’s`).
"""
from __future__ import annotations

import re
import unicodedata

_TOKEN = re.compile(r"[^\W_]+")  # letters and digits of any script; an underscore separates, as it always did
_APOSTROPHES = str.maketrans("", "", "'’‘ʼ＇")
_IGNORABLE = frozenset("PZ")     # punctuation and separators carry no word; a symbol, a mark or a control character might (an emoji, a combining accent)


def normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower().translate(_APOSTROPHES)


def tokens(text: str) -> tuple[str, ...]:
    return tuple(_TOKEN.findall(normal(text)))


def case_tokens(text: str) -> tuple[str, ...]:
    """The same tokens as `tokens`, with their original case kept, so a proper name can be told from a word the grammar already has.
    A caller that finds a different count from `tokens` cannot trust the alignment and should fail closed."""
    raw = unicodedata.normalize("NFKC", text or "").translate(_APOSTROPHES)
    return tuple(_TOKEN.findall(raw))


_ONES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
         "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def spell(n: int) -> str:
    """A count in words. Text a viewer reads in a composed view carries no digits (Lang is digit-free), so a coverage sentence spells its numbers."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else "")
    return "many"


def token_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of each token in `normal(text)`, in the order `tokens` yields them, so a token index can be tied back to its place in the
    text (to tell whether a comma sits INSIDE a name, `Perry, GA`, or between words)."""
    return [m.span() for m in _TOKEN.finditer(normal(text))]


def stray(text: str) -> list[str]:
    """Characters in the text that are neither part of a token, nor whitespace, nor punctuation: symbols, marks, controls, anything the tokenizer
    drops that is not a plain separator. A question holding one is not fully accounted for, whatever the remaining words say."""
    out = []
    for char in normal(text):
        if _TOKEN.fullmatch(char) or char.isspace() or char == "_":
            continue
        if unicodedata.category(char)[0] not in _IGNORABLE:
            out.append(char)
    return out
