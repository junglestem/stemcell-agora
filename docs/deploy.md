# Deploying and operating Agora (kernel tier)

Companion to the Render Blueprint (`render.yaml`, prepared but not yet applied to a workspace). One Agora per client stack; the stack's own FQDN is the issuer.

## Environment

Names only; see `.env.example` for the full list and `docs/oidc-clients.md`, `docs/breakglass.md` for the details.

| Name | Where | |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | shared runtime group and separately on the migration base | Render generates it |
| `AGORA_APP_DATABASE_URL` | web, outbox cron | Private DSN authenticated as `agora_app` |
| `DATABASE_URL` | migration base only | Private DSN authenticated as `agora_migrate` |
| `MOAB_RO_DATABASE_URL`, `MOAB_APP_DATABASE_URL`, `CANOPY_APP_DATABASE_URL` | web | Private DSNs authenticated as the corresponding module roles |
| `AGORA_ISSUER` | web, cron | `https://agora.<client>.jstem.io`. **Permanent** once clients bind to it. Settings refuse to start without it (an https URL on a `.jstem.io` host, a bare origin). |
| `OIDC_RSA_PRIVATE_KEY` | web | PEM from `generate_oidc_key`, typed into the dashboard. `check --deploy` refuses to deploy without it. |
| `OIDC_CLIENTS_FILE` | web | path of the secret-free client declarations ([oidc-clients.md](oidc-clients.md)) |
| `OIDC_CLIENT_SECRET_<ID>` | web | supplies each new client's secret so the deploy hook never prints one |
| `BREAKGLASS_LOGIN_PATH` | web | an unguessable per-deployment path segment; the default `local-access` is public in this repo, so do not ship it |
| `BREAKGLASS_ALERT_TO` | web | |
| `AGORA_INSTANCE_NAME` | web | the stack's own name, shown small under the product name on Agora's login screen: `jungleSTEM` on jungleSTEM's deployment, the client's name on theirs. Display only; empty hides the line |
| `AGORA_RESET_CODE_MINUTES` | web | optional; how long a password-reset code for an app's login screen lives (default 30) |
| `EMAIL_*` | cron only | the outbox drain's send target: the relay's private address (wired by `fromService`), `EMAIL_HOST_USER=agora`, and `EMAIL_HOST_PASSWORD`, Agora's own generated relay credential. Agora's credential exists on the cron service alone; no Graph code or secret is in the web service or the cron |
| `GRAPH_EMAIL_*`, `RELAY_CREDENTIAL_*` | `agora-relay` only | the mail relay's Microsoft Graph app and each submitting service's own credential ([mail-relay.md](mail-relay.md)). The Graph set is declared on the relay service and nowhere else, in no env group |
| `STEMCELL_SUITE_DEPLOYMENT`, `STEMCELL_SUITE_APPS` | web | the registry behind the suite icon bar |
| `FEEDBACK_EXPORT_TOKEN` | web | bearer token for `GET /feedback/export`, the read-only composer feedback the daily docs sweep pulls. Unset, the export is closed (401 to everyone, including a signed-in admin). The same value goes in the sweep's secret store. A token in the query string is not read |

## Deploy sequence

The Release Agora workflow deploys the migration base build, checks its commit, then runs a Render one-off job that
applies migrations and checks effective privileges. The web deploy starts only after the job succeeds. Web pre-deploy
runs `migrate --check --database agora_app`, checks each runtime alias with `verify_db_roles --aliases`, applies the OIDC declarations with
`sync_oidc_clients --vault-only`, and runs `check --deploy --fail-level ERROR`. A failure keeps the previous web version serving.

Configure the GitHub environment `agora-render` with `RENDER_API_KEY` and the variables
`RENDER_MIGRATION_BASE_ID`, `RENDER_WEB_ID`, and `RENDER_OUTBOX_ID`.
Set the repository variable `RENDER_AUTO_RELEASE=true` to run releases after successful main CI.
Use the workflow dispatch on main for the initial release and to retry a release.

For first provisioning, supply `AGORA_PROVISION_DATABASE_URL` (Render database-owner DSN) and the six
`<ROLE>_PASSWORD` variables on the migration base alone, using vaulted values. Set the runtime and migration
DSNs from the same vault. Dispatch Release Agora with **Provision database roles and TimescaleDB** selected.
The one-off job enables the extension, prints its version and license, and transfers existing Agora kernel objects
before connecting as `agora_migrate`. After success, remove the provisioning DSN and passwords from the base and
redeploy it so subsequent jobs inherit only the migration DSN. The runtime services never receive these values.
For the Grafana retirement release (#133), run the provisioning step once on the existing database as well.
It removes the old read-only login and its grants before the release applies migrations. Remove the
old relay credential and any ABOS Grafana service left in the Render workspace when applying the Blueprint.
The hosted PRISM integration uses its own Grafana read credential and remains in service.

On a staging instance, capture the deployed edition and verify compression availability in the release record before
the ports. Keep telemetry uncompressed. The full-scale budget is about 1.6–1.7 TB per year including the two
indexes, plus headroom. Measure heap and index bytes per row on a representative staging fixture before
choosing the production disk tier. Plan fact history and document blobs separately.

Use expand/contract releases. Apply additive migrations before the code starts using the additions. Remove old
structures in a later release after the previous code and workers have stopped using them. Keep a transaction on
one database alias. Agora uses `agora_app` at runtime for its ORM, raw SQL, sessions and atomic blocks. Django's runtime fallback connection is inert. Future Moab
shared models route to `moab_ro`, local models to `moab_app`, and Canopy models to `canopy_app`. The kernel session tables stay on `agora_app`.

### Grafana integration key cutover (#660)

For the release crossing commondata 0037, use the manual rollout sequence so the
one-off runs before the service deploys. Apply the schema on the migration base first.
Before rolling out web, collector and outbox, run the following one-off from the
release artifact with the collector environment (`AGORA_COLLECTOR_DATABASE_URL`):

```sh
python manage.py migrate --check --database agora_collector && python manage.py retarget_grafana_token
```

The collector login already has update access to the token table. The command
updates only the integration key and can be rerun. Migration 0037 leaves the old
integration disabled because deleting its parent row would invoke a foreign-key
check in the restricted schema.

After rollout, confirm the first `grafana` poll settles and stages Grafana data and open the intake wizard's consultation step with a booking
that has a join URL to verify the link is displayed.

## First deploy (once)

From the Render shell, never from a committed script:

1. `manage.py bootstrap_tenant --tenant-name … --owner-email … --owner-name …` creates the client's tenant and its owner: the one jungleSTEM account of the tenant, the top in-app authority, single and immutable (password from a prompt or `AGORA_BOOTSTRAP_PASSWORD`; refuses to run twice, and on any instance that already has a tenant). One suite instance serves one client; there is no platform console and no in-app way to create another tenant.
2. `manage.py seed_units` copies the generic unit set (gallons, drum and bucket, their patterns) into the tenant as ordinary rows to adjust in the console ([units.md](units.md)); it does nothing once the tenant has units. Optional: the tenant owner can load it from the Units page instead.
3. `manage.py provision_breakglass --generate`: vault the printed password.
4. Sign in at `/` as the owner and invite the client's people: the client's administrators get `agora.tenant_admin`, site managers and users their site's tier, client companies and their users the client tiers ([rbac.md](rbac.md), "The permissions model"). The owner seat is the jungleSTEM account itself, so jungleSTEM staff need no further grant.
5. The admin logs keep 12 months and the cron trims them (`manage.py trim_logs`, chained to the outbox cron in `render.yaml`; nothing else to schedule).

**Upgrading an instance bootstrapped before stemcell-agora#21** (it has a platform tenant): the deploy's `migrate` handles it as data. Alongside a client tenant it retires the platform tenant; when it is the instance's only tenant it is converted and kept (owner, memberships and grants intact). See [rbac.md](rbac.md), "Upgrading an instance that was bootstrapped with the platform layer". Do not run `bootstrap_tenant` there. An instance whose only tenant was already retired by the first version of that migration is repaired with `manage.py restore_sole_tenant` (same section; stemcell-agora#32).

## First launch: owner steps, then smoke

What only the owner can do (each needs the Render workspace, the DNS zone, or a secret that is not in the repo):

1. **Pick the FQDN** `agora.<client>.jstem.io`. It is the OIDC issuer and permanent once any client binds to it.
2. **Create the Blueprint** from `render.yaml` in the Render workspace (New > Blueprint). The dashboard prompts for every `sync: false` name: `AGORA_ISSUER` (the FQDN as `https://…`, no path), `OIDC_RSA_PRIVATE_KEY` (run `manage.py generate_oidc_key` locally, paste the PEM, vault the copy), `BREAKGLASS_LOGIN_PATH` (a random segment, vaulted with the break-glass password), `BREAKGLASS_ALERT_TO`, the `agora-relay` set (`GRAPH_EMAIL_*` and the per-service `RELAY_CREDENTIAL_*`, which the provisioning pipeline places; [mail-relay.md](mail-relay.md)), `EMAIL_HOST_PASSWORD` and `EMAIL_FROM` on the cron service (the relay and these **before** the first invite: a message that fails six times is marked failed, not retried forever), and `OIDC_CLIENTS_FILE` / `STEMCELL_SUITE_*` (leave empty for a standalone kernel with no suite app).
3. **Add the custom domain** `agora.<client>.jstem.io` to `agora-web` and create the DNS record Render shows (a CNAME in the jstem.io zone); wait for the certificate.
4. **First owner and break-glass** from the Render shell (see "First deploy" above). Vault the break-glass password with its path.

Then run the smoke test from the same shell. It uses the real HTTP surface plus the database, so it needs the service's environment:

```
SMOKE_OWNER_EMAIL=… SMOKE_OWNER_PASSWORD=… python tools/smoke_launch.py --base-url https://agora.<client>.jstem.io
```

Add `--breakglass` (with `BREAKGLASS_PASSWORD` set) to also exercise the break-glass sign-in; that uses the account up, so run `rotate_breakglass --generate` straight afterwards and re-vault. The run creates, in the owner's tenant, two throwaway sites and two `…@smoke.example` users, plus one throwaway second tenant `smoke-other-<stamp>` (nothing is deleted): retire the sites from the Sites page and deactivate the users from People once it passes, and retire the second tenant from the shell (`tenancy.set_tenant_active`; there is no in-app way to retire a tenant). Run it on a deployment being launched, never on one that holds client data.

## Routine operations

- **Mail:** the `agora-outbox` cron runs `send_outbox` each minute and submits to `agora-relay` (the suite mail relay, a private service; each submission is logged there with its identity, recipients, subject and outcome: [mail-relay.md](mail-relay.md)). A growing backlog is `manage.py shell -c "from apps.outbox import services; print(services.pending_count())"`; after six failed attempts a message stays visible as failed rather than retrying forever.
- **Threshold alerts:** that same cron runs `evaluate_thresholds` after draining mail. It checks the latest
  staged reading for each configured twin and metric. A breach creates an open episode and queues mail to
  the email addresses routed to that threshold. An in-range reading clears the episode and permits a new
  alert on the next breach. Health & Events ▸ Business events shows the episode and the email delivery counts
  for sites the viewer can read. Accepted means the relay accepted submission to Graph.
- **Signing key rotation, client secrets, redirect URIs:** [oidc-clients.md](oidc-clients.md).
- **Break-glass used:** [breakglass.md](breakglass.md).

## Time

Everything is stored in UTC; pages render `<time datetime=…Z>` and the browser localizes. No deployment time zone is assumed.

## Partner integration credential backport

Provision the same existing `COLLECTOR_VAULT_KEY` for `agora-web` and `agora-collector`
from the deployment vault. Keep it with the backup recovery configuration. The application
stores encrypted credentials by integration and by the names already declared in
`credential_env`. The collector uses each stored value before consulting its environment.

From the collector service, run `python manage.py backport_collector_credentials <integration>`.
The command preserves existing vault values and keeps the environment in place. Verify the
integration settles a poll using the vault before removing its legacy environment credentials.
To reverse the backport, first ensure the original environment credentials are available in the
collector, then run the same command with `--rollback`. This removes only backported
values and preserves credentials entered or rotated by the tenant owner. For Google Analytics,
backport reads the service-account JSON file named by the environment variable and encrypts
its contents. Keep the file and its environment entry available for rollback.

For a new QuickBooks sandbox integration, enter the OAuth access and refresh tokens and
their timezone-qualified expirations during onboarding. The collector continues to own refreshes
in the existing encrypted token store. Render onboarding accepts the collector’s read-only key.

## QuickBooks sandbox token cutover

After merging #108, have Rexy stop the old Moab QuickBooks refresh job before reading its final pair. Keep the Agora collector as the only refresh writer for the sandbox company.

Generate a Fernet key with `Fernet.generate_key()` from `cryptography.fernet`. Store it in the deployment vault and provide it as `COLLECTOR_VAULT_KEY` to the seed process and `agora-collector`. Retain the key with the deployment secrets so a restart or restore can decrypt the pair. The worker uses the existing `QBO_CLIENT_ID` and `QBO_CLIENT_SECRET`. Remove any legacy `QBO_ACCESS_TOKEN` from the collector's deployment configuration.

In a trusted shell with the collector's database and encryption key configuration, stream the source row directly from Moab. Use a configured libpq service named `moab-readonly` for the old database and turn off shell tracing. This query emits the pair into the seed command's stdin. Keep that stream out of terminal output and files.

```bash
set -o pipefail
psql 'service=moab-readonly' -XAt -v ON_ERROR_STOP=1 -c "
  SELECT row_to_json(pair)
  FROM (
    SELECT system, access_token, refresh_token, access_expires_at, refresh_expires_at
    FROM adapter_quickbooks_quickbookstoken
    WHERE system = 'sandbox-9341458600290816'
  ) AS pair
" | python manage.py seed_qbo_token
```

The command uses the `agora_collector` database alias, checks the configured sandbox realm, and refuses to overwrite an existing pair. Confirm that the QuickBooks integration is enabled with a five-minute cadence and the sandbox company in its target scope. After an unattended cycle that refreshes the pair, check that the encrypted row's `updated_at` advanced, the run settled, and the demo board finance panels show current sandbox data.

## Model bakeoff

Auto-tune and a first enable only mark the integration due. `manage.py run_model_bakeoff` runs one due battery. It uses the web database layout: `agora_app` for the deployment owner and the assisted profile, `moab_ro` for staged reads, plus `COMPOSER_API_KEY` and `COMPOSER_MODEL` on `agora-web`. The collector worker does not run the battery. Its login cannot read the owner, and its default database is the dummy connection. Tune columns are written by `agora_app` only.

jungleSTEM's running services are updated by Render's GitHub integration. Those deploys restart `agora-web`, `agora-collector`, and `agora-relay`. They do not run `tools/render/release.py`, and web's `migrate --check` does not apply schema. This deployment does not have a separate bakeoff cron. After the migration below, the web process runs one tune a minute after gunicorn loads (`apps/moab/bakeoff_loop.py`). Two workers share the command's advisory lock, so one battery runs at a time. The loop uses the composer settings and the staged reader already on that web process.

### Operator command

Hold the `agora-web` deploy of a commit until the migration job for that same commit has succeeded. The job runs from the release artifact on `agora-migration-base`, as `agora_migrate`. `DATABASE_URL` on that base is the `agora_migrate` login. Do not run the job on `agora-web`, and do not run it as `agora_app`. `agora_app` cannot apply the schema.

Run this from a clean checkout of the release branch, with that branch's tip equal to the release commit on origin, and with the Render API key for this workspace. A detached checkout stops before any deploy:

```sh
RENDER_API_KEY=... python3 tools/render/verify_handoff.py
```

That command is the whole handoff. It deploys the checkout's commit to `agora-migration-base`. Cron deploys cannot pin a commit, so the command points the base at this branch, waits until the build is live, and checks the built commit. The base's build writes `RENDER_GIT_COMMIT` to `.migration-build-sha`. The one-off job then inherits that build and the base's `DATABASE_URL`. Its start command is the same one Release Agora runs (`tools/render/release.py`):

```sh
test "$(cat .migration-build-sha)" = '<release sha>' && python manage.py migrate_agora
```

The test fails closed when the artifact is a different commit, before `migrate_agora`. The job takes the migration lock, applies the migrations (including 0019 and 0020), and checks the grants.

Deploy that same commit to `agora-web` only after the job succeeds, and only when this commit already contains the commit `agora-web` is serving. Web pre-deploy and the web start command run `migrate --check --database agora_app`. That check does not apply migrations. It passes once 0019 and 0020 are applied, and gunicorn starts the loop with `COMPOSER_API_KEY`, `COMPOSER_MODEL`, and `MOAB_RO_DATABASE_URL` already on `agora-web`. The command then starts a one-off on that web service: `python manage.py verify_deployed_tunes`. The one-off uses the deployed composer settings and the staged reader. It enables one disabled integration that has never been tuned and already has its credentials stored, then runs that battery. It also presses Auto-tune for Plaid and for Home Assistant and runs those batteries. Square is that first enable only when no other never-tuned row is ready.

When the release commit does not contain the live web commit, the command does not deploy `agora-web`, because that would replace the live site with an older commit. It copies the web service's composer settings and staged reader onto a temporary cron named `agora-tune-verify`, runs the same tune command there, and deletes that cron. The copied values are not printed.

Each result is a line starting with `HANDOFF_RESULT`. Those lines are the score records: winner, applied, and the candidate passes, stability, richness, relevance, and cost. The command does not invent a winner. It reads them from the current job only. Service-wide logs are not evidence. It prints every result line before it exits. A succeeded job is incomplete evidence, and the command exits non-zero, when the first-enable line or the Plaid or Home Assistant line is missing. A non-zero exit also means an entry did not apply a winner; the lines already printed are the measurement. If `agora-migration-base` is missing, the command stops and names that cron and the `agora_migrate` `DATABASE_URL` it needs. If `agora-web` is missing a composer setting or `MOAB_RO_DATABASE_URL`, it names that setting and does not start the tune.

Render's GitHub integration does not run this command. Do not add a bakeoff cron. Release Agora deploys the migration base, runs the migration job, and only then deploys web. This command is that order for the GitHub path, plus the tune.

A winner is stored only when a candidate records an assisted pass and the row is still the request that run claimed. That completion clears the manual override only when nobody saved a different choice after the request. An older completion leaves a newer Auto-tune queued. When the guarded write matches no row, that run is superseded: the scores are reported with applied false, and the winner is not applied. An all-refusal keeps the previous selection and leaves the scores on the row. Cost for a candidate is the cost on that generation's usage record.

## jungleSTEM collector reconciliation

After the updated migration base is deployed, run this command as a one-off job on that base.

```sh
python manage.py reconcile_junglestem_moab
```

The command uses existing integration settings first and fills missing identity settings from the
job environment. Supply the non-secret `PLAID_ITEM_ID` (the item returned by Plaid Accounts Get)
and `SQUARE_LOCATION_IDS` (a comma-separated list of authorized Square location IDs) if the
rows do not already have them. QuickBooks uses `QBO_REALM_ID` and Render uses `RENDER_OWNER_ID`.
Fresh seed uses the same bindings and also accepts these settings via `--integration-settings`.
An existing account or site binding is preserved. Grafana's token is the gate. Reconcile
clears a project allow-list, including the old nine airport groups and any Influx bucket
such as `stemcell-moab-prism`, and drops leftover `INFLUX_*` settings. Folders the token
can list are staged, including GrafanaCloud and PRISM Dashboards. Seed does not rewrite
an existing row; reconcile does. Influx is not read. Airport identity on a staged Grafana
fact is the folder title, or an explicit airport label when Grafana sent one.

### Collector declaration conformance

The collector measures staged currents and capture admission counts in housekeeping. It runs when the deployed declaration content changes and every 24 hours. The catalog's raw payload shapes come from the December 31 staged-current inventory for #788. Expected-sparse projection fields state a minimum presence. The initial minima use half the observed non-null sample share for the best evidenced input path. A shape path observed with a non-null value is monitored for complete disappearance. A failed or empty sample cannot prove recovery.

The collector writes flag measurements to `collector_conformance_flag` and reports open and pending issue counts in its housekeeping health log. The detector measures absence and collapse. It cannot determine whether a present field has the intended meaning. A unique, fully observed casing-only substitution is a correction. All other findings require a decision. The marker hands the issue to the factory queue or owner under that rule.

To enable issue filing, provision `COLLECTOR_CONFORMANCE_GITHUB_TOKEN` only on `agora-collector` with Issues write on `junglestem/stemcell-agora`. The worker sends declaration paths, aggregate counts and sampling context. Source payload values and record identifiers stay in the database. Flags and re-measurements persist before filing, and a conforming re-measurement closes a filed issue.
