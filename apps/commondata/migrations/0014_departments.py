from django.db import migrations


def move_operations_grants(apps, schema_editor):
    """Keep existing Operations read grants at their original nodes."""
    alias = schema_editor.connection.alias
    grants = apps.get_model("access", "Grant").objects.using(alias)
    audit = apps.get_model("access", "AuditEntry").objects.using(alias)
    before, after = "agora.right_operations_read", "department.operations.view"
    for grant in grants.filter(role=before).select_related("node", "user").iterator():
        grants.filter(pk=grant.pk).update(role=after)
        audit.create(
            action="grant.replace", target_user_id=grant.user_id, target_email=grant.user.email,
            tenant_id=grant.node.tenant_id, node_id=grant.node_id, role=after,
            before={"role": before}, after={"role": after}, detail={"via": "migration", "issue": 275},
        )


def restore_operations_grants(apps, schema_editor):
    grants = apps.get_model("access", "Grant").objects.using(schema_editor.connection.alias)
    grants.filter(role="department.operations.view").update(role="agora.right_operations_read")
    grants.filter(role__startswith="department.").delete()


class Migration(migrations.Migration):
    # 0013_partner_integrations already created tenant_department, seeded the five
    # starting departments, and added collector_integration's home-department columns.
    dependencies = [("commondata", "0013_partner_integrations"), ("access", "0005_remove_moab_owner")]
    operations = [
        migrations.RunSQL(
            """
            SET CONSTRAINTS ALL IMMEDIATE;
            ALTER TABLE public.tenant_department
                ADD CONSTRAINT tenant_department_code_check CHECK (code ~ '^[a-z0-9_]{1,32}$');
            ALTER TABLE public.tenancy_orgnode ADD UNIQUE (id, tenant_id);
            ALTER TABLE public.collector_integration
                ADD CONSTRAINT collector_integration_department_node_fkey
                    FOREIGN KEY (org_node_id, department_tenant_id)
                    REFERENCES public.tenancy_orgnode (id, tenant_id);
            CREATE INDEX collector_integration_department
                ON public.collector_integration (department_tenant_id, department_code);

            -- Keep the catalog role key and its domain on the same grant row.
            ALTER TABLE public.access_grant
                ADD COLUMN department_tenant_id uuid,
                ADD COLUMN department_code text GENERATED ALWAYS AS (
                    CASE WHEN role LIKE 'department.%' THEN split_part(role, '.', 2) END
                ) STORED,
                ADD FOREIGN KEY (department_tenant_id, department_code)
                    REFERENCES public.tenant_department MATCH FULL,
                ADD FOREIGN KEY (node_id, department_tenant_id)
                    REFERENCES public.tenancy_orgnode (id, tenant_id);
            CREATE INDEX access_grant_department
                ON public.access_grant (department_tenant_id, department_code);
            CREATE UNIQUE INDEX access_one_department_tier
                ON public.access_grant (user_id, node_id, department_code)
                WHERE department_code IS NOT NULL;

            CREATE FUNCTION public.scope_department_grant() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
            BEGIN
                NEW.department_tenant_id := CASE WHEN NEW.role LIKE 'department.%'
                    THEN (SELECT tenant_id FROM public.tenancy_orgnode WHERE id = NEW.node_id)
                    END;
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER scope_department_grant
                BEFORE INSERT OR UPDATE ON public.access_grant
                FOR EACH ROW EXECUTE FUNCTION public.scope_department_grant();
            """,
            """
            SET CONSTRAINTS ALL IMMEDIATE;
            DROP TRIGGER scope_department_grant ON public.access_grant;
            DROP FUNCTION public.scope_department_grant();
            ALTER TABLE public.access_grant DROP COLUMN department_tenant_id, DROP COLUMN department_code;
            ALTER TABLE public.collector_integration
                DROP CONSTRAINT collector_integration_department_node_fkey;
            DROP INDEX public.collector_integration_department;
            ALTER TABLE public.tenancy_orgnode DROP CONSTRAINT tenancy_orgnode_id_tenant_id_key;
            ALTER TABLE public.tenant_department DROP CONSTRAINT tenant_department_code_check;
            """,
        ),
        migrations.RunPython(move_operations_grants, restore_operations_grants),
    ]
