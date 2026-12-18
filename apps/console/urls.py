from django.urls import path, re_path

from . import views

app_name = "console"

urlpatterns = [
    path("", views.home, name="home"),
    path("sites-and-companies/sites/", views.sites, name="sites"),
    path("observe/registry/sites/", views.sites, name="observe_sites"),
    path("sites-and-companies/sites/create/", views.site_create, name="site_create"),
    path("sites-and-companies/sites/customer/create/", views.customer_site_create, name="customer_site_create"),
    path("sites-and-companies/sites/<str:location_id>/retire/", views.site_retire, name="site_retire"),
    path("sites-and-companies/", views.companies, name="companies"),
    path("sites-and-companies/create/", views.company_create, name="company_create"),
    path("sites-and-companies/<uuid:node_id>/retire/", views.company_retire, name="company_retire"),
    path("users-and-access/", views.people, name="people"),
    path("users-and-access/invite/", views.invite, name="invite"),
    path("users-and-access/<uuid:user_id>/", views.person, name="person"),
    path("users-and-access/<uuid:user_id>/roles-for/", views.roles_for, name="roles_for"),
    path("users-and-access/<uuid:user_id>/grants/add/", views.grant_add, name="grant_add"),
    path("users-and-access/<uuid:user_id>/grants/revoke/", views.grant_revoke, name="grant_revoke"),
    path("users-and-access/<uuid:user_id>/remove/", views.member_remove, name="member_remove"),
    path("users-and-access/<uuid:user_id>/account/", views.account_state, name="account_state"),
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
    path("system/audit/", views.tenant_audit, name="tenant_audit"),
    path("system/logs/", views.logs_view, name="logs"),
    path("help/runbooks/", views.runbooks, name="runbooks"),
    re_path(r"^(?P<rest>(?:sites|companies|people|audit|logs)/.*)$", views.legacy_section),
    # Old tenant-prefixed bookmarks go through the same route mapping.
    re_path(r"^t/(?P<slug>[-\w]+)/(?P<rest>.*)$", views.legacy_tenant_prefix, name="legacy_tenant_prefix"),
]
