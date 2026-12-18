from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path("observe/health/business-events/", views.events, name="events"),
    path("account/subscriptions/", views.save_subscriptions, name="save_subscriptions"),
]
