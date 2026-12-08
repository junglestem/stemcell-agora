import getpass
import os

from django.core.management.base import BaseCommand, CommandError

from apps.breakglass import services


class Command(BaseCommand):
    help = "Replace the break-glass password (required after any use). --generate prints the new one once for the vault; otherwise BREAKGLASS_PASSWORD or a prompt."

    def add_arguments(self, parser):
        parser.add_argument("--generate", action="store_true")

    def handle(self, *args, **opts):
        generated = opts["generate"]
        password = services.generate_password() if generated else os.environ.get("BREAKGLASS_PASSWORD") or getpass.getpass("New break-glass password: ")
        try:
            services.rotate(password)
        except services.BreakGlassError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("break-glass password rotated")
        if generated:
            self.stdout.write(f"password (shown once; put it in the vault now): {password}")
