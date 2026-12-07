"""The ONLY identity write path (report §1: one policy path). Every function bumps the sync feed in the same
transaction, so the feed can never miss a change that committed."""
from django.db import connection, transaction

from .models import Grant, OrgNode, User

_FEED_LOCK = 0x53304644  # arbitrary advisory-lock key for the feed


def bump(user_ids):
    """Give each user the next position in the change feed.

    The advisory *transaction* lock is taken before nextval() and held until commit, so feed positions are
    assigned in commit order. Without it a slow transaction could commit position 5 after position 6 and a client
    whose cursor is already at 6 would never see it (the classic outbox ordering gap)."""
    assert connection.in_atomic_block, "bump() must run inside the transaction that made the change"
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", [_FEED_LOCK])
        for uid in sorted({str(u) for u in user_ids}):
            cur.execute("UPDATE s0_idp_user SET sync_seq = nextval('s0_sync_seq') WHERE id = %s", [uid])


def _users_reaching(node):
    """Users whose effective grants can change when `node`'s subtree changes: grants on the node or any ancestor."""
    ids, n = [], node
    while n is not None:
        ids.append(n.pk)
        n = n.parent
    return list(Grant.objects.filter(node_id__in=ids).values_list("user_id", flat=True))


@transaction.atomic
def create_user(email, password, name):
    user = User.objects.create_user(email, password, name=name)
    bump([user.pk])
    return user


@transaction.atomic
def set_password(user, password):
    user.set_password(password)
    user.save(update_fields=["password"])
    bump([user.pk])


@transaction.atomic
def resync(user):
    bump([user.pk])


@transaction.atomic
def rename(user, name):
    """Pseudonymization (ruling 6): display name changes, `sub` and every record link stay."""
    user.name = name
    user.save(update_fields=["name"])
    bump([user.pk])


@transaction.atomic
def deactivate_user(user):
    """Never delete (ruling 6). Also revokes every OAuth token, because DOT does not check is_active on refresh."""
    from oauth2_provider.models import AccessToken, RefreshToken

    user.is_active = False
    user.save(update_fields=["is_active"])
    for rt in RefreshToken.objects.filter(user=user, revoked__isnull=True):
        rt.revoke()
    AccessToken.objects.filter(user=user).delete()
    bump([user.pk])


@transaction.atomic
def add_node(name, kind, parent=None):
    node = OrgNode.objects.create(name=name, kind=kind, parent=parent)
    if parent is not None:
        bump(_users_reaching(parent))  # a new site changes the effective grants of everyone above it
    return node


@transaction.atomic
def grant(user, node, role):
    g, _ = Grant.objects.get_or_create(user=user, node=node, role=role)
    bump([user.pk])
    return g


@transaction.atomic
def revoke(user, node, role):
    Grant.objects.filter(user=user, node=node, role=role).delete()
    bump([user.pk])
