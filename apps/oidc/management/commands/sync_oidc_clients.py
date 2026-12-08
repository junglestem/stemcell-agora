from django.core.management.base import BaseCommand, CommandError

from apps.oidc import services


class Command(BaseCommand):
    help = "Apply the client declaration file (OIDC_CLIENTS_FILE). New client secrets are printed once, for the vault; existing secrets are never changed."

    def add_arguments(self, parser):
        parser.add_argument("--vault-only", action="store_true", help="Deploy hooks: refuse to generate a secret (new clients must have OIDC_CLIENT_SECRET_<ID> set), so none is ever printed to a log.")
        parser.add_argument("--rotate", metavar="CLIENT_ID", help="Also rotate this client's secret and print the new one once.")

    def handle(self, *args, **opts):
        try:
            for applied in services.sync_declared(vault_only=opts["vault_only"]):
                state = "created" if applied.created else "updated"
                self.stdout.write(f"{applied.client_id}: {state}")
                if applied.secret:
                    self.stdout.write(f"  client_secret (shown once; store it in the vault now): {applied.secret}")
            if opts["rotate"]:
                self.stdout.write(f"{opts['rotate']}: new client_secret (shown once): {services.rotate_client_secret(opts['rotate'])}")
        except services.ClientConfigError as exc:
            raise CommandError(str(exc)) from exc
