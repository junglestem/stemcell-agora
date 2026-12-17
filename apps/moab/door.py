"""Host-only URLconf. The Agora issuer and console stay on their own door."""
from django.urls import include, path

from . import chessviews, document_views, entry, query_views
from .leaderboard import views as scores

shell_routes = [
    path("", entry.index, name="index"),
    path("login", entry.login, name="login"),
    path("login/reset/<str:step>", entry.login_reset, name="login_reset"),
    path("logout", entry.logout, name="logout"),
    path("kiosk", entry.kiosk_setting, name="kiosk"),
    path("kiosk/state", entry.kiosk_state, name="kiosk_state"),
    path("kiosk/enter", entry.kiosk_enter, name="kiosk_enter"),
    path("kiosk/exit", entry.logout, name="kiosk_exit"),
    path("mentalbreak/chess/lobby", entry.require_party(chessviews.lobby), name="chess_lobby"),
    path("mentalbreak/chess/waiting", entry.require_party(chessviews.waiting), name="chess_waiting"),
    path("mentalbreak/chess/challenge", entry.require_party(chessviews.challenge), name="chess_challenge"),
    path("mentalbreak/chess/games/<int:pk>", entry.require_party(chessviews.game), name="chess_game"),
    path("mentalbreak/chess/games/<int:pk>/accept", entry.require_party(chessviews.accept), name="chess_accept"),
    path("mentalbreak/chess/games/<int:pk>/decline", entry.require_party(chessviews.decline), name="chess_decline"),
    path("mentalbreak/chess/games/<int:pk>/move", entry.require_party(chessviews.move), name="chess_move"),
    path("mentalbreak/chess/games/<int:pk>/resign", entry.require_party(chessviews.resign), name="chess_resign"),
    path("mentalbreak/chess/games/<int:pk>/draw", entry.require_party(chessviews.draw), name="chess_draw"),
    path("guide/user", entry.guide_viewer, name="user_guide_viewer"),
    path("guide/viewer", entry.guide_viewer, {"overview": True}, name="guide_viewer"),
    path("settings", entry.settings_page, name="settings"),
    path("settings/password/<str:step>", entry.settings_password, name="settings_password"),
    path("preferences", entry.preferences, name="preferences"),
    path("ask", entry.require_entry(query_views.ask), name="ask"),
    path("rerun", entry.require_entry(query_views.rerun), name="rerun"),
    path("pins", entry.require_entry(query_views.pin_create), name="pin_create"),
    path("pins/<int:pk>", entry.require_entry(query_views.pin), name="pin"),
    path("pins/<int:pk>/rename", entry.require_entry(query_views.pin_rename), name="pin_rename"),
    path("pins/<int:pk>/remove", entry.require_entry(query_views.pin_remove), name="pin_remove"),
    path("documents", entry.require_entry(document_views.upload), name="document_upload"),
    path("documents/<int:pk>/remove", entry.require_entry(document_views.remove), name="document_remove"),
    path("mentalbreak/content/<path:path>", entry.game_asset, name="game_asset"),
]
score_routes = [
    path("arcade/score", entry.require_entry(scores.score), name="score"),
    path("arcade/board", entry.require_entry(scores.board), name="board"),
    path("arcade/top", entry.require_entry(scores.top), name="top"),
    path("arcade/tag", entry.require_entry(scores.tag), name="tag"),
]
urlpatterns = [
    path("", include((shell_routes, "shell"))),
    path("", include((score_routes, "leaderboard"))),
]
