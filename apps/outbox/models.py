from django.db import models


class OutboxMessage(models.Model):
    """A transactional email waiting to go (invites, password resets, break-glass alerts). Alert delivery is not
    this app's job (Canopy/Grafana own it): this is only the mail Agora sends about accounts.

    Rows are written in the caller's transaction, so a rolled-back invite sends nothing, and drained by a separate
    process (`manage.py send_outbox`, a cron job on Render): no Celery, no Redis."""

    kind = models.CharField(max_length=40, blank=True)
    to_email = models.EmailField()
    subject = models.CharField(max_length=200)
    body = models.TextField()  # scrubbed once sent: invite and reset bodies carry a live token
    html_body = models.TextField(blank=True, default="")
    qr_url = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)  # gave up after MAX_ATTEMPTS
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(auto_now_add=True)
    last_error = models.CharField(max_length=300, blank=True)

    class Meta:
        indexes = [models.Index(fields=["sent_at", "failed_at", "next_attempt_at"], name="outbox_due")]
