"""Adopt each legacy Plaid Item into the per-item set.

``PLAID_ITEM_ID`` plus a vault row named ``PLAID_ACCESS_TOKEN`` becomes one
element of ``PLAID_ITEMS``. The ciphertext is copied to
``PLAID_ACCESS_TOKEN:<item id>``. That name is not an environment variable
(``credential_env`` allows only ``[A-Z_][A-Z0-9_]*``), so it stays in the
vault and in ``PLAID_ITEMS``. The scheduler resolves it from the item set.
The shared name is dropped from ``credential_env`` once the copy exists.
The original vault row stays, so the token does not have to be sealed
again. A row with no sealed token keeps the legacy name, which still
resolves from the collector environment. Other vault names are not
adopted. ``plaid`` and ``plaid_demo`` both take this path.
"""
from django.db import migrations

SQL = r"""
DO $plaid_items$
DECLARE
    rec record;
    item_id text;
    cred_name text;
    copied boolean;
    account_values jsonb;
BEGIN
    FOR rec IN
        SELECT integration_key, settings, target_scope, credential_env
        FROM public.collector_integration
        WHERE integration_key IN ('plaid', 'plaid_demo')
        FOR UPDATE
    LOOP
        IF jsonb_typeof(rec.settings->'PLAID_ITEMS') = 'array'
           AND jsonb_array_length(rec.settings->'PLAID_ITEMS') > 0 THEN
            CONTINUE;
        END IF;
        item_id := btrim(COALESCE(rec.settings->>'PLAID_ITEM_ID', ''));
        IF item_id = '' THEN
            CONTINUE;
        END IF;

        cred_name := 'PLAID_ACCESS_TOKEN:' || item_id;
        INSERT INTO public.collector_credential (integration_key, name, ciphertext, backported)
        SELECT integration_key, cred_name, ciphertext, backported
        FROM public.collector_credential
        WHERE integration_key = rec.integration_key
          AND name = 'PLAID_ACCESS_TOKEN'
        ON CONFLICT (integration_key, name) DO NOTHING;
        copied := EXISTS (
            SELECT 1 FROM public.collector_credential
            WHERE integration_key = rec.integration_key AND name = cred_name
        );
        IF NOT copied THEN
            cred_name := 'PLAID_ACCESS_TOKEN';
        END IF;

        account_values := CASE
            WHEN jsonb_typeof(COALESCE(rec.target_scope, '{}'::jsonb)->'account') = 'array'
                THEN COALESCE(rec.target_scope, '{}'::jsonb)->'account'
            WHEN btrim(COALESCE(rec.target_scope->>'account', '')) <> ''
                THEN jsonb_build_array(btrim(rec.target_scope->>'account'))
            ELSE '[]'::jsonb
        END;

        UPDATE public.collector_integration
        SET settings = COALESCE(settings, '{}'::jsonb) || jsonb_build_object(
                'PLAID_ITEMS', jsonb_build_array(
                    jsonb_build_object('item_id', item_id, 'credential', cred_name)
                )
            ),
            target_scope = jsonb_set(
                COALESCE(target_scope, '{}'::jsonb),
                '{account}',
                (
                    SELECT COALESCE(jsonb_agg(item ORDER BY ord), '[]'::jsonb)
                    FROM (
                        SELECT item, min(ord) AS ord
                        FROM (
                            SELECT btrim(value) AS item, ord
                            FROM jsonb_array_elements_text(account_values)
                                WITH ORDINALITY AS listed(value, ord)
                            WHERE btrim(value) <> ''
                            UNION ALL
                            SELECT item_id, 1000000
                        ) raw
                        GROUP BY item
                    ) deduped
                ),
                true
            ),
            credential_env = (
                SELECT COALESCE(array_agg(name ORDER BY ord), ARRAY[]::text[])
                FROM (
                    SELECT name, min(ord) AS ord
                    FROM (
                        SELECT name, ord
                        FROM unnest(COALESCE(rec.credential_env, ARRAY[]::text[]))
                            WITH ORDINALITY AS listed(name, ord)
                        WHERE NOT (copied AND name = 'PLAID_ACCESS_TOKEN')
                    ) raw
                    GROUP BY name
                ) deduped
            )
        WHERE integration_key = rec.integration_key;
    END LOOP;
END
$plaid_items$;
"""


class Migration(migrations.Migration):
    dependencies = [("commondata", "0037_grafana_integration")]

    operations = [migrations.RunSQL(SQL, migrations.RunSQL.noop)]
