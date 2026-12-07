# Deploying and operating Agora (kernel tier)

Companion to the Render Blueprint stub (`render.yaml`, nothing applied yet). One Agora per client stack; the stack's own FQDN is the issuer.

## Environment

Names only; see `.env.example` for the full list and `docs/oidc-clients.md`, `docs/breakglass.md` for the details.

| Name | Where | |
| --- | --- | --- |
| `DJANGO_SECRET_KEY`, `DATABASE_URL` | web, cron | Render generates and wires them |
| `AGORA_ISSUER` | web, cron | `https://agora.<client>.jstem.io`. **Permanent** once clients bind to it. Settings refuse to start without it (an https URL on a `.jstem.io` host, a bare origin). |
| `OIDC_RSA_PRIVATE_KEY` | web | PEM from `generate_oidc_key`, typed into the dashboard. `check --deploy` refuses to deploy without it. |
| `OIDC_CLIENTS_FILE` | web | path of the secret-free client declarations ([oidc-clients.md](oidc-clients.md)) |
| `OIDC_CLIENT_SECRET_<ID>` | web | supplies each new client's secret so the deploy hook never prints one |
| `BREAKGLASS_ALERT_TO`, `BREAKGLASS_LOGIN_PATH` | web | |
| `EMAIL_*` | cron only | SMTP credentials exist only on the service that sends |
| `STEMCELL_SUITE_DEPLOYMENT`, `STEMCELL_SUITE_APPS` | web | the registry behind the suite icon bar |

## Deploy sequence

Pre-deploy: `migrate` → `sync_oidc_clients --vault-only` → `check --deploy --fail-level ERROR`. A failed step stops the deploy and the previous version keeps serving.

## First deploy (once)

From the Render shell, never from a committed script:

1. `manage.py bootstrap_platform --email … --name …` creates the platform tenant and the first platform administrator (password from a prompt or `AGORA_BOOTSTRAP_PASSWORD`; refuses to run twice).
2. `manage.py provision_breakglass --generate`: vault the printed password.
3. Sign in at `/`, create the first client tenant and its owner invitation from the platform console.

## Routine operations

- **Mail:** the `agora-outbox` cron runs `send_outbox` each minute. A growing backlog is `manage.py shell -c "from apps.outbox import services; print(services.pending_count())"`; after six failed attempts a message stays visible as failed rather than retrying forever.
- **Signing key rotation, client secrets, redirect URIs:** [oidc-clients.md](oidc-clients.md).
- **After restoring the database from a backup:** `manage.py resync_feed --new-epoch`, so every client cache discards what it holds and starts over ([sync-feed.md](sync-feed.md)).
- **Break-glass used:** [breakglass.md](breakglass.md).

## Time

Everything is stored in UTC; pages render `<time datetime=…Z>` and the browser localizes. No deployment time zone is assumed.
