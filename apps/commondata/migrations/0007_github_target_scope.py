from django.db import migrations


# The GitHub poller binds every record to the junglestem account. An empty target_scope drops
# those records before they are stored, and the run can still finish settled. Fill only a github
# row that names no account. An account an operator already set is left alone. Reconcile is not
# part of deploy, so this is the path that reaches an existing row.
_FILL = """
UPDATE public.collector_integration
SET target_scope = '{"account": ["junglestem"]}'::jsonb
WHERE integration_key = 'github'
  AND (
    target_scope = '{}'::jsonb
    OR target_scope->'account' IS NULL
    OR target_scope->'account' = 'null'::jsonb
    OR target_scope->'account' = '[]'::jsonb
  );
"""

_REVERT = """
UPDATE public.collector_integration
SET target_scope = '{}'::jsonb
WHERE integration_key = 'github'
  AND target_scope = '{"account": ["junglestem"]}'::jsonb;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("commondata", "0006_drop_public_scope"),
    ]

    operations = [
        migrations.RunSQL(_FILL, _REVERT),
    ]
