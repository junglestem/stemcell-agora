"""The one management UI, at two authority scopes: platform (`/platform/`, and any tenant through platform reach) and tenant
(`/t/<slug>/`). It writes only through `apps.access.services` / `apps.locations.services`, never to a model.

Controls the viewer's authority does not cover are not rendered at all (the templates test capabilities computed here); the services
re-check everything, so an absent control is a courtesy, never the protection. A tenant the viewer cannot open answers 404, so
the response does not reveal that it exists."""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from apps.access import services as access
from apps.accounts import services as accounts
from apps.locations import services as locations
from apps.tenancy import services as tenancy

from .forms import InviteForm, LocationForm, RenameForm, SiteForm, TenantForm


# --- plumbing -------------------------------------------------------------------------------------------------------------------
def is_htmx(request) -> bool:
    return request.headers.get("HX-Request") == "true"


def tenant_scope(view):
    """Resolve `<slug>` to a tenant the viewer may open (else 404) and attach what they may do there."""
    @wraps(view)
    @login_required
    def wrapper(request, slug, *args, **kwargs):
        tenant = tenancy.get_tenant(slug=slug)
        visible = {t.pk for t in access.visible_tenants(request.user)}
        if tenant is None or tenant.pk not in visible:
            raise Http404("No such tenant.")
        request.tenant = tenant
        request.auth = access.authority(request.user)
        request.perms_anywhere = access.permissions_anywhere(request.user, tenant)
        request.root = tenancy.root_of(tenant)
        request.root_perms = request.auth.permissions_at(request.root)
        request.platform_perms = request.auth.platform_permissions
        return view(request, *args, **kwargs)

    return wrapper


def base_context(request, **extra) -> dict:
    """Navigation and capability flags every page shares. Templates render a section or control only if its flag is true."""
    ctx = {"tenant": None, "platform_perms": access.platform_permissions(request.user), "visible_tenants": access.visible_tenants(request.user)}
    ctx["is_platform"] = bool(ctx["platform_perms"])
    tenant = getattr(request, "tenant", None)
    if tenant is not None:
        pa = request.perms_anywhere
        ctx.update(
            tenant=tenant, can_see_people="identity.view" in pa, can_see_sites=bool(pa & {"identity.view", "locations.view"}),
            can_see_locations="locations.view" in pa, can_see_audit="identity.view" in request.root_perms,
            can_invite="identity.invite" in request.root_perms and tenant.is_active,
            can_end_members="identity.members.end" in request.root_perms,
            can_manage_sites="platform.sites.manage" in request.platform_perms and tenant.is_active,
            can_retire_tenant="platform.tenants.manage" in request.platform_perms,
        )
    ctx.update(extra)
    return ctx


def policy_message(exc) -> str:
    return getattr(exc, "message", str(exc))


def render_htmx_or_redirect(request, template, ctx, fallback_url):
    return render(request, template, ctx) if is_htmx(request) else redirect(fallback_url)


# --- home -----------------------------------------------------------------------------------------------------------------------
@login_required
def home(request):
    ctx = base_context(request)
    if len(ctx["visible_tenants"]) == 1 and not ctx["is_platform"]:
        return redirect("console:tenant", slug=ctx["visible_tenants"][0].slug)
    return render(request, "console/home.html", ctx)


# --- platform scope -------------------------------------------------------------------------------------------------------------
def platform_required(view):
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        request.platform_perms = access.platform_permissions(request.user)
        if "platform.view" not in request.platform_perms:
            raise Http404("Not found.")
        return view(request, *args, **kwargs)

    return wrapper


@platform_required
@require_http_methods(["GET", "POST"])
def platform_home(request):
    form, error = TenantForm(request.POST or None), ""
    if request.method == "POST":
        if "platform.tenants.manage" not in request.platform_perms:
            raise Http404("Not found.")
        if form.is_valid():
            d = form.cleaned_data
            try:
                tenant = access.create_tenant(request.user, d["name"], d["slug"], d["owner_email"], d["owner_name"])
                return redirect("console:tenant", slug=tenant.slug)
            except access.PolicyDenied as exc:
                error = policy_message(exc)
    rows = [{"tenant": t, "members": len(accounts.members_of(t, active_only=True))} for t in tenancy.list_tenants()]
    return render(request, "console/platform_home.html", base_context(request, rows=rows, form=form, error=error, can_create="platform.tenants.manage" in request.platform_perms))


@platform_required
def platform_audit(request):
    return render(request, "console/audit.html", base_context(request, entries=access.audit_entries(request.user), scope_title="Audit trail (all tenants)"))


# --- tenant scope ---------------------------------------------------------------------------------------------------------------
@tenant_scope
def tenant_home(request):
    tree = [(n, [c for c in tenancy.nodes_of(request.tenant) if c.parent_id == n.pk]) for n in tenancy.nodes_of(request.tenant) if n.parent_id is None]
    return render(request, "console/tenant_home.html", base_context(
        request, tree=tree, member_count=len(accounts.members_of(request.tenant, active_only=True)) if "identity.view" in request.perms_anywhere else None))


def _site_rows(request):
    by_node = {l.node_id: l for l in locations.list_locations(request.user, request.tenant, include_archived=True) if l.node_id}
    return [{"node": n, "loc": by_node.get(n.pk)} for n in tenancy.nodes_of(request.tenant)]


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
            return redirect("console:sites", slug=request.tenant.slug)
        except access.PolicyDenied as exc:
            error = policy_message(exc)
        except locations.LocationError as exc:
            for field, message in exc.errors.items():
                form.add_error(field if field in form.fields else None, message)
    return render(request, "console/sites.html", base_context(request, rows=_site_rows(request), form=form, error=error), status=400)


@tenant_scope
@require_POST
def site_retire(request, location_id):
    loc = locations.get_location(request.user, location_id) if _valid_uuid(location_id) else None
    if loc is None or loc.tenant_id != request.tenant.pk:
        raise Http404("Not found.")
    try:
        locations.archive_location(request.user, loc)
    except access.PolicyDenied:
        raise Http404("Not found.")
    return redirect("console:sites", slug=request.tenant.slug)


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
    rows = [{"grant": g, "role_label": access.role_label(g.role), "can_revoke": (not is_self) and auth.via(g.node, role=g.role) is not None} for g in grants]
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
    ctx.update(can_remove=ctx["can_end_members"] and membership.is_active and request.user.pk != user.pk, can_deactivate="platform.users.deactivate" in request.platform_perms and request.user.pk != user.pk, rename_form=RenameForm(initial={"name": user.name}))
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
    return render_htmx_or_redirect(request, "console/_grants_panel.html", _grants_ctx(request, user, membership, error=error), f"/t/{request.tenant.slug}/people/{user.pk}/")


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
    return render_htmx_or_redirect(request, "console/_grants_panel.html", _grants_ctx(request, user, membership, error=error), f"/t/{request.tenant.slug}/people/{user.pk}/")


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
    return redirect("console:people", slug=request.tenant.slug)


@tenant_scope
@require_POST
def account_state(request, user_id):
    """Platform authority only: deactivate or reactivate the account itself, or change a display name."""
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
    return redirect("console:person", slug=request.tenant.slug, user_id=user.pk)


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
            return redirect("console:locations", slug=request.tenant.slug)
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
                return redirect("console:location_edit", slug=request.tenant.slug, location_id=loc.pk)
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
    return redirect("console:locations", slug=request.tenant.slug)


# --- audit ----------------------------------------------------------------------------------------------------------------------
@tenant_scope
def tenant_audit(request):
    try:
        entries = access.audit_entries(request.user, request.tenant)
    except access.PolicyDenied:
        raise Http404("Not found.")
    return render(request, "console/audit.html", base_context(request, entries=entries, scope_title=f"Audit trail: {request.tenant.name}"))
