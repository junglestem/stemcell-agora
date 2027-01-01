from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0042_freeze_composer_models")]

    operations = [
        migrations.RunSQL(
            """
            ALTER TABLE public.collector_integration
                ADD COLUMN bounded_settlement boolean NOT NULL DEFAULT false;

            CREATE UNLOGGED TABLE public.collector_settlement_spool (
                run_id bigint NOT NULL,
                construction_seq bigint NOT NULL,
                settlement_seq bigint,
                created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
                record json NOT NULL,
                PRIMARY KEY (run_id, construction_seq),
                UNIQUE (run_id, settlement_seq)
            );

            CREATE INDEX collector_settlement_spool_created_at
                ON public.collector_settlement_spool (created_at);
            """,
            """
            DROP TABLE public.collector_settlement_spool;
            ALTER TABLE public.collector_integration DROP COLUMN bounded_settlement;
            """,
        ),
    ]
