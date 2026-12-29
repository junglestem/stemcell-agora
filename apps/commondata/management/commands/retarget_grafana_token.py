from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections
from django.utils.connection import ConnectionDoesNotExist


class Command(BaseCommand):
    help = "Retarget the legacy Grafana token using the collector database login."

    def handle(self, **options):
        try:
            with connections["agora_collector"].cursor() as cursor:
                cursor.execute("""
                    UPDATE collector_secret.oauth_token SET integration_key = 'grafana'
                    WHERE integration_key = 'prism'
                      AND EXISTS (
                          SELECT 1 FROM public.collector_integration WHERE integration_key = 'grafana'
                      )
                """)
        except (DatabaseError, ConnectionDoesNotExist):
            raise CommandError("Grafana token retarget failed. Check the collector database role.") from None
