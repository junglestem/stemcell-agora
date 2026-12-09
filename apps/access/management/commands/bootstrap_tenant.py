import getpass
import os

from django.core.management.base import BaseCommand, CommandError

from apps.access import services as access


class Command(BaseCommand):
    help = (
        "One shot, at deploy time: create this instance's tenant, its corporate node and its first owner (the top in-app authority). "
        "One suite instance serves one client, so this refuses to run once any tenant exists. The password comes from "
        "AGORA_BOOTSTRAP_PASSWORD or a prompt, never from an argument."
    )

    def add_arguments(self, parser):
        parser.add_argument("--tenant-name", required=True, help="the client's name, e.g. 'Eagle Bridges'")
        parser.add_argument("--tenant-slug", default="", help="identifier, not part of any URL (default: derived from the name)")
        parser.add_argument("--owner-email", required=True)
        parser.add_argument("--owner-name", required=True)

    def handle(self, *args, **opts):
        password = os.environ.get("AGORA_BOOTSTRAP_PASSWORD") or getpass.getpass("Password for the first tenant owner: ")
        from django.contrib.auth import password_validation
        from django.core.exceptions import ValidationError

        try:
            password_validation.validate_password(password)
            tenant, user = access.bootstrap_tenant(opts["tenant_name"], opts["tenant_slug"], opts["owner_email"], opts["owner_name"], password)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages)) from exc
        except (access.PolicyDenied, ValueError) as exc:
            raise CommandError(getattr(exc, "message", str(exc))) from exc
        self.stdout.write(f"tenant {tenant.slug!r} created; first owner: {user.email}")
