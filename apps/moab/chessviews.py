"""The JSON endpoints behind the Chess cartridge's "Vs Player" (#370). The cartridge is a static page in the monitor's iframe on the same origin, so it calls these with the visitor's own
session; every one needs a real signed-in account (the public board's shared Demo identity and a kiosk session get a 403), and the server (`chessnet`) decides everything."""
import json
from functools import wraps

from django.http import JsonResponse
from django.views.decorators.cache import never_cache

from . import chessnet


def _body(request, limit: int = 2000) -> dict:
    try:
        data = json.loads(request.body[:limit] or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def player(method: str):
    """A `method` request from a signed-in user, answering JSON; a ChessError becomes its status and message."""
    return lambda view: _wrap(view, method)


def _wrap(view, method):
    @wraps(view)
    @never_cache
    def wrapped(request, *args, **kwargs):
        if request.method != method:
            return JsonResponse({"error": "method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"error": "sign in with your own account to play other people"}, status=403)
        try:
            return JsonResponse(view(request, *args, **kwargs))
        except chessnet.ChessError as exc:
            return JsonResponse({"error": str(exc)}, status=exc.status)

    return wrapped


@player("GET")
def lobby(request):
    return chessnet.lobby(str(request.user.pk))


@player("GET")
def waiting(request):
    return {"waiting": chessnet.waiting(str(request.user.pk))}


@player("POST")
def challenge(request):
    body = _body(request)
    if not isinstance(body.get("opponent"), str):
        raise chessnet.ChessError("choose a player")
    return chessnet.challenge(str(request.user.pk), body["opponent"], body.get("color") or "random")


@player("GET")
def game(request, pk):
    return chessnet.game_for(str(request.user.pk), pk)


@player("POST")
def accept(request, pk):
    return chessnet.answer(str(request.user.pk), pk, True)


@player("POST")
def decline(request, pk):
    return chessnet.answer(str(request.user.pk), pk, False)


@player("POST")
def move(request, pk):
    body = _body(request)
    return chessnet.move(str(request.user.pk), pk, body.get("move"), body.get("ply"))


@player("POST")
def resign(request, pk):
    return chessnet.resign(str(request.user.pk), pk)


@player("POST")
def draw(request, pk):
    return chessnet.draw(str(request.user.pk), pk, _body(request).get("action"))
