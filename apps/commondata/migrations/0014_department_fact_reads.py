from importlib import import_module

from django.db import migrations


history = import_module("apps.commondata.migrations.0006_drop_public_scope").SHARED_FACTS_VIEW
current_module = import_module("apps.commondata.migrations.0008_facts_record_current")
current = "CREATE OR REPLACE VIEW v_shared_current_facts" + current_module.FORWARD.split(
    "CREATE OR REPLACE VIEW v_shared_current_facts", 1
)[1].split("CREATE OR REPLACE VIEW v_operational_current_facts", 1)[0]

# The existing views also serve the legacy D6 contract outside Analytics.
# Analytics always binds department grants, including an empty object.
DEPARTMENT_FILTER = """
              AND CASE WHEN NULLIF(current_setting('app.department_grants', true), '') IS NOT NULL
                  THEN EXISTS (
                      SELECT FROM public.collector_integration i
                      JOIN public.tenancy_orgnode n ON n.id = i.org_node_id
                      JOIN public.tenancy_orgnode fact_node ON fact_node.id = e.org_node_id
                      JOIN public.tenancy_tenant t ON t.id = n.tenant_id
                      WHERE i.integration_key = e.integration_key AND fact_node.tenant_id = n.tenant_id
                        AND n.is_active AND t.is_active
                        AND (
                            NULLIF(current_setting('app.department_grants', true), '')::jsonb -> '*' -> 'read'
                                @> jsonb_build_array(i.org_node_id::text, e.org_node_id::text)
                            OR (i.department_tenant_id = n.tenant_id
                                AND NULLIF(current_setting('app.department_grants', true), '')::jsonb -> i.department_code -> 'read'
                                    @> jsonb_build_array(i.org_node_id::text, e.org_node_id::text))
                        )
                  )
                  ELSE EXISTS (
"""


def department_view(sql):
    body = sql.replace("AND EXISTS (", DEPARTMENT_FILTER, 1).rstrip().removesuffix(";")
    return body.rstrip() + " END;\n"


class Migration(migrations.Migration):
    dependencies = [("commondata", "0014_departments")]
    operations = [migrations.RunSQL(department_view(history) + department_view(current), history + current)]
