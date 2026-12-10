"""The suite mail relay: SMTP submission in, Microsoft Graph out (jstem-devops #92, stemcell-agora #62).

A standalone private service in Agora's worker tier. It is not a Django app and imports nothing from `apps` or `config`
(`lint-imports` enforces both directions): it is the one place in the stack that holds the Graph secret.
"""
