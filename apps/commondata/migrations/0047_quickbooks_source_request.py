from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0046_retire_failure_backoff")]

    operations = [
        migrations.RunSQL(
            """
            CREATE UNLOGGED TABLE public.quickbooks_source_request (
                id uuid PRIMARY KEY,
                expires_at timestamptz NOT NULL,
                request jsonb NOT NULL,
                claimed boolean NOT NULL DEFAULT false,
                response jsonb
            );
            CREATE INDEX quickbooks_source_request_expiry
                ON public.quickbooks_source_request (expires_at);
            """,
            "DROP TABLE public.quickbooks_source_request;",
        ),
    ]
