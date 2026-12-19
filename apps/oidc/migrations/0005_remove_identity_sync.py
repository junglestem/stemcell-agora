from django.db import migrations, models


def delete_identity_clients(apps, schema_editor):
    alias = schema_editor.connection.alias
    application = apps.get_model("oauth2_provider", "Application")
    profiles = apps.get_model("oidc", "ClientProfile").objects.using(alias).filter(
        kind="sync", application__client_id__in=("moab-sync", "canopy-sync"),
    )
    application_ids = list(profiles.values_list("application_id", flat=True))
    apps.get_model("oidc", "PushEndpoint").objects.using(alias).filter(profile__in=profiles).delete()
    profiles.delete()
    application.objects.using(alias).filter(pk__in=application_ids).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("oidc", "0004_login_kind"),
        ("oauth2_provider", "0022_refreshtoken_token_family_index"),
    ]
    operations = [
        migrations.RunPython(delete_identity_clients),
        migrations.RunSQL("""
            DROP TRIGGER oidc_feedchange_append_only ON oidc_feedchange;
            DROP TRIGGER agora_feed_node ON tenancy_orgnode;
            DROP TRIGGER agora_feed_tenant ON tenancy_tenant;
            DROP TRIGGER agora_feed_grant ON access_grant;
            DROP TRIGGER agora_feed_membership ON accounts_membership;
            DROP TRIGGER agora_feed_user ON accounts_user;
            DROP FUNCTION agora_feed_node();
            DROP FUNCTION agora_feed_tenant();
            DROP FUNCTION agora_feed_grant();
            DROP FUNCTION agora_feed_membership();
            DROP FUNCTION agora_feed_user();
            DROP FUNCTION agora_feed_touch(text, uuid);
        """),
        migrations.DeleteModel(name="FeedChange"),
        migrations.DeleteModel(name="FeedState"),
        migrations.DeleteModel(name="PushEndpoint"),
        migrations.AlterField(
            model_name="clientprofile",
            name="kind",
            field=models.CharField(max_length=10, choices=[
                ("web", "Web app (authorization code + PKCE)"),
                ("sync", "Reference data reader (client credentials)"),
                ("login", "App login screen (back-channel credential validation: password grant)"),
            ]),
        ),
    ]
