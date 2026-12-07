import getpass
import os

from django.core.management.base import BaseCommand, CommandError

from apps.access import services as access


class Command(BaseCommand):
    help = (
        "One shot: create the platform tenant and its first platform administrator (the root recovery path for the whole suite). Refuses to run "
        "twice. The password comes from AGORA_BOOTSTRAP_PASSWORD or a prompt, never from an argument."
    )

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--tenant-name", default="jungleSTEM")

    def handle(self, *args, **opts):
        password = os.environ.get("AGORA_BOOTSTRAP_PASSWORD") or getpass.getpass("Password for the first platform administrator: ")
        from django.contrib.auth import password_validation
        from django.core.exceptions import ValidationError

        try:
            password_validation.validate_password(password)
            _tenant, user = access.bootstrap_platform(opts["email"], opts["name"], password, opts["tenant_name"])
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages)) from exc
        except (access.PolicyDenied, ValueError) as exc:
            raise CommandError(getattr(exc, "message", str(exc))) from exc
        self.stdout.write(f"platform tenant created; first platform administrator: {user.email}")
