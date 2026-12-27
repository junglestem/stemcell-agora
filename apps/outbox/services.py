"""The seam: `enqueue` (inside the caller's transaction) and `drain` (the cron job). The only place in Agora that
imports django.core.mail (a test enforces it)."""
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.db import transaction
from django.utils import timezone

from .models import OutboxMessage

MAX_ATTEMPTS = 6
BACKOFF = timedelta(minutes=2)  # doubles per attempt


def enqueue(to_email: str, subject: str, body: str, kind: str = "", *, html_body: str = "") -> None:
    """Queue one message. Call inside the transaction that makes the message true."""
    OutboxMessage.objects.create(kind=kind, to_email=to_email, subject=subject[:200], body=body, html_body=html_body)


def drain(limit: int = 50) -> dict:
    """Send what is due. A failed send backs off exponentially and is abandoned after MAX_ATTEMPTS (the row stays, as
    evidence). Safe to run concurrently: rows are locked with SKIP LOCKED."""
    sent = failed = 0
    now = timezone.now()
    with transaction.atomic(using=settings.AGORA_DB_ALIAS):
        due = (
            OutboxMessage.objects.select_for_update(skip_locked=True)
            .filter(sent_at__isnull=True, failed_at__isnull=True, next_attempt_at__lte=now)
            .order_by("id")[:limit]
        )
        for msg in due:
            try:
                message_class = EmailMultiAlternatives if msg.html_body else EmailMessage
                email = message_class(subject=msg.subject, body=msg.body, to=[msg.to_email])
                if msg.html_body:
                    email.attach_alternative(msg.html_body, "text/html")
                email.send(fail_silently=False)
            except Exception as exc:  # the transport can raise anything; record why and retry later
                msg.attempts += 1
                msg.last_error = f"{type(exc).__name__}: {exc}"[:300]
                if msg.attempts >= MAX_ATTEMPTS:
                    msg.failed_at = now
                else:
                    msg.next_attempt_at = now + BACKOFF * (2 ** (msg.attempts - 1))
                msg.save(update_fields=["attempts", "last_error", "failed_at", "next_attempt_at"])
                failed += 1
            else:
                msg.sent_at = now
                msg.body = ""  # resume links can remain valid after delivery
                msg.html_body = ""
                msg.last_error = ""
                msg.save(update_fields=["sent_at", "body", "html_body", "last_error"])
                sent += 1
    return {"sent": sent, "failed": failed}


def pending_count() -> int:
    return OutboxMessage.objects.filter(sent_at__isnull=True, failed_at__isnull=True).count()


def dead_count() -> int:
    return OutboxMessage.objects.filter(failed_at__isnull=False).count()
