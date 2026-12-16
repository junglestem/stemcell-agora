"""The leaderboard seam (#363): score events in, the standings, the board out, and the gamer tag. All of it local to the tenant (#380): no score or tag leaves this deployment.

Collection mirrors the feedback pipeline: a small event is stored (`record_score`), and `publish` rolls the events up into the standings. The standings are CURRENT (#450): a
newly recorded score refreshes today's board in the same request, and the collector's five-minute `publish_leaderboard` is the idempotent catch-up (it also picks up a changed
gamer tag). Only a final score and the result are ever kept: never gameplay state.

Identity: scores belong to the profile (`sub`); the tag is only how the board draws that profile. The board shows the tag, else the arcade initials derived from the account name,
and never a real name. A public-board (demo) entry has no account behind it: it is its arcade initials, entered per score.
"""
from __future__ import annotations

import re
import uuid
import logging
from datetime import timedelta

from django.db import IntegrityError, router, transaction
from django.db.models import Max
from django.utils import timezone

from . import screen
from .models import BoardState, Player, ScoreEvent, Standing

log = logging.getLogger(__name__)

TOP = 10  # rows on a published board
ARCADE_TOP = 3  # rows per game on the jungleGYM panel (#381)
# The per-game sanity cap on a plausible final score. Scores are client-reported and this is a fun feature: honor system beyond the cap. A new scored cartridge needs a line here
# (apps/shell/test_leaderboard.py fails if the shelf and this list drift apart).
GAME_CAPS = {
    "asteroids": 5_000_000,
    "spaceinvaders": 5_000_000,
    "pacman": 3_500_000,  # a perfect Pac-Man game is 3,333,360
    "frogger": 5_000_000,
    "snake": 900,  # the 30x30 grid
    "brickwall": 1_000_000,
    "jouster": 1_000_000,  # ten waves, with points for enemy riders and eggs
    "pinball": 5_000_000,  # 100 per bumper, 25 per slingshot; no ceiling in the game itself
    "patternpad": 1_000,  # completed patterns, each one step longer than the last
    "hexpuzzle": 423,  # up to 299 before the final move, 4 blocks and at most 12 completed lines
    "skyhop": 1_000_000,  # one point per 8 px climbed; no ceiling in the game itself
    "roadhopper": 100_000,  # lanes crossed; the road is endless, so this is only a sanity bound
    "centibug": 5_000_000,  # an open-ended shooter: a spider is 300-900, a head shot is 100, and the waves do not end
    "2048": 4_000_000,  # the best possible 4x4 game scores about 3.93 million
    "missiledefense": 5_000_000,  # missiles, cities and ammo, times a wave multiplier that caps at 6
    "tetrix": 50_000_000,  # 100/300/500/800 per clear, times the level; the level climbs with every ten lines
    "protector": 5_000_000,  # 150 to 1000 a kill, plus a wave bonus; the same sanity ceiling as the other shooters
    "ludo": 1_440,  # 1000 for a win, 100 for each of four tokens home, 2 for each of twenty captures
}
RESULTS = ("", "win", "loss")
TAG = re.compile(r"[A-Za-z0-9]+(?: [A-Za-z0-9]+)*")  # letters and numbers, single spaces between words (no leading, trailing or doubled space)
TAG_MIN, TAG_MAX = 3, 12
ARCADE_INITIALS = re.compile(r"[A-Z]{3}")
ACCOUNT_RATE = 30  # events a minute from one account (a finished game takes longer than two seconds)
DEMO_RATE = 120  # events a minute across the whole public board


class ScoreError(ValueError):
    """A score post that is refused; the message is safe to show."""


class TagError(ValueError):
    """A gamer tag that is refused; the message is safe to show."""


def _state() -> BoardState:
    return BoardState.objects.get_or_create(pk=1)[0]


# --- identity on the board -----------------------------------------------------------------------------------------------------------

def initials_from_name(name: str, email: str = "") -> str:
    """The arcade initials of an account: the first letters of up to three words of the name (two letters of a single word). The name itself is never kept. With no name, the
    local part of the email is read the same way. Nothing usable, or initials the screen refuses: `???`."""
    for source in (name, (email or "").partition("@")[0]):
        words = re.findall(r"[^\W\d_]+", source or "")
        if not words:
            continue
        letters = [w[0] for w in words[:3]] if len(words) > 1 else list(words[0][:2])
        initials = "".join(letters).upper()
        if screen.is_clean(initials):
            return initials
        return "???"
    return "???"


def _touch_player(sub: str, name: str, email: str, now) -> Player:
    initials = initials_from_name(name, email)
    player, _ = Player.objects.get_or_create(sub=sub, defaults={"initials": initials, "updated_at": now})
    if initials != "???" and player.initials != initials:
        player.initials, player.updated_at = initials, now
        player.save(update_fields=["initials", "updated_at"])
    return player


def check_tag(tag: str) -> str:
    """The tag as it would be stored, or TagError. Letters, numbers and single spaces, 3 to 12 characters once trimmed ("Major Crash" is a tag), past the profanity screen."""
    tag = (tag or "").strip()
    if not TAG_MIN <= len(tag) <= TAG_MAX or not TAG.fullmatch(tag):
        raise TagError("A gamer tag is 3 to 12 letters, numbers and single spaces.")
    if not screen.is_clean(tag):
        raise TagError("That tag is not allowed. Pick another.")
    return tag


def tag_key(tag: str) -> str:
    """The form uniqueness is judged on: case-folded, so "Major Crash" and "major crash" are the same tag."""
    return tag.casefold()


def set_tag(sub: str, tag: str, *, name: str = "", email: str = "") -> str:
    """Set (or, with an empty tag, clear) the player's gamer tag. Unique per deployment, case-insensitively, and judged HERE, on the server: a taken tag is refused (TagError) and nothing is
    saved. Their scores are untouched: the new tag shows on the next refresh (the next recorded score, or the collector's five-minute cycle). Returns the tag as stored."""
    tag = (tag or "").strip()
    if tag:
        tag = check_tag(tag)
        if Player.objects.filter(tag_key=tag_key(tag)).exclude(sub=sub).exists():
            raise TagError("That tag is taken. Pick another.")
    now = timezone.now()
    try:
        with transaction.atomic(using=router.db_for_write(ScoreEvent)):
            player = _touch_player(sub, name, email, now)
            player.tag, player.tag_key, player.updated_at = tag, (tag_key(tag) or None), now
            player.save(update_fields=["tag", "tag_key", "updated_at"])
    except IntegrityError:  # two players took it at once: the unique column decides
        raise TagError("That tag is taken. Pick another.") from None
    return tag


def tag_of(sub: str) -> str:
    return Player.objects.filter(sub=sub).values_list("tag", flat=True).first() or ""


def tags() -> dict:
    """Every gamer tag set on this deployment, {sub: tag} (networked chess, #370, shows a player by tag, else initials)."""
    return dict(Player.objects.exclude(tag="").values_list("sub", "tag"))


# --- collection ----------------------------------------------------------------------------------------------------------------------

def _int(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
        raise ScoreError("The score must be a whole number.")
    return int(value)


def record_score(*, game, score, run, result="", sub="", name="", email="", initials="", now=None) -> tuple[ScoreEvent, bool]:
    """Record one finished game. (event, created): a retried post with the same `run` is the same event, not a second. An account's score carries its `sub` (and refreshes the
    initials derived from `name`); a public-board entry carries three arcade initials instead. Anything else about the play is not accepted or kept."""
    now = now or timezone.now()
    cap = GAME_CAPS.get(game) if isinstance(game, str) else None
    if cap is None:
        raise ScoreError("That game does not keep scores.")
    score = _int(score)
    if not 0 <= score <= cap:
        raise ScoreError("That score is outside what the game allows.")
    if result not in RESULTS:
        raise ScoreError("The result is a win, a loss or nothing.")
    try:
        run = uuid.UUID(str(run))
    except (ValueError, AttributeError):
        raise ScoreError("A finished game needs its run id.") from None
    if sub:
        initials = ""
        window, ceiling, who = {"sub": sub}, ACCOUNT_RATE, sub
    else:
        initials = (initials or "").strip().upper()
        if not ARCADE_INITIALS.fullmatch(initials) or not screen.is_clean(initials):
            raise ScoreError("Enter three letters.")
        window, ceiling, who = {"sub": ""}, DEMO_RATE, ""
    existing = ScoreEvent.objects.filter(run=run).first()
    if existing:
        return existing, False
    if ScoreEvent.objects.filter(recorded_at__gte=now - timedelta(minutes=1), **window).count() >= ceiling:
        raise ScoreError("Too many scores at once. Try again in a minute.")
    try:
        with transaction.atomic(using=router.db_for_write(ScoreEvent)):
            if sub:
                _touch_player(sub, name, email, now)
            event = ScoreEvent.objects.create(sub=sub, initials=initials, game=game, score=score, result=result, run=run, recorded_at=now)
    except IntegrityError:
        return ScoreEvent.objects.get(run=run), False
    _refresh(now)
    return event, True


# --- the rollup ----------------------------------------------------------------------------------------------------------------

def _standings_for(game: str) -> list[dict]:
    """The ranked rows of one game from every score recorded: an account's best (by its sub, so a tag change never splits it), a demo entry's best by its initials."""
    base = ScoreEvent.objects.filter(game=game, score__gt=0)
    accounts = list(base.exclude(sub="").values("sub").annotate(best=Max("score")))
    players = {p.sub: p for p in Player.objects.filter(sub__in=[a["sub"] for a in accounts])}
    rows = [{"sub": a["sub"], "name": (players[a["sub"]].tag or players[a["sub"]].initials or "???") if a["sub"] in players else "???", "score": a["best"]} for a in accounts]
    rows += [{"sub": "", "name": d["initials"], "score": d["best"]} for d in base.filter(sub="").values("initials").annotate(best=Max("score"))]
    rows.sort(key=lambda r: (-r["score"], r["name"].lower(), r["sub"]))
    return rows[:TOP]


def publish(now=None):
    """The rollup: recompute every game's standings from every recorded score and publish them, REPLACING the board in place. `now` only dates the board (today, UTC): no event is ever left out for being newer than it, so two overlapping refreshes cannot publish a stale board over a fresh one. Idempotent and always
    current (#450): there is no once-a-day gate, so running it again the same day incorporates the newer events (and a day with no new scores republishes the same board). Safe to call from
    a request and from the collector's five-minute cycle at once: the board row is locked for the replace. Returns the date published."""
    now = now or timezone.now()
    today = now.date()
    with transaction.atomic(using=router.db_for_write(ScoreEvent)):
        state = BoardState.objects.select_for_update().get_or_create(pk=1)[0]
        Standing.objects.all().delete()
        Standing.objects.bulk_create(
            Standing(game=game, rank=rank, name=row["name"], score=row["score"], sub=row["sub"])
            for game in GAME_CAPS for rank, row in enumerate(_standings_for(game), start=1)
        )
        state.published_on, state.published_at = today, now
        state.save(update_fields=["published_on", "published_at"])
    return today


def _refresh(now) -> None:
    """Bring today's standings up to date after a score was recorded (#450). The score is already stored: a failed refresh must never fail the post (the collector's next cycle catches up)."""
    try:
        publish(now)
    except Exception:  # noqa: BLE001 - the event is kept; the five-minute cycle republishes
        log.exception("leaderboard refresh after a recorded score failed")


# --- the board the drawer shows --------------------------------------------------------------------------------------------------------

def board(game: str, *, sub: str = "") -> dict:
    """One game's published standings for a viewer: this deployment's own board with its date, and nothing from anywhere else. The viewer's own row is marked `mine`. A name here is
    always a tag or initials."""
    if game not in GAME_CAPS:
        raise ScoreError("That game does not keep scores.")
    state = _state()
    return {
        "game": game,
        "date": state.published_on.isoformat() if state.published_on else "",
        "rows": [{"rank": r.rank, "name": r.name, "score": r.score, "mine": bool(sub) and r.sub == sub} for r in Standing.objects.filter(game=game)],
    }


def arcade_top(*, sub: str = "") -> dict:
    """The jungleGYM panel's data (#381): the deployment's own current board, the top ARCADE_TOP of every game that HAS a published score, in the shelf's order. A game with no
    scores is left out entirely (owner ruling on #381: no empty states, no placeholders; the list grows as games get played). Local to the deployment: there is no cross-tenant board here."""
    state = _state()
    by_game: dict[str, list] = {}
    for row in Standing.objects.filter(rank__lte=ARCADE_TOP).order_by("game", "rank"):
        by_game.setdefault(row.game, []).append({"rank": row.rank, "name": row.name, "score": row.score, "mine": bool(sub) and row.sub == sub})
    return {
        "date": state.published_on.isoformat() if state.published_on else "",
        "games": [{"game": game, "rows": by_game[game]} for game in GAME_CAPS if game in by_game],
    }


def drawer_state(sub: str = "") -> dict:
    """What the drawer needs to draw itself: the viewer's saved tag (the field shows it on open) and their derived initials (the fallback they would be shown as)."""
    player = Player.objects.filter(sub=sub).first() if sub else None
    return {"tag": player.tag if player else "", "initials": player.initials if player else ""}


def events() -> list[tuple]:
    """The raw stats in the order recorded, as (sub, initials, game, score): for tests and for the owner's own inspection."""
    return list(ScoreEvent.objects.order_by("id").values_list("sub", "initials", "game", "score"))
