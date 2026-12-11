from .views import base_context, open_tenant

# Signed-in pages that another app owns but that live in the console shell (left rail, middle panel, events panel). The accounts app sits
# below the console in the layer order, so it cannot compute the rail's capability flags; the console supplies them here instead.
SHELL_PAGES = frozenset({"accounts:account_profile_view", "accounts:change_password"})  # My Settings and its Change password form


def shell(request):
    """The rail context (`tenant`, `can_see_*`, `nav_current`) for the pages in SHELL_PAGES. Every other request gets nothing:
    the console's own views already pass `base_context`, and a view's context wins over a processor's."""
    match = getattr(request, "resolver_match", None)
    user = getattr(request, "user", None)
    if match is None or match.view_name not in SHELL_PAGES or user is None or not user.is_authenticated:
        return {}
    open_tenant(request)
    return base_context(request)
