"""ABOS mounts for the existing Moab read surfaces and personal artifacts."""
from django.urls import path

from . import document_views, entry, query_views

orient_routes = [
    path("boards/", entry.index, name="index"),
    path("boards/pinned/", entry.index, {"panel": "pinned"}, name="pinned"),
    path("ask/", entry.index, {"panel": "ask"}, name="composer"),
    path("ask/documents/", entry.index, {"panel": "document_questions"}, name="document_questions"),
    path("sources/documents/", entry.index, {"panel": "documents"}, name="documents"),
    path("sources/<slug:source>/", entry.index, {"panel": "source"}, name="source"),
    path("ask/query", entry.require_entry(query_views.ask), name="ask"),
    path("boards/rerun", entry.require_entry(query_views.rerun), name="rerun"),
    path("boards/pins", entry.require_entry(query_views.pin_create), name="pin_create"),
    path("boards/pins/<int:pk>", entry.require_entry(query_views.pin), name="pin"),
    path("boards/pins/<int:pk>/rename", entry.require_entry(query_views.pin_rename), name="pin_rename"),
    path("boards/pins/<int:pk>/remove", entry.require_entry(query_views.pin_remove), name="pin_remove"),
    path("sources/documents/upload", entry.require_entry(document_views.upload), name="document_upload"),
    path("sources/documents/<int:pk>/remove", entry.require_entry(document_views.remove), name="document_remove"),
]

help_routes = [
    path("user/", entry.guide_viewer, name="user_guide_viewer"),
    path("overview/", entry.guide_viewer, {"overview": True}, name="guide_viewer"),
]

settings_routes = [
    path("preferences", entry.preferences, name="preferences"),
]
