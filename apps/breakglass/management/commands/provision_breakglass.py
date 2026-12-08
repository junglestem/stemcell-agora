import getpass
import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.breakglass import services


class Command(BaseCommand):
    help = (
        "Create the one break-glass account (deploy time, command line only). Use --generate to have a strong password made and printed "
        "once for the vault; otherwise the password comes from BREAKGLASS_PASSWORD or a prompt (never from an argument)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--generate", action="store_true")

    def handle(self, *args, **opts):
        generated = opts["generate"]
        password = services.generate_password() if generated else os.environ.get("BREAKGLASS_PASSWORD") or getpass.getpass("Break-glass password: ")
        try:
            services.provision(password)
        except services.BreakGlassError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"break-glass account created; its sign-in path is /{settings.BREAKGLASS_LOGIN_PATH}/login/")
        if generated:
            self.stdout.write(f"password (shown once; put it in the vault now): {password}")
