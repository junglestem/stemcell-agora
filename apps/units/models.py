"""Units, containers and quantity patterns (issue #52; moved from Canopy's Operations/Units section).

Application configuration, authored jungleSTEM-side and read by everything else: Agora's own modules through `apps.units.services`, and the
suite's consumer stacks (Canopy, Moab) through the reference read path (docs/units.md). All three tables hold one tenant's rows; the stack has one
tenant, so a consumer reads the deployment's.

  Unit       what a quantity is measured in. The `code` is the stable key consumers bind to and never changes.
  Container  a vessel type that holds a default amount of one unit (a drum holds 55 gal).
  Pattern    how a quantity is formatted and validated for one (context, unit[, container]): integer digits, decimal places, step,
             minimum, maximum. A container's pattern for a context overrides its unit's pattern for that context.

Nothing here is deleted except a pattern row: a unit or container that stops being offered is set inactive and still resolves for the
records that carry it.
"""
from decimal import Decimal

from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

CODE_VALIDATOR = RegexValidator(r"^[a-z][a-z0-9_]*$", "Use lowercase letters, digits and underscores, starting with a letter.")

# Storage bounds, shared by every quantity column: 12 integer digits and 6 decimal places.
INT_DIGITS_MAX, SCALE_MAX = 12, 6
QUANTITY = dict(max_digits=INT_DIGITS_MAX + SCALE_MAX, decimal_places=SCALE_MAX)


class Unit(models.Model):
    tenant = models.ForeignKey("tenancy.Tenant", on_delete=models.PROTECT, related_name="+")
    code = models.CharField(max_length=16, validators=[CODE_VALIDATOR])
    name = models.CharField(max_length=64)
    name_plural = models.CharField(max_length=64)
    symbol = models.CharField(max_length=16)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="units_unit_code_unique")]

    def __str__(self):
        return f"{self.name} ({self.code})"


class Container(models.Model):
    tenant = models.ForeignKey("tenancy.Tenant", on_delete=models.PROTECT, related_name="+")
    code = models.CharField(max_length=32, validators=[CODE_VALIDATOR])
    name = models.CharField(max_length=64)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="containers")
    default_amount = models.DecimalField(**QUANTITY)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="units_container_code_unique"),
            models.CheckConstraint(condition=Q(default_amount__gte=0), name="units_container_default_gte_zero"),
        ]

    def __str__(self):
        return f"{self.name} ({self.code})"


class Pattern(models.Model):
    """The format of one (context, unit[, container]). `context` is a free code naming where a quantity is entered or shown ("default",
    "fill", "threshold", "total"); a later module adds its own by authoring rows. The structured fields are the stored truth; the `nn.d`
    mask is a derived display. `container` null = the unit's pattern."""

    DEFAULT_CONTEXT = "default"

    context = models.CharField(max_length=32, validators=[CODE_VALIDATOR])
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="patterns")
    container = models.ForeignKey(Container, null=True, blank=True, on_delete=models.PROTECT, related_name="patterns")
    int_digits = models.PositiveSmallIntegerField()
    scale = models.PositiveSmallIntegerField()
    step = models.DecimalField(**QUANTITY)
    min_value = models.DecimalField(**QUANTITY)
    max_value = models.DecimalField(null=True, blank=True, **QUANTITY)  # null = as much as the width and decimal places can hold
    grouping = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["unit__code", "context", "container__code"]
        constraints = [
            models.UniqueConstraint(fields=["context", "unit"], condition=Q(container__isnull=True), name="units_pattern_unit_level_unique"),
            models.UniqueConstraint(fields=["context", "unit", "container"], condition=Q(container__isnull=False), name="units_pattern_container_level_unique"),
            models.CheckConstraint(condition=Q(int_digits__gte=1, int_digits__lte=INT_DIGITS_MAX), name="units_pattern_int_digits_range"),
            models.CheckConstraint(condition=Q(scale__lte=SCALE_MAX), name="units_pattern_scale_range"),
            models.CheckConstraint(condition=Q(step__gt=0), name="units_pattern_step_gt_zero"),
            models.CheckConstraint(condition=Q(min_value__gte=0), name="units_pattern_min_gte_zero"),
            models.CheckConstraint(condition=Q(max_value__isnull=True) | Q(max_value__gte=F("min_value")), name="units_pattern_max_gte_min"),
        ]

    def __str__(self):
        where = f"{self.unit.code}/{self.container.code}" if self.container_id else self.unit.code
        return f"{self.context}: {where} {self.mask}"

    @property
    def natural_max(self) -> Decimal:
        """The most the width and decimal places can hold (nnn.d -> 999.9)."""
        return Decimal(10) ** self.int_digits - Decimal(1).scaleb(-self.scale)

    @property
    def mask(self) -> str:
        return "n" * self.int_digits + ("." + "d" * self.scale if self.scale else "")
