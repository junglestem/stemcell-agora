from django.db import models, router, transaction
from django.db.models import Q


class Pin(models.Model):
    """A pinned view (#126): a saved QUESTION, never a saved answer. It holds the view's definition and nothing the view showed: opening a pin re-renders live under the
    OPENING viewer's own scope (facts re-read at serve, the same claim gate a fresh ask passes, no model call), so a pin never carries a value and never carries a scope.
    Pins are the viewer's own (`owner_sub`, their Agora sub); `curated` rows are not rendered as shortcuts.

      view   `spec` is the durable query spec the answer was served from (`apps.composer.interpretations.Spec`: entities, endpoint references, plan), `lang` is that plan, `question` is
             the wording it was asked in (the claim gate reads it on every open), `claimed` (whether a model's claim is what the gate judges), and `spec_key` is the key of the interpretation it came from. A thumbs-down that evicts the
             interpretation makes the pin say it no longer resolves.
      integration  a view generated from an integration's schema (#204, saved from #229's pin control): `spec` is {integration, queries, summary} (the validated read-only queries, in
             the schema's own names) and `lang` is the dashboard; opening it re-validates both against the schema NOW, reads the current staged rows and calls no model. `sources` is the
             data-source selection set the question was asked under (the integration's key); a composer view has none.
      board  `board_id` is a historical published board identifier.

    A row with no `spec_key` and no `board_id` is a view saved before #126 (Lang only): it opens as it always did, through scope validation.

    A template (#259) is the same row, not a second store: `kind` is `template`, `template_key` is stable across edits, and each edit appends a new row with the next `version` (the policy's append-only versions). `audience` is the org nodes allowed to load it. The spec holds layout and query shapes only, never staged rows."""

    VIEW, BOARD, INTEGRATION, TEMPLATE = "view", "board", "integration", "template"

    title = models.CharField(max_length=120)
    lang = models.TextField(blank=True)
    curated = models.BooleanField(default=False)
    owner_sub = models.CharField(max_length=64, blank=True, default="", db_index=True, help_text="the owner's Agora `sub`")
    created_at = models.DateTimeField(auto_now_add=True)
    kind = models.CharField(max_length=12, default=VIEW, choices=[(VIEW, "view"), (BOARD, "board"), (INTEGRATION, "integration"), (TEMPLATE, "template")])
    sources = models.JSONField(default=list, blank=True, help_text="The data-source selection set the question was asked under (integration keys); empty for a view asked of the composer")
    template_key = models.CharField(max_length=64, blank=True, default="", db_index=True, help_text="Stable id of a dashboard template across versions; empty on a personal pin")
    label = models.SlugField(max_length=120, blank=True, default="")
    version = models.PositiveIntegerField(default=0, help_text="Template revision, counting up from 1 the way a policy version does; 0 on a personal pin")
    retired = models.BooleanField(default=False)
    binding = models.CharField(max_length=8, blank=True, default="", help_text="exact: the saved queries stay bound; open: the dataset is chosen when the template is loaded")
    audience = models.JSONField(default=list, blank=True, help_text="Org node ids that may load this template. Empty on a personal pin")
    spec = models.JSONField(default=dict, blank=True, help_text="A view's durable query spec: {v, entities, refs, plan}. No scope, no values")
    spec_key = models.CharField(max_length=64, blank=True, help_text="The interpretation the view was served from (its eviction is what 'no longer resolves' reads)")
    claimed = models.BooleanField(default=True, help_text="The view rests on a model's claim (proposed, cached or matched), so the claim gate judges it on every open; False: the resolver proved it")
    question = models.TextField(blank=True, help_text="The wording the view was asked in: what the claim gate judges the spec against on every open")
    board_id = models.CharField(max_length=200, blank=True, help_text="A board pin's board id as the Canopy registry publishes it; never a URL")

    class Meta:
        db_table = '"moab_local"."shell_pin"'
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["owner_sub", "spec_key"], condition=~Q(spec_key="") & ~Q(owner_sub=""), name="one_pin_per_owner_per_spec"),
            models.UniqueConstraint(fields=["owner_sub", "board_id"], condition=~Q(board_id="") & ~Q(owner_sub=""), name="one_pin_per_owner_per_board"),
            models.UniqueConstraint(fields=["template_key", "version"], condition=~Q(template_key=""), name="one_template_version"),
            # The original version reserves the label for all revisions.
            models.UniqueConstraint(
                fields=["label"], condition=Q(kind="template", version=1, retired=False) & ~Q(label=""),
                name="one_active_template_per_label",
            ),
        ]

    def __str__(self):
        return self.title


class SavedBoardState(models.Model):
    """A board's state for one user (#362, WS10): what the person has done to the board they are looking at, kept so it survives a reload and follows the saved view.

    A board is an integration answer whose shape is a Dashboard; its identity is the key a pin of it carries (`spec_key`: a hash of the integration, queries and dashboard as saved), so state
    made while the board is an answer in the conversation is the state of the pin made from it, and the pin opens with it. State is the viewer's own (`owner_sub`, their Agora sub): another
    user's pin of the same board has its own.

      params  the choices on the board's controls and picks, exactly the parameters `/rerun` takes: {period, range, filters, select} (a window, a hidden series or a grouping belong to
              other controls and ride along if the browser sent them). The browser holds and sends them; the server applies them only where the board offers them
      layout  the edits the conversation made to the board's layout: ops over the saved Lang (`apps.registry.layout`), replayed in order each render. Only a validated steer writes them

    It holds no query, no row and no value: the saved view stays the one copy of the query, and the staged rows are read when the board renders. An answer never pinned leaves a row too (the
    state of the conversation's board), so the oldest unpinned ones are pruned (`services.save_board_state`); a pinned board's state is never pruned."""

    owner_sub = models.CharField(max_length=64, db_index=True)
    key = models.CharField(max_length=64)
    params = models.JSONField(default=dict, blank=True)
    layout = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"moab_local"."shell_boardstate"'
        constraints = [models.UniqueConstraint(fields=["owner_sub", "key"], name="one_board_state_per_owner_per_board")]

    def __str__(self):
        return f"board state of {self.owner_sub}: {self.key[:8]}"


class UserPreference(models.Model):
    """One preferences record per user (#53): the shell state that follows the user across sessions and devices. `values` holds only
    the preferences the user has actually set, keyed by name (the vocabulary and each value's shape live in `services.PREFERENCES`), so
    a new shell preference is a registry entry, not a migration, and "unset" is simply an absent key (the client then keeps its own default)."""

    user_sub = models.CharField(max_length=64, null=True, unique=True)
    values = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"moab_local"."shell_userpreference"'

    def __str__(self):
        return f"preferences of {self.user_sub}"


def add_pin(user, **fields) -> tuple["Pin", bool]:
    """The viewer's pin for this spec (or board), created if they have none: pinning twice is one pin. (pin, created).

    A new pin is keyed by the Agora `sub` (`owner_sub`)."""
    sub = getattr(user, "sub", "") or ""
    ident = {"spec_key": fields["spec_key"]} if fields.get("spec_key") else {"board_id": fields["board_id"]}
    with transaction.atomic(using=router.db_for_write(Pin)):
        return Pin.objects.get_or_create(owner_sub=sub, **ident, defaults=fields)


class PinnedViewShare(models.Model):
    """Share state on the audit connection, keyed by the pin's id across the database boundary."""

    pin_id = models.BigIntegerField(primary_key=True)
    token = models.CharField(max_length=43, unique=True, null=True)
