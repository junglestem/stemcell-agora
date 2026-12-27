from django.urls import path

from config.route_compat import legacy_path

from . import views

app_name = "notifications"

urlpatterns = [
    path("health/business-events/refresh/", views.events_refresh, name="events_refresh"),
    path("health/business-events/", views.events, name="events"),
    legacy_path("observe/health/business-events/", "notifications:events"),
    path("account/subscriptions/", views.save_subscriptions, name="save_subscriptions"),
]
