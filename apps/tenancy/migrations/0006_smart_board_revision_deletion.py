from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0005_tenantsettingversion")]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="smart_board_deleted_version",
            field=models.PositiveIntegerField(db_default=0),
        ),
        migrations.RunSQL(
            """
            CREATE FUNCTION public.tenancy_protect_smart_board_original() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'The original Smart Board policy is permanent' USING ERRCODE = '23514';
            END;
            $$;
            CREATE TRIGGER tenancy_protect_smart_board_original
            BEFORE DELETE ON public.tenancy_tenantsettingversion
            FOR EACH ROW WHEN (OLD.key = 'smart-board-policy' AND OLD.version = 1)
            EXECUTE FUNCTION public.tenancy_protect_smart_board_original();
            """,
            """
            DROP TRIGGER tenancy_protect_smart_board_original ON public.tenancy_tenantsettingversion;
            DROP FUNCTION public.tenancy_protect_smart_board_original();
            """,
        ),
    ]
