"""Mental Break scores and standings (#363).

Two tiers, the feedback pipeline's shape: a client posts a small event (`ScoreEvent`, the raw stats, kept) and a rollup does the publishing (`Standing`, the one published
board, REPLACED in place on every refresh, never accumulated; kept current, #450: a recorded score refreshes it at once, the collector every five minutes). Gaming data stays local to the tenant (#380): nothing here is ever sent to, or read from, another deployment or a central service.

Identity: a score is tied to the Moab profile (`sub`), never to the gamer tag. The tag is a mutable display attribute on `Player`; changing it changes how every standing of
that player renders on the next refresh and never touches the scores. No real name is stored anywhere here: a player's `initials` are all that is kept of it.
"""
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Player(models.Model):
    """One row per profile that plays: the display attributes of a `sub`. `tag` is the gamer tag (empty: none, the board falls back to `initials`); `tag_key` is its case-folded
    form, unique per deployment (null while there is no tag). `initials` is derived from the account name when a score is recorded or the tag is set; the name itself is never kept."""

    sub = models.CharField(max_length=64, unique=True, help_text="The player's Agora `sub`: the permanent key; the tag hangs off it")
    tag = models.CharField(max_length=12, blank=True, default="")
    tag_key = models.CharField(max_length=12, null=True, blank=True, unique=True, help_text="the tag, case-folded: no two players share a tag in one deployment")
    initials = models.CharField(max_length=3, blank=True, default="", help_text="the arcade initials shown when there is no tag")
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = '"moab_local"."leaderboard_player"'

    def __str__(self):
        return self.tag or self.initials or self.sub


class ScoreEvent(models.Model):
    """One finished game: who, which game, the final score, the result (win or loss where the game has one), when. Nothing of the play itself (no moves, no state)."""

    sub = models.CharField(max_length=64, blank=True, default="", db_index=True, help_text="the player's Agora `sub`; empty for a public-board (demo) entry")
    initials = models.CharField(max_length=3, blank=True, default="", help_text="a demo entry's arcade initials (no account behind them); empty for an account's score")
    game = models.CharField(max_length=32)
    score = models.PositiveBigIntegerField()
    result = models.CharField(max_length=4, blank=True, default="", choices=[("win", "win"), ("loss", "loss")], help_text="empty for a game with no win or loss")
    run = models.UUIDField(unique=True, help_text="the client's id for this finished game: a retried post is the same event")
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = '"moab_local"."leaderboard_scoreevent"'
        ordering = ["-recorded_at", "-id"]
        constraints = [models.CheckConstraint(condition=~Q(sub="") | ~Q(initials=""), name="score_has_a_player")]
        indexes = [models.Index(fields=["game", "-score"], name="score_game_best_idx")]

    def __str__(self):
        return f"{self.score} in {self.game} by {self.sub or self.initials}"


class Standing(models.Model):
    """The published board of one game: a row per ranked player. The whole table is replaced by each refresh. `name` is the tag or initials as the rollup resolved them (a real
    name is never here); `sub` (empty for a demo entry) is only how the board finds the viewer's own row, and is never sent out."""

    game = models.CharField(max_length=32)
    rank = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=12)
    score = models.PositiveBigIntegerField()
    sub = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        db_table = '"moab_local"."leaderboard_standing"'
        ordering = ["game", "rank"]
        constraints = [models.UniqueConstraint(fields=["game", "rank"], name="one_standing_per_rank")]


class BoardState(models.Model):
    """The one row (pk=1): when this deployment's board was last published."""

    published_on = models.DateField(null=True, blank=True, help_text="the date of the published board: the day of the last refresh (the board is always today's, #450)")
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"moab_local"."leaderboard_boardstate"'
