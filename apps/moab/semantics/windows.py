"""The time domain: the one parser and the one resolver for every window a question can name (#167; owner ruling, #48 D1).

A question names a stretch of the record in ordinary words, and any phrasing is PARSED, never matched against a list of known windows:

  * a lookback: any `<count> <unit>`, digits or words ("last 6 hours", "the past six hours", "ninety minutes", "an hour and a half", "one hour and thirty minutes",
    "one hour thirty minutes", "1 hour 30 minutes", "two weeks ago", "half an hour", "past week"). The units and the words that make a bare unit a count of one are declared once, in the pack (`thesaurus.lookback`); the count is a grammar (`read_duration`),
    so no count is enumerated. A lookback of an exact legacy span keeps its id (`hour`, `day`, `week`...), so stored views keep meaning what they meant; every other span is
    the digit-free token `last_<count>_<unit>` (`last_six_hours`), which Lang can carry.
  * a named window the pack declares (`today`, `yesterday`, `since this morning`, `last week`) and `since <time>`.

The phrases and the units are the pack thesaurus (`windows`, `lookback` and `buckets` on the lexicon packs). `register` teaches them to M1's closed grammar
(`grammar.register_expression`), which is what stops `since` inside one of them from vetoing a bind. This module does not keep a second list of phrases or a second
duration parser, and nothing else does (the composer's answer builders ask here). It matches what the pack declares, and it turns a window id into a UTC interval in the
asking user's zone. An unknown or missing zone is UTC, and the payload says so. No deployment zone is hardcoded.

`series_bounds` is the resolver the facts seam calls (`facts.register_window_resolver`): a series and a log both read the interval it returns, so a window is honoured the
same way wherever it is asked. What the record actually holds (each source's snapshot interval, its retention, where it begins) is the facts seam's to publish; this
module says which interval was asked.

"Today" runs from local midnight through the frozen clock. "This morning" starts at 06:00 local, "noon" at
12:00 local, each the most recent such instant at or before the clock unless the phrase says "today" and that
instant is still ahead. "Last week" is the previous complete local week, Monday through Monday, half-open.
"Since <time>" is that clock time. Buckets anchor at the resolved start; the facts service rolls them up.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from functools import cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apps.core.services import utcnow

from .packs import shipped
from .text import normal, spell, token_spans, tokens

# Ids the clock arithmetic below implements. A pack phrase names one of these; the phrase text stays in the pack. A contract test ties this set to the pack's
# `thesaurus.windows`, so a window the pack declares and the code cannot resolve (or the reverse) fails the build. `since_time` and `lookback` are patterns, not tokens.
WINDOW_IDS = frozenset({"today", "yesterday", "since_morning", "since_noon", "since_noon_today", "since_time", "last_week", "lookback"})
PATTERN_IDS = frozenset({"since_time", "lookback"})
MORNING_HOUR = 6  # local start of "this morning"

_HOUR_WORDS = ("twelve", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven")
_HOUR_OF = {word: index for index, word in enumerate(_HOUR_WORDS)}
_ONES = "one|two|three|four|five|six|seven|eight|nine"
_TEENS = "ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen"
_TENS = "twenty|thirty|forty|fifty"
_MINUTE = rf"(?:oclock|{_TEENS}|{_ONES}|(?:{_TENS})(?:[\s-](?:{_ONES}))?)"
_NAMED_CLOCK = {"midnight": (0, 0), "noon": (12, 0)}


@dataclass(frozen=True)
class SeriesWindow:
    """The absolute window a question named, and the bucket phrase if it named one (else "")."""
    token: str
    bucket: str
    label: str


@dataclass(frozen=True)
class Bounds:
    """A resolved absolute window. `since`/`until` are UTC. `exclusive` means a reading at `until` is the next window."""
    since: datetime
    until: datetime
    exclusive: bool
    label: str
    zone: str
    fallback: bool
    now: datetime
    pending: bool = False  # the named instant is still ahead today, so the window is empty on purpose
    relative: bool = False  # a lookback: that long, ending now. It has no zone to say


@dataclass(frozen=True)
class _Hit:
    start: int
    end: int
    kind: str  # "window" or "bucket"
    token: str
    label: str


# --- the lookback grammar ----------------------------------------------------------------------------------------
#
# What a pack declares (`thesaurus.lookback`): the units, the leads, the ids an exact span keeps, the defaults. What the code below is: the grammar of a count and a unit.
# Nothing here lists a phrase. "Last six hours", "past 90 minutes", "an hour and a half", "one hour and thirty minutes", "one hour thirty minutes",
# "1 hour 30 minutes", "two weeks ago" and "half an hour" are all one reading of one grammar.

MAX_COUNT = 999  # the largest count a token spells (a viewer who asks for more asks in a coarser unit, or is told the span cannot be drawn)
_ONE_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}
_TEEN_WORDS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS_WORDS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_SMALL = {**{word: n for word, n in _ONE_WORDS.items()}, **_TEEN_WORDS}
_FRACTIONS = {"half": Fraction(1, 2), "quarter": Fraction(1, 4)}
_PER = frozenset({"every", "each", "per"})  # a duration led by one of these is a bucket width, not a lookback
_ARTICLES = frozenset({"a", "an"})


@dataclass(frozen=True)
class Unit:
    id: str
    seconds: int
    words: frozenset


@dataclass(frozen=True)
class Declaration:
    leads: frozenset
    units: tuple  # Unit, finest first
    named: tuple  # (id, seconds)
    default_series: str
    default_log: str

    @property
    def by_word(self) -> dict:
        return {word: unit for unit in self.units for word in unit.words}

    @property
    def by_id(self) -> dict:
        return {unit.id: unit for unit in self.units}


@cache
def declaration() -> Declaration:
    """The lookback vocabulary the shipped packs declare. Exactly one pack owns it (a contract test holds that), and the units come from nowhere else."""
    found = [pack.thesaurus["lookback"] for pack in shipped() if "lookback" in pack.thesaurus]
    if len(found) != 1:
        raise RuntimeError(f"exactly one lexicon pack declares thesaurus.lookback; {len(found)} do")
    raw = found[0]
    units = tuple(sorted((Unit(u["id"], u["seconds"], frozenset(w.lower() for w in u["words"])) for u in raw["units"]), key=lambda u: u.seconds))
    return Declaration(frozenset(w.lower() for w in raw["leads"]), units, tuple((n["id"], n["seconds"]) for n in raw.get("named", [])), raw["default_series"], raw["default_log"])


def spell_words(count: int) -> list[str]:
    """A count of 1..999 as words (`ninety`, `one hundred twenty five`); the Lang a window id lives in carries no digits."""
    if not 1 <= count <= MAX_COUNT:
        raise ValueError(f"cannot spell {count}")
    if count < 20:
        return [next(w for w, n in _SMALL.items() if n == count)]
    if count < 100:
        tens, ones = divmod(count, 10)
        return [next(w for w, n in _TENS_WORDS.items() if n == tens * 10)] + ([next(w for w, n in _ONE_WORDS.items() if n == ones)] if ones else [])
    hundreds, rest = divmod(count, 100)
    return [next(w for w, n in _ONE_WORDS.items() if n == hundreds), "hundred"] + (spell_words(rest) if rest else [])


def _read_below_hundred(tokens, at: int) -> tuple[int, int] | None:
    word = tokens[at] if at < len(tokens) else None
    if word in _SMALL:
        return _SMALL[word], at + 1
    if word in _TENS_WORDS:
        value = _TENS_WORDS[word]
        if at + 1 < len(tokens) and tokens[at + 1] in _ONE_WORDS:
            return value + _ONE_WORDS[tokens[at + 1]], at + 2
        return value, at + 1
    return None


def _read_cardinal(tokens, at: int) -> tuple[int, int] | None:
    """A whole number in words, 1..999: `six`, `twenty four`, `ninety`, `one hundred`, `a hundred and fifty`, `two hundred ten`."""
    if at >= len(tokens):
        return None
    head = tokens[at]
    if (head in _ONE_WORDS or head in _ARTICLES) and at + 1 < len(tokens) and tokens[at + 1] == "hundred":
        value, end = (_ONE_WORDS.get(head, 1)) * 100, at + 2
        if end < len(tokens) and tokens[end] == "and":
            end += 1
        rest = _read_below_hundred(tokens, end)
        if rest is not None:
            return value + rest[0], rest[1]
        return value, end - (1 if tokens[end - 1] == "and" else 0)
    return _read_below_hundred(tokens, at)


def _read_amount(tokens, at: int, units: dict) -> tuple[Fraction, int] | None:
    """The amount of a duration: digits (`90`, `1.5` as the tokenizer splits it), words (`ninety`), `a`/`an` (one), or a fraction (`half an`, `a quarter of an`, `quarter`)."""
    if at >= len(tokens):
        return None
    head = tokens[at]
    if head.isdigit():
        end = at + 1
        value = Fraction(int(head))
        if end + 1 < len(tokens) and tokens[end].isdigit() and tokens[end + 1] in units:
            value = Fraction(f"{head}.{tokens[end]}")
            end += 1
        return value, end
    if head in _ARTICLES and at + 1 < len(tokens) and tokens[at + 1] in _FRACTIONS:
        at, head = at + 1, tokens[at + 1]
    if head in _FRACTIONS:
        end = at + 1
        if end < len(tokens) and tokens[end] == "of":
            end += 1
        if end < len(tokens) and tokens[end] in _ARTICLES:
            end += 1
        return _FRACTIONS[head], end
    cardinal = _read_cardinal(tokens, at)
    if cardinal is not None:
        return Fraction(cardinal[0]), cardinal[1]
    if head in _ARTICLES:
        return Fraction(1), at + 1
    return None


def _read_and_a_fraction(tokens, at: int) -> tuple[Fraction, int] | None:
    """`and a half`, `and a quarter`: the tail of `an hour and a half` and the middle of `two and a half hours`."""
    if at + 1 < len(tokens) and tokens[at] == "and":
        rest = tokens[at + 1:at + 3]
        if len(rest) == 2 and rest[0] in _ARTICLES and rest[1] in _FRACTIONS:
            return _FRACTIONS[rest[1]], at + 3
        if rest and rest[0] in _FRACTIONS:
            return _FRACTIONS[rest[0]], at + 2
    return None


@dataclass(frozen=True)
class Duration:
    """A duration the tokens say: tokens [start, end), its length in seconds (None: a duration the vocabulary reads but cannot draw as one token: zero, a fraction of
    a second, a count past the largest the token spells), the unit the viewer said and the whole count of it when it was a whole count."""
    start: int
    end: int
    seconds: int | None
    unit: Unit
    count: int | None


def _measure(total: Fraction, unit: Unit) -> tuple[int | None, int | None]:
    """(seconds, whole count of `unit`). Seconds is None when the span is not a positive whole number of them (zero, a fraction of a second)."""
    exact = total * unit.seconds
    seconds = int(exact) if exact.denominator == 1 and exact >= 1 else None
    count = int(total) if total.denominator == 1 and total >= 1 else None
    return seconds, count


def _starts_span(tokens, at: int, units: dict) -> bool:
    """True when tokens[at] begins another `<amount> <unit>`, so `and half an hour` is a second term and not `+ 1/2` of the term before it."""
    if at >= len(tokens):
        return False
    word = tokens[at]
    if word in units or word in _FRACTIONS:
        return True
    return word in _ARTICLES and at + 1 < len(tokens) and (tokens[at + 1] in units or tokens[at + 1] in _FRACTIONS)


def _read_span(tokens, at: int, width: bool = False) -> tuple[int, int, Fraction, Unit] | None:
    """One `<amount> <unit>` starting at tokens[at] (optional lead, optional `and a half`), or None. It does not cross `and <another unit>`.
    A bare unit is a count of one after a lead (`the past hour`) or when the span is a bucket width (`width`: `every hour`)."""
    decl = declaration()
    units = decl.by_word
    start, i = at, at
    lead = i < len(tokens) and tokens[i] in decl.leads
    if lead:
        i += 1
    amount = _read_amount(tokens, i, units)
    if amount is None and not ((lead or width) and i < len(tokens) and tokens[i] in units):
        return None
    total, j = (None, i) if amount is None else amount
    if amount is not None:
        middle = _read_and_a_fraction(tokens, j)
        if middle is not None:
            total, j = total + middle[0], middle[1]
    if amount is None:
        total = Fraction(1)  # `the past hour`: a lead and a bare unit
    elif j >= len(tokens) or tokens[j] not in units:
        return None
    unit = units[tokens[j]]
    end = j + 1
    tail = _read_and_a_fraction(tokens, end)
    # `an hour and a half` and `the last hour and a half` add half an hour. `an hour and half an hour` does not: the half begins the next term.
    if tail is not None and not _starts_span(tokens, tail[1], units):
        total, end = total + tail[0], tail[1]
    return start, end, total, unit


def _continues_duration(tokens, at: int, width: bool = False) -> int | None:
    """Where the next term of a compound starts, or None when tokens[at] does not continue the span already read.

    `and` joins a term (`and thirty minutes`, `and the past thirty minutes`, `and last thirty minutes`). With the conjunction omitted, the next term continues
    the span only when it begins with its own amount (`1 hour 30 minutes`, `one hour thirty minutes`). A lead without `and` is a new window (`6 hours last week`),
    not another term of this one. A bucket width takes no lead at all: `every 15 minutes and the last 6 hours` is a width and a window."""
    if at >= len(tokens):
        return None
    if tokens[at] == "and":
        nxt = at + 1
        if nxt < len(tokens) and tokens[nxt] == "the":
            nxt += 1
        if width and nxt < len(tokens) and tokens[nxt] in declaration().leads:
            return None
        return nxt
    if _read_amount(tokens, at, declaration().by_word) is None:
        return None
    return at


def read_duration(tokens, at: int, width: bool = False) -> Duration | None:
    """The duration starting at tokens[at], or None. A bare unit is a count of one only after a lead (`the past hour`), or when the duration is a bucket width (`width`: the
    words after `every`, which say `every hour`, `every hour and a half` and `every 15 minutes 30 seconds` whole); `every hour` is not a lookback.

    Adjacent terms are one span, joined by `and` or written next to each other (`one hour and thirty minutes`, `one hour thirty minutes` and `1 hour 30 minutes`
    are ninety minutes). A `the` may sit after `and` (`and the past thirty minutes`). A following lead without `and` is left alone (`6 hours last week`). When any
    term is read but cannot be drawn, the whole compound is undrawn, so a later term is not served in its place."""
    span = _read_span(tokens, at, width)
    if span is None:
        return None
    start, end, total, unit = span
    seconds, count = _measure(total, unit)
    while (nxt_at := _continues_duration(tokens, end, width)) is not None:
        nxt = _read_span(tokens, nxt_at)
        if nxt is None:
            break
        _nstart, nend, ntotal, nunit = nxt
        nseconds, ncount = _measure(ntotal, nunit)
        end = nend
        if seconds is None or nseconds is None:
            seconds, count = None, None
        else:
            seconds += nseconds
            if count is not None and ncount is not None and nunit.id == unit.id:
                count += ncount
            else:
                count = None
    if end < len(tokens) and tokens[end] == "ago":
        end += 1
    return Duration(start, end, seconds, unit, count)


def _after_per(tokens, at: int) -> bool:
    """True when tokens[at] is the first word of a bucket width: the word before it is `every`, `each` or `per`."""
    return at > 0 and tokens[at - 1] in _PER


def bucket_widths(question: str) -> dict[int, int]:
    """{where `every` starts: where its width ends}, in characters of the normalised question, for every bucket width the question says whole: `every` and the whole duration
    after it (`every hour and a half`, `every 15 minutes 30 seconds`). A registered bucket phrase is a bucket only when it is the whole width: `every 15 minutes` is not the width of
    `every 15 minutes 30 seconds`."""
    toks, spans = tokens(question), token_spans(question)
    found: dict[int, int] = {}
    for i in range(1, len(toks)):
        if toks[i - 1] in _PER:
            d = read_duration(toks, i, width=True)
            if d is not None:
                found[spans[i - 1][0]] = spans[d.end - 1][1]
    return found


def _plural(unit: Unit, count: int) -> str:
    return unit.id if count == 1 else unit.id + "s"


def lookback_id(seconds: int, unit: Unit | None = None, count: int | None = None) -> str | None:
    """The one id a span of `seconds` carries. An exact span the pack names keeps that name (`hour`, `day`). Any other is `last_<count>_<unit>`, in the unit the viewer said when
    the count is whole, else in the coarsest unit that holds the span in whole counts. None when no unit can say it."""
    decl = declaration()
    for ident, span in decl.named:
        if span == seconds:
            return ident
    if unit is None or count is None or not 1 <= count <= MAX_COUNT or count * unit.seconds != seconds:
        unit, count = None, None
        for candidate in reversed(decl.units):
            if seconds % candidate.seconds == 0 and 1 <= seconds // candidate.seconds <= MAX_COUNT:
                unit, count = candidate, seconds // candidate.seconds
                break
        if unit is None:
            return None
    return "last_" + "_".join(spell_words(count)) + "_" + _plural(unit, count)


@dataclass(frozen=True)
class Lookback:
    seconds: int
    unit: Unit | None  # None for an id the pack names (`hour`): the span is the whole story
    count: int | None
    id: str


@cache
def _count_values() -> dict:
    return {tuple(spell_words(n)): n for n in range(1, MAX_COUNT + 1)}


def parse_lookback_id(token: str) -> Lookback | None:
    """The span a lookback id means, or None when it is not one. Accepts exactly the language `lookback_id` writes, either number of the unit (`last_one_hours` is
    still one hour), so the registry pattern and this parse are one grammar."""
    decl = declaration()
    for ident, span in decl.named:
        if token == ident:
            return Lookback(span, None, None, ident)
    match = re.fullmatch(r"last_([a-z_]+?)_([a-z]+)", token or "")
    if not match:
        return None
    unit = decl.by_id.get(match.group(2)) or decl.by_id.get(match.group(2).removesuffix("s"))
    count = _count_values().get(tuple(match.group(1).split("_")))
    if unit is None or count is None:
        return None
    return Lookback(count * unit.seconds, unit, count, token)


def lookback_pattern() -> str:
    """The regex of every lookback id `lookback_id` can write: what the registry's window prop accepts beside the named ids. Derived, never typed."""
    decl = declaration()
    ones, teens, tens = "|".join(_ONE_WORDS), "|".join(_TEEN_WORDS), "|".join(_TENS_WORDS)
    below = rf"(?:{teens}|(?:{tens})(?:_(?:{ones}))?|{ones})"
    count = rf"(?:(?:{ones})_hundred(?:_{below})?|{below})"
    units = "|".join(f"{u.id}s?" for u in decl.units)
    return rf"last_{count}_(?:{units})"


def _count_label(count: int) -> str:
    words = spell_words(count)
    out, i = [], 0
    while i < len(words):
        if words[i] in _TENS_WORDS and i + 1 < len(words) and words[i + 1] in _ONE_WORDS:
            out.append(f"{words[i]}-{words[i + 1]}")
            i += 2
        else:
            out.append(words[i])
            i += 1
    return " ".join(out)


def lookback_label(token: str) -> str | None:
    """How a lookback id reads back, in digit-free words: `the past six hours`, `the past hour`, `the past quarter hour`."""
    found = parse_lookback_id(token)
    if found is None:
        return None
    if found.unit is None:
        return "the past " + found.id.replace("_", " ")
    return f"the past {_count_label(found.count) + ' ' if found.count != 1 else ''}{_plural(found.unit, found.count)}"


def span_words(seconds: int) -> str:
    """A span in digit-free words, in the coarsest unit that holds it whole: `five minutes`, `ninety days`, `one week`. For a sentence that says what the record is."""
    for unit in reversed(declaration().units):
        if seconds % unit.seconds == 0 and 1 <= seconds // unit.seconds <= MAX_COUNT:
            count = seconds // unit.seconds
            return f"{_count_label(count)} {_plural(unit, count)}"
    return "a while"


def lookback_words() -> frozenset:
    """Every word that says a unit (`hours`, `hrs`, `min`): the closed grammar's window words, from the declaration."""
    return frozenset(declaration().by_word)


def unresolved_durations(question: str) -> list[str]:
    """Durations the question says that the vocabulary reads but cannot draw (`0 minutes`, `a 1.37 hours`, ten thousand minutes), as the words said. A bucket width (`every 30
    minutes`) is not a lookback and is not listed."""
    toks, spans = tokens(question), token_spans(question)
    text = normal(question)
    found, i = [], 0
    while i < len(toks):
        d = read_duration(toks, i, width=_after_per(toks, i))
        if d is None:
            i += 1
            continue
        bucket = _after_per(toks, d.start)
        if not bucket and (d.seconds is None or lookback_id(d.seconds, d.unit, d.count) is None):
            found.append(text[spans[d.start][0]:spans[d.end - 1][1]])
        i = d.end
    return found


def _match_duration(tokens, at: int):
    """A grammar matcher for a duration: the end index when the tokens at `at` say one (a lookback or a bucket width), else None."""
    found = read_duration(tokens, at)
    return None if found is None else found.end


def _entries(key: str) -> list[dict]:
    return [item for pack in shipped() for item in pack.thesaurus.get(key, [])]


def _phrases(key: str) -> list[tuple[str, dict]]:
    """(normalised phrase, entry), longest phrase first, so "since this morning" claims its words before "today"."""
    found = []
    for entry in _entries(key):
        for phrase in entry.get("phrases", []):
            text = normal(phrase)
            if text:
                found.append((text, entry))
    found.sort(key=lambda item: len(item[0]), reverse=True)
    return found


def _occupied(start: int, end: int, taken: set[int]) -> bool:
    return any(i in taken for i in range(start, end))


def _claim(start: int, end: int, taken: set[int]) -> None:
    taken.update(range(start, end))


def _minute_value(text: str) -> int | None:
    text = re.sub(r"[\s-]+", " ", text).strip()
    if text in ("", "oclock"):
        return 0
    for minute in range(60):
        if spell(minute).replace("-", " ") == text:
            return minute
    return None


def _clock_from(hour: int, minute: int) -> tuple[int, int] | None:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def _am_pm(hour: int, minute: int, ap: str) -> tuple[int, int] | None:
    if not (1 <= hour <= 12 and 0 <= minute <= 59):
        return None
    base = 0 if hour == 12 else hour
    return base if ap == "a" else base + 12, minute


def _read_clock(rest: str) -> tuple[tuple[int, int] | None, int, bool]:
    """The clock at the start of `rest`: ((hour, minute), characters consumed including a trailing "today", today-flag)."""
    named = re.match(r"(midnight|noon)\b", rest)
    if named:
        today, extra = _today(rest[named.end():])
        return _NAMED_CLOCK[named.group(1)], named.end() + extra, today
    ampm = re.match(rf"(\d{{1,2}})(?::(\d{{2}}))?\s*([ap])\.?m\.?\b", rest)
    if ampm:
        minute = int(ampm.group(2) or 0)
        clock = _am_pm(int(ampm.group(1)), minute, ampm.group(3))
        today, extra = _today(rest[ampm.end():])
        return clock, (ampm.end() + extra if clock else 0), today
    h24 = re.match(r"([01]?\d|2[0-3]):([0-5]\d)\b", rest)
    if h24:
        clock = _clock_from(int(h24.group(1)), int(h24.group(2)))
        today, extra = _today(rest[h24.end():])
        return clock, (h24.end() + extra if clock else 0), today
    spoken = re.match(rf"({_ONES}|ten|eleven|twelve)(?:\s+({_MINUTE}))?\s+([ap])m\b", rest)
    if spoken:
        minute = _minute_value(spoken.group(2) or "")
        hour = _HOUR_OF.get(spoken.group(1))
        clock = None if minute is None or hour is None else _am_pm(12 if hour == 0 else hour, minute, spoken.group(3))
        today, extra = _today(rest[spoken.end():])
        return clock, (spoken.end() + extra if clock else 0), today
    return None, 0, False


def _today(rest: str) -> tuple[bool, int]:
    match = re.match(r"\s+today\b", rest)
    return (True, match.end()) if match else (False, 0)


def _clock_token(hour: int, minute: int, today: bool) -> str:
    word = _HOUR_WORDS[hour % 12]
    minute_word = "oclock" if minute == 0 else spell(minute).replace("-", "_")
    token = f"since_{word}_{minute_word}_{'am' if hour < 12 else 'pm'}"
    return token + ("_today" if today else "")


def _spoken(hour: int, minute: int, today: bool) -> str:
    word = _HOUR_WORDS[hour % 12]
    minute_word = "oclock" if minute == 0 else spell(minute).replace("-", " ")
    tail = " today" if today else ""
    return f"since {word} {minute_word} {'am' if hour < 12 else 'pm'}{tail}"


def _label(entry: dict, token: str) -> str:
    labels = {
        "today": "today", "yesterday": "yesterday", "since_morning": "this morning", "since_noon": "since noon",
        "since_noon_today": "since noon today", "last_week": "last week",
    }
    return labels.get(token, entry.get("id", token).replace("_", " "))


def hits(question: str) -> list[_Hit]:
    """Every registered window or bucket phrase in the question, plus a `since <time>` the pack still registers."""
    text = normal(question)
    taken: set[int] = set()
    found: list[_Hit] = []
    # Bare "today" is claimed after a `since <time>`, so "since 3pm today" stays one clock token. A longer phrase
    # that already includes the word ("since noon today") is claimed first and keeps its own id.
    deferred: list[tuple[str, dict]] = []
    for phrase, entry in _phrases("windows"):
        if entry["id"] == "today" and phrase == "today":
            deferred.append((phrase, entry))
            continue
        for match in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", text):
            if _occupied(match.start(), match.end(), taken):
                continue
            _claim(match.start(), match.end(), taken)
            found.append(_Hit(match.start(), match.end(), "window", entry["id"], _label(entry, entry["id"])))
    if any(entry.get("id") == "since_time" for entry in _entries("windows")):
        for match in re.finditer(r"\bsince\s+", text):
            if _occupied(match.start(), match.end(), taken):
                continue
            clock, consumed, today = _read_clock(text[match.end():])
            if clock is None or consumed == 0:
                continue
            end = match.end() + consumed
            if _occupied(match.end(), end, taken):
                continue
            _claim(match.start(), end, taken)
            hour, minute = clock
            found.append(_Hit(match.start(), end, "window", _clock_token(hour, minute, today), _spoken(hour, minute, today)))
    for phrase, entry in deferred:
        for match in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", text):
            if _occupied(match.start(), match.end(), taken):
                continue
            _claim(match.start(), match.end(), taken)
            found.append(_Hit(match.start(), match.end(), "window", entry["id"], _label(entry, entry["id"])))
    if any(entry.get("id") == "lookback" for entry in _entries("windows")):
        found += _lookback_hits(question, taken)
    widths = bucket_widths(question)
    for phrase, entry in _phrases("buckets"):
        for match in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", text):
            if _occupied(match.start(), match.end(), taken):
                continue
            if widths.get(match.start(), match.end()) != match.end():
                continue  # the phrase is the front of a wider width (`every 15 minutes` in `every 15 minutes 30 seconds`): not a bucket the chart draws
            _claim(match.start(), match.end(), taken)
            found.append(_Hit(match.start(), match.end(), "bucket", entry["id"], entry["id"]))
    return found


def _lookback_hits(question: str, taken: set[int]) -> list[_Hit]:
    """Every lookback the question says, as one window hit. A compound (`one hour and thirty minutes`, or `1 hour 30 minutes` with the conjunction omitted) is one hit:
    `read_duration` has already folded it. A duration led by
    `every`, `each` or `per` is a bucket width and is left to the bucket phrases."""
    toks, spans = tokens(question), token_spans(question)
    found: list[_Hit] = []
    i = 0
    while i < len(toks):
        d = read_duration(toks, i, width=_after_per(toks, i))
        if d is None:
            i += 1
            continue
        i = d.end
        if _after_per(toks, d.start):
            continue
        ident = None if d.seconds is None else lookback_id(d.seconds, d.unit, d.count)
        start, end = spans[d.start][0], spans[d.end - 1][1]
        if ident is None or _occupied(start, end, taken):
            continue
        _claim(start, end, taken)
        found.append(_Hit(start, end, "window", ident, lookback_label(ident)))
    return found


OWNER = "m2"  # expressions this module registers on M1's grammar; the core resolver is not edited


def _clock_surface(chunk: tuple[str, ...]) -> str:
    """Tokens back into the text `_read_clock` parses. The tokenizer splits `3:30pm` into `3` and `30pm`."""
    if len(chunk) >= 2 and chunk[0].isdigit() and re.fullmatch(r"\d{2}(?:[ap]m)?", chunk[1]):
        tail = " ".join(chunk[2:])
        return chunk[0] + ":" + chunk[1] + (f" {tail}" if tail else "")
    return " ".join(chunk)


def _match_since_time(tokens: tuple, at: int):
    """A grammar matcher for `since <time>`: the end index when the tokens at `at` are a clock, else None."""
    if at >= len(tokens) or tokens[at] != "since":
        return None
    rest = tokens[at + 1:at + 7]
    best = None
    for count in range(1, len(rest) + 1):
        text = _clock_surface(rest[:count])
        clock, consumed, _today = _read_clock(text)
        if clock is not None and consumed == len(text):
            best = at + 1 + count
    return best


def register() -> None:
    """Register the pack's window and bucket phrases on M1's grammar. Idempotent: a second call leaves the grammar as it is.

    Aspect words the series path needs (latency, ping, a sensor's measure) are registered by the composer's own
    vocabulary, on this same grammar. This function does not register them again."""
    from .grammar import GRAMMAR
    from .grammar import phrase as literal

    if any(entry.owner == OWNER for entry in GRAMMAR.expressions):
        return
    for text, entry in _phrases("windows"):
        if entry.get("id") in PATTERN_IDS:
            continue
        words = tuple(text.split())
        if words:
            GRAMMAR.register_expression(OWNER, f"window:{entry['id']}:{text}", literal(*words), label=_label(entry, entry["id"]))
    if any(entry.get("id") == "since_time" for entry in _entries("windows")):
        GRAMMAR.register_expression(OWNER, "window:since_time", _match_since_time, label="since a time")
    if any(entry.get("id") == "lookback" for entry in _entries("windows")):
        GRAMMAR.register_expression(OWNER, "window:lookback", _match_duration, label="a span of time")  # after the phrases: at a tie the pack's own phrase (`last week`) wins
    for text, entry in _phrases("buckets"):
        words = tuple(text.split())
        if words:
            GRAMMAR.register_expression(OWNER, f"bucket:{entry['id']}:{text}", literal(*words), label=entry["id"].replace("_", " "))


def expression_coverage(question: str) -> set[int]:
    """Token indexes a registered window or bucket phrase covers. The grammar claims these same tokens once `register` has run."""
    covered: set[int] = set()
    spans = token_spans(question)
    for hit in hits(question):
        for index, (start, end) in enumerate(spans):
            if start < hit.end and end > hit.start:
                covered.add(index)
    return covered


def _prefer(window_hits: list[_Hit]) -> _Hit:
    def rank(hit: _Hit) -> tuple[int, int]:
        if hit.token.startswith("since"):
            group = 0
        elif hit.token == "last_week":
            group = 1
        else:
            group = 2
        return group, hit.start

    return sorted(window_hits, key=rank)[0]


def is_series_window_phrase(text: str) -> bool:
    """Whether one registered window expression accounts for the entire phrase."""
    normalized = normal(text)
    article = re.match(r"the\s+", normalized)
    allowed_starts = {0, article.end()} if article else {0}
    return any(hit.kind == "window" and hit.start in allowed_starts and hit.end == len(normalized) for hit in hits(text))


def series_window(question: str) -> SeriesWindow | None:
    """The absolute window the question names, or None when it names none of the registered expressions."""
    found = hits(question)
    windows = [hit for hit in found if hit.kind == "window"]
    if not windows:
        return None
    chosen = _prefer(windows)
    bucket = next((hit.token for hit in found if hit.kind == "bucket"), "")
    return SeriesWindow(chosen.token, bucket, chosen.label)


def bucket_phrase(question: str) -> str:
    """The bucket id a registered bucket phrase names, or "" when the question names none."""
    return next((hit.token for hit in hits(question) if hit.kind == "bucket"), "")


def clock_tokens() -> list[str]:
    """Every digit-free clock token the parser can emit, with and without `_today`. The registry pattern must accept each one."""
    return [_clock_token(hour, minute, today) for hour in range(24) for minute in range(60) for today in (False, True)]


def parse_clock_token(token: str) -> tuple[int, int, bool] | None:
    """(hour, minute, today) from a digit-free `since_<hour>_<minute>_<ap>` token, or None."""
    today = token.endswith("_today")
    body = token[: -len("_today")] if today else token
    match = re.fullmatch(rf"since_({'|'.join(_HOUR_WORDS)})_(oclock|{_TEENS}|{_ONES}|(?:{_TENS})(?:_(?:{_ONES}))?)_(am|pm)", body)
    if not match:
        return None
    minute = _minute_value(match.group(2).replace("_", " "))
    if minute is None:
        return None
    hour12 = _HOUR_OF[match.group(1)]
    clock = _am_pm(12 if hour12 == 0 else hour12, minute, match.group(3)[0])
    if clock is None:
        return None
    return clock[0], clock[1], today


def _zone(name: str) -> tuple[ZoneInfo, bool]:
    if name:
        try:
            return ZoneInfo(name), False
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return ZoneInfo("UTC"), True


def _local(moment: datetime, zone: ZoneInfo) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(zone)


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc)


def _at(local_now: datetime, hour: int, minute: int) -> datetime:
    return local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def series_bounds(token: str, *, tz: str = "", now: datetime | None = None) -> Bounds | None:
    """The UTC interval for a window id, or None when the id is not a window. A lookback is that long, ending now, in no zone; every other window is a stretch of the asking
    user's local day or week. The facts seam calls this for every series and every log, so a window means one interval wherever it is read."""
    now = now or utcnow()
    lookback = parse_lookback_id(token)
    if lookback is not None:
        end = _utc(_local(now, ZoneInfo("UTC")))
        return Bounds(end - timedelta(seconds=lookback.seconds), end, False, lookback_label(token), "", False, end, relative=True)
    zone, fallback = _zone(tz)
    local_now = _local(now, zone)
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    exclusive, pending = False, False
    if token == "today":
        start, end, label = midnight, local_now, "today"
    elif token == "since_morning":
        start = _at(local_now, MORNING_HOUR, 0)
        if start > local_now:
            start -= timedelta(days=1)
        end, label = local_now, "this morning"
    elif token in ("since_noon", "since_noon_today"):
        start = _at(local_now, 12, 0)
        if token == "since_noon" and start > local_now:
            start -= timedelta(days=1)
        pending = start > local_now
        end = start if pending else local_now
        label = "since noon today" if token == "since_noon_today" else "since noon"
    elif token == "last_week":
        monday = midnight - timedelta(days=local_now.weekday())
        start, end, exclusive, label = monday - timedelta(days=7), monday, True, "last week"
    elif token == "yesterday":
        start, end, exclusive, label = midnight - timedelta(days=1), midnight, True, "yesterday"
    else:
        parsed = parse_clock_token(token)
        if parsed is None:
            return None
        hour, minute, today = parsed
        start = _at(local_now, hour, minute)
        if not today and start > local_now:
            start -= timedelta(days=1)
        pending = start > local_now
        end = start if pending else local_now
        label = _spoken(hour, minute, today)
    return Bounds(_utc(start), _utc(end), exclusive, label, getattr(zone, "key", "UTC"), fallback, _utc(now), pending)


# --- what the rest of the system may ask of this module ---------------------------------------------------------------------

def window_label(token: str) -> str:
    """How a window id reads back (`the past six hours`, `today`, `since noon`), in digit-free words. The id itself when it is none (it is never invented)."""
    label = lookback_label(token)
    if label is not None:
        return label
    parsed = parse_clock_token(token)
    if parsed is not None:
        return _spoken(*parsed)
    return _label({}, token) if token in WINDOW_IDS else token.replace("_", " ")


def window_span(token: str) -> int | None:
    """The length in seconds of a lookback id, or None for a window that is a stretch of the calendar (today, last week) and has no fixed length."""
    found = parse_lookback_id(token)
    return None if found is None else found.seconds


def canonical_window(token: str) -> str:
    """The one id a window has: two spans of the same length (`last_sixty_minutes`, `hour`) are the same window. Any other id is its own."""
    found = parse_lookback_id(token)
    if found is None:
        return token
    return lookback_id(found.seconds) or token


def window_values() -> list[str]:
    """Every fixed window id the declaration names: the pack's exact-span lookbacks, then its named windows. The registry's `window` props take exactly these, plus `window_pattern`."""
    named = [ident for ident, _span in declaration().named]
    fixed = [entry["id"] for entry in _entries("windows") if entry["id"] not in PATTERN_IDS]
    return list(dict.fromkeys([*named, *fixed]))


def window_pattern() -> str:
    """The regex of the ids that are patterns, not names: `since_<clock>` and `last_<count>_<unit>`. Derived from the grammar that writes them."""
    hours, ones, teens, tens = "|".join(_HOUR_WORDS[1:] + _HOUR_WORDS[:1]), _ONES, _TEENS, _TENS
    clock = rf"since_(?:{hours})_(?:oclock|{teens}|{ones}|(?:{tens})(?:_(?:{ones}))?)_(?:am|pm)(?:_today)?"
    return rf"^(?:{clock}|{lookback_pattern()})$"


def default_window(kind: str) -> str:
    """The window a series (`series`) or a log (`log`) draws when the question names none, as the pack declares it."""
    return getattr(declaration(), f"default_{kind}")
