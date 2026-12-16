"""Networked chess (#370): the server side of the Chess cartridge's "Vs Player".

Two signed-in users of this deployment play a game the server holds (`models.ChessGame`): a challenge, an accept, then alternating moves, each checked here (`chessrules`: whose turn,
which move number, and the move's legality), and a result the server itself works out (checkmate, stalemate, resignation, an agreed draw). There is no push channel: a board that is open
asks for the game again every few seconds (`chess.js`, POLL_MS) and draws what is new.

Everything a person sees of another person goes through `labels()`: a player is a tag, never a name: the gamer tag they set in the drawer (#363), else their initials (the leaderboard's own
rule, `leaderboard.initials_from_name`). Two people who would show under the same label are told apart by a number after it ("JS", "JS 2"), ordered by `sub`, so a list never shows two
players under one label.

Abandonment is read, not scheduled: any lobby, game or move request first closes every challenge and game nobody has touched for ABANDON_AFTER (state abandoned, no result). A game nobody reads
is only ever a row in the table, and the stats read (`record`) counts finished games alone.
"""
import secrets
from datetime import timedelta

from django.db import router, transaction
from django.utils import timezone

from apps.access import services as access
from apps.accounts import services as accounts
from apps.tenancy import services as tenancy

from .leaderboard import services as leaderboard

from . import chessrules
from .models import ChessGame

ABANDON_AFTER = timedelta(days=7)  # no move, accept or challenge activity for this long: the game is abandoned
MAX_OUTGOING = 10  # unanswered challenges one player may have out at once
RECENT_FINISHED = 5


class ChessError(Exception):
    """A refusal the browser can show as it is: `status` is the HTTP status the view answers with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---- who a player is, to another player ---------------------------------------------------------------------------------------------------------------------------------
def labels() -> dict:
    """{sub: label} for every player on the deployment: the gamer tag, else the initials, numbered where two players share one."""
    tags = leaderboard.tags()
    seen: dict = {}
    out = {}
    tenant = tenancy.deployment_tenant()
    if tenant is None:
        return {}
    resolver = access.access_resolver()
    members = accounts.members_of(tenant, active_only=True)
    for person in sorted((member.user for member in members), key=lambda user: str(user.pk)):
        if not person.is_active or not resolver.access_for(person.pk)[1].get("view"):
            continue
        sub = str(person.pk)
        tag = tags.get(sub) or leaderboard.initials_from_name(person.name, person.email)
        seen[tag.lower()] = seen.get(tag.lower(), 0) + 1
        out[sub] = tag if seen[tag.lower()] == 1 else f"{tag} {seen[tag.lower()]}"
    return out


# ---- the clock ------------------------------------------------------------------------------------------------------------------------------------------------------------
def expire(now=None) -> int:
    """Close every challenge and game with no activity for ABANDON_AFTER as abandoned (no result)."""
    now = now or timezone.now()
    return ChessGame.objects.filter(state__in=[ChessGame.PENDING, ChessGame.ACTIVE], active_at__lt=now - ABANDON_AFTER).update(state=ChessGame.ABANDONED, draw_offer="", finished_at=now)


# ---- reading --------------------------------------------------------------------------------------------------------------------------------------------------------------
def _color(game: ChessGame, sub: str) -> str:
    return game.challenger_color if sub == game.challenger_sub else ("b" if game.challenger_color == "w" else "w")


def _turn(game: ChessGame) -> str:
    return "w" if len(game.moves) % 2 == 0 else "b"


def _view(game: ChessGame, me: str, names: dict) -> dict:
    mine = _color(game, me)
    other = game.opponent_sub if me == game.challenger_sub else game.challenger_sub
    active = game.state == ChessGame.ACTIVE
    offer = "you" if game.draw_offer == me else "them" if game.draw_offer else ""
    return {
        "id": game.pk,
        "state": game.state,
        "you": mine,
        "opponent": names.get(other, "Player"),
        "challenge": ("outgoing" if me == game.challenger_sub else "incoming") if game.state == ChessGame.PENDING else "",
        "moves": list(game.moves),
        "turn": _turn(game) if active else "",
        "your_turn": bool(active and _turn(game) == mine),
        "draw_offer": offer if active else "",
        "result": game.result,
        "reason": game.reason,
        "outcome": ("draw" if game.result == "draw" else "win" if game.result == ("white" if mine == "w" else "black") else "loss") if game.state == ChessGame.FINISHED else "",
        "active_at": game.active_at.isoformat(),
    }


def record(sub: str) -> dict:
    """A player's finished games as {win, loss, draw}: the stats a leaderboard (#363) reads. The server works the result out itself, so there is nothing a client reported to trust."""
    out = {"win": 0, "loss": 0, "draw": 0}
    for game in ChessGame.objects.filter(state=ChessGame.FINISHED).filter(challenger_sub=sub) | ChessGame.objects.filter(state=ChessGame.FINISHED, opponent_sub=sub):
        out["draw" if game.result == "draw" else "win" if game.result == ("white" if _color(game, sub) == "w" else "black") else "loss"] += 1
    return out


def lobby(me: str) -> dict:
    """What the Vs Player screen shows: who can be challenged, the challenges in and out, the games being played (your turn first) and the last few finished."""
    expire()
    names = labels()
    mine = list(ChessGame.objects.filter(challenger_sub=me) | ChessGame.objects.filter(opponent_sub=me))
    views = [_view(g, me, names) for g in mine]
    finished = sorted((g for g in mine if g.state == ChessGame.FINISHED), key=lambda g: g.finished_at, reverse=True)[:RECENT_FINISHED]
    return {
        "you": {"tag": names.get(me, "You"), "record": record(me)},
        "players": [{"id": sub, "tag": tag} for sub, tag in names.items() if sub != me],
        "incoming": [v for v in views if v["challenge"] == "incoming"],
        "outgoing": [v for v in views if v["challenge"] == "outgoing"],
        "games": sorted((v for v in views if v["state"] == ChessGame.ACTIVE), key=lambda v: (not v["your_turn"], v["opponent"])),
        "finished": [_view(g, me, names) for g in finished],
    }


def waiting(me: str) -> int:
    """How many things wait on this player: challenges to answer, games where it is their move, draw offers to answer (the badge on the Chess cartridge)."""
    expire()
    count = 0
    for game in ChessGame.objects.filter(challenger_sub=me) | ChessGame.objects.filter(opponent_sub=me):
        if game.state == ChessGame.PENDING and game.opponent_sub == me:
            count += 1
        elif game.state == ChessGame.ACTIVE and (_turn(game) == _color(game, me) or game.draw_offer not in ("", me)):
            count += 1
    return count


def _mine(game_id: int, me: str, *, lock: bool = False) -> ChessGame:
    """The game, if this player is in it. A game of two other people is a 404, not a 403: it is not even confirmed to exist."""
    query = ChessGame.objects.select_for_update() if lock else ChessGame.objects
    game = query.filter(pk=game_id).first()
    if game is None or me not in (game.challenger_sub, game.opponent_sub):
        raise ChessError("no such game", 404)
    return game


def game_for(me: str, game_id: int) -> dict:
    expire()
    return _view(_mine(game_id, me), me, labels())


# ---- the challenge ------------------------------------------------------------------------------------------------------------------------------------------------------
def challenge(me: str, opponent: str, color: str = "random") -> dict:
    """Send a challenge to another player. `color` is the challenger's own: white, black or random (settled now, by the server)."""
    expire()
    names = labels()
    if opponent == me:
        raise ChessError("you cannot challenge yourself")
    if opponent not in names:
        raise ChessError("no such player", 404)
    if color not in ("white", "black", "random"):
        raise ChessError("play white, black or random")
    with transaction.atomic(using=router.db_for_write(ChessGame)):
        pending = ChessGame.objects.select_for_update().filter(state=ChessGame.PENDING)
        if pending.filter(challenger_sub=me, opponent_sub=opponent).exists():
            raise ChessError("you have already challenged them", 409)
        if pending.filter(challenger_sub=opponent, opponent_sub=me).exists():
            raise ChessError("they have already challenged you: accept their challenge", 409)
        if pending.filter(challenger_sub=me).count() >= MAX_OUTGOING:
            raise ChessError("too many challenges waiting for an answer", 409)
        mine = {"white": "w", "black": "b"}.get(color) or secrets.choice("wb")
        game = ChessGame.objects.create(challenger_sub=me, opponent_sub=opponent, challenger_color=mine, active_at=timezone.now())
    return _view(game, me, names)


def answer(me: str, game_id: int, accept: bool) -> dict:
    """The opponent accepts (the game starts) or declines; the challenger can also take a challenge back (which is a decline)."""
    expire()
    with transaction.atomic(using=router.db_for_write(ChessGame)):
        game = _mine(game_id, me, lock=True)
        if game.state != ChessGame.PENDING:
            raise ChessError("that challenge has already been answered", 409)
        if accept:
            if me != game.opponent_sub:
                raise ChessError("only the player challenged can accept", 403)
            game.state = ChessGame.ACTIVE
            game.active_at = timezone.now()
        else:
            game.state = ChessGame.DECLINED
            game.finished_at = timezone.now()
        game.save(update_fields=["state", "active_at", "finished_at"])
    return _view(game, me, labels())


# ---- play ----------------------------------------------------------------------------------------------------------------------------------------------------------------
def _finish(game: ChessGame, result: str, reason: str) -> None:
    game.state, game.result, game.reason, game.draw_offer, game.finished_at = ChessGame.FINISHED, result, reason, "", timezone.now()


def move(me: str, game_id: int, text: str, ply) -> dict:
    """Record a move. It must be this player's turn (403), it must extend the game as the server holds it: `ply` is how many moves the player's board has, and it must be the server's count
    (409, the board re-reads the game), and it must be a legal move (400). A move that mates or stalemates ends the game, and the server writes the result."""
    expire()
    with transaction.atomic(using=router.db_for_write(ChessGame)):
        game = _mine(game_id, me, lock=True)
        if game.state != ChessGame.ACTIVE:
            raise ChessError("this game is not being played", 409)
        if _turn(game) != _color(game, me):
            raise ChessError("it is not your turn", 403)
        if not isinstance(ply, int) or isinstance(ply, bool) or ply != len(game.moves):
            raise ChessError("that move does not follow the game as it stands: your board is out of date", 409)
        try:
            after = chessrules.play(chessrules.replay(game.moves), text)
        except chessrules.IllegalMove as exc:
            raise ChessError(str(exc)) from None
        game.moves = [*game.moves, text]
        game.active_at, game.draw_offer = timezone.now(), ""  # a move answers a draw offer with no
        ended = chessrules.outcome(after)
        if ended == "checkmate":
            _finish(game, "white" if _color(game, me) == "w" else "black", "checkmate")
        elif ended == "stalemate":
            _finish(game, "draw", "stalemate")
        game.save()
    return _view(game, me, labels())


def resign(me: str, game_id: int) -> dict:
    expire()
    with transaction.atomic(using=router.db_for_write(ChessGame)):
        game = _mine(game_id, me, lock=True)
        if game.state != ChessGame.ACTIVE:
            raise ChessError("this game is not being played", 409)
        _finish(game, "black" if _color(game, me) == "w" else "white", "resignation")
        game.save()
    return _view(game, me, labels())


def draw(me: str, game_id: int, action: str) -> dict:
    """offer (to the opponent), accept (their offer: the game is drawn) or decline (their offer)."""
    expire()
    with transaction.atomic(using=router.db_for_write(ChessGame)):
        game = _mine(game_id, me, lock=True)
        if game.state != ChessGame.ACTIVE:
            raise ChessError("this game is not being played", 409)
        if action == "offer":
            if game.draw_offer == me:
                raise ChessError("you have already offered a draw", 409)
            if game.draw_offer:
                raise ChessError("they have offered a draw: answer it", 409)
            game.draw_offer = me
        elif action in ("accept", "decline"):
            if not game.draw_offer or game.draw_offer == me:
                raise ChessError("there is no draw offer to answer", 409)
            if action == "accept":
                _finish(game, "draw", "agreement")
            else:
                game.draw_offer = ""
        else:
            raise ChessError("offer, accept or decline")
        game.save()
    return _view(game, me, labels())
