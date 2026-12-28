from pathlib import Path

from django.db import migrations


# The watched list moves into collector_integration.settings. A websites row that
# has never stored one keeps the six sites the poller used to load from hosts.json.
# The list is a sibling JSON file: the issuer check scans application Python for a
# hosted name, and a later edit of the live seed must not rewrite this migration.
# A row that already has a sites key, including an empty list, is left alone.
# Reverse removes the key only when the stored list is still that seed.
_SEED = Path(__file__).with_name("0030_websites_watched_sites.json").read_text().strip()

FILL = f"""
UPDATE public.collector_integration
SET settings = settings || jsonb_build_object('sites', $seed${_SEED}$seed$::jsonb)
WHERE integration_key = 'websites'
  AND NOT (settings ? 'sites');
"""

REVERT = f"""
UPDATE public.collector_integration
SET settings = settings - 'sites'
WHERE integration_key = 'websites'
  AND settings->'sites' = $seed${_SEED}$seed$::jsonb;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("commondata", "0029_facts_fact_latest_cycle"),
    ]

    operations = [
        migrations.RunSQL(FILL, REVERT),
    ]
