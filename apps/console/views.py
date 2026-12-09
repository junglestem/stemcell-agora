"""The one management UI, at the root of the stack's subdomain: the stack has one tenant, designated by the FQDN and resolved from
the deployment (`tenancy.deployment_tenant`), never from the URL (issues #21, #44). There is no platform scope. It writes only through
`apps.access.services` / `apps.locations.services`, never to a model.

Controls the viewer's authority does not cover are not rendered at all (the templates test capabilities computed here); the services
re-check everything, so an absent control is a courtesy, never the protection. A viewer who may not open the tenant gets a 404."""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from apps.access import services as access
from apps.accounts import services as accounts
from apps.locations import services as locations
from apps.tenancy import services as tenancy

from .forms import InviteForm, LocationForm, RenameForm, SiteForm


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
    "grant_add": "people", "grant_revoke": "people", "member_remove": "people", "account_state": "people",
    "sites": "sites", "site_create": "sites", "site_retire": "sites",
    "locations": "locations", "location_create": "locations", "location_edit": "locations", "location_archive": "locations",
    "tenant_audit": "audit",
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
            tenant=tenant, can_see_people="identity.view" in pa, can_see_sites=bool(pa & {"identity.view", "locations.view"}),
            can_see_locations="locations.view" in pa, can_see_audit="identity.view" in request.root_perms,
            can_invite="identity.invite" in request.root_perms and tenant.is_active,
            can_end_members="identity.members.end" in request.root_perms,
            can_manage_sites="identity.sites.manage" in request.root_perms and tenant.is_active,
        )
    ctx.update(extra)
    return ctx


def policy_message(exc) -> str:
    return getattr(exc, "message", str(exc))


def render_htmx_or_redirect(request, template, ctx, fallback_url):
    return render(request, template, ctx) if is_htmx(request) else redirect(fallback_url)


# --- home -----------------------------------------------------------------------------------------------------------------------
def _overview(request):
    return render(request, "console/tenant_home.html", base_context(request))


@login_required
def home(request):
    """The tenant's overview at `/`; a signed-in member with nothing to administer gets a plain page instead."""
    if open_tenant(request):
        return _overview(request)
    return render(request, "console/home.html", base_context(request))


def legacy_tenant_prefix(request, slug, rest):
    """`/t/<slug>/<rest>` -> `/<rest>`, query string kept. 301 for reads; 308 for writes, so a stale form post is not turned into a GET.
    The slug is ignored (the deployment names the tenant). Leading slashes are stripped so the target can never be protocol-relative."""
    target = "/" + rest.lstrip("/\\")
    if request.META.get("QUERY_STRING"):
        target += "?" + request.META["QUERY_STRING"]
    if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        target = "/"
    response = HttpResponseRedirect(target)
    response.status_code = 301 if request.method in ("GET", "HEAD") else 308
    return response


# --- tenant scope ---------------------------------------------------------------------------------------------------------------
def _site_rows(request):
    """Each node with its location. The owner shapes the org tree without holding locations.view, so they get the location of a
    site (to retire it) through the narrower `identity.sites.manage` read."""
    by_node = {l.node_id: l for l in locations.list_locations(request.user, request.tenant, include_archived=True) if l.node_id}
    shapes_tree = "identity.sites.manage" in request.root_perms
    return [{"node": n, "loc": by_node.get(n.pk) or (locations.location_of_node(n.pk) if shapes_tree else None)} for n in tenancy.nodes_of(request.tenant)]


@tenant_scope
def sites(request):
    if not request.perms_anywhere & {"identity.view", "locations.view"}:
        raise Http404("Not found.")
    return render(request, "console/sites.html", base_context(request, rows=_site_rows(request), form=SiteForm(), error=""))


@tenant_scope
@require_POST
def site_create(request):
    form, error = SiteForm(request.POST), ""
    if form.is_valid():
        facts = form.facts()
        try:
            locations.create_site(request.user, request.tenant, facts.pop("kind"), **facts)
            return redirect("console:sites")
        except access.PolicyDenied as exc:
            error = policy_message(exc)
        except locations.LocationError as exc:
            for field, message in exc.errors.items():
                form.add_error(field if field in form.fields else None, message)
    return render(request, "console/sites.html", base_context(request, rows=_site_rows(request), form=form, error=error), status=400)


@tenant_scope
@require_POST
def site_retire(request, location_id):
    loc = locations.get_site(request.user, location_id) if _valid_uuid(location_id) else None
    if loc is None or loc.tenant_id != request.tenant.pk:
        raise Http404("Not found.")
    try:
        locations.archive_location(request.user, loc)
    except access.PolicyDenied:
        raise Http404("Not found.")
    return redirect("console:sites")


# --- people ---------------------------------------------------------------------------------------------------------------------
def _people_rows(request):
    return accounts.members_of(request.tenant)


@tenant_scope
def people(request):
    if "identity.view" not in request.perms_anywhere:
        raise Http404("Not found.")
    return render(request, "console/people.html", base_context(request, members=_people_rows(request), form=InviteForm(), result=None, error=""))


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
    return render(request, "console/_people_body.html" if is_htmx(request) else "console/people.html", ctx)


def _person(request, user_id):
    user = accounts.get_user(user_id)
    membership = accounts.get_membership(user, request.tenant) if user else None
    if user is None or membership is None or "identity.view" not in request.perms_anywhere:
        raise Http404("Not found.")
    return user, membership


def _grants_ctx(request, user, membership, *, error="", note=""):
    auth = access.authority(request.user)
    is_self = request.user.pk == user.pk
    grants = access.grants_of_user(request.user, user, request.tenant)
    rows = [{"grant": g, "role_label": access.role_label(g.role), "can_revoke": (not is_self) and auth.can_assign(g.node, g.role)} for g in grants]
    options = []
    if membership.is_active and user.is_active and not is_self and request.tenant.is_active:
        for node in tenancy.nodes_of(request.tenant):
            if node.is_active and auth.grantable_roles(node):
                options.append(node)
    roles = auth.grantable_roles(options[0]) if options else []
    return base_context(request, person=user, membership=membership, rows=rows, is_self=is_self, node_options=options, role_options=roles, error=error, note=note)


@tenant_scope
def person(request, user_id):
    user, membership = _person(request, user_id)
    ctx = _grants_ctx(request, user, membership)
    ctx.update(can_remove=ctx["can_end_members"] and membership.is_active and request.user.pk != user.pk, can_deactivate=request.user.pk != user.pk and access.can_manage_account(request.user, user), rename_form=RenameForm(initial={"name": user.name}))
    return render(request, "console/person.html", ctx)


@tenant_scope
def roles_for(request, user_id):
    """The role <select> for a chosen node: only roles the viewer may assign there."""
    node = tenancy.get_node(request.GET.get("node", "")) if _valid_uuid(request.GET.get("node", "")) else None
    roles = request.auth.grantable_roles(node) if node is not None and node.tenant_id == request.tenant.pk else []
    return render(request, "console/_role_options.html", {"role_options": roles})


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
            access.grant_role(request.user, user, node, request.POST.get("role", ""))
        except access.PolicyDenied as exc:
            error = policy_message(exc)
    return render_htmx_or_redirect(request, "console/_grants_panel.html", _grants_ctx(request, user, membership, error=error), reverse("console:person", args=[user.pk]))


@tenant_scope
@require_POST
def grant_revoke(request, user_id):
    user, membership = _person(request, user_id)
    error = ""
    node = tenancy.get_node(request.POST.get("node", "")) if _valid_uuid(request.POST.get("node", "")) else None
    if node is None or node.tenant_id != request.tenant.pk:
        error = "Unknown grant."
    else:
        try:
            access.revoke_role(request.user, user, node, request.POST.get("role", ""))
        except access.PolicyDenied as exc:
            error = policy_message(exc)
    return render_htmx_or_redirect(request, "console/_grants_panel.html", _grants_ctx(request, user, membership, error=error), reverse("console:person", args=[user.pk]))


@tenant_scope
@require_POST
def member_remove(request, user_id):
    user, membership = _person(request, user_id)
    try:
        access.end_membership(request.user, request.tenant, user)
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
        ctx = _grants_ctx(request, user, membership, error=error)
        ctx.update(can_remove=False, can_deactivate=True, rename_form=RenameForm(initial={"name": user.name}))
        return render(request, "console/person.html", ctx, status=400)
    return redirect("console:person", user_id=user.pk)


# --- locations ------------------------------------------------------------------------------------------------------------------
@tenant_scope
def location_list(request):
    if "locations.view" not in request.perms_anywhere:
        raise Http404("Not found.")
    items = locations.list_locations(request.user, request.tenant)
    can_create = "locations.manage" in request.root_perms and request.tenant.is_active
    return render(request, "console/locations.html", base_context(request, items=items, form=LocationForm(), can_create=can_create, error=""))


@tenant_scope
@require_POST
def location_create(request):
    form, error = LocationForm(request.POST), ""
    if form.is_valid():
        try:
            locations.create_customer_location(request.user, request.tenant, **form.facts())
            return redirect("console:locations")
        except access.PolicyDenied as exc:
            error = policy_message(exc)
        except locations.LocationError as exc:
            for field, message in exc.errors.items():
                form.add_error(field if field in form.fields else None, message)
    items = locations.list_locations(request.user, request.tenant)
    return render(request, "console/locations.html", base_context(request, items=items, form=form, can_create=True, error=error), status=400)


def _location(request, location_id):
    loc = locations.get_location(request.user, location_id) if _valid_uuid(location_id) else None
    if loc is None or loc.tenant_id != request.tenant.pk:
        raise Http404("Not found.")
    return loc


@tenant_scope
@require_http_methods(["GET", "POST"])
def location_edit(request, location_id):
    loc = _location(request, location_id)
    can_edit = locations.can_manage(request.user, loc) and loc.archived_at is None
    form, error = (LocationForm(request.POST) if request.method == "POST" else LocationForm.from_location(loc)), ""
    if request.method == "POST":
        if not can_edit:
            raise Http404("Not found.")
        if form.is_valid():
            try:
                locations.update_location(request.user, loc, **form.facts())
                return redirect("console:location_edit", location_id=loc.pk)
            except access.PolicyDenied as exc:
                error = policy_message(exc)
            except locations.LocationError as exc:
                for field, message in exc.errors.items():
                    form.add_error(field if field in form.fields else None, message)
        return render(request, "console/location_edit.html", base_context(request, loc=loc, form=form, can_edit=can_edit, error=error), status=400)
    return render(request, "console/location_edit.html", base_context(request, loc=loc, form=form, can_edit=can_edit, error=error,
                                                                     can_archive=can_edit and not loc.node_id))


@tenant_scope
@require_POST
def location_archive(request, location_id):
    loc = _location(request, location_id)
    try:
        locations.archive_location(request.user, loc)
    except access.PolicyDenied:
        raise Http404("Not found.")
    return redirect("console:locations")


# --- audit ----------------------------------------------------------------------------------------------------------------------
@tenant_scope
def tenant_audit(request):
    try:
        entries = access.audit_entries(request.user, request.tenant)
    except access.PolicyDenied:
        raise Http404("Not found.")
    return render(request, "console/audit.html", base_context(request, entries=entries, scope_title=f"Audit trail: {request.tenant.name}"))
