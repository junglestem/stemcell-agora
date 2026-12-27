# The suite mail relay

Owner-ruled Dec 9, 2026 (stemcell-agora #62; pattern record jstem-devops #92, "Suite mail relay: SMTP in, Graph out"). Every suite stack ships skinny Agora, so every stack has this relay by construction: a small private service in Agora's worker tier. Services submit mail to it by SMTP over the stack's private network, each with its **own** generated credential. The relay alone talks Microsoft Graph, sending as the deployment's notifications mailbox. SMTP AUTH on the mailbox is never enabled and the mailbox password exists in no config.

```
agora-outbox (cron) ─┐                                         ┌─ Entra token endpoint (client credentials)
canopy               ├─ SMTP + AUTH, private network ─▶ agora-relay ─┤
grafana              ┘   (own credential each)            (pserv)    └─ POST /users/{mailbox}/sendMail  (Mail.Send)
```

Code: `relay/` (not a Django app; imports nothing from `apps` or `config`, and nothing in them imports it, both enforced by `lint-imports`). Start command: `python -m relay`. Blueprint service: `agora-relay`, `type: pserv` (a Render private service: reachable by name on the workspace's private network, no public URL; a background worker cannot accept inbound connections).

## Pattern check

The Graph outbound engine follows Canopy's pattern in **stemcell-canopy**: `apps/notifications/mailbox.py` (`MailboxClient`) and its Django email backend `apps/notifications/email_backend.py`. `relay/mailbox.py` ports `MailboxClient`: MSAL `ConfidentialClientApplication` client-credentials token for `https://graph.microsoft.com/.default`, a cached token refreshed a minute before expiry, 30 s timeouts, and the one send-only call `POST https://graph.microsoft.com/v1.0/users/{user}/sendMail` with `{"message": …, "saveToSentItems": false}`. `relay/message.py` plays the part of the backend's `_build_graph_message` (subject, HTML-over-text body, to/cc/bcc, reply-to, file attachments). A submission that is plain text plus HTML, with or without inline images, is rebuilt as MIME and sent as the raw `sendMail` body instead, so both text parts survive.

The only deviation from the reference pattern is the ruled placement: a standalone private service in Agora's worker tier instead of code inside a web app process. Four behaviors differ because the placement or the brief requires it, and are recorded here rather than silently settled:

- **Sender.** The submitted From/Sender is never forwarded; the relay sends as the notifications mailbox only (Canopy's backend forwards From). This is the brief's "send only as the deployment's notifications identity".
- **Allowlist.** Canopy's backend honors a recipient allowlist kill switch (`OPERATIONS_OVERRIDES_JSON`, `email_allowlist`). Once Canopy submits here that check no longer sees the mail, so the relay has an optional `RELAY_EMAIL_ALLOWLIST` (comma-separated addresses; unset = unrestricted). It is a plain allowlist, not Canopy's fail-closed pause; how Canopy's staging pause is carried over is for stemcell-canopy #126.
- **Custom headers.** `extra_headers` are not forwarded (Graph accepts only `x-` internet headers, at most five, and nothing in the suite needs them).
- **Inline image with both text parts.** Graph's JSON message has one body, and HTML wins, so it cannot carry a plain-text part and a Content-ID image together. A submission that is `multipart/mixed` or `multipart/related`, whose first part is a `multipart/alternative` of exactly `text/plain` then `text/html`, and whose other parts are inline `image/*` parts with Content-IDs, is rebuilt as `multipart/related` (that alternative, then each image with the same Content-ID and `Content-Disposition: inline`) and submitted on the MIME `sendMail` path. That is the path the two-text alternative already uses. Ordinary file attachments stay on the JSON path. The MIME path cannot set `saveToSentItems`.

## Submission

- Host and port: Render's private address of `agora-relay` (`fromService` `host` and `port` in the Blueprint). `PORT` sets the listener port (default 10000); bind host `0.0.0.0` is safe only because the service is private.
- AUTH: `PLAIN` or `LOGIN`, required before any mail. The SMTP user is the identity (`agora`, `canopy`, `grafana`), the password is that identity's credential. Anything else is `535`. Comparison is constant-time. One identity's credential never opens another: a leaked credential impersonates one service to this one relay.
- TLS: with no certificate configured, the listener takes AUTH in the clear, which is the posture for a private-network-only service (consumers set `EMAIL_USE_TLS=0`). Setting `RELAY_TLS_CERT_FILE` and `RELAY_TLS_KEY_FILE` turns on STARTTLS and then requires it before AUTH.
- Limits: 3 MiB per message (`RELAY_MAX_MESSAGE_BYTES`), 50 recipients (`RELAY_MAX_RECIPIENTS`). Recipients must be plain addresses (no display names, no angle brackets, no control characters).
- Result codes: `250` accepted by Graph; `451` a retryable failure (Graph 5xx/429/401, token failure, network), so a caller that retries, like the outbox, does; `554` a refusal that will not improve (validation, Graph 4xx). A submitter's outbox keeps its own retry policy; the relay does not queue.

## Submission log

One JSON object per line on the `relay.submissions` logger (stdout, in Render's log stream): `event`, `identity`, `recipients`, `subject`, `outcome` (`sent`, `failed`, `rejected`, `auth-failed`) and a short `detail`. This feeds the suite audit-log direction. Never logged: credentials, tokens, message bodies, the Graph secret. aiosmtpd's own `mail.log` echoes client command lines (including `AUTH PLAIN <base64>`) at INFO, so the relay pins it to WARNING; a test fails if a credential reaches any log. A failed login logs `identity: "-"` and the claimed name in `detail`.

## Environment surface

Everything the relay reads. `GRAPH_EMAIL_*` is declared on this service only: not on `agora-web` or `agora-outbox`, and in no env group (`config/test_render_blueprint.py` enforces it, and `config/test_relay_boundary.py` keeps Graph code and names out of `apps/` and `config/`).

| Name | Required | |
| --- | --- | --- |
| `GRAPH_EMAIL_TENANT_ID`, `GRAPH_EMAIL_CLIENT_ID` | yes | the deployment's Entra app |
| `GRAPH_EMAIL_CLIENT_SECRET` | yes | the Graph app secret; lives here and nowhere else |
| `GRAPH_EMAIL_USER_ID` | yes | the notifications mailbox the relay sends as |
| `GRAPH_EMAIL_SAVE_TO_SENT` | no | default off (the same name Canopy uses) |
| `RELAY_CREDENTIAL_AGORA`, `RELAY_CREDENTIAL_CANOPY`, `RELAY_CREDENTIAL_GRAFANA` | at least one | each identity's own generated credential; empty or unset disables the identity. A new service (Moab, later) is another `RELAY_CREDENTIAL_<NAME>` plus its own credential on its side. Min 24 characters; two identities may not share one |
| `PORT`, `RELAY_BIND_HOST` | no | listener (default `10000`, `0.0.0.0`) |
| `RELAY_TLS_CERT_FILE`, `RELAY_TLS_KEY_FILE` | no | both or neither |
| `RELAY_MAX_MESSAGE_BYTES`, `RELAY_MAX_RECIPIENTS`, `RELAY_EMAIL_ALLOWLIST` | no | see above |

The relay refuses to start (naming variables, never values) when Graph configuration is incomplete, when no identity is enabled, or when two identities share a credential.

## Provisioning

The Blueprint declares names only: every secret is `sync: false`. At provisioning the pipeline generates each service's relay credential and places the same value in two places: the relay's `RELAY_CREDENTIAL_<IDENTITY>` and the consumer's own env (for Agora, `EMAIL_HOST_PASSWORD` on `agora-outbox`; Canopy and Grafana follow stemcell-canopy #126). The Graph set goes only into the relay. No human creates or copies a credential. Cutover from Canopy's staging service (copying `GRAPH_EMAIL_*` here and stripping Canopy's env) is a separate, live step done through the Render API and is not part of this build.

## Agora's own sending

Unchanged design: outbox rows are the committed source of truth and a drain sends them (here the `agora-outbox` cron runs `send_outbox`; there is no Huey in this repo yet, and the outbox seam does not change when there is). Only values change: `EMAIL_HOST`/`EMAIL_PORT` are the relay's private address, `EMAIL_HOST_USER` is `agora`, `EMAIL_HOST_PASSWORD` is Agora's own relay credential, `EMAIL_USE_TLS` is `0`, and `EMAIL_FROM` should be the notifications mailbox address (the relay sends as that mailbox whatever From is submitted). `EMAIL_TIMEOUT` (default 90 s) bounds a stuck relay.
