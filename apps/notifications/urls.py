from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path("events/panel/", views.events_panel, name="events_panel"),
    path("account/subscriptions/", views.save_subscriptions, name="save_subscriptions"),
]
