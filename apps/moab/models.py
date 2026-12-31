from django.db import models

from .boards.models import SavedBoardState
from .boards.models import Pin, PinnedViewShare, UserPreference
from .documents.models import Document, DocumentTable
from .leaderboard.models import BoardState, Player, ScoreEvent, Standing

__all__ = [
    "AnswerVote", "BoardState", "Document", "DocumentTable", "Pin", "Player",
    "PinnedViewShare", "SavedBoardState", "ScoreEvent", "SelectedContext",
    "SelectedPolicyVersion", "Standing", "UserPreference",
]


class ChessGame(models.Model):
    """A networked chess game between two users of this deployment (#370; the Chess cartridge's "Vs Player"). The server is the source of truth: a row is the challenge, the game and its
    result, and `moves` is the whole position (the cartridge's own text moves, "e2e4", "e7e8q"; see `chessrules`). Players are Agora `sub`s, never foreign keys (like `Pin.owner_sub`).

      state      pending (a challenge the opponent has not answered), active, finished (`result` and `reason` say how), declined (the opponent said no, or the challenger took it back)
                 or abandoned (nobody moved for ABANDON_AFTER: no result, it counts for nobody)
      result     white, black or draw, once finished; empty otherwise
      reason     checkmate, stalemate, resignation or agreement
      draw_offer the `sub` who has offered a draw and is waiting for an answer, or empty
      active_at  the last time anything moved the game on (the challenge, the accept, a move): the abandonment clock
    """

    PENDING, ACTIVE, FINISHED, DECLINED, ABANDONED = "pending", "active", "finished", "declined", "abandoned"

    challenger_sub = models.CharField(max_length=64, db_index=True)
    opponent_sub = models.CharField(max_length=64, db_index=True)
    challenger_color = models.CharField(max_length=1, choices=[("w", "white"), ("b", "black")])
    state = models.CharField(max_length=10, default=PENDING, db_index=True)
    result = models.CharField(max_length=5, blank=True, default="")
    reason = models.CharField(max_length=12, blank=True, default="")
    moves = models.JSONField(default=list)
    draw_offer = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    active_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"moab_local"."shell_chessgame"'
        ordering = ["id"]

    def __str__(self):
        return f"chess #{self.pk} ({self.state})"


class AnswerVote(models.Model):
    """One viewer's vote on one Analytics answer. A second vote replaces the first. Withdrawing keeps the row with an empty vote, so the export still has the trail.

    `categories` and `explanation` are the latest thumbs-down miss. `history` is the append-only trail of vote and explanation events. A vote written before that trail is copied in as its first event, on the next change and by the history backfill, so the export revision moves and the original vote stays. `binding` is the answer identity the export returns (no question text, no Lang). `changed_at` is the time of the latest event, which the export cursor is built from.
    """

    owner_sub = models.CharField(max_length=64)
    answer_key = models.CharField(max_length=64)
    vote = models.CharField(max_length=4, blank=True, default="")
    categories = models.JSONField(default=list, blank=True)
    explanation = models.TextField(blank=True, default="")
    history = models.JSONField(default=list, blank=True)
    interaction = models.CharField(max_length=64, blank=True, default="")
    binding = models.JSONField(default=dict, blank=True)
    changed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"moab_local"."shell_answervote"'
        constraints = [
            models.UniqueConstraint(fields=["owner_sub", "answer_key"], name="one_vote_per_user_per_answer"),
        ]

    def __str__(self):
        return f"{self.vote} by {self.owner_sub}"


class QueryHistory(models.Model):
    """The most recent submitted questions for one viewer and source, oldest first."""

    owner_sub = models.CharField(max_length=64)
    source = models.CharField(max_length=64)
    questions = models.JSONField(default=list)
    unmatched_snapshots = models.JSONField(default=list)

    class Meta:
        db_table = '"moab_local"."shell_queryhistory"'
        constraints = [
            models.UniqueConstraint(fields=["owner_sub", "source"], name="one_query_history_per_user_source"),
        ]


class QueryPlan(models.Model):
    """A compiled plan for one viewer, keyed by question and selected sources."""

    owner_sub = models.CharField(max_length=64)
    key = models.CharField(max_length=64)
    schema_version = models.CharField(max_length=64, blank=True, default="")
    spec = models.JSONField()

    class Meta:
        db_table = '"moab_local"."shell_queryplan"'
        constraints = [
            models.UniqueConstraint(fields=["owner_sub", "key"], name="one_query_plan_per_user_key"),
        ]


class SelectedContext(models.Model):
    """The Analytics sources one viewer last left selected. One row per viewer, same key as QueryHistory.

    `revision` is the viewer's selection order. A save that left the browser earlier can arrive after
    the one made as they navigated away; the lower revision does not replace the row.
    """

    owner_sub = models.CharField(max_length=64)
    sources = models.JSONField(default=list)
    revision = models.BigIntegerField(default=0)

    class Meta:
        db_table = '"moab_local"."shell_selectedcontext"'
        constraints = [
            models.UniqueConstraint(fields=["owner_sub"], name="one_selected_context_per_user"),
        ]

    def __str__(self):
        return f"context of {self.owner_sub}"


class SelectedPolicyVersion(models.Model):
    """The Smart Board policy revision one viewer last chose. One row per viewer, same key as QueryHistory.

    The Analytics context selection persists the same way: one `moab_local` row keyed by `owner_sub`,
    written when the viewer chooses and read on the next open. This row is that mechanism for the
    policy dropdown.
    """

    owner_sub = models.CharField(max_length=64)
    version = models.PositiveIntegerField()

    class Meta:
        db_table = '"moab_local"."shell_selectedpolicyversion"'
        constraints = [
            models.UniqueConstraint(fields=["owner_sub"], name="one_selected_policy_version_per_user"),
        ]

    def __str__(self):
        return f"policy version {self.version} of {self.owner_sub}"
