from django.urls import path, re_path

from . import views

app_name = "console"

urlpatterns = [
    path("", views.home, name="home"),
    path("sites/", views.sites, name="sites"),
    path("sites/create/", views.site_create, name="site_create"),
    path("sites/<str:location_id>/retire/", views.site_retire, name="site_retire"),
    path("people/", views.people, name="people"),
    path("people/invite/", views.invite, name="invite"),
    path("people/<uuid:user_id>/", views.person, name="person"),
    path("people/<uuid:user_id>/roles-for/", views.roles_for, name="roles_for"),
    path("people/<uuid:user_id>/grants/add/", views.grant_add, name="grant_add"),
    path("people/<uuid:user_id>/grants/revoke/", views.grant_revoke, name="grant_revoke"),
    path("people/<uuid:user_id>/remove/", views.member_remove, name="member_remove"),
    path("people/<uuid:user_id>/account/", views.account_state, name="account_state"),
    path("locations/", views.location_list, name="locations"),
    path("locations/create/", views.location_create, name="location_create"),
    path("locations/<str:location_id>/", views.location_edit, name="location_edit"),
    path("locations/<str:location_id>/archive/", views.location_archive, name="location_archive"),
    path("audit/", views.tenant_audit, name="tenant_audit"),
    # Old multi-tenant URLs (`/t/<slug>/...`): kept as permanent redirects to the same path at the root, so bookmarks and old links work.
    re_path(r"^t/(?P<slug>[-\w]+)/(?P<rest>.*)$", views.legacy_tenant_prefix, name="legacy_tenant_prefix"),
]
