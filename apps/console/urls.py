from django.urls import path, re_path

from . import views

app_name = "console"

urlpatterns = [
    path("", views.home, name="home"),
    path("sites/", views.sites, name="sites"),
    path("sites/create/", views.site_create, name="site_create"),
    path("sites/<str:location_id>/retire/", views.site_retire, name="site_retire"),
    path("companies/", views.companies, name="companies"),
    path("companies/create/", views.company_create, name="company_create"),
    path("companies/<uuid:node_id>/retire/", views.company_retire, name="company_retire"),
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
    path("units/", views.units_list, name="units"),
    path("units/seed/", views.units_seed, name="units_seed"),
    path("units/new-unit/", views.unit_create, name="unit_create"),
    path("units/unit/<str:code>/", views.unit_edit, name="unit_edit"),
    path("units/unit/<str:code>/active/", views.unit_active, name="unit_active"),
    path("units/new-container/", views.container_create, name="container_create"),
    path("units/container/<str:code>/", views.container_edit, name="container_edit"),
    path("units/container/<str:code>/active/", views.container_active, name="container_active"),
    path("units/pattern/", views.pattern_edit, name="pattern_edit"),
    path("units/pattern/delete/", views.pattern_delete, name="pattern_delete"),
    path("audit/", views.tenant_audit, name="tenant_audit"),
    path("logs/", views.logs_view, name="logs"),
    # Old multi-tenant URLs (`/t/<slug>/...`): kept as permanent redirects to the same path at the root, so bookmarks and old links work.
    re_path(r"^t/(?P<slug>[-\w]+)/(?P<rest>.*)$", views.legacy_tenant_prefix, name="legacy_tenant_prefix"),
]
