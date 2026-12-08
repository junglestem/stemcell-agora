from django.urls import path

from . import views

app_name = "console"

urlpatterns = [
    path("", views.home, name="home"),
    path("platform/", views.platform_home, name="platform"),
    path("platform/audit/", views.platform_audit, name="platform_audit"),
    path("t/<slug:slug>/", views.tenant_home, name="tenant"),
    path("t/<slug:slug>/sites/", views.sites, name="sites"),
    path("t/<slug:slug>/sites/create/", views.site_create, name="site_create"),
    path("t/<slug:slug>/sites/<str:location_id>/retire/", views.site_retire, name="site_retire"),
    path("t/<slug:slug>/people/", views.people, name="people"),
    path("t/<slug:slug>/people/invite/", views.invite, name="invite"),
    path("t/<slug:slug>/people/<uuid:user_id>/", views.person, name="person"),
    path("t/<slug:slug>/people/<uuid:user_id>/roles-for/", views.roles_for, name="roles_for"),
    path("t/<slug:slug>/people/<uuid:user_id>/grants/add/", views.grant_add, name="grant_add"),
    path("t/<slug:slug>/people/<uuid:user_id>/grants/revoke/", views.grant_revoke, name="grant_revoke"),
    path("t/<slug:slug>/people/<uuid:user_id>/remove/", views.member_remove, name="member_remove"),
    path("t/<slug:slug>/people/<uuid:user_id>/account/", views.account_state, name="account_state"),
    path("t/<slug:slug>/locations/", views.location_list, name="locations"),
    path("t/<slug:slug>/locations/create/", views.location_create, name="location_create"),
    path("t/<slug:slug>/locations/<str:location_id>/", views.location_edit, name="location_edit"),
    path("t/<slug:slug>/locations/<str:location_id>/archive/", views.location_archive, name="location_archive"),
    path("t/<slug:slug>/audit/", views.tenant_audit, name="tenant_audit"),
]
