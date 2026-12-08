import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

# Push-on-change (issue #8, owner ruling Dec 8, 2026): the feed trigger now also NOTIFYs the push worker. `pg_notify` is delivered by
# Postgres when the writing transaction COMMITS (never before, never on rollback), so a woken worker always finds the change visible. The
# payload is empty: a notification is only a doorbell; the worker reads the log. Identical notifications inside one transaction collapse
# into one, so a bulk change rings once. The worker also wakes on a timer, so a lost notification (a dropped connection) costs seconds,
# not changes.
NOTIFY = """
CREATE OR REPLACE FUNCTION agora_feed_touch(kind text, entity uuid) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(5304404);
  INSERT INTO oidc_feedchange(kind, entity_id) VALUES (kind, entity);
  PERFORM pg_notify('agora_feed', '');
END $$;
"""
UNNOTIFY = """
CREATE OR REPLACE FUNCTION agora_feed_touch(kind text, entity uuid) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(5304404);
  INSERT INTO oidc_feedchange(kind, entity_id) VALUES (kind, entity);
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("oidc", "0002_feed_triggers")]
    operations = [
        migrations.CreateModel(
            name="PushEndpoint",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("url", models.URLField(max_length=300)),
                ("enabled", models.BooleanField(default=True)),
                ("acked_seq", models.BigIntegerField(blank=True, null=True)),
                ("next_attempt_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("last_attempt_at", models.DateTimeField(blank=True, null=True)),
                ("last_success_at", models.DateTimeField(blank=True, null=True)),
                ("failures", models.PositiveIntegerField(default=0)),
                ("last_error", models.CharField(blank=True, max_length=300)),
                ("profile", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="push", to="oidc.clientprofile")),
            ],
        ),
        migrations.RunSQL(NOTIFY, UNNOTIFY),
    ]
