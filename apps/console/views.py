"""The one management UI, at the root of the stack's subdomain: the stack has one tenant, designated by the FQDN and resolved from
the deployment (`tenancy.deployment_tenant`), never from the URL (issues #21, #44). There is no platform scope. It writes only through
`apps.access.services` / `apps.locations.services` / `apps.console.logo_theme`, never to a model.

Controls the viewer's authority does not cover are not rendered at all (the templates test capabilities computed here); the services
re-check everything, so an absent control is a courtesy, never the protection. A viewer who may not open the tenant gets a 404."""
import json
from datetime import datetime, timezone
from functools import wraps
from secrets import token_urlsafe

from django.apps import apps
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from django.views.decorators.vary import vary_on_headers

from apps.access import services as access
from apps.accounts import services as accounts
from apps.canopy import services as canopy
from apps.commondata.services import (
    CAPTURE_HEALTH_NOTE,
    PartnerError,
    VaultError,
    add_department,
    beat_badge,
    change_partner,
    partner_catalog,
    capture_totals,
    collector_api_badge,
    list_capture_health,
    scheduler_settings,
    set_max_threads,
    set_run_order,
    set_snapshot_schedule,
    set_system_beat,
    snapshot_schedule_settings,
    system_beat_seconds,
    update_department,
)
from apps.core.badges import UPSTREAM_EMPTY_BADGE
from apps.core.configure_writes import ConfigureWriteBusy, configure_action, configure_error
from apps.locations import services as locations
from apps.logs import services as logs
from apps.moab.services import (
    ModelRegistryError,
    add_model,
    dataset_badges,
    integration_mark,
    selection_appearance,
    model_surface,
    remove_model,
    response_model_sizers,
    restore_model,
)
from apps.tenancy import services as tenancy
from apps.units import services as units

from . import logo_theme
from .services import render_section, section_scope
from .forms import AddressForm, ContainerEditForm, ContainerForm, CustomerSiteForm, InviteForm, PatternForm, RenameForm, SiteFactsForm, SiteForm, UnitEditForm, UnitForm
from .logo_theme import MAX_BYTES, LogoImageError, NoUsableColor


# --- plumbing -------------------------------------------------------------------------------------------------------------------
def is_htmx(request) -> bool:
    return request.headers.get("HX-Request") == "true"


def open_tenant(request) -> bool:
    """Attach the deployment's tenant and what the viewer may do there; False when there is none or they may not open it."""
    tenant = tenancy.deployment_tenant()
    if tenant is None or tenant.pk not in {t.pk for t in access.visible_tenants(request.user)}:
        return False
    request.tenant = tenant
    request.auth = access.authority(request.user)
    request.perms_anywhere = access.permissions_anywhere(request.user, tenant)
    request.root = tenancy.root_of(tenant)
    request.root_perms = request.auth.permissions_at(request.root)
    return True


def tenant_scope(view):
    """Sign-in required, then the stack's tenant for a viewer who may open it (else 404)."""
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not open_tenant(request):
            raise Http404("Not found.")
        return view(request, *args, **kwargs)

    return wrapper


# Rail section for the current view. Sub-pages stay on their section (a person is still People).
_NAV_SECTION = {
    "home": "home",
    "people": "people", "invite": "people", "person": "people", "roles_for": "people",
    "user_create": "people", "user_invite": "people",
    "grant_add": "people", "grant_revoke": "people", "member_remove": "people", "account_state": "people",
    "sites": "sites", "site_detail": "sites", "observe_sites": "sites", "site_create": "sites", "customer_site_create": "sites", "site_retire": "sites",
    "companies": "companies", "company_detail": "companies", "company": "companies", "company_create": "companies", "company_retire": "companies",
    "company_logo_upload": "companies", "company_logo_save": "companies",
    "company_logo_remove": "companies", "company_logo_slot": "companies", "company_logo_slot_remove": "companies",
    "units": "units", "unit_create": "units", "unit_edit": "units", "unit_active": "units", "units_seed": "units",
    "container_create": "units", "container_edit": "units", "container_active": "units", "pattern_edit": "units", "pattern_delete": "units",
    "tenant_audit": "audit", "logs": "logs", "departments": "departments",
    "department_create": "departments", "department_detail": "departments",
}


def base_context(request, **extra) -> dict:
    """Navigation and capability flags every page shares. Templates render a section or control only if its flag is true."""
    match = getattr(request, "resolver_match", None)
    ctx = {
        "tenant": None,
        "nav_current": _NAV_SECTION.get(match.url_name if match else "", ""),
    }
    tenant = getattr(request, "tenant", None)
    if tenant is not None:
        pa = request.perms_anywhere
        ctx.update(
            tenant=tenant, can_see_people="identity.view" in pa, can_see_sites=bool(pa & {"identity.view", "data.view"}), can_see_companies=bool(pa & {"identity.view", "data.view"}),
            can_see_units="units.view" in request.root_perms, can_see_audit="identity.view" in request.root_perms,
            can_see_logs="logs.view" in pa,
            can_invite="identity.invite" in pa and tenant.is_active,  # a site manager invites for their own site
            can_end_members="identity.members.end" in pa,
            can_manage_sites="identity.sites.manage" in request.root_perms and tenant.is_active,
            can_manage_clients="data.create" in request.root_perms and tenant.is_active,
        )
    ctx.update(extra)
    return ctx


def policy_message(exc) -> str:
    return getattr(exc, "message", str(exc))


def render_htmx_or_redirect(request, template, ctx, fallback_url):
    return render(request, template, ctx) if is_htmx(request) else redirect(fallback_url)


# --- home -----------------------------------------------------------------------------------------------------------------------
def _overview(request):
    return render_section(request, "console/tenant_home.html", "console/_home_section.html", base_context(request))


@login_required
@never_cache
@vary_on_headers("HX-Request", "X-ABOS-Section")
def home(request):
    """The tenant's overview at `/`; a signed-in member with nothing to administer gets a plain page instead."""
    if open_tenant(request):
        return _overview(request)
    return render(request, "console/home.html", base_context(request))


LEGACY_SECTIONS = {
    "sites": "organizations/sites",
    "companies": "organizations/companies",
    "people": "organizations/users",
    "audit": "monitor/logs/audit",
    "logs": "monitor/logs/application-logs",
}


def legacy_tenant_prefix(request, slug, rest):
    """Keep old bookmarks and stale form submissions working across the route move."""
    return legacy_section(request, rest)


def legacy_section(request, rest):
    clean = rest.lstrip("/\\")
    section, separator, tail = clean.partition("/")
    target = "/" + LEGACY_SECTIONS.get(section, section) + separator + tail
    if request.META.get("QUERY_STRING"):
        target += "?" + request.META["QUERY_STRING"]
    if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        target = "/"
    response = HttpResponseRedirect(target)
    response.status_code = 301 if request.method in ("GET", "HEAD") else 308
    return response


# --- tenant scope ---------------------------------------------------------------------------------------------------------------
def _site_rows(request):
    """The tenant's sites, then its customer sites. A tenant or client site shows its location and the company it is linked to; the owner
    shapes the org tree without holding locations.view, so they get the location of a site (to retire it) through the narrower
    `identity.sites.manage` read. A customer site is a ship-to address with no org node and no company: it is listed to whoever may view
    business data at the tenant root, and retired by whoever may delete there (the services re-check both)."""
    visible = locations.list_locations(request.user, request.tenant, include_archived=True)
    by_node = {l.node_id: l for l in visible if l.node_id}
    shapes_tree = "identity.sites.manage" in request.root_perms
    rows = []
    for n in tenancy.nodes_of(request.tenant):
        if n.kind != tenancy.OrgNode.SITE:
            continue
        loc = by_node.get(n.pk) or (locations.location_of_node(n.pk) if shapes_tree else None)
        rows.append({"name": n.name, "company": n.parent.name, "loc": loc, "customer": False, "active": n.is_active, "side": _SIDE[tenancy.node_class(n)],
                     "detail_url": reverse("console:site_detail", args=[loc.pk]) if loc else ""})
    rows += [{"name": l.name, "company": "", "loc": l, "customer": True, "active": l.archived_at is None, "side": "ship-to", "detail_url": reverse("console:site_detail", args=[l.pk])}
             for l in visible if not l.node_id]
    return rows


def _company_rows(request):
    """The Company list: the tenant company (the root) and every client company, each with the number of active sites linked to it."""
    nodes = tenancy.nodes_of(request.tenant)
    counts = {}
    for n in nodes:
        if n.kind == tenancy.OrgNode.SITE and n.is_active:
            counts[n.parent_id] = counts.get(n.parent_id, 0) + 1
    owner = _is_tenant_owner(request)
    rows = []
    for n in nodes:
        if n.kind not in (tenancy.OrgNode.CORPORATE, tenancy.OrgNode.COMPANY):
            continue
        record_url = reverse("console:company", args=[n.pk]) if owner and n.kind == tenancy.OrgNode.CORPORATE else ""
        rows.append({"node": n, "side": _SIDE[tenancy.node_class(n)], "sites": counts.get(n.pk, 0), "record_url": record_url,
                     "detail_url": reverse("console:company_detail", args=[n.pk]) if n.kind == tenancy.OrgNode.COMPANY else ""})
    return rows


_SIDE = {"root": "tenant", "company": "client", "tenant_site": "tenant", "client_site": "client"}


def _company_choices(request) -> list:
    """The Company list a new site links to: the tenant company (only for whoever shapes the org tree) and the active client companies
    (only for whoever may create business data). A choice the viewer could not act on is not offered."""
    out = []
    if "identity.sites.manage" in request.root_perms and request.tenant.is_active:
        out.append(request.root)
    if "data.create" in request.root_perms and request.tenant.is_active:
        out += [n for n in tenancy.nodes_of(request.tenant) if n.kind == tenancy.OrgNode.COMPANY and n.is_active]
    return out


def _can_add_customer_site(request) -> bool:
    return "data.create" in request.root_perms and request.tenant.is_active


def _show_inactive(request):
    return request.GET.get("state") == "inactive"


def _entity_list(request, section, ctx):
    ctx["show_inactive"] = _show_inactive(request)
    fragment = is_htmx(request) and request.headers.get("HX-History-Restore-Request") != "true"
    return render(request, f"console/_{section}_body.html" if fragment else f"console/{section}.html", ctx)


def _entity_detail(request, section, ctx, *, status=200):
    return render(request, "console/entity_detail.html", {
        **ctx, "entity_section": section, "body_template": f"console/_{section}_detail.html",
    }, status=status)


def _site_create_context(request, choices, **extra):
    ctx = dict(form=SiteForm(companies=choices), can_add_site=bool(choices),
               customer_form=CustomerSiteForm(auto_id="customer_%s"),
               can_add_customer_site=_can_add_customer_site(request))
    ctx.update(extra)
    return base_context(request, **ctx)


@tenant_scope
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
def sites(request):
    if not request.perms_anywhere & {"identity.view", "data.view"}:
        raise Http404("Not found.")
    rows = [row for row in _site_rows(request) if row["active"] != _show_inactive(request)]
    return _entity_list(request, "sites", base_context(
        request, rows=rows, can_add_site=bool(_company_choices(request)),
        can_add_customer_site=_can_add_customer_site(request),
    ))


@tenant_scope
@require_http_methods(["GET", "POST"])
def site_create(request):
    """A new site, linked to the company chosen from the Company dropdown: the tenant company makes a tenant site, a client company a client site."""
    choices = _company_choices(request)
    if request.method == "GET":
        if not (choices or _can_add_customer_site(request)):
            raise Http404("Not found.")
        return _entity_detail(request, "sites", _site_create_context(request, choices))
    form, error = SiteForm(request.POST, companies=choices), ""
    if form.is_valid():
        facts = form.facts()
        company = tenancy.get_node(facts.pop("company"))
        kind = facts.pop("kind")
        try:
            loc = locations.add_site(request.user, company, kind, **facts)
            return redirect("console:site_detail", location_id=loc.pk)
        except access.PolicyDenied as exc:
            error = policy_message(exc)
        except locations.LocationError as exc:
            for field, message in exc.errors.items():
                form.add_error(field if field in form.fields else None, message)
    return _entity_detail(request, "sites", _site_create_context(request, choices, form=form, error=error), status=400)


@tenant_scope
@require_POST
def customer_site_create(request):
    """A new customer site (a ship-to address): name and address only, no company and no org node."""
    form, error = CustomerSiteForm(request.POST, auto_id="customer_%s"), ""
    if form.is_valid():
        try:
            loc = locations.create_customer_location(request.user, request.tenant, **form.facts())
            return redirect("console:site_detail", location_id=loc.pk)
        except access.PolicyDenied as exc:
            error = policy_message(exc)
        except locations.LocationError as exc:
            for field, message in exc.errors.items():
                form.add_error(field if field in form.fields else None, message)
    return _entity_detail(request, "sites", _site_create_context(request, _company_choices(request), customer_form=form, customer_error=error), status=400)


def _retirable_site(request, location_id):
    """The location a Retire button names: a tenant or client site (by `get_site`), else a customer site (a location with no org node)."""
    if not _valid_uuid(location_id):
        return None
    loc = locations.get_site(request.user, location_id)
    if loc is None:
        loc = locations.get_location(request.user, location_id)
        loc = loc if loc is not None and not loc.node_id else None
    return loc if loc is not None and loc.tenant_id == request.tenant.pk else None


@tenant_scope
@require_POST
def site_retire(request, location_id):
    loc = _retirable_site(request, location_id)
    if loc is None:
        raise Http404("Not found.")
    try:
        locations.archive_location(request.user, loc)
    except access.PolicyDenied:
        raise Http404("Not found.")
    return redirect("console:sites")


@tenant_scope
@require_http_methods(["GET", "POST"])
def site_detail(request, location_id):
    managed = _retirable_site(request, location_id)
    loc = managed or locations.get_location(request.user, location_id)
    if not loc or loc.tenant_id != request.tenant.pk:
        raise Http404("Not found.")
    can_update = loc.archived_at is None and locations.can_manage(request.user, loc)
    can_state = bool(managed and (loc.node_id or "data.delete" in request.root_perms))
    form_type = SiteFactsForm if loc.node_id else AddressForm
    initial = {field: getattr(loc, field) for field in form_type.base_fields}
    if loc.node_id:
        initial["contacts"] = "\n".join(" | ".join(contact.get(key, "") for key in ("name", "email", "phone", "role"))
                                        for contact in loc.contacts)
        initial["external_refs"] = "\n".join(f"{key} = {value}" for key, value in loc.external_refs.items())
    action = request.POST.get("action")
    form = form_type(request.POST if action == "save" else None, initial=initial)
    ctx = base_context(request, location=loc, form=form, can_update=can_update, can_state=can_state,
                       site_active=loc.node.is_active if loc.node_id else loc.archived_at is None)
    if request.method == "GET":
        return _entity_detail(request, "sites", ctx)
    try:
        if action == "save" and can_update:
            if not form.is_valid():
                return _entity_detail(request, "sites", ctx, status=400)
            locations.update_location(request.user, loc, **{field: value for field, value in form.facts().items()
                                                            if field in form.changed_data})
        elif action == "deactivate" and can_state:
            locations.archive_location(request.user, loc)
        elif action == "reactivate" and can_state:
            locations.reactivate_location(request.user, loc)
        else:
            raise Http404("Not found.")
    except access.PolicyDenied:
        raise Http404("Not found.")
    except locations.LocationError as exc:
        ctx["error"] = "; ".join(exc.errors.values())
        return _entity_detail(request, "sites", ctx, status=400)
    return redirect("console:site_detail", location_id=loc.pk)


# --- companies ------------------------------------------------------------------------------------------------------------------
@tenant_scope
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
def companies(request):
    """The Company section: the tenant company and the client companies. A client's sites are added under a company on the Sites page,
    where the company is chosen from this list."""
    if not request.perms_anywhere & {"identity.view", "data.view"}:
        raise Http404("Not found.")
    rows = [row for row in _company_rows(request) if row["node"].is_active != _show_inactive(request)]
    return _entity_list(request, "companies", base_context(request, rows=rows))


@tenant_scope
@require_http_methods(["GET", "POST"])
def company_create(request):
    ctx = base_context(request, company_form=RenameForm())
    if request.method == "GET":
        if not ctx["can_manage_clients"]:
            raise Http404("Not found.")
        return _entity_detail(request, "companies", ctx)
    form, error = RenameForm(request.POST), ""
    if form.is_valid():
        try:
            company = locations.create_company(request.user, request.tenant, form.cleaned_data["name"])
            return redirect("console:company_detail", node_id=company.pk)
        except access.PolicyDenied as exc:
            error = policy_message(exc)
        except locations.LocationError as exc:
            error = "; ".join(exc.errors.values())
    ctx.update(company_form=form, error=error)
    return _entity_detail(request, "companies", ctx, status=400)


@tenant_scope
@require_http_methods(["GET", "POST"])
def company_detail(request, node_id):
    company = tenancy.get_node(node_id)
    if (company is None or company.tenant_id != request.tenant.pk or company.kind != tenancy.OrgNode.COMPANY
            or not request.perms_anywhere & {"identity.view", "data.view"}):
        raise Http404("Not found.")
    action = request.POST.get("action")
    form = RenameForm(request.POST if action == "save" else None, initial={"name": company.name})
    ctx = base_context(request, client_company=company, company_form=form,
                       can_update=request.auth.has_permission(company, "data.update"),
                       can_state=request.auth.has_permission(company, "data.delete"))
    if request.method == "GET":
        return _entity_detail(request, "companies", ctx)
    try:
        if action == "save":
            if not form.is_valid():
                return _entity_detail(request, "companies", ctx, status=400)
            locations.update_company(request.user, company, name=form.cleaned_data["name"])
        elif action == "deactivate":
            locations.archive_company(request.user, company)
        elif action == "reactivate":
            locations.update_company(request.user, company, reactivate=True)
        else:
            raise Http404("Not found.")
    except access.PolicyDenied:
        raise Http404("Not found.")
    except locations.LocationError as exc:
        ctx["error"] = "; ".join(exc.errors.values())
        return _entity_detail(request, "companies", ctx, status=400)
    return redirect("console:company_detail", node_id=company.pk)


@tenant_scope
@require_POST
def company_retire(request, node_id):
    company = tenancy.get_node(node_id)
    if company is None or company.tenant_id != request.tenant.pk or company.kind != tenancy.OrgNode.COMPANY:
        raise Http404("Not found.")
    try:
        locations.archive_company(request.user, company)
    except (access.PolicyDenied, locations.LocationError):
        raise Http404("Not found.")
    return redirect("console:companies")


def _is_tenant_owner(request):
    """Same seat as Partner integrations: the tenant owner, and nobody else."""
    return access.has_tenant_owner_tier(request.user)


@never_cache
@tenant_scope
@require_safe
def style_guide(request):
    if not access.can_view_wiki(request.user):
        raise Http404("Not found.")

    # The stock ABOS tokens are the measurement surface even when the tenant
    # uses a branded palette. The shell's normal light/dark preference still applies.
    baseline = {
        "tenant_palette": "standard",
        "tenant_logo_palette": False,
        "logo_theme_css": "",
        "logo_theme_label": "",
    }
    if request.GET.get("example") == "sign-in":
        return render(request, "accounts/login.html", base_context(request, reference_preview=True, **baseline))

    url = reverse("style_guide")
    fields = InviteForm(initial={"name": "Example operator", "email": "operator@example.com"})
    fields.fields["email"].disabled = True
    fields.fields["email"].help_text = "Email is read-only in this example."
    choices = [{"value": "all", "label": "All dates"}, {"value": "today", "label": "Today"}]
    range_example = {
        "ranges": choices,
        "range_action": f"{url}#fields",
        "range_value": request.GET.get("range", "all"),
        "stats": [{"icon": "flag", "label": "Events", "value": 2}],
    }
    second_page = request.GET.get("page") == "2"
    columns = [{"label": label} for label in ("Type", "Event", "Status", "Raised", "Cleared")]
    raised_at = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
    events = [
        {
            "get_event_type_display": "Integration",
            "title": "Example API interruption",
            "status_label": "Open",
            "status_class": "badge-danger",
            "raised_at": raised_at,
        },
        {
            "get_event_type_display": "Integration",
            "title": "Example API recovery",
            "status_label": "Cleared",
            "status_class": "badge-ok",
            "raised_at": raised_at,
            "cleared_at": raised_at,
            "is_cleared": True,
        },
    ]
    table = {
        "columns": columns,
        "count_label": "2 Events",
        "stats": [
            {"icon": "flag", "label": "Events", "value": 2},
            {"icon": "warning", "label": "Open", "value": 1},
            {"icon": "positive", "label": "Cleared", "value": 1},
        ],
        "rows_template": "notifications/_event_rows.html",
        "pagination": {
            "previous": f"{url}#lists" if second_page else None,
            "next": f"{url}?page=2#lists" if not second_page else None,
            "pages": [
                {"n": 1, "current": not second_page, "href": f"{url}#lists"},
                {"n": 2, "current": second_page, "href": f"{url}?page=2#lists"},
            ],
        },
    }
    integration_examples = [
        {
            "key": f"guide-{key}", "name": name, "mark": integration_mark(key),
            "enabled": enabled, "configured": enabled, "api": collector_api_badge(enabled, failures, raised_at, backing_off),
            "list_badge": {"value": cadence}, "model": selection_appearance(None, model),
        }
        for key, name, enabled, failures, backing_off, cadence, model in (
            ("github", "GitHub", True, 0, False, "300s (auto)", "anthropic/claude-sonnet-4.6"),
            ("plaid", "Plaid", True, 1, True, "900s (manual)", "meta/muse-wonder"),
            ("websites", "Websites", True, 1, False, "300s (auto)", "anthropic/claude-sonnet-4.6"),
            ("analytics", "Analytics", False, 0, False, "—", ""),
        )
    ]
    empty_table = {
        "columns": columns,
        "count_label": "0 Events",
        "empty": {"icon": "info", "heading": "No events", "body": "New events will appear here."},
    }
    model_sizers = list(response_model_sizers())
    shown_model = model_sizers[0]
    query_response_examples = [
        {"route": "Cache", "model": "", "observed": "observed 2h ago"},
        {"route": "Local", "model": shown_model, "observed": "observed 57m ago"},
        {"route": "Remote", "model": shown_model, "observed": "observed just now"},
    ]
    return render(request, "console/style_guide.html", base_context(
        request,
        api_badges=[
            collector_api_badge(enabled=True, failures=0, last_success=raised_at),
            collector_api_badge(enabled=True, failures=1, last_success=None),
        ],
        upstream_empty_badge=UPSTREAM_EMPTY_BADGE,
        guide_source_picker_row={
            **integration_mark("analytics"), "state": "ready", "upstream_empty": True,
        },
        updated_stamp_example={"generated_at": raised_at.isoformat(), "commit": "abcdef0"},
        provenance_examples=[
            {"kind": "renamed", "detail": "MetaData.LastUpdatedTime"},
            {"kind": "derived", "detail": "Days from DueDate to the current UTC date"},
            {"kind": "lookup", "detail": "teams.name"},
            {"kind": "fallback", "detail": "headline → subject → empty string"},
            {"kind": "bookkeeping", "detail": "Original staged source record"},
        ],
        beat_badges=[beat_badge("auto", system_beat_seconds()), beat_badge("manual", 60)],
        events=[events[int(second_page)]],
        table=table,
        empty_table=empty_table,
        integration_examples=_integration_groups(integration_examples),
        integration_count=len(integration_examples),
        guide_vault_setup={
            "name": "guide-vault-setup", "label": "API key", "required": True, "vault_actions": True,
        },
        guide_setup={"name": "guide-setup", "label": "Access token", "required": True},
        guide_enabled_row={"key": "guide", "enabled": True},
        guide_setup_row={"key": "guide", "enabled": False, "department": None},
        guide_loaded={"name": "guide-loaded", "label": "Production secret", "stored": True, "vault_actions": True},
        guide_oauth={"name": "guide-oauth", "label": "Refresh token", "stored": True},
        guide_url=url,
        model_sizers=model_sizers,
        query_response_examples=query_response_examples,
        guide_integration_mark=integration_mark("quickbooks"),
        example_logo={"mode": "light", "url": static("core/img/junglestem-logo-light.png")},
        page_sizes=("10", "25", "50"),
        guide_query=request.GET.get("q", ""),
        guide_per_page=request.GET.get("per_page", "10"),
        example_fields=fields,
        example_range={**range_example, "range_id": "guide-range"},
        disabled_range={
            **range_example, "range_id": "guide-range-disabled",
            "range_label": "Dates (unavailable)", "range_disabled": True,
        },
        wizard_progress={
            "number": 2, "total": 3, "completed": 1,
            "steps": [{"state": "filled"}, {"state": "upcoming", "current": True}, {"state": "upcoming"}],
        },
        type_families=(("ui", "Active UI"), ("inter", "Inter"), ("system", "System"), ("console", "Console")),
        type_sizes=(12, 14, 16, 18, 20, 24, 48, 60),
        type_inks=(
            ("text", "Body"), ("muted", "Muted"), ("accent", "Accent"), ("info-text", "Information"),
            ("ok", "Success"), ("warn", "Warning"), ("danger", "Error"),
        ),
        **baseline,
    ))


def _tenant_company(request, node_id):
    """The deployment tenant's own company, and only for its owner."""
    if not _is_tenant_owner(request):
        raise Http404("Not found.")
    company = tenancy.get_node(node_id)
    if company is None or company.tenant_id != request.tenant.pk or company.kind != tenancy.OrgNode.CORPORATE:
        raise Http404("Not found.")
    return company


def _logo_body(derived, label, message):
    return {
        "primary_hex": derived["primary_hex"], "css": derived["css"], "label": label, "message": message,
        **{key: derived[key] for key in ("plate", "contrast", "plate_css") if key in derived},
    }


_LOGO_MODES = ("light", "dark")


def _logo_mode(mode):
    if mode not in _LOGO_MODES:
        raise Http404("Not found.")
    return mode


def _company_logo_context(request, company, *, error="", advisory=""):
    variants = tenancy.tenant_logo_variants(request.tenant)
    return base_context(
        request, company=company,
        slots=[{"mode": mode, "url": variants.get(mode, "")} for mode in _LOGO_MODES],
        logo_error=error, logo_advisory=advisory,
        theme_choices=logo_theme.choices(request.tenant),
        refresh_theme=is_htmx(request),
    )


def _render_company_logos(request, company, *, error="", advisory=""):
    """The logos region. HTMX swaps it into #company-logos and refreshes the sidebar logo; a full navigation gets the company page."""
    ctx = _company_logo_context(request, company, error=error, advisory=advisory)
    if is_htmx(request):
        ctx["shell_logo_oob"] = True
        return render(request, "console/_company_logos.html", ctx)
    return render(request, "console/company.html", ctx)


def _store_logo_slot(request, mode, data):
    try:
        failing = logo_theme.update_variants(request.tenant, {mode: data})
    except LogoImageError as exc:
        return str(exc), ""
    if failing:
        return "", f"The supplied logo may be hard to read in {' and '.join(failing)} mode."
    return "", ""


@tenant_scope
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def company(request, node_id):
    """The tenant company's record. The owner picks the theme here, beside the logo."""
    node = _tenant_company(request, node_id)
    return render(request, "console/company.html", _company_logo_context(request, node))


@tenant_scope
@require_POST
def company_theme(request, node_id):
    """Store the owner's theme. Anyone else gets the same 404 as the record itself."""
    _tenant_company(request, node_id)
    from apps.core.themes import ThemeError

    try:
        # The tenant row is on AGORA_DB_ALIAS. Production leaves Django's default
        # connection dummy, and a bare atomic() opens that connection and raises
        # before the save. The palette fragment is rendered in this same transaction
        # so it reads the theme just written.
        with transaction.atomic(using=settings.AGORA_DB_ALIAS):
            logo_theme.set_theme(request.tenant, request.POST.get("theme", ""))
            if is_htmx(request):
                return render(request, "console/_company_palette.html", base_context(request))
    except ThemeError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return redirect("console:company", node_id)


@tenant_scope
@require_POST
def company_logo_upload(request, node_id):
    _tenant_company(request, node_id)
    upload = request.FILES.get("file")
    if upload is None:
        return JsonResponse({"error": "Choose a PNG logo."}, status=400)
    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return JsonResponse({"error": "That file is too large."}, status=400)
    try:
        derived = logo_theme.preview_file(data)
    except NoUsableColor as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except LogoImageError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    label = logo_theme.theme_label(request.tenant)
    return JsonResponse(_logo_body(derived, label, "Preview is on. Save to keep this palette."))


def _accepted_logo(request):
    """The PNG sent with a save, or None when this save uses the stored logo. Too-large is an error string."""
    upload = request.FILES.get("file")
    if upload is None:
        return None, None
    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return None, "That file is too large."
    return data, None


@tenant_scope
@require_POST
def company_logo_save(request, node_id):
    """Save the generated theme. The file is stored when the owner sends it.

    A save without a file derives from the stored PNG. A posted primary is ignored.
    """
    _tenant_company(request, node_id)
    png, file_error = _accepted_logo(request)
    if file_error:
        return JsonResponse({"error": file_error}, status=400)
    try:
        if png is None:
            values = json.loads(request.body or b"{}")
        else:
            values = request.POST
        derived = logo_theme.save_logo(request.tenant, png, values.get("plate"))
    except NoUsableColor as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except LogoImageError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({"error": "Choose a light or dark logo plate."}, status=400)
    label = logo_theme.theme_label(request.tenant)
    # `logo` is the sidebar src (#211). A color-only save keeps the stored PNG, so this is the current file.
    return JsonResponse({
        **_logo_body(derived, label, f"Saved. {label} is the logo palette."),
        "saved": True,
        "logo": tenancy.tenant_logo(request.tenant),
    })


@tenant_scope
@require_safe
@cache_control(private=True, max_age=31536000, immutable=True)
def tenant_logo_file(request):
    """The deployment tenant's saved PNG. Signed-in only; another tenant's file is never this response."""
    mode = request.GET.get("mode")
    if mode not in (None, "light", "dark"):
        raise Http404("Not found.")
    data = logo_theme.stored_file(request.tenant, mode)
    if not data:
        raise Http404("Not found.")
    return HttpResponse(data, content_type="image/png")


@tenant_scope
@require_POST
def company_logo_remove(request, node_id):
    _tenant_company(request, node_id)
    logo_theme.remove(request.tenant)
    return JsonResponse({"removed": True, "message": "Deleted logo."})


@tenant_scope
@never_cache
@require_POST
def company_logo_slot(request, node_id, mode):
    """Store one slot as soon as its file is chosen. The original bytes are kept."""
    company = _tenant_company(request, node_id)
    mode = _logo_mode(mode)
    upload = request.FILES.get("file")
    error, advisory = "Choose a PNG logo.", ""
    if upload is not None:
        data = upload.read(MAX_BYTES + 1)
        if data:
            error, advisory = _store_logo_slot(request, mode, data)
    return _render_company_logos(request, company, error=error, advisory=advisory)


@tenant_scope
@never_cache
@require_POST
def company_logo_slot_remove(request, node_id, mode):
    """Drop one slot. The other slot, when it has a file, stays."""
    company = _tenant_company(request, node_id)
    logo_theme.update_variants(request.tenant, {_logo_mode(mode): b""})
    return _render_company_logos(request, company)


# --- people ---------------------------------------------------------------------------------------------------------------------
def _people_rows(request):
    return [m for m in accounts.members_of(request.tenant) if (m.is_active and m.user.is_active) != _show_inactive(request)]


@tenant_scope
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
def people(request):
    if "identity.view" not in request.perms_anywhere:
        raise Http404("Not found.")
    return _entity_list(request, "people", base_context(request, members=_people_rows(request)))


@tenant_scope
@require_POST
def invite(request):
    form, result, error = InviteForm(request.POST), None, ""
    if form.is_valid():
        try:
            result = access.invite_member(request.user, request.tenant, form.cleaned_data["email"], form.cleaned_data["name"])
            form = InviteForm()
        except access.PolicyDenied as exc:
            error = policy_message(exc)
    ctx = base_context(request, members=_people_rows(request), form=form, result=result, error=error)
    return _entity_list(request, "people", ctx)


def _person(request, user_id):
    user = accounts.get_user(user_id)
    membership = accounts.get_membership(user, request.tenant) if user else None
    if user is None or membership is None or "identity.view" not in request.perms_anywhere:
        raise Http404("Not found.")
    return user, membership


def _grants_ctx(request, user, membership, *, error="", note=""):
    auth = access.authority(request.user)
    is_self = request.user.pk == user.pk
    immutable = access.is_owner(user, request.tenant)  # the tenant owner's access is read-only from everyone's perspective
    grants = access.grants_of_user(request.user, user, request.tenant)
    # Unknown role keys fail closed. Department roles take their labels from this tenant.
    department_rows = access.departments(request.tenant, with_state=True)
    departments = {code: name for code, name, _ in department_rows}
    catalog = access.cat.load()
    rows = []
    department_tiers = {}
    for grant in grants:
        role = catalog.role(grant.role)
        if role is not None:
            label = role.label
        elif role := access.cat.department_role(grant.role):
            _, code, tier = grant.role.split(".")
            if code not in departments:
                continue
            department_tiers[code, grant.node_id] = tier
            label = f"{departments[code]} · {role.label}"
        else:
            continue
        rows.append({"grant": grant, "role_label": label,
                     "can_revoke": not is_self and not immutable and auth.can_revoke(grant.node, grant.role)})
    options = []
    if membership.is_active and user.is_active and not is_self and not immutable and request.tenant.is_active:
        for node in tenancy.nodes_of(request.tenant):
            if node.is_active and access.grantable_to(request.user, user, node):
                options.append(node)
    roles = access.grantable_to(request.user, user, options[0]) if options else []
    active_departments = {code: name for code, name, active in department_rows if active}
    department_groups = _department_tier_groups(request, user, options, active_departments, department_tiers)
    return base_context(request, department_groups=department_groups, department_tiers=access.DEPARTMENT_TIERS,
                        person=user, membership=membership, rows=rows, is_self=is_self, node_options=options, role_groups=role_groups(roles),
                        side=access.account_side(user, request.tenant), is_owner=immutable, error=error, note=note)


@tenant_scope
@require_safe
@vary_on_headers("HX-Request", "HX-History-Restore-Request")
def departments(request):
    if "identity.view" not in request.perms_anywhere:
        raise Http404("Not found.")
    rows = [(code, name) for code, name, active in access.departments(request.tenant, with_state=True)
            if active != _show_inactive(request)]
    return _entity_list(request, "departments", base_context(
        request, departments=rows, can_manage=_is_tenant_owner(request),
    ))


@tenant_scope
@require_http_methods(["GET", "POST"])
def department_detail(request, code=None):
    if "identity.view" not in request.perms_anywhere or not _is_tenant_owner(request):
        raise Http404("Not found.")
    record = next((row for row in access.departments(request.tenant, with_state=True) if row[0] == code), None)
    if code and record is None:
        raise Http404("Not found.")
    ctx = base_context(request, record=record, form=RenameForm(initial={"name": record[1]} if record else {}))
    if request.method == "GET":
        return _entity_detail(request, "departments", ctx)
    action = request.POST.get("action")
    kwargs = {"actor": request.user, "tenant": request.tenant}
    try:
        if code is None:
            code = add_department(**kwargs, name=request.POST.get("name", ""))
        elif action == "rename":
            update_department(**kwargs, code=code, name=request.POST.get("name", ""))
        elif action in {"deactivate", "reactivate"}:
            update_department(**kwargs, code=code, active=action == "reactivate")
        else:
            raise Http404("Not found.")
    except access.PolicyDenied as exc:
        ctx.update(error=policy_message(exc), form=RenameForm(request.POST))
        return _entity_detail(request, "departments", ctx, status=400)
    return redirect("console:department_detail", code=code)


def _department_tier_groups(request, user, nodes, departments, tiers):
    if not _is_tenant_owner(request) or access.account_side(user, request.tenant) == access.cat.CLIENT_SIDE:
        return []
    return [
        (node, [(code, name, tiers.get((code, node.pk), "")) for code, name in departments.items()])
        for node in nodes if tenancy.node_class(node) in access.cat.PLACEMENTS["tenant"]
    ]


@tenant_scope
@require_POST
def department_tier(request, user_id):
    user, membership = _person(request, user_id)
    node_id = request.POST.get("node", "")
    node = tenancy.get_node(node_id) if _valid_uuid(node_id) else None
    if node is None or node.tenant_id != request.tenant.pk:
        raise Http404("Not found.")
    error = ""
    try:
        access.set_department_tier(request.user, user, node, request.POST.get("department", ""),
                                   request.POST.get("tier", ""))
    except access.PolicyDenied as exc:
        error = policy_message(exc)
    if error and not is_htmx(request):
        ctx = _grants_ctx(request, user, membership, error=error)
        ctx["rename_form"] = RenameForm(initial={"name": user.name})
        return render(request, "console/person.html", ctx, status=400)
    return render_htmx_or_redirect(request, "console/_grants_panel.html",
                                   _grants_ctx(request, user, membership, error=error),
                                   reverse("console:person", args=[user.pk]))



def role_groups(roles) -> list[tuple[str, list]]:
    """The role <select>'s groups: the tier (the default for a kind of person) and the rights overrides (granular read / write / create / delete)."""
    tiers = [r for r in roles if not r.key.startswith("agora.right_")]
    rights = [r for r in roles if r.key.startswith("agora.right_")]
    return [(label, group) for label, group in (("Roles", tiers), ("Rights override (adds to the role, at this place)", rights)) if group]


@tenant_scope
def person(request, user_id):
    user, membership = _person(request, user_id)
    return render(request, "console/person.html", _person_context(request, user, membership))


def _person_context(request, user, membership):
    ctx = _grants_ctx(request, user, membership)
    ctx.update(can_remove=ctx["can_end_members"] and membership.is_active and request.user.pk != user.pk and not ctx["is_owner"], can_deactivate=request.user.pk != user.pk and access.can_manage_account(request.user, user), rename_form=RenameForm(initial={"name": user.name}))
    return ctx


@tenant_scope
@require_http_methods(["GET", "POST"])
def user_create(request):
    ctx = base_context(request, form=InviteForm(request.POST if request.method == "POST" else None))
    if not ctx["can_invite"]:
        raise Http404("Not found.")
    if request.method == "GET":
        return _entity_detail(request, "people", ctx)
    form = ctx["form"]
    if form.is_valid():
        try:
            user = access.add_member(request.user, request.tenant, **form.cleaned_data)
            return redirect("console:person", user_id=user.pk)
        except access.PolicyDenied as exc:
            ctx["error"] = policy_message(exc)
    return _entity_detail(request, "people", ctx, status=400)


@tenant_scope
@require_POST
def user_invite(request, user_id):
    user, membership = _person(request, user_id)
    try:
        access.invite_existing_member(request.user, request.tenant, user)
    except access.PolicyDenied:
        raise Http404("Not found.")
    ctx = _person_context(request, user, membership)
    ctx["invite_sent"] = True
    return render(request, "console/person.html", ctx)


@tenant_scope
def roles_for(request, user_id):
    """The role <select> for a chosen node: only roles the viewer may assign there."""
    user, _membership = _person(request, user_id)
    node = tenancy.get_node(request.GET.get("node", "")) if _valid_uuid(request.GET.get("node", "")) else None
    roles = access.grantable_to(request.user, user, node) if node is not None and node.tenant_id == request.tenant.pk else []
    return render(request, "console/_role_options.html", {"role_groups": role_groups(roles)})


def _valid_uuid(value) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


@tenant_scope
@require_POST
def grant_add(request, user_id):
    user, membership = _person(request, user_id)
    error = ""
    node = tenancy.get_node(request.POST.get("node", "")) if _valid_uuid(request.POST.get("node", "")) else None
    if node is None or node.tenant_id != request.tenant.pk:
        error = "Choose a node."
    else:
        try:
            role = request.POST.get("role", "")
            undo = request.POST.get("undo")
            if undo:
                access.undo_grant_revoke(request.user, user, node, role, undo)
            else:
                access.grant_role(request.user, user, node, role)
        except access.PolicyDenied as exc:
            error = policy_message(exc)
    ctx = _grants_ctx(request, user, membership, error=error)
    if error and request.POST.get("undo") and not is_htmx(request):
        return render(request, "console/person.html", ctx, status=400)
    return render_htmx_or_redirect(request, "console/_grants_panel.html", ctx, reverse("console:person", args=[user.pk]))


def _removal_undo(statement, url, **fields):
    return {"statement": statement, "url": url, "fields": fields}


@tenant_scope
@require_POST
def grant_revoke(request, user_id):
    user, membership = _person(request, user_id)
    error, undo_action = "", None
    node = tenancy.get_node(request.POST.get("node", "")) if _valid_uuid(request.POST.get("node", "")) else None
    if node is None or node.tenant_id != request.tenant.pk:
        error = "Unknown grant."
    else:
        role = request.POST.get("role", "")
        try:
            audit = access.revoke_role(request.user, user, node, role, return_audit=True)
            if audit:
                undo_action = _removal_undo(
                    f"Removed access for {user.name} at {node.name}.",
                    reverse("console:grant_add", args=[user.pk]), node=str(node.pk), role=role, undo=str(audit.pk),
                )
        except access.PolicyDenied as exc:
            error = policy_message(exc)
    ctx = _grants_ctx(request, user, membership, error=error)
    if is_htmx(request):
        ctx["grant_undo"] = undo_action
    elif undo_action:
        request.session["removal_undo"] = undo_action
    return render_htmx_or_redirect(request, "console/_grants_panel.html", ctx, reverse("console:person", args=[user.pk]))


@tenant_scope
@require_POST
def member_remove(request, user_id):
    user, membership = _person(request, user_id)
    try:
        undo_id = request.POST.get("undo")
        if undo_id:
            access.undo_membership_end(request.user, request.tenant, user, undo_id)
            return redirect("console:person", user_id=user.pk)
        audit = access.end_membership(request.user, request.tenant, user, return_audit=True)
        if audit:
            request.session["removal_undo"] = _removal_undo(
                f"Removed {user.name} from {request.tenant.name}.",
                reverse("console:member_remove", args=[user.pk]), undo=str(audit.pk),
            )
    except access.PolicyDenied as exc:
        ctx = _grants_ctx(request, user, membership, error=policy_message(exc))
        ctx.update(can_remove=True, can_deactivate=False, rename_form=RenameForm(initial={"name": user.name}))
        return render(request, "console/person.html", ctx, status=400)
    return redirect("console:people")


@tenant_scope
@require_POST
def account_state(request, user_id):
    """Tenant-owner authority, for an account whose authority sits entirely inside this tenant: deactivate or reactivate the account
    itself (never a deletion), or change a display name."""
    user, membership = _person(request, user_id)
    error = ""
    try:
        action = request.POST.get("action")
        if action in {"deactivate", "reactivate"}:
            access.set_user_active(request.user, user, action == "reactivate")
        elif action == "rename":
            access.rename_user(request.user, user, request.POST.get("name", ""))
    except access.PolicyDenied as exc:
        error = policy_message(exc)
    if error:
        return render(request, "console/person.html", {**_person_context(request, user, membership), "error": error}, status=400)
    return redirect("console:person", user_id=user.pk)


# --- units, containers and patterns (issue #52) ----------------------------------------------------------------------------------
# Tenant-level application configuration. Reading needs units.view at the corporate node (the tenant owner and the tenant administrators);
# authoring needs units.manage (the tenant owner). A route a viewer may not use is a 404, and its controls are not rendered.
def units_scope(*, author=False):
    need = "units.manage" if author else "units.view"

    def decorate(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            if need not in request.root_perms:
                raise Http404("Not found.")
            return view(request, *args, **kwargs)

        return tenant_scope(inner)

    return decorate


def _add_errors(form, exc) -> None:
    for field, message in exc.errors.items():
        form.add_error(field if field in form.fields else None, message)


def _attempt(action):
    """Run one authoring write. None on success, the UnitsError when the data is refused. A policy refusal or an unknown row is a 404: the
    control was never offered."""
    try:
        action()
    except (access.PolicyDenied, units.UnknownUnit, units.UnknownContainer):
        raise Http404("Not found.")
    except units.UnitsError as exc:
        return exc
    return None


def _choices(data, *, retired=False):
    """(unit choices, container choices) for the forms. Retired rows are offered only to edit a pattern that already sits on one."""
    return (
        [(u.code, f"{u.name} ({u.code})") for u in data["units"] if u.active or retired],
        [(b.code, f"{b.name} ({b.code}), {b.unit.code}") for b in data["containers"] if b.active or retired],
    )


def _units_page(request, *, status=200, error="", **forms):
    data = units.overview(request.user, request.tenant)
    unit_choices, container_choices = _choices(data)
    ctx = base_context(request, error=error, can_author="units.manage" in request.root_perms and request.tenant.is_active, **data)
    if ctx["can_author"]:
        ctx["unit_form"] = forms.get("unit_form") or UnitForm(initial={"scale": 1, "step": "0.1", "min_value": "0.1"})
        ctx["container_form"] = forms.get("container_form") or ContainerForm(unit_choices=unit_choices)
        ctx["pattern_form"] = forms.get("pattern_form") or PatternForm(unit_choices=unit_choices, container_choices=container_choices)
    return render(request, "console/units.html", ctx, status=status)


def _can_edit(request) -> bool:
    return "units.manage" in request.root_perms and request.tenant.is_active


@units_scope()
def units_list(request):
    return _units_page(request)


@units_scope(author=True)
@require_POST
def unit_create(request):
    form = UnitForm(request.POST)
    if form.is_valid():
        d = form.cleaned_data
        exc = _attempt(lambda: units.create_unit(request.user, request.tenant, code=d["code"], name=d["name"], name_plural=d["name_plural"], symbol=d["symbol"], **form.pattern_facts()))
        if exc is None:
            return redirect("console:units")
        _add_errors(form, exc)
    return _units_page(request, status=400, unit_form=form)


@units_scope(author=True)
@require_POST
def units_seed(request):
    exc = _attempt(lambda: units.apply_starter(request.tenant, request.user))
    if exc is not None:
        return _units_page(request, status=400, error="; ".join(exc.errors.values()))
    return redirect("console:units")


@units_scope()
@require_http_methods(["GET", "POST"])
def unit_edit(request, code):
    unit = units.get_unit(request.user, request.tenant, code)
    if unit is None:
        raise Http404("Not found.")
    if request.method == "GET":
        form = UnitEditForm(initial={"name": unit.name, "name_plural": unit.name_plural, "symbol": unit.symbol})
        return render(request, "console/unit_edit.html", base_context(request, unit=unit, form=form, can_edit=_can_edit(request)))
    if "units.manage" not in request.root_perms:
        raise Http404("Not found.")
    form = UnitEditForm(request.POST)
    if form.is_valid():
        exc = _attempt(lambda: units.update_unit(request.user, request.tenant, code, **form.cleaned_data))
        if exc is None:
            return redirect("console:unit_edit", code=code)
        _add_errors(form, exc)
    return render(request, "console/unit_edit.html", base_context(request, unit=unit, form=form, can_edit=_can_edit(request)), status=400)


@units_scope(author=True)
@require_POST
def unit_active(request, code):
    exc = _attempt(lambda: units.set_unit_active(request.user, request.tenant, code, request.POST.get("active") == "1"))
    if exc is not None:
        return _units_page(request, status=400, error="; ".join(exc.errors.values()))
    return redirect("console:units")


@units_scope(author=True)
@require_POST
def container_create(request):
    form = ContainerForm(request.POST, unit_choices=_choices(units.overview(request.user, request.tenant))[0])
    if form.is_valid():
        exc = _attempt(lambda: units.create_container(request.user, request.tenant, **form.cleaned_data))
        if exc is None:
            return redirect("console:units")
        _add_errors(form, exc)
    return _units_page(request, status=400, container_form=form)


@units_scope()
@require_http_methods(["GET", "POST"])
def container_edit(request, code):
    box = units.get_container(request.user, request.tenant, code)
    if box is None:
        raise Http404("Not found.")
    if request.method == "GET":
        form = ContainerEditForm(initial={"name": box.name, "default_amount": format(box.default_amount.normalize(), "f")})
        return render(request, "console/container_edit.html", base_context(request, box=box, form=form, can_edit=_can_edit(request)))
    if "units.manage" not in request.root_perms:
        raise Http404("Not found.")
    form = ContainerEditForm(request.POST)
    if form.is_valid():
        exc = _attempt(lambda: units.update_container(request.user, request.tenant, code, **form.cleaned_data))
        if exc is None:
            return redirect("console:container_edit", code=code)
        _add_errors(form, exc)
    return render(request, "console/container_edit.html", base_context(request, box=box, form=form, can_edit=_can_edit(request)), status=400)


@units_scope(author=True)
@require_POST
def container_active(request, code):
    exc = _attempt(lambda: units.set_container_active(request.user, request.tenant, code, request.POST.get("active") == "1"))
    if exc is not None:
        return _units_page(request, status=400, error="; ".join(exc.errors.values()))
    return redirect("console:units")


@units_scope()
@require_http_methods(["GET", "POST"])
def pattern_edit(request):
    """View or edit the pattern for (context, unit[, container]), named in the query string. Saving an existing key replaces it."""
    data = units.overview(request.user, request.tenant)
    choices = dict(zip(("unit_choices", "container_choices"), _choices(data, retired=True)))
    if request.method == "POST":
        if "units.manage" not in request.root_perms:
            raise Http404("Not found.")
        form = PatternForm(request.POST, **choices)
        if form.is_valid():
            d = form.cleaned_data
            exc = _attempt(lambda: units.save_pattern(request.user, request.tenant, context=d["context"], unit=d["unit"], container=d["container"] or None, **form.pattern_facts()))
            if exc is None:
                return redirect("console:units")
            _add_errors(form, exc)
        return render(request, "console/pattern_edit.html", base_context(request, form=form, can_edit=_can_edit(request), pattern=None), status=400)
    key = (request.GET.get("context", ""), request.GET.get("unit", ""), request.GET.get("container", ""))
    pattern = next((p for p in data["patterns"] if (p.context, p.unit.code, p.container.code if p.container_id else "") == key), None)
    if pattern is None:
        raise Http404("Not found.")
    return render(request, "console/pattern_edit.html", base_context(request, form=PatternForm.from_pattern(pattern, **choices), can_edit=_can_edit(request), pattern=pattern))


@units_scope(author=True)
@require_POST
def pattern_delete(request):
    exc = _attempt(lambda: units.delete_pattern(request.user, request.tenant, context=request.POST.get("context", ""), unit=request.POST.get("unit", ""), container=request.POST.get("container") or None))
    if exc is not None:
        return _units_page(request, status=400, error="; ".join(exc.errors.values()))
    return redirect("console:units")


# --- logs -----------------------------------------------------------------------------------------------------------------------
def _log_entries(request):
    try:
        return logs.recent(request.user, request.tenant)
    except access.PolicyDenied:
        raise Http404("Not found.")


@tenant_scope
@require_safe
def logs_view(request):
    """The admin logs: read-only, the last 48 hours (the in-system log keeps 12 months, the view shows recent activity). No write
    route exists; a POST is a 405."""
    return render(request, "console/logs.html", base_context(request, entries=_log_entries(request), hours=logs.VIEW_HOURS))


@tenant_scope
@require_safe
def logs_refresh(request):
    """The workflow-event table. The page polls this; a navigation load stays on logs_view."""
    return render(request, "console/_logs_data.html", base_context(request, entries=_log_entries(request), hours=logs.VIEW_HOURS))


# --- audit ----------------------------------------------------------------------------------------------------------------------
def _audit_entries(request):
    try:
        entries = access.audit_entries(request.user, request.tenant)
    except access.PolicyDenied:
        raise Http404("Not found.")
    return sorted(entries, key=lambda entry: entry.at, reverse=True)[:100]


def _audit_context(request):
    return base_context(request, entries=_audit_entries(request), scope_title=f"User events: {request.tenant.name}")


@tenant_scope
def tenant_audit(request):
    return render(request, "console/audit.html", _audit_context(request))


@tenant_scope
@require_safe
def tenant_audit_refresh(request):
    """The user-event table. The page polls this; a navigation load stays on tenant_audit."""
    return render(request, "console/_audit_data.html", _audit_context(request))


# --- runbooks -------------------------------------------------------------------------------------------------------------------
@login_required
@never_cache
@require_safe
def runbooks(request):
    """Steps of each published process, read from the definition when the page opens.

    A kernel-only stack omits apps.workflow. The page stays, and it lists nothing.
    """
    books = []
    if apps.is_installed("apps.workflow"):
        from apps.workflow.services import published_runbooks

        books = published_runbooks()
    return render(request, "core/runbooks.html", {"books": books})


def _health_operator(request):
    """Same gate the Health & Events placeholders used: tenant owner or tenant admin."""
    if not access.deployment_operator_tier(request.user, tenancy.deployment_tenant()):
        raise Http404("Not found.")


def _integration_groups(rows):
    return {
        "enabled_rows": [row for row in rows if row["enabled"]],
        "disabled_rows": sorted(
            (row for row in rows if not row["enabled"]), key=lambda row: row["name"].casefold(),
        ),
    }


def _health_rows():
    rows = [row for row in list_capture_health(include_dataset_coverage=False) if row["enabled"]]
    badges = dataset_badges()
    missing = {"slug": "datasets", "label": "Datasets", "value": "—", "tone": "neutral"}
    for row in rows:
        row["mark"] = integration_mark(row["key"])
        row["badges"].append(badges.get(row["key"], missing))
    return rows


@login_required
@never_cache
@require_safe
@vary_on_headers("HX-Request", "X-ABOS-Section")
def integration_health(request):
    _health_operator(request)
    rows = _health_rows()
    return render_section(request, "console/integration_health.html", "console/_health_section.html", {
        "rows": rows, "totals": capture_totals(rows), "refresh_beat": system_beat_seconds(),
        "note": CAPTURE_HEALTH_NOTE,
    })


@login_required
@never_cache
@require_safe
def integration_health_refresh(request):
    """Refresh the summary and enabled cards, including any changes to run order."""
    _health_operator(request)
    rows = _health_rows()
    response = render(request, "console/_health_live.html", {
        "rows": rows, "totals": capture_totals(rows), "poll": True,
    })
    response.headers["X-ABOS-Section-Scope"] = section_scope(request)
    return response


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
@configure_action
def composer_models(request):
    """The tenant owner's model registry. Same seat as Integrations."""
    if not open_tenant(request) or not access.is_owner(request.user, request.tenant):
        raise Http404("Not found.")
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "add":
                add_model(actor=request.user, node=request.root, model_id=request.POST.get("model", ""))
            elif action == "remove":
                registration = remove_model(actor=request.user, node=request.root, model_id=request.POST.get("model", ""))
                token = token_urlsafe(16)
                request.session["composer_model_undo"] = {
                    "tenant": str(request.tenant.pk), "registration": registration, "token": token,
                }
                request.session["removal_undo"] = _removal_undo(
                    f"Removed {registration[1]}.", reverse("console:composer_models"),
                    action="undo_remove", undo=token,
                )
            elif action == "undo_remove":
                saved = request.session.get("composer_model_undo")
                if not saved or saved["tenant"] != str(request.tenant.pk) or saved["token"] != request.POST.get("undo"):
                    raise ModelRegistryError("This model removal can no longer be undone.")
                restore_model(actor=request.user, node=request.root, registration=saved["registration"])
                request.session.pop("composer_model_undo", None)
            else:
                raise Http404("Not found.")
        except (ModelRegistryError, ConfigureWriteBusy) as exc:
            error = configure_error(request, exc)
        else:
            return redirect("console:composer_models")
    page = model_surface(actor=request.user, node=request.root)
    return render(request, "console/composer_models.html", {**page, "error": error}, status=400 if error else 200)


def _partner_owner(request):
    if not open_tenant(request) or not access.is_owner(request.user, request.tenant):
        raise Http404("Not found.")


def _partner_rows(request):
    rows, _departments = partner_catalog(actor=request.user, node=request.root)
    for row in rows:
        row["mark"] = integration_mark(row["key"])
    return rows


def _partner_saved_card(request, key):
    groups = _integration_groups(_partner_rows(request))
    for rows in groups.values():
        for index, row in enumerate(rows):
            if row["key"] == key:
                following = rows[index + 1:index + 2]
                return {"saved_card": row, "next_card_key": following[0]["key"] if following else ""}
    raise Http404("Not found.")


def _partner_card_context(request):
    rows = _partner_rows(request)
    return {
        **_integration_groups(rows),
        "integration_count": len(rows),
        "manual_pins": sum(row["cadence_mode"] == "manual" for row in rows),
    }


@login_required
@never_cache
@vary_on_headers("HX-Request", "X-ABOS-Section")
@require_http_methods(["GET", "HEAD", "POST"])
@configure_action
def partner_integrations(request):
    _partner_owner(request)
    action = request.POST.get("action")
    error = ""
    if request.method == "POST":
        try:
            if action == "set_system_beat":
                set_system_beat(
                    actor=request.user, tenant=request.tenant, seconds=request.POST.get("system_beat_seconds"),
                )
            elif action == "set_max_threads":
                set_max_threads(actor=request.user, tenant=request.tenant, value=request.POST.get("max_threads"))
            elif action == "set_snapshot_schedule":
                set_snapshot_schedule(
                    actor=request.user, tenant=request.tenant,
                    daily=request.POST.get("snapshot_daily") == "on",
                    weekdays=request.POST.getlist("snapshot_days"), value=request.POST.get("snapshot_time"),
                )
            elif action == "set_run_order":
                set_run_order(actor=request.user, tenant=request.tenant, keys=request.POST.getlist("run_order"))
            else:
                raise Http404("Not found.")
        except (PartnerError, ConfigureWriteBusy) as exc:
            error = configure_error(request, exc)
        if is_htmx(request):
            if action == "set_run_order":
                return render(request, "console/partner_integration_cards.html", {
                    **_partner_card_context(request), "order_error": error,
                })
            if action == "set_snapshot_schedule":
                return render(request, "console/_snapshot_schedule_feedback.html", {
                    "snapshot_error": error, "out_of_band": True,
                })
            return render(request, "console/_collector_setting_result.html", {
                "setting": action, "error": error, **scheduler_settings(),
            })
        if not error:
            return redirect("console:partner_integrations")
    context = {
        "section_title": f"Integrations · {request.tenant.name}",
        **_partner_card_context(request), **scheduler_settings(),
        "snapshot_schedule": snapshot_schedule_settings(),
        "snapshot_error": error if action == "set_snapshot_schedule" else "",
        "beat_error": error if action == "set_system_beat" else "",
        "threads_error": error if action == "set_max_threads" else "",
        "order_error": error if action == "set_run_order" else "",
    }
    response = render_section(request, "console/partner_integrations.html",
                              "console/_partner_integrations_section.html", context)
    response.status_code = 400 if error else 200
    return response


@login_required
@never_cache
@require_safe
def partner_integrations_refresh(request):
    """The integration cards. The page polls this; a navigation load stays on partner_integrations."""
    _partner_owner(request)
    response = render(request, "console/partner_integration_cards.html", _partner_card_context(request))
    response["X-ABOS-Section-Scope"] = section_scope(request)
    return response


@login_required
@never_cache
@vary_on_headers("HX-Request", "X-Shell-Detail", "X-Integration-List")
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "POST"])
@configure_action
def partner_integration_detail(request, key):
    _partner_owner(request)
    htmx = is_htmx(request)
    sidecar = request.headers.get("X-Shell-Detail") == "true"
    cards = {}
    error = ""
    busy = False
    action = request.POST.get("action") if request.method == "POST" else ""
    from_list = htmx and not sidecar and request.headers.get("X-Integration-List") == "true"
    list_toggle = from_list and action in {"enable", "disable"}
    if from_list and not list_toggle:
        return render(request, "console/partner_integration_cards.html", _partner_card_context(request))
    if request.method == "POST":
        try:
            data = request.POST
            if action == "restore_site":
                saved = request.session.get("watched_site_undo")
                if not saved or saved["tenant"] != str(request.tenant.pk) or saved["token"] != request.POST.get("undo"):
                    raise PartnerError("This watched site removal can no longer be undone.")
                data = saved["removed"]
            value = change_partner(actor=request.user, node=request.root, key=key, action=action, data=data)
        except (PartnerError, VaultError, ConfigureWriteBusy) as exc:
            busy = isinstance(exc, ConfigureWriteBusy)
            if action == "reveal":
                return JsonResponse({"error": str(exc), **({"busy": True} if busy else {})}, status=400)
            error = configure_error(request, exc)
        else:
            if action == "reveal":
                return JsonResponse({"value": value})
            if action == "restore_site":
                request.session.pop("watched_site_undo", None)
            if action == "remove_site" and value:
                token = token_urlsafe(16)
                request.session["watched_site_undo"] = {
                    "tenant": str(request.tenant.pk), "token": token, "removed": value,
                }
                request.session["removal_undo"] = _removal_undo(
                    f"Removed {value['site']['name']} from watched sites.",
                    reverse("console:partner_integration_detail", args=[key]),
                    action="restore_site", undo=token, return_to=request.POST.get("return_to", ""),
                )
            stays_open = action in {
                "set_cadence", "set_request_budget",
                "rotate", "set_department", "set_model", "add_site", "remove_site", "restore_site",
            }
            if action in {"remove_site", "restore_site"} and request.POST.get("return_to") == "integration_list":
                stays_open = False
            if list_toggle:
                return render(request, "console/partner_integration_cards.html", _partner_card_context(request))
            if sidecar:
                cards = _partner_saved_card(request, key)
                if not stays_open:
                    return render(request, "console/_partner_save_result.html", {**cards, "close_sidecar": True})
            elif not htmx or action not in {
                "set_cadence", "set_request_budget",
                "set_model", "rotate", "set_department",
            }:
                if stays_open:
                    return redirect("console:partner_integration_detail", key=key)
                return redirect("console:partner_integrations")
    if list_toggle:
        return render(request, "console/partner_integration_cards.html", {
            **_partner_card_context(request), "toggle_key": key, "toggle_error": error,
        })
    if htmx and action == "set_cadence":
        return render(request, "console/_partner_save_result.html", {
            **cards, "save_fragment": "console/_cadence_result.html", "cadence_key": key, "error": error,
        })
    if htmx and action == "set_request_budget":
        row, _departments = _partner_detail(request, key, selected=key)
        return render(request, "console/_partner_save_result.html", {
            **cards, "save_fragment": "console/_request_budget_result.html", "row": row, "error": error,
        }, status=400 if error and not busy else 200)
    model_fragment = htmx and action == "set_model"
    row, departments = _partner_detail(request, key, selected=None if model_fragment else key)
    if htmx and action == "rotate":
        credential = next(
            (item for item in row["credentials"] if item["name"] == request.POST.get("credential_name")), None,
        )
        if credential is None:
            return HttpResponseBadRequest(error)
        return render(request, "console/_partner_save_result.html", {
            **cards, "save_fragment": "console/_partner_credential.html",
            "row": row, "credential": credential, "credential_error": error,
        })
    if htmx and action == "set_department":
        return render(request, "console/_partner_save_result.html", {
            **cards, "save_fragment": "console/_partner_department_result.html",
            "row": row, "error": error, "department_saved": not error,
        })
    if model_fragment:
        return render(request, "console/_partner_save_result.html", {
            **cards, "save_fragment": "console/_partner_model.html",
            "row": row, "model_error": error, "oob_badge": True,
        })
    response = render(request, "console/partner_integration_detail.html", {
        **cards, "row": row, "departments": departments, "error": error, "refresh_beat": system_beat_seconds(),
    }, status=400 if error else 200)
    response["X-ABOS-Section-Scope"] = section_scope(request)
    return response


def _partner_detail(request, key, *, selected):
    rows, departments = partner_catalog(actor=request.user, node=request.root, selected=selected)
    row = next((row for row in rows if row["key"] == key), None)
    if row is None:
        raise Http404("Not found.")
    row["mark"] = integration_mark(key)
    return row, [(code, name) for code, name, active in departments if active or code == row["department"]]


@login_required
@never_cache
@require_safe
def partner_integration_status(request, key):
    """Live integration badges. The detail page polls this."""
    _partner_owner(request)
    row, departments = _partner_detail(request, key, selected=key)
    response = render(request, "console/_partner_live.html", {
        "row": row, "departments": departments, "error": "",
        "refresh_beat": system_beat_seconds(), "poll": True,
    })
    response["X-ABOS-Section-Scope"] = section_scope(request)
    return response


@login_required
@never_cache
@require_safe
def placeholder(request, title, visibility=None):
    if visibility == "canopy" and not canopy.reachable(request.user, request):
        raise Http404("Not found.")
    if visibility == "people" and not (open_tenant(request) and base_context(request)["can_see_people"]):
        raise Http404("Not found.")
    if visibility == "operator":
        _health_operator(request)
    if visibility == "owner" and not _is_tenant_owner(request):
        raise Http404("Not found.")
    return render(request, "console/placeholder.html", {"title": title})
