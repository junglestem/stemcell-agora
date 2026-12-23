"""Copy votes stored before `history` existed into that trail.

The export treats an empty trail as revision 1 of the current vote. The sweep keeps the highest revision per record,
so the stored vote has to be in the trail before a later change appends the next event. Rows the new write path
already filled are left alone. `changed_at` stays the original vote time, which is the cursor the empty trail used.
"""
from django.db import migrations


def _stamp(moment) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def seed_existing_votes(apps, schema_editor):
    alias = schema_editor.connection.alias
    AnswerVote = apps.get_model("moab", "AnswerVote")
    pending = []
    stored = (
        AnswerVote.objects.using(alias)
        .filter(vote__in=["up", "down"])
        .values_list("pk", "vote", "history", "changed_at", "updated_at")
    )
    for pk, vote, history, changed_at, updated_at in stored:
        events = history if isinstance(history, list) else []
        if any(isinstance(entry, dict) and entry.get("kind") == "vote" for entry in events):
            continue
        moment = changed_at or updated_at
        if moment is None:
            continue
        pending.append((pk, events, vote, moment))
    for pk, events, vote, moment in pending:
        AnswerVote.objects.using(alias).filter(pk=pk).update(
            history=[{"kind": "vote", "from": "", "vote": vote, "at": _stamp(moment)}, *events],
            changed_at=moment,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("moab", "0015_answervote_feedback"),
    ]

    operations = [
        migrations.RunPython(seed_existing_votes, migrations.RunPython.noop),
    ]
