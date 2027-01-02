from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.access.services import can_view_wiki

from . import help_examples
from .components import composition, descriptors
from .integrations.prompt import component_block


@login_required
@never_cache
@require_safe
def component_library(request):
    """OpenUI component definitions, built for this request and not stored."""
    if not can_view_wiki(request.user):
        raise Http404
    registry = descriptors.read_registry()
    components = sorted(registry["components"], key=lambda item: item["name"].casefold())
    for component in components:
        component.setdefault("surfaces", ["composer"])
        signature, example = component_block({"components": [component]}).split("\n  e.g. ", 1)
        component["prompt_signature"] = signature.removeprefix("- ")
        component["prompt_example"] = example
    return render(request, "moab/component_library.html", {
        "version": registry["version"],
        "count": len(registry["components"]),
        "components": components,
        "composition_rules": [
            ("Stack composition", composition.prompt_block().removeprefix("## ").splitlines()),
            ("Assisted Stack composition", composition.prompt_block(assisted=True).removeprefix("## ").splitlines()),
            ("Dashboard composition", composition.board_prompt_block().removeprefix("## ").splitlines()),
        ],
    })


@login_required
@never_cache
@require_safe
def dashboard_examples(request):
    """Worked prompts for an exact dashboard, rendered for this request and not stored."""
    if not can_view_wiki(request.user):
        raise Http404
    examples = sorted(help_examples.EXAMPLES, key=lambda example: example["goal"].casefold())
    return render(request, "moab/dashboard_examples.html", {"examples": examples})
