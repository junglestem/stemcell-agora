class NotConfigured(Exception):
    """Required credentials or settings are absent. Nothing was read."""


class PollError(Exception):
    """A poll failure whose text is an error class, never a body or a credential.

    ``retry_after`` is seconds the server asked the scheduler to wait. It is set for a throttle
    and left unset for every other failure, which comes back at the row's cadence.
    ``rate_limit`` is the RateLimit-Limit / Remaining / Reset snapshot from that response.
    It holds counts and a wait, never a credential.
    """

    def __init__(self, error_class, *, retry_after=None, rate_limit=None):
        super().__init__(error_class)
        self.error_class = error_class
        self.retry_after = retry_after
        self.rate_limit = rate_limit


class BudgetExhausted(Exception):
    """The integration spent its own request budget. This is not an upstream failure."""

    def __init__(self, integration):
        super().__init__(integration)
        self.integration = integration


def propagate_throttle(exc):
    """A credential-wide throttle has to reach the scheduler. Per-record isolation must not swallow it."""
    if isinstance(exc, BudgetExhausted):
        raise exc
    if getattr(exc, "retry_after", None) is not None:
        raise exc
