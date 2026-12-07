from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path(".well-known/stemcell-suite.json", views.suite_registry, name="suite_registry"),
]
