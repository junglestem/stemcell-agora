"""Pull collector for the common data layer.

``run_collector`` is the Huey worker. A periodic task dispatches each enabled
``collector_integration`` row on the deployment beat.
Credentials are named by ``credential_env`` and resolved from the encrypted store, then from the
collector environment. Non-secret hosts and
environments come from ``settings``. Observations land in ``facts_endpoint`` / ``facts_fact``.
A token-like JSON value is stored as ``{"present": true}``. Tokens and cookies issued during a
poll are scrubbed with the configured credentials. This package never sets ``enabled``.
"""
