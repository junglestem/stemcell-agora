"""Pull collector for the common data layer.

``run_collector`` is the Huey worker. A periodic task dispatches each ``collector_integration`` row by
``enabled`` and ``cadence_seconds``.
Credentials are the environment variables named by ``credential_env``. Non-secret hosts and
environments come from ``settings``. Observations land in ``facts_endpoint`` / ``facts_fact``.
A token-like JSON value is stored as ``{"present": true}``. Tokens and cookies issued during a
poll are scrubbed with the environment credentials. This package never sets ``enabled``.
"""
