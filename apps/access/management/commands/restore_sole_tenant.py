from django.core.management.base import BaseCommand, CommandError

from apps.access import services as access


class Command(BaseCommand):
    help = (
        "Repair an instance whose ONLY tenant was retired by the original migration access.0003 (stemcell-agora#32): reactivate the tenant "
        "and its corporate node, restore the memberships and grants the migration removed (the first administrator becomes the tenant owner), "
        "and replace the reserved slug. Safe to re-run: on an active tenant it changes nothing and ignores --slug and --owner-email. "
        "Refuses on an instance with more than one tenant, and on a tenant that was not retired by that migration. Nothing is deleted; "
        "every change is one actor-less audit entry."
    )

    def add_arguments(self, parser):
        parser.add_argument("--slug", default="", help="the tenant's new slug, applied only while restoring a tenant the migration retired (default: its name, or its id when that slugifies to nothing or to the reserved name)")
        parser.add_argument("--owner-email", default="", help="name the tenant owner, only while restoring a tenant the migration retired that has none")

    def handle(self, *args, **opts):
        try:
            report = access.restore_sole_tenant(slug=opts["slug"], owner_email=opts["owner_email"])
        except access.PolicyDenied as exc:
            raise CommandError(exc.message) from exc
        for line in report.changes:
            self.stdout.write(f"  {line}")
        for line in report.skipped:
            self.stdout.write(self.style.WARNING(f"  not restored: {line}"))
        self.stdout.write(f"tenant {report.tenant.slug!r}: " + ("restored" if report.changes else "nothing to restore"))
