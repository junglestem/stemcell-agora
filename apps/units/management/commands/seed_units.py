from django.core.management.base import BaseCommand, CommandError

from apps.tenancy import services as tenancy
from apps.units import services as units


class Command(BaseCommand):
    help = (
        "Copy the generic unit set (apps/units/starter.toml) into this instance's tenant as ordinary, adjustable rows. Does nothing once the "
        "tenant has any unit, so an adjusted instance is never put back. Deploy-time and actor-less like bootstrap_tenant; audited."
    )

    def handle(self, *args, **opts):
        tenant = tenancy.deployment_tenant()
        if tenant is None:
            raise CommandError("There is no tenant yet: run bootstrap_tenant first.")
        try:
            seeded = units.apply_starter(tenant)
        except units.UnitsError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("starter units copied" if seeded else "this tenant already has units; nothing changed")
