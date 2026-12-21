from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("commondata", "0012_throttle_streak")]
    operations = [
        migrations.RunSQL(
            """
            CREATE TABLE public.collector_credential (
                integration_key text NOT NULL REFERENCES public.collector_integration ON DELETE CASCADE,
                name text NOT NULL,
                ciphertext bytea NOT NULL,
                backported boolean NOT NULL DEFAULT false,
                PRIMARY KEY (integration_key, name)
            );
            CREATE TABLE public.tenant_department (
                tenant_id uuid NOT NULL REFERENCES public.tenancy_tenant ON DELETE CASCADE,
                code text NOT NULL,
                name text NOT NULL,
                PRIMARY KEY (tenant_id, code)
            );
            CREATE FUNCTION public.seed_tenant_departments() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
            BEGIN
                INSERT INTO public.tenant_department (tenant_id, code, name) VALUES
                    (NEW.id, 'finance', 'Finance'),
                    (NEW.id, 'operations', 'Operations'),
                    (NEW.id, 'customer_service', 'Customer Service'),
                    (NEW.id, 'human_resources', 'Human Resources'),
                    (NEW.id, 'sales_marketing', 'Sales & Marketing');
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER seed_tenant_departments AFTER INSERT ON public.tenancy_tenant
                FOR EACH ROW EXECUTE FUNCTION public.seed_tenant_departments();
            INSERT INTO public.tenant_department (tenant_id, code, name)
            SELECT t.id, d.code, d.name FROM public.tenancy_tenant t CROSS JOIN (VALUES
                ('finance', 'Finance'), ('operations', 'Operations'),
                ('customer_service', 'Customer Service'), ('human_resources', 'Human Resources'),
                ('sales_marketing', 'Sales & Marketing')
            ) AS d(code, name);
            ALTER TABLE public.collector_integration
                ADD COLUMN department_tenant_id uuid,
                ADD COLUMN department_code text,
                ADD FOREIGN KEY (department_tenant_id, department_code)
                    REFERENCES public.tenant_department MATCH FULL;
            """,
            """
            ALTER TABLE public.collector_integration
                DROP COLUMN department_tenant_id, DROP COLUMN department_code;
            DROP TRIGGER seed_tenant_departments ON public.tenancy_tenant;
            DROP FUNCTION public.seed_tenant_departments();
            DROP TABLE public.tenant_department;
            DROP TABLE public.collector_credential;
            """,
        ),
    ]
