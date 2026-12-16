"""The closed grammar: the one vocabulary a question must be made of before it is bound without a guess (composer v2, M1; owner ruling Dec 5, 2026).

A question binds deterministically only when EVERY token is accounted for by this vocabulary. Anything that is not accounted for is residue, and residue
defeats the bind: nothing is matched loosely, and a word nobody vouches for stays a possible name. The vocabulary is a REGISTRY, so a slice that teaches the
composer something new (M2: time windows; M3: the kinds that are status targets) registers entries here and the core is not edited:

  words        a class and a set of words. FUNCTION (the glue of a sentence: `the`, `of`, `is`), INTENT (what to show: `show`, `graph`, `status`), ASPECT (which
               facet of the thing: `power`, `latency`, `down`), WINDOW (words of time that are not themselves a window: `past`, `hour`, `today`). An entry may carry
               a `label`: how the words read when the system says back what it understood ("response time", "a graph").
  expressions  a matcher over the tokens that CLAIMS a run of them as one phrase (`since noon today`, `every thirty minutes`). Tokens a matcher claims are
               accounted for, including a word that would otherwise veto the question (`since` opens a subordinate clause unless a window expression took it).
  targets      a kind (`website`, `repo`) that a question made of nothing else may bind as a WHOLE: every visible entity of the kind, for a viewer. A target may
               name the words one of which the question must carry (`when`: the status words), so a bare kind word never binds on its own.

Names and synonyms are not registered here: they come from the generated roster and the lexicon packs (`merge`/`packs`), and the resolver accounts for them
first. This module owns what every other word of a question may be.

The registry is process-wide state that the apps fill in at startup (`AppConfig.ready`), and a test can take it apart and put it back (`restored`, `core_only`).
Pure over its entries: no I/O, no clock.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterable

FUNCTION, INTENT, ASPECT, WINDOW = "function", "intent", "aspect", "window"
CLASSES = (FUNCTION, INTENT, ASPECT, WINDOW)
CORE = "core"  # the owner of the entries this module ships

# A matcher is given the question's tokens and a position and returns the position just past the phrase it recognises there, or None.
Matcher = Callable[[tuple, int], "int | None"]

# Words that open a clause the question's subject is not part of: telling which words belong to it is parsing, so the question is not provable.
# `as` is one only when it does not open how the answer is shown (`as a graph`).
SUBORDINATORS = frozenset({"after", "before", "during", "because", "since", "following", "despite", "while", "amid", "until", "once", "when", "whenever",
                           "if", "although", "given", "unless", "so", "then", "as"})
# A word that makes a question a list or a comparison: more than one thing is asked about, or one is excluded.
LISTING = frozenset({"and", "or", "plus", "vs", "versus", "both", "either", "between", "compare", "compared", "besides", "except", "excluding",
                     "including", "than", "also", "but", "nor", "other", "others", "along"})
PRESENTATION = frozenset({"graph", "chart", "plot", "list"})


def phrase(*words: str) -> Matcher:
    """A matcher for one literal run of tokens (`phrase("since", "noon")`)."""
    run = tuple(w.lower() for w in words)

    def match(tokens: tuple, at: int):
        return at + len(run) if run and tuple(tokens[at:at + len(run)]) == run else None

    return match


@dataclass(frozen=True)
class Words:
    owner: str
    cls: str
    words: frozenset
    label: str = ""


@dataclass(frozen=True)
class Expression:
    owner: str
    name: str
    match: Matcher
    label: str = ""


@dataclass(frozen=True)
class Target:
    owner: str
    kind: str
    label: str = ""
    when: frozenset = frozenset()


@dataclass(frozen=True)
class Match:
    """An expression's claim on the question: tokens [start, end), which entry made it, and how it reads when said back."""
    start: int
    end: int
    name: str
    label: str
    owner: str

    @property
    def indices(self) -> range:
        return range(self.start, self.end)


@dataclass(frozen=True)
class Accounting:
    """Every token of one question, and what accounts for it. `classes[i]` is `name` | `expression` | `accepted` | `pack` | a registry class | `""` (nothing: residue)."""
    tokens: tuple
    classes: tuple
    expressions: tuple = ()
    residue: tuple = ()
    vetoes: tuple = ()

    @property
    def complete(self) -> bool:
        """Every token is accounted for and nothing in the question opens a clause or a list."""
        return not self.residue and not self.vetoes


@dataclass
class Grammar:
    words: list = field(default_factory=list)
    expressions: list = field(default_factory=list)
    targets: list = field(default_factory=list)

    # --- registration (what a slice does at startup) --------------------------------------------------------------

    def register_words(self, owner: str, cls: str, words: Iterable[str], *, label: str = "") -> None:
        if cls not in CLASSES:
            raise ValueError(f"unknown word class {cls!r}: one of {CLASSES}")
        entry = Words(owner, cls, frozenset(w.lower() for w in words if w), label)
        if entry.words and entry not in self.words:
            self.words.append(entry)

    def register_expression(self, owner: str, name: str, match: Matcher, *, label: str = "") -> None:
        """Teach the grammar a phrase. The matcher claims tokens; what it claims is accounted for, and a clause word inside it no longer vetoes the question."""
        if any(e.owner == owner and e.name == name for e in self.expressions):
            raise ValueError(f"expression {name!r} is already registered by {owner}")
        self.expressions.append(Expression(owner, name, match, label))

    def register_target(self, owner: str, kind: str, *, label: str = "", when: Iterable[str] = ()) -> None:
        """Declare that a question made of nothing but accounted-for tokens and this kind's word binds the whole kind for the viewer."""
        if any(t.owner == owner and t.kind == kind for t in self.targets):
            raise ValueError(f"target {kind!r} is already registered by {owner}")
        self.targets.append(Target(owner, kind, label, frozenset(w.lower() for w in when)))

    # --- reading ----------------------------------------------------------------------------------------------------

    def vocabulary(self, *classes: str) -> frozenset:
        """Every registered word (of the given classes, or of any)."""
        return frozenset(w for e in self.words if not classes or e.cls in classes for w in e.words)

    def class_of(self, word: str) -> str:
        for cls in CLASSES:
            if any(e.cls == cls and word in e.words for e in self.words):
                return cls
        return ""

    def label_of(self, word: str) -> str:
        """How the entry that holds this word says it back, or empty. The first registered entry with a label wins."""
        return next((e.label for e in self.words if e.label and word in e.words), "")

    def target(self, kind: str) -> Target | None:
        return next((t for t in self.targets if t.kind == kind), None)

    def find(self, tokens: tuple, avoid: Iterable[int] = ()) -> list[Match]:
        """The expressions the question holds, left to right, none overlapping, none touching a token in `avoid` (a name claimed it first: a name is matched
        before any phrase, so a phrase can never hide one). At one position the longest claim wins; a matcher that raises claims nothing."""
        blocked, found, i = set(avoid), [], 0
        while i < len(tokens):
            best = None
            for e in self.expressions:
                try:
                    end = e.match(tokens, i)
                except Exception:  # noqa: BLE001 - a broken matcher must never turn a question into a bind: it simply claims nothing
                    end = None
                if end is not None and end > i and not blocked & set(range(i, end)) and (best is None or end > best.end):
                    best = Match(i, end, e.name, e.label, e.owner)
            if best:
                found.append(best)
                i = best.end
            else:
                i += 1
        return found

    def vetoes(self, tokens: tuple, claimed: Iterable[int] = ()) -> list[tuple]:
        """(index, word, reason) for each word that makes the question unprovable: a clause word (`subordinate_clause`) or a list word (`list`), unless an
        expression the grammar holds, or a name, claimed that token."""
        inside = set(claimed)
        out = []
        for i, w in enumerate(tokens):
            if i in inside:
                continue
            if w in SUBORDINATORS and not (w == "as" and _presentation(tokens, i)):
                out.append((i, w, "subordinate_clause"))
            elif w in LISTING:
                out.append((i, w, "list"))
        return out

    def account(self, tokens: tuple, *, named: Iterable[int] = (), pack_words: frozenset = frozenset(), accepted: Iterable[str] = ()) -> Accounting:
        """Account for every token. `named` are the indices a name claimed, `pack_words` the words the lexicon packs vouch for (kind words, concepts, chart words)
        and the caller's own vouching, `accepted` the words a confirmation already stands behind (the words a clarification offered a name for)."""
        named = set(named)
        matches = self.find(tokens, avoid=named)
        claimed = {i for m in matches for i in m.indices}
        vocabulary, accepted = self.vocabulary(), frozenset(w.lower() for w in accepted)
        classes: list[str] = []
        for i, w in enumerate(tokens):
            if i in named:
                classes.append("name")
            elif i in claimed:
                classes.append("expression")
            elif w in accepted:
                classes.append("accepted")
            elif w in vocabulary:
                classes.append(self.class_of(w))
            elif w in pack_words:
                classes.append("pack")
            else:
                classes.append("")
        residue = tuple(w for w, c in zip(tokens, classes) if not c)
        vetoes = tuple((w, why) for _i, w, why in self.vetoes(tokens, claimed | named))
        return Accounting(tuple(tokens), tuple(classes), tuple(matches), residue, vetoes)

    # --- tests and tooling ------------------------------------------------------------------------------------------

    @contextmanager
    def restored(self):
        """Whatever is registered inside the block is gone after it (a test's own entries), and whatever the block removed is back."""
        saved = (list(self.words), list(self.expressions), list(self.targets))
        try:
            yield self
        finally:
            self.words[:], self.expressions[:], self.targets[:] = saved

    @contextmanager
    def core_only(self):
        """Inside the block only the entries this module ships are registered: the grammar before any app taught it anything."""
        with self.restored():
            self.words[:] = [e for e in self.words if e.owner == CORE]
            self.expressions[:] = [e for e in self.expressions if e.owner == CORE]
            self.targets[:] = [e for e in self.targets if e.owner == CORE]
            yield self


def _presentation(tokens: tuple, at: int) -> bool:
    """`as` at `at` opens how the answer is shown (`as a graph`, `as a chart`), not a clause about something else."""
    rest = tokens[at + 1:at + 3]
    return bool(rest) and (rest[0] in PRESENTATION or (rest[0] in ("a", "an") and len(rest) > 1 and rest[1] in PRESENTATION))


GRAMMAR = Grammar()

# A duration (`30 minutes`, `six hours`, `an hour and a half`) is the time domain's: the one parser lives in `windows.py`, which registers it on this grammar
# (`windows.register`, owner m2) beside the pack's window phrases. The core ships no second duration reader, and so lets no digit stand on its own.

# What the core itself vouches for. Deliberately short: a word missing from here makes a question unresolved, which is free; a word added widens what is
# provable and needs a reason.
GRAMMAR.register_words(CORE, FUNCTION, (
    "a", "an", "the", "of", "for", "on", "in", "at", "to", "is", "are", "was", "were", "be", "do", "does", "did", "has", "have", "what", "whats", "which",
    "who", "how", "why", "where", "me", "my", "our", "i", "it", "its", "this", "that", "there", "here", "all", "any", "every", "each", "please", "about",
    "with", "from", "by", "many", "much", "full", "whole", "entire", "overall", "systems", "system", "make", "provide", "as", "active", "open",
))
GRAMMAR.register_words(CORE, INTENT, ("show", "give", "tell", "list", "get", "see", "check"))
GRAMMAR.register_words(CORE, INTENT, ("graph", "chart", "plot"), label="a graph")
GRAMMAR.register_words(CORE, INTENT, ("status", "state", "health", "summary", "overview"), label="status")
GRAMMAR.register_words(CORE, INTENT, ("number", "count", "total"), label="a count")
GRAMMAR.register_words(CORE, ASPECT, ("ok", "okay", "up", "down", "doing", "healthy", "unhealthy", "working", "running", "failing", "passing", "broken",
                                      "online", "offline", "degraded"), label="status")
GRAMMAR.register_words(CORE, ASPECT, ("slow", "fast", "http"))
GRAMMAR.register_words(CORE, WINDOW, ("now", "today", "currently", "current", "latest", "recent", "last", "past", "week", "day", "hour", "minute", "month",
                                      "over", "time", "times"))
