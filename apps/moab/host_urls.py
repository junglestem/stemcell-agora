from django.urls import include, path

from .entry import index

urlpatterns = [
    path("", index),
    path("", include("config.shell_urls")),
]
