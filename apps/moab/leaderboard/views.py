"""The leaderboard's HTTP edge (#363). Three small endpoints under /arcade/: a finished game's score, one game's board and the viewer's gamer tag. Local to the tenant (#380): none of them calls out.

Who plays is the board's own split: a signed-in user (their scores accrue to their profile), or anyone on the public board, kiosk session or not (its scores are arcade initials under the
shared jungleSTEM Demo identity, with no account behind them). A failed post is only ever the browser's to ignore: no game depends on it."""
import json

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import services


def _body(request) -> dict:
    try:
        data = json.loads(request.body[:4096] or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _account(request) -> bool:
    return bool(request.user.is_authenticated)


@require_POST
def score(request):
    """One finished game. An account's score carries no more than game, score, result and a run id; a public-board entry adds its three initials (it is refused without them)."""
    body = _body(request)
    account = _account(request)
    try:
        _, created = services.record_score(
            game=body.get("game"), score=body.get("score"), result=body.get("result") or "", run=body.get("run"),
            sub=str(request.user.pk) if account else "", name=getattr(request.user, "name", "") if account else "", email=request.user.email if account else "",
            initials="" if account else body.get("initials"),
        )
    except services.ScoreError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"recorded": created})


@never_cache
@require_GET
def board(request):
    try:
        return JsonResponse(services.board(request.GET.get("game", ""), sub=str(request.user.pk) if _account(request) else ""))
    except services.ScoreError as exc:
        return JsonResponse({"error": str(exc)}, status=400)


@never_cache
@require_GET
def top(request):
    """The jungleGYM panel's data (#381): the top three of every game that has scores. Read-only, local to this deployment."""
    return JsonResponse(services.arcade_top(sub=str(request.user.pk) if _account(request) else ""))


@require_POST
def tag(request):
    """Set or clear the signed-in user's gamer tag. Only an account has one (the public board plays under the shared Demo identity)."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "sign in to set a gamer tag"}, status=403)
    try:
        stored = services.set_tag(str(request.user.pk), _body(request).get("tag", ""), name=getattr(request.user, "name", ""), email=request.user.email)
    except services.TagError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"tag": stored})
