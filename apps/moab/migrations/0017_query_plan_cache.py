"""Move compiled plans out of the question recall list."""
import hashlib
import json

from django.db import migrations, models


SPEC_FIELDS = ("keys", "queries", "lang", "summary")


def _legacy_key(source, question, spec):
    if not isinstance(question, str) or not question.strip():
        return None
    if not isinstance(spec, dict) or not all(field in spec for field in SPEC_FIELDS):
        return None
    sources = spec["keys"]
    if isinstance(sources, str):
        sources = [sources]
    if not isinstance(sources, list) or not all(isinstance(key, str) and key for key in sources):
        return None
    if source not in sources:
        return None
    material = json.dumps([question.strip(), sorted(set(sources))], separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()


def backfill_plans(apps, schema_editor):
    alias = schema_editor.connection.alias
    history = apps.get_model("moab", "QueryHistory").objects.using(alias)
    plans = apps.get_model("moab", "QueryPlan").objects.using(alias)
    for row in history.select_for_update().order_by("owner_sub", "source").iterator():
        if not isinstance(row.questions, list):
            continue
        questions = []
        unmatched = list(row.unmatched_snapshots)
        for entry in row.questions:
            if not isinstance(entry, dict) or "snapshot" not in entry:
                questions.append(entry)
                continue
            question, spec = entry.get("text"), entry["snapshot"]
            key = _legacy_key(row.source, question, spec)
            if key is None:
                unmatched.append(entry)
            else:
                # Overlapping source histories can contain copies of the same plan.
                plans.update_or_create(
                    owner_sub=row.owner_sub, key=key,
                    defaults={"spec": {field: spec[field] for field in SPEC_FIELDS}},
                )
            if isinstance(question, str):
                questions.append(question)
        if questions != row.questions:
            row.questions = questions
            row.unmatched_snapshots = unmatched
            row.save(using=alias, update_fields=["questions", "unmatched_snapshots"])


class Migration(migrations.Migration):

    dependencies = [
        ('moab', '0016_answervote_history'),
    ]

    operations = [
        migrations.AddField(
            model_name='queryhistory',
            name='unmatched_snapshots',
            field=models.JSONField(default=list),
        ),
        migrations.CreateModel(
            name='QueryPlan',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('owner_sub', models.CharField(max_length=64)),
                ('key', models.CharField(max_length=64)),
                ('spec', models.JSONField()),
            ],
            options={
                'db_table': '"moab_local"."shell_queryplan"',
                'constraints': [models.UniqueConstraint(fields=('owner_sub', 'key'), name='one_query_plan_per_user_key')],
            },
        ),
        migrations.RunPython(backfill_plans, migrations.RunPython.noop),
    ]
