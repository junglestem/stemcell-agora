from django.db import migrations


# The watched list moves into collector_integration.settings. A websites row that
# has never stored one keeps the six sites the poller used to load from hosts.json.
# The list is embedded here so a later edit of the seed file does not rewrite this
# migration. A row that already has a sites key, including an empty list, is left
# alone. Reverse removes the key only when the stored list is still that seed.
_SEED = """[
  {"slug": "junglestem-com", "name": "junglestem.com", "host": "junglestem.com", "url": "https://junglestem.com"},
  {"slug": "peachcounty-gov", "name": "peachcounty.gov", "host": "peachcounty.gov", "url": "https://peachcounty.gov"},
  {"slug": "fvmethodist-org", "name": "fvmethodist.org", "host": "fvmethodist.org", "url": "https://fvmethodist.org"},
  {"slug": "prism-jstem-io", "name": "prism.jstem.io", "host": "prism.jstem.io", "url": "https://prism.jstem.io"},
  {"slug": "gacooling-com", "name": "gacooling.com", "host": "www.gacooling.com", "url": "https://www.gacooling.com/"},
  {"slug": "appalachian-ministry-com", "name": "appalachian-ministry.com", "host": "www.appalachian-ministry.com", "url": "https://www.appalachian-ministry.com/"}
]"""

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
