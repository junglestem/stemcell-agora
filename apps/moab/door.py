"""ABOS mounts for the existing Moab read surfaces and personal artifacts."""
from django.urls import path

from config.route_compat import legacy_path

from . import document_views, entry, feedback_export, query_views, share_views, smart_board, template_views

monitor_routes = [
    path("s/<str:token>/data/", share_views.public_data, name="shared_pin_data"),
    path("s/<str:token>/", share_views.public, name="shared_pin"),
    path("monitor/pinned-views/pins/<int:pk>/share", entry.require_entry(share_views.manage), name="pin_share"),
    path("monitor/analytics/scope/", entry.scope_refresh, name="scope_refresh"),
    path("monitor/analytics/", entry.index, name="index"),
    legacy_path("orient/boards/", "shell:index"),
    legacy_path("monitor/pinned-views/", "shell:index"),
    legacy_path("orient/boards/pinned/", "shell:index"),
    path("monitor/analytics/ask/", entry.index, {"panel": "ask"}, name="composer"),
    legacy_path("orient/ask/", "shell:composer"),
    path("monitor/analytics/sources/<slug:source>/", entry.index, {"panel": "source"}, name="source"),
    legacy_path("orient/sources/<slug:source>/", "shell:source"),
    path("monitor/analytics/ask/query", entry.require_entry(query_views.ask), name="ask"),
    path("monitor/analytics/context", entry.remember_context, name="context"),
    legacy_path("orient/ask/query", "shell:ask"),
    path("monitor/analytics/ask/vote", entry.require_entry(query_views.vote), name="vote"),
    legacy_path("orient/ask/vote", "shell:vote"),
    # The daily docs sweep reads this. A bearer token authorizes it. A session does not, so it is not behind require_entry.
    path("feedback/export", feedback_export.feedback_export, name="feedback_export"),
    path("monitor/analytics/smart-board-policy", entry.require_entry(smart_board.editor), name="smart_board_policy"),
    path(
        "monitor/analytics/smart-board-policy/<int:version>/delete",
        entry.require_entry(smart_board.delete_revision), name="smart_board_policy_delete",
    ),
    path(
        "monitor/analytics/smart-board-policy/retire",
        entry.require_entry(smart_board.retire), name="smart_board_policy_retire",
    ),
    path("monitor/analytics/templates", entry.require_entry(template_views.collection), name="templates"),
    path("monitor/analytics/templates/import", entry.require_entry(template_views.import_file), name="template_import"),
    path("monitor/analytics/templates/<str:key>", entry.require_entry(template_views.detail), name="template"),
    path("monitor/analytics/templates/<str:key>/star", entry.require_entry(template_views.star), name="template_star"),
    path("monitor/analytics/templates/<str:key>/export", entry.require_entry(template_views.export), name="template_export"),
    path("monitor/analytics/templates/<str:key>/delete", entry.require_entry(template_views.delete), name="template_delete"),
    path(
        "monitor/analytics/templates/<str:key>/<int:version>/delete",
        entry.require_entry(template_views.delete_version), name="template_version_delete",
    ),
    path("monitor/analytics/rerun", entry.require_entry(query_views.rerun), name="rerun"),
    legacy_path("orient/boards/rerun", "shell:rerun"),
    path("monitor/pinned-views/pins", entry.require_entry(query_views.pin_create), name="pin_create"),
    legacy_path("orient/boards/pins", "shell:pin_create"),
    path("monitor/pinned-views/pins/<int:pk>", entry.require_entry(query_views.pin), name="pin"),
    legacy_path("orient/boards/pins/<int:pk>", "shell:pin"),
    path("monitor/pinned-views/pins/<int:pk>/rename", entry.require_entry(query_views.pin_rename), name="pin_rename"),
    legacy_path("orient/boards/pins/<int:pk>/rename", "shell:pin_rename"),
    path("monitor/pinned-views/pins/<int:pk>/remove", entry.require_entry(query_views.pin_remove), name="pin_remove"),
    legacy_path("orient/boards/pins/<int:pk>/remove", "shell:pin_remove"),
    path("monitor/analytics/sources/documents/upload", entry.require_entry(document_views.upload), name="document_upload"),
    legacy_path("orient/sources/documents/upload", "shell:document_upload"),
    path("monitor/analytics/sources/documents/<int:pk>/remove", entry.require_entry(document_views.remove), name="document_remove"),
    legacy_path("orient/sources/documents/<int:pk>/remove", "shell:document_remove"),
]

help_routes = [
    path("user/", entry.guide_viewer, name="user_guide_viewer"),
    path("overview/", entry.guide_viewer, {"overview": True}, name="guide_viewer"),
]

settings_routes = [
    path("preferences", entry.preferences, name="preferences"),
]
