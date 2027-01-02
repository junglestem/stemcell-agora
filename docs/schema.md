# Schema

**Summary**: Entity map and field-level dictionary for the consolidated Agora codebase. Django models and migrations are authoritative (STD-DOC-11).

**Sources**: [Installed apps](../config/settings.py), [database router](../config/db_router.py), model definitions under `apps/`, and the migrations, including [the shared SQL schema](../apps/commondata/migrations/0001_structures.sql). [Wiki operating rules](schema/README.md).

**Last updated**: 2026-12-29

---

The map covers all 73 active Django models, the generated Django group-permission join, and the SQL-only application tables. The standalone [kernel spike](../spikes/kernel_s0/README.md) has its own settings and schema. Client deployments omit the [intake app](../config/client_settings.py). The swapped-out Django `auth.User` has no table here. `django_migrations` is Django's migration ledger.

## Entity relationships

Diagrams use model labels prefixed with the Django app label and SQL names for tables without a model. Edges name the referencing field or column tuple. Dashed lines mark non-identifying relationships. Labels marked “logical” describe an application reference without a database foreign key. Entities referenced across sections repeat as needed.

### Identity, tenancy and access

```mermaid
erDiagram
  accounts_User |o..o{ access_AuditEntry : "actor_id"
  tenancy_Tenant |o..o{ access_AuditEntry : "actor_tenant_id"
  tenancy_OrgNode |o..o{ access_AuditEntry : "node_id"
  accounts_User |o..o{ access_AuditEntry : "target_user_id"
  tenancy_Tenant |o..o{ access_AuditEntry : "tenant_id"
  tenant_department |o..o{ access_Grant : "department_tenant_id, department_code"
  accounts_User |o..o{ access_Grant : "granted_by_id"
  tenancy_OrgNode ||..o{ access_Grant : "node_id"
  tenancy_OrgNode |o..o{ access_Grant : "node_id, department_tenant_id"
  accounts_User ||..o{ access_Grant : "user_id"
  tenancy_Tenant ||..o{ accounts_Membership : "tenant_id"
  accounts_User ||..o{ accounts_Membership : "user_id"
  accounts_User ||..o{ accounts_ResetCode : "user_id"
  auth_Permission ||..o{ auth_Group_permissions : "permission_id"
  auth_Group ||..o{ auth_Group_permissions : "group_id"
  contenttypes_ContentType ||..o{ auth_Permission : "content_type_id"
  tenancy_Tenant ||..o| core_LogoTheme : "tenant_id"
  tenancy_Tenant ||..o| core_TenantLogo : "tenant_id"
  tenancy_OrgNode |o..o| locations_Location : "node_id"
  tenancy_Tenant ||..o{ locations_Location : "tenant_id"
  tenancy_OrgNode |o..o{ tenancy_OrgNode : "parent_id"
  tenancy_Tenant ||..o{ tenancy_OrgNode : "tenant_id"
  tenancy_Tenant ||..o{ tenancy_TenantSettingVersion : "tenant_id"
  access_AuditEntry {
    bigint id PK
    uuid actor_id FK
    uuid actor_tenant_id FK
    uuid node_id FK
    uuid target_user_id FK
    uuid tenant_id FK
  }
  access_Grant {
    bigint id PK
    uuid granted_by_id FK
    uuid node_id FK
    uuid user_id FK
    uuid department_tenant_id FK
    text department_code FK
  }
  accounts_Membership {
    bigint id PK
    uuid tenant_id FK
    uuid user_id FK
  }
  accounts_ResetCode {
    bigint id PK
    uuid user_id FK
  }
  accounts_User {
    uuid id PK
  }
  auth_Group {
    integer id PK
  }
  auth_Group_permissions {
    bigint id PK
    integer group_id FK
    integer permission_id FK
  }
  auth_Permission {
    integer id PK
    integer content_type_id FK
  }
  contenttypes_ContentType {
    integer id PK
  }
  core_LoginAttempt {
    bigint id PK
  }
  core_LogoTheme {
    bigint id PK
    uuid tenant_id FK
  }
  core_TenantLogo {
    bigint id PK
    uuid tenant_id FK
  }
  locations_Location {
    uuid id PK
    uuid node_id FK
    uuid tenant_id FK
  }
  sessions_Session {
    varchar session_key PK
  }
  tenancy_OrgNode {
    uuid id PK
    uuid parent_id FK
    uuid tenant_id FK
  }
  tenancy_Tenant {
    uuid id PK
  }
  tenancy_TenantSettingVersion {
    bigint id PK
    uuid tenant_id FK
  }
```

### OIDC and emergency access

```mermaid
erDiagram
  oauth2_provider_Application |o..o{ oauth2_provider_AccessToken : "application_id"
  oauth2_provider_IDToken |o..o| oauth2_provider_AccessToken : "id_token_id"
  oauth2_provider_RefreshToken |o..o| oauth2_provider_AccessToken : "source_refresh_token_id"
  accounts_User |o..o{ oauth2_provider_AccessToken : "user_id"
  accounts_User |o..o{ oauth2_provider_Application : "user_id"
  accounts_User |o..o{ oauth2_provider_DeviceGrant : "user_id"
  oauth2_provider_Application ||..o{ oauth2_provider_Grant : "application_id"
  accounts_User ||..o{ oauth2_provider_Grant : "user_id"
  oauth2_provider_Application |o..o{ oauth2_provider_IDToken : "application_id"
  accounts_User |o..o{ oauth2_provider_IDToken : "user_id"
  oauth2_provider_AccessToken |o..o| oauth2_provider_RefreshToken : "access_token_id"
  oauth2_provider_Application ||..o{ oauth2_provider_RefreshToken : "application_id"
  accounts_User ||..o{ oauth2_provider_RefreshToken : "user_id"
  oauth2_provider_Application ||..o| oidc_ClientProfile : "application_id"
  breakglass_BreakGlassAccount {
    bigint id PK
  }
  breakglass_BreakGlassEvent {
    bigint id PK
  }
  oauth2_provider_AccessToken {
    bigint id PK
    bigint application_id FK
    uuid user_id FK
    bigint source_refresh_token_id FK
    bigint id_token_id FK
  }
  oauth2_provider_Application {
    bigint id PK
    uuid user_id FK
  }
  oauth2_provider_DeviceGrant {
    bigint id PK
    uuid user_id FK
  }
  oauth2_provider_Grant {
    bigint id PK
    bigint application_id FK
    uuid user_id FK
  }
  oauth2_provider_IDToken {
    bigint id PK
    bigint application_id FK
    uuid user_id FK
  }
  oauth2_provider_RefreshToken {
    bigint id PK
    bigint access_token_id FK
    bigint application_id FK
    uuid user_id FK
  }
  oidc_ClientProfile {
    bigint id PK
    bigint application_id FK
  }
```

### Operations and engines

```mermaid
erDiagram
  accounts_User |o..o{ logs_LogEntry : "actor_id"
  tenancy_OrgNode |o..o{ logs_LogEntry : "node_id"
  tenancy_Tenant ||..o{ logs_LogEntry : "tenant_id"
  tenancy_OrgNode ||..o{ notifications_NotificationEvent : "node_id"
  tenancy_Tenant ||..o{ notifications_NotificationEvent : "tenant_id"
  tenancy_OrgNode ||..o{ notifications_NotificationOptIn : "node_id"
  accounts_User ||..o{ notifications_NotificationOptIn : "user_id"
  accounts_User |o..o{ rules_DecisionDefinition : "publisher_id"
  tenancy_Tenant ||..o{ units_Container : "tenant_id"
  units_Unit ||..o{ units_Container : "unit_id"
  units_Container |o..o{ units_Pattern : "container_id"
  units_Unit ||..o{ units_Pattern : "unit_id"
  tenancy_Tenant ||..o{ units_Unit : "tenant_id"
  workflow_ProcessInstance ||..o{ workflow_AdvanceReceipt : "instance_id"
  accounts_User |o..o{ workflow_ProcessDefinition : "publisher_id"
  workflow_ProcessDefinition ||..o{ workflow_ProcessInstance : "definition_id"
  tenancy_OrgNode ||..o{ workflow_ProcessInstance : "org_node_id"
  logs_LogEntry {
    bigint id PK
    uuid actor_id FK
    uuid node_id FK
    uuid tenant_id FK
  }
  notifications_NotificationEvent {
    bigint id PK
    uuid node_id FK
    uuid tenant_id FK
  }
  notifications_NotificationOptIn {
    bigint id PK
    uuid node_id FK
    uuid user_id FK
  }
  outbox_OutboxMessage {
    bigint id PK
  }
  rules_DecisionDefinition {
    bigint id PK
    uuid publisher_id FK
  }
  units_Container {
    bigint id PK
    uuid tenant_id FK
    bigint unit_id FK
  }
  units_Pattern {
    bigint id PK
    bigint container_id FK
    bigint unit_id FK
  }
  units_Unit {
    bigint id PK
    uuid tenant_id FK
  }
  workflow_AdvanceReceipt {
    bigint id PK
    uuid instance_id FK
  }
  workflow_ProcessDefinition {
    bigint id PK
    uuid publisher_id FK
  }
  workflow_ProcessInstance {
    uuid id PK
    bigint definition_id FK
    uuid org_node_id FK
  }
```

### Client intake

```mermaid
erDiagram
  intake_ClientRecord ||..o{ intake_DepartmentChoice : "record_id"
  intake_ClientRecord ||..o{ intake_IntegrationChoice : "record_id"
  intake_ClientRecord ||..o{ intake_MutationReceipt : "record_id"
  intake_IntegrationChoice ||..o{ intake_Question : "integration_id"
  intake_ClientRecord ||..o{ intake_WorkflowDocument : "record_id"
  intake_ClientRecord {
    uuid id PK
  }
  intake_DepartmentChoice {
    uuid id PK
    uuid record_id FK
  }
  intake_IntegrationChoice {
    uuid id PK
    uuid record_id FK
  }
  intake_MutationReceipt {
    uuid id PK
    uuid record_id FK
  }
  intake_Question {
    uuid id PK
    uuid integration_id FK
  }
  intake_RateHit {
    uuid id PK
  }
  intake_WorkflowDocument {
    bigint id PK
    uuid record_id FK
  }
```

### Moab analytics and shell

```mermaid
erDiagram
  moab_Document ||..o{ moab_DocumentTable : "document_id"
  moab_Pin |o..o| moab_PinnedViewShare : "pin_id (logical)"
  moab_AnswerVote {
    bigint id PK
  }
  moab_BoardState {
    bigint id PK
  }
  moab_ChessGame {
    bigint id PK
  }
  moab_Document {
    bigint id PK
  }
  moab_DocumentTable {
    bigint id PK
    bigint document_id FK
  }
  moab_Pin {
    bigint id PK
  }
  moab_PinnedViewShare {
    bigint pin_id PK
  }
  moab_Player {
    bigint id PK
  }
  moab_QueryHistory {
    bigint id PK
  }
  moab_SavedBoardState {
    bigint id PK
  }
  moab_ScoreEvent {
    bigint id PK
  }
  moab_SelectedContext {
    bigint id PK
  }
  moab_SelectedPolicyVersion {
    bigint id PK
  }
  moab_Standing {
    bigint id PK
  }
  moab_UserPreference {
    bigint id PK
  }
  moab_local_access_kiosksetting {
    bigint id PK
  }
```

### Canopy registry and control

```mermaid
erDiagram
  canopy_registry_ControlEndpoint ||..o{ canopy_registry_ControlCommand : "device_id, endpoint_key"
  canopy_registry_ControlCommand |o..o{ canopy_registry_ControlCommandAudit : "command_id (logical)"
  canopy_registry_Device ||..o{ canopy_registry_ControlEndpoint : "device_id"
  canopy_registry_DeviceType ||..o{ canopy_registry_Device : "device_type_id"
  canopy_registry_Gateway ||..o{ canopy_registry_Device : "gateway_id"
  canopy_registry_Device ||--o| canopy_registry_DeviceCredential : "device_id"
  locations_Location ||..o{ canopy_registry_Gateway : "location_id"
  canopy_registry_DeviceType ||..o{ canopy_registry_Metric : "device_type_id"
  canopy_registry_NotificationTarget ||..o{ canopy_registry_NotificationRoute : "target_id"
  canopy_registry_TwinThreshold ||..o{ canopy_registry_NotificationRoute : "threshold_id"
  tenancy_Tenant ||..o{ canopy_registry_NotificationTarget : "tenant_id"
  canopy_registry_Device ||..o{ canopy_registry_Sensor : "device_id"
  canopy_registry_Twin |o..o{ canopy_registry_Sensor : "twin_id"
  locations_Location ||..o{ canopy_registry_Twin : "location_id"
  canopy_registry_Metric ||..o{ canopy_registry_TwinThreshold : "metric_id"
  canopy_registry_Twin ||..o{ canopy_registry_TwinThreshold : "twin_id"
  canopy_registry_Device ||..o{ canopy_registry_WebhookSource : "device_id"
  canopy_registry_ControlCommand {
    uuid id PK
    bigint device_id FK
    text endpoint_key FK
  }
  canopy_registry_ControlCommandAudit {
    bigint id PK
  }
  canopy_registry_ControlEndpoint {
    bigint id PK
    bigint device_id FK
  }
  canopy_registry_Device {
    bigint id PK
    bigint device_type_id FK
    bigint gateway_id FK
  }
  canopy_registry_DeviceCredential {
    bigint device_id PK, FK
  }
  canopy_registry_DeviceType {
    bigint id PK
  }
  canopy_registry_Gateway {
    bigint id PK
    uuid location_id FK
  }
  canopy_registry_GeneratedDashboard {
    bigint id PK
  }
  canopy_registry_Metric {
    bigint id PK
    bigint device_type_id FK
  }
  canopy_registry_NotificationRoute {
    bigint id PK
    bigint threshold_id FK
    bigint target_id FK
  }
  canopy_registry_NotificationTarget {
    bigint id PK
    uuid tenant_id FK
  }
  canopy_registry_Sensor {
    bigint id PK
    bigint device_id FK
    bigint twin_id FK
  }
  canopy_registry_Twin {
    bigint id PK
    uuid location_id FK
  }
  canopy_registry_TwinThreshold {
    bigint id PK
    bigint twin_id FK
    bigint metric_id FK
  }
  canopy_registry_WebhookSource {
    bigint id PK
    bigint device_id FK
  }
```

### Shared collector and facts

```mermaid
erDiagram
  collector_integration ||--o| collector_capture_stat : "integration_key"
  facts_endpoint ||--o{ collector_compression_credit : "endpoint_id"
  collector_integration ||..o{ collector_compression_credit : "integration_key"
  collector_integration ||--o{ collector_credential : "integration_key"
  tenancy_OrgNode |o..o{ collector_integration : "org_node_id, department_tenant_id"
  tenant_department |o..o{ collector_integration : "department_tenant_id, department_code"
  tenancy_OrgNode ||..o{ collector_integration : "org_node_id"
  collector_integration ||..o{ collector_run : "integration_key"
  collector_integration ||..o{ collector_schedule_revision : "integration_key"
  collector_integration ||--o| collector_secret_oauth_token : "integration_key"
  collector_integration ||--o| collector_state : "integration_key"
  facts_fact |o..o| facts_endpoint : "id, latest_settled_fact_id, latest_fact_state"
  collector_integration ||..o{ facts_endpoint : "integration_key"
  tenancy_OrgNode ||..o{ facts_endpoint : "org_node_id"
  facts_endpoint ||..o{ facts_fact : "endpoint_id"
  facts_fact |o..o{ facts_record_current : "endpoint_id, fact_id, fact_state"
  facts_endpoint ||--o{ facts_record_current : "endpoint_id"
  canopy_registry_Device ||--o| registry_device_seen : "device_id"
  canopy_registry_Sensor |o..o| telemetry_measurement : "sensor_id (logical)"
  canopy_registry_Twin |o..o{ telemetry_measurement : "twin_id (logical)"
  tenancy_Tenant ||--o{ tenant_department : "tenant_id"
  collector_capture_stat {
    text integration_key PK, FK
  }
  collector_compression_credit {
    text integration_key FK
    bigint endpoint_id PK, FK
    timestamptz effective_at PK
  }
  collector_credential {
    text integration_key PK, FK
    text name PK
  }
  collector_integration {
    text integration_key PK
    uuid org_node_id FK
    uuid department_tenant_id FK
    text department_code FK
  }
  collector_run {
    bigint id PK
    text integration_key FK
  }
  collector_schedule_revision {
    bigint id PK
    text integration_key FK
  }
  collector_secret_oauth_token {
    text integration_key PK, FK
  }
  collector_snapshot_schedule {
    boolean singleton PK
  }
  collector_state {
    text integration_key PK, FK
  }
  composer_model {
    text model_id PK
  }
  facts_endpoint {
    bigint id PK, FK
    text integration_key FK
    uuid org_node_id FK
    bigint latest_settled_fact_id FK
    text latest_fact_state FK
  }
  facts_fact {
    bigint id PK
    bigint endpoint_id FK
  }
  facts_record_current {
    bigint endpoint_id PK, FK
    text source_record PK
    bigint fact_id FK
    text fact_state FK
  }
  registry_device_seen {
    bigint device_id PK, FK
  }
  telemetry_measurement {
    bigint sensor_id PK
    varchar metric PK
    timestamptz ts PK
  }
  tenant_department {
    uuid tenant_id PK, FK
    text code PK
  }
```

## Identity, tenancy and access

Field names follow Django. A different physical column is shown in parentheses. SQL-only entries use column names. The first type is PostgreSQL storage. An “ORM type” qualifier shows a different model declaration. Database constraints come from the migrated schema. Defaults labeled “ORM” apply at the model layer. Blank is Django input validation and null is database storage.

### `access_auditentry` (`access.AuditEntry`)

Append-only.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `at` | timestamptz, ORM default `now` |  |
| `action` | varchar(40) |  |
| `actor_email` | varchar(254), blank |  |
| `target_email` | varchar(254), blank |  |
| `role` | varchar(60), blank |  |
| `module` | varchar(40), blank |  |
| `before` | jsonb, null |  |
| `after` | jsonb, null |  |
| `detail` | jsonb, blank, ORM default `dict` |  |
| `actor` (`actor_id`) | uuid, null | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |
| `actor_tenant` (`actor_tenant_id`) | uuid, null | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |
| `node` (`node_id`) | uuid, null | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. |
| `target_user` (`target_user_id`) | uuid, null | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |
| `tenant` (`tenant_id`) | uuid, null | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

### `access_grant` (`access.Grant`)

(user, org node, role).

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `role` | varchar(60) |  |
| `created_at` | timestamptz, ORM default `now` |  |
| `granted_by` (`granted_by_id`) | uuid, null | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |
| `node` (`node_id`) | uuid | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. Composite FK (node_id, department_tenant_id) → `tenancy_orgnode(id, tenant_id)`. |
| `user` (`user_id`) | uuid | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |
| `department_tenant_id` | uuid, null | Composite FK (department_tenant_id, department_code) → `tenant_department(tenant_id, code)`. Composite FK (node_id, department_tenant_id) → `tenancy_orgnode(id, tenant_id)`. SQL-only column maintained by the department grant trigger. |
| `department_code` | text, null, DB default ` CASE     WHEN ((role)::text ~~ 'department.%'::text) THEN split_part((role)::text, '.'::text, 2)     ELSE NULL::text END` | Composite FK (department_tenant_id, department_code) → `tenant_department(tenant_id, code)`. SQL-only column maintained by the department grant trigger. |

- `UNIQUE (user_id, node_id, role)`
- Partial unique index `(user_id, node_id, department_code) WHERE (department_code IS NOT NULL)`

### `accounts_membership` (`accounts.Membership`)

A user's place in a tenant.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `is_active` | boolean, ORM default `True` |  |
| `created_at` | timestamptz | Set on creation. |
| `ended_at` | timestamptz, null |  |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |
| `user` (`user_id`) | uuid | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |

- `UNIQUE (user_id, tenant_id)`

### `accounts_resetcode` (`accounts.ResetCode`)

A one-time password-reset code issued to an app's login screen (docs/consumer-contract.md section 9).

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `audience` | varchar(40) |  |
| `code_hash` | varchar(64) |  |
| `created_at` | timestamptz | Set on creation. |
| `expires_at` | timestamptz |  |
| `attempts` | smallint, ORM default `0` |  |
| `used_at` | timestamptz, null |  |
| `user` (`user_id`) | uuid | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |

- `CHECK ((attempts >= 0))`

### `accounts_user` (`accounts.User`)

| Field | Type | Meaning |
|---|---|---|
| `password` | varchar(128) |  |
| `last_login` | timestamptz, null |  |
| `id` | uuid, PK, ORM default `uuid4` |  |
| `email` | varchar(254), unique |  |
| `name` | varchar(200) |  |
| `is_active` | boolean, ORM default `True` |  |
| `created_at` | timestamptz | Set on creation. |

- `CHECK (((email)::text = lower((email)::text)))`

### `auth_group` (`auth.Group`)

Groups are a generic way of categorizing users to apply permissions, or some other label, to those users.

| Field | Type | Meaning |
|---|---|---|
| `id` | integer, PK, generated identity |  |
| `name` | varchar(150), unique |  |
| `permissions` | many-to-many | `auth.Permission` via `auth_group_permissions`. |

### `auth_group_permissions` (`auth.Group_permissions`)

Implicit join for `auth.Group.permissions`, which relates groups and permissions many-to-many.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity, ORM type integer |  |
| `group` (`group_id`) | integer | ORM → `auth.Group.id` (CASCADE). FK → `auth_group(id)`. |
| `permission` (`permission_id`) | integer | ORM → `auth.Permission.id` (CASCADE). FK → `auth_permission(id)`. |

- `UNIQUE (group_id, permission_id)`

### `auth_permission` (`auth.Permission`)

The permissions system provides a way to assign permissions to specific users and groups of users.

| Field | Type | Meaning |
|---|---|---|
| `id` | integer, PK, generated identity |  |
| `name` | varchar(255) |  |
| `content_type` (`content_type_id`) | integer | ORM → `contenttypes.ContentType.id` (CASCADE). FK → `django_content_type(id)`. |
| `codename` | varchar(100) |  |

- `UNIQUE (content_type_id, codename)`

### `django_content_type` (`contenttypes.ContentType`)

| Field | Type | Meaning |
|---|---|---|
| `id` | integer, PK, generated identity |  |
| `app_label` | varchar(100) |  |
| `model` | varchar(100) |  |

- `UNIQUE (app_label, model)`

### `core_loginattempt` (`core.LoginAttempt`)

One failed sign-in.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `scope` | varchar(20) |  |
| `key_hash` | varchar(64) |  |
| `at` | timestamptz | Set on creation. |

### `core_logotheme` (`core.LogoTheme`)

One generated accent family for a tenant, from that tenant's logo.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `primary` | varchar(7) |  |
| `light` | jsonb |  |
| `dark` | jsonb |  |
| `updated_at` | timestamptz | Updated on model save. |
| `tenant` (`tenant_id`) | uuid, unique | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

### `core_tenantlogo` (`core.TenantLogo`)

The tenant’s supplied PNGs.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `content` | bytea, ORM default `bytes` |  |
| `updated_at` | timestamptz | Updated on model save. |
| `tenant` (`tenant_id`) | uuid, unique | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |
| `dark_content` | bytea, ORM default `bytes` |  |

### `locations_location` (`locations.Location`)

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `kind` | varchar(20) | Choices: `production_site`, `facility`, `customer_site`, `client_site`. |
| `name` | varchar(200) |  |
| `address_line1` | varchar(200) |  |
| `address_line2` | varchar(200), blank |  |
| `city` | varchar(100) |  |
| `region` | varchar(100), blank |  |
| `postal_code` | varchar(20), blank |  |
| `country` | varchar(2) |  |
| `timezone` | varchar(64) |  |
| `contacts` | jsonb, blank, ORM default `list` |  |
| `external_refs` | jsonb, blank, ORM default `dict` |  |
| `archived_at` | timestamptz, null |  |
| `created_at` | timestamptz | Set on creation. |
| `updated_at` | timestamptz | Updated on model save. |
| `node` (`node_id`) | uuid, unique, null | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

- `CHECK (((NOT ((name)::text = ''::text)) AND (NOT ((address_line1)::text = ''::text)) AND (NOT ((city)::text = ''::text)) AND (NOT ((timezone)::text = ''::text)) AND ((country)::text ~ '^[A-Z]{2}$'::text)))`
- `CHECK (((((kind)::text = 'customer_site'::text) AND (node_id IS NULL)) OR ((NOT ((kind)::text = 'customer_site'::text)) AND (node_id IS NOT NULL))))`

### `django_session` (`sessions.Session`)

Django provides full support for anonymous sessions.

| Field | Type | Meaning |
|---|---|---|
| `session_key` | varchar(40), PK |  |
| `session_data` | text |  |
| `expire_date` | timestamptz |  |

### `tenancy_orgnode` (`tenancy.OrgNode`)

A node of the org tree (owner permissions model, stemcell-agora#48).

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `kind` | varchar(10) | Choices: `corporate`, `company`, `site`. |
| `name` | varchar(200) |  |
| `is_active` | boolean, ORM default `True` |  |
| `created_at` | timestamptz | Set on creation. |
| `parent` (`parent_id`) | uuid, null | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

- `CHECK (((((kind)::text = 'corporate'::text) AND (parent_id IS NULL)) OR (((kind)::text = ANY ((ARRAY['company'::character varying, 'site'::character varying])::text[])) AND (parent_id IS NOT NULL))))`
- `UNIQUE (tenant_id, name)`
- `UNIQUE (id, tenant_id)`
- Partial unique index `(tenant_id) WHERE (parent_id IS NULL)`

### `tenancy_tenant` (`tenancy.Tenant`)

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `slug` | varchar(40), unique |  |
| `name` | varchar(200) |  |
| `is_active` | boolean, ORM default `True` |  |
| `created_at` | timestamptz | Set on creation. |
| `smart_board_deleted_version` | integer, DB default `0` |  |
| `theme` | varchar(32), DB default `'junglestem'::character varying`, ORM default `'junglestem'` |  |

- `CHECK ((smart_board_deleted_version >= 0))`

### `tenancy_tenantsettingversion` (`tenancy.TenantSettingVersion`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `key` | varchar(64) |  |
| `version` | integer |  |
| `text` | text |  |
| `edited_by` | uuid, null |  |
| `created_at` | timestamptz | Set on creation. |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

- `UNIQUE (tenant_id, key, version)`
- `CHECK ((version >= 0))`

## OIDC and emergency access

### `breakglass_breakglassaccount` (`breakglass.BreakGlassAccount`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `username` | varchar(40), unique, ORM default `'breakglass'` |  |
| `password` | varchar(128) |  |
| `created_at` | timestamptz | Set on creation. |
| `last_used_at` | timestamptz, null |  |
| `last_rotated_at` | timestamptz | Set on creation. |
| `rotation_required` | boolean, ORM default `False` |  |

### `breakglass_breakglassevent` (`breakglass.BreakGlassEvent`)

Every use, logged.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `at` | timestamptz | Set on creation. |
| `kind` | varchar(30) |  |
| `ip` | varchar(64), blank |  |
| `user_agent` | varchar(200), blank |  |
| `detail` | jsonb, blank, ORM default `dict` |  |

### `oauth2_provider_accesstoken` (`oauth2_provider.AccessToken`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `token` | text |  |
| `expires` | timestamptz |  |
| `scope` | text, blank |  |
| `application` (`application_id`) | bigint, null | ORM → `oauth2_provider.Application.id` (CASCADE). FK → `oauth2_provider_application(id)`. |
| `user` (`user_id`) | uuid, null | ORM → `accounts.User.id` (CASCADE). FK → `accounts_user(id)`. |
| `created` | timestamptz | Set on creation. |
| `updated` | timestamptz | Updated on model save. |
| `source_refresh_token` (`source_refresh_token_id`) | bigint, unique, null | ORM → `oauth2_provider.RefreshToken.id` (SET_NULL). FK → `oauth2_provider_refreshtoken(id)`. |
| `id_token` (`id_token_id`) | bigint, unique, null | ORM → `oauth2_provider.IDToken.id` (CASCADE). FK → `oauth2_provider_idtoken(id)`. |
| `token_checksum` | varchar(64), unique |  |
| `resource` | jsonb, blank, ORM default `list` |  |

### `oauth2_provider_application` (`oauth2_provider.Application`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `client_id` | varchar(255), unique, ORM default `generate_client_id` |  |
| `redirect_uris` | text, blank | Allowed URIs list, space separated |
| `client_type` | varchar(32) | Choices: `confidential`, `public`. |
| `authorization_grant_type` | varchar(44) | Choices: `authorization-code`, `urn:ietf:params:oauth:grant-type:device_code`, `implicit`, `password`, `client-credentials`, `openid-hybrid`. |
| `client_secret` | varchar(255), blank, ORM default `generate_client_secret` | Client secret for authentication |
| `name` | varchar(255), blank |  |
| `user` (`user_id`) | uuid, null | ORM → `accounts.User.id` (CASCADE). FK → `accounts_user(id)`. |
| `skip_authorization` | boolean, ORM default `False` |  |
| `created` | timestamptz | Set on creation. |
| `updated` | timestamptz | Updated on model save. |
| `algorithm` | varchar(5), blank, ORM default `''` | Choices: ``, `RS256`, `HS256`. |
| `post_logout_redirect_uris` | text, blank, ORM default `''` | Allowed Post Logout URIs list, space separated |
| `hash_client_secret` | boolean, ORM default `True` |  |
| `allowed_origins` | text, blank, ORM default `''` | Allowed origins list to enable CORS, space separated |
| `registration_source` | varchar(32), ORM default `AbstractApplication.RegistrationSource.MANUAL` | How this application was registered (manual, DCR per RFC 7591, or CIMD) Choices: `manual`, `dcr`, `cimd`. |
| `cimd_expires_at` | timestamptz, null, ORM default `None` | When the cached Client ID Metadata Document should be re-fetched |

### `oauth2_provider_devicegrant` (`oauth2_provider.DeviceGrant`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `device_code` | varchar(100), unique |  |
| `user_code` | varchar(100) |  |
| `scope` | text, blank |  |
| `interval` | integer, ORM default `5` |  |
| `expires` | timestamptz |  |
| `status` | varchar(64), blank, ORM default `'authorization-pending'` | Choices: `authorized`, `authorization-pending`, `expired`, `denied`. |
| `client_id` | varchar(100) |  |
| `last_checked` | timestamptz | Updated on model save. |
| `user` (`user_id`) | uuid, null | ORM → `accounts.User.id` (CASCADE). FK → `accounts_user(id)`. |

### `oauth2_provider_grant` (`oauth2_provider.Grant`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `code` | varchar(255), unique |  |
| `expires` | timestamptz |  |
| `redirect_uri` | text |  |
| `scope` | text, blank |  |
| `application` (`application_id`) | bigint | ORM → `oauth2_provider.Application.id` (CASCADE). FK → `oauth2_provider_application(id)`. |
| `user` (`user_id`) | uuid | ORM → `accounts.User.id` (CASCADE). FK → `accounts_user(id)`. |
| `created` | timestamptz | Set on creation. |
| `updated` | timestamptz | Updated on model save. |
| `code_challenge` | varchar(128), blank, ORM default `''` |  |
| `code_challenge_method` | varchar(10), blank, ORM default `''` | Choices: `plain`, `S256`. |
| `nonce` | varchar(255), blank, ORM default `''` |  |
| `claims` | text, blank |  |
| `resource` | jsonb, blank, ORM default `list` |  |

### `oauth2_provider_idtoken` (`oauth2_provider.IDToken`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `jti` | uuid, unique, ORM default `uuid4` |  |
| `expires` | timestamptz |  |
| `scope` | text, blank |  |
| `created` | timestamptz | Set on creation. |
| `updated` | timestamptz | Updated on model save. |
| `application` (`application_id`) | bigint, null | ORM → `oauth2_provider.Application.id` (CASCADE). FK → `oauth2_provider_application(id)`. |
| `user` (`user_id`) | uuid, null | ORM → `accounts.User.id` (CASCADE). FK → `accounts_user(id)`. |

### `oauth2_provider_refreshtoken` (`oauth2_provider.RefreshToken`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `token` | text |  |
| `access_token` (`access_token_id`) | bigint, unique, null | ORM → `oauth2_provider.AccessToken.id` (SET_NULL). FK → `oauth2_provider_accesstoken(id)`. |
| `application` (`application_id`) | bigint | ORM → `oauth2_provider.Application.id` (CASCADE). FK → `oauth2_provider_application(id)`. |
| `user` (`user_id`) | uuid | ORM → `accounts.User.id` (CASCADE). FK → `accounts_user(id)`. |
| `created` | timestamptz | Set on creation. |
| `updated` | timestamptz | Updated on model save. |
| `revoked` | timestamptz, null |  |
| `token_family` | uuid, null |  |
| `token_checksum` | varchar(64) |  |
| `resource` | jsonb, blank, ORM default `list` |  |

- `UNIQUE (token_checksum, revoked)`

### `oidc_clientprofile` (`oidc.ClientProfile`)

What Agora knows about a registered OAuth client beyond DOT's Application: which module's roles it is issued (its audience), what kind it is, and which scopes it may ever ask for.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `kind` | varchar(10) | Choices: `web`, `sync`, `login`. |
| `audience` | varchar(40) |  |
| `scopes` | varchar(200) |  |
| `application` (`application_id`) | bigint, unique | ORM → `oauth2_provider.Application.id` (PROTECT). FK → `oauth2_provider_application(id)`. |

## Operations and engines

### `logs_logentry` (`logs.LogEntry`)

One line of the in-system log: a status change, a notification, a sign-off or a similar system event (owner ruling on #48, Dec 9, 2026).

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `at` | timestamptz, ORM default `now` |  |
| `kind` | varchar(20) | Choices: `status_change`, `notification`, `signoff`, `system`. |
| `summary` | varchar(300) |  |
| `subject` | varchar(200), blank |  |
| `actor_email` | varchar(254), blank |  |
| `detail` | jsonb, blank, ORM default `dict` |  |
| `actor` (`actor_id`) | uuid, null | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |
| `node` (`node_id`) | uuid, null | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

### `notifications_notificationevent` (`notifications.NotificationEvent`)

One event Agora raised for a site.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `event_type` | varchar(40) | Choices: `order_updated`, `order_shipped`, `order_backlogged`, `order_complete`, `order_confirmed`, `shipping_commitment_missed`, `low_inventory`, `integration_health`. |
| `title` | varchar(200) |  |
| `subtitle` | varchar(200), blank |  |
| `description` | text, blank |  |
| `detail_lines` | jsonb, blank, ORM default `list` |  |
| `raised_at` | timestamptz, ORM default `now` |  |
| `cleared_at` | timestamptz, null |  |
| `node` (`node_id`) | uuid | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

### `notifications_notificationoptin` (`notifications.NotificationOptIn`)

One opt-in: this user wants this type of business event from this site.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `event_type` | varchar(40) | Choices: `order_updated`, `order_shipped`, `order_backlogged`, `order_complete`, `order_confirmed`, `shipping_commitment_missed`, `low_inventory`. |
| `enabled` | boolean, ORM default `True` |  |
| `updated_at` | timestamptz | Updated on model save. |
| `node` (`node_id`) | uuid | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. |
| `user` (`user_id`) | uuid | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |

- `UNIQUE (user_id, node_id, event_type)`

### `outbox_outboxmessage` (`outbox.OutboxMessage`)

A transactional email waiting to go (invites, password resets, break-glass alerts).

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `kind` | varchar(40), blank |  |
| `to_email` | varchar(254) |  |
| `subject` | varchar(200) |  |
| `body` | text |  |
| `created_at` | timestamptz | Set on creation. |
| `sent_at` | timestamptz, null |  |
| `failed_at` | timestamptz, null |  |
| `attempts` | smallint, ORM default `0` |  |
| `next_attempt_at` | timestamptz | Set on creation. |
| `last_error` | varchar(300), blank |  |
| `html_body` | text, blank, ORM default `''` |  |
| `qr_url` | text, blank, ORM default `''` |  |

- `CHECK ((attempts >= 0))`

### `rules_decisiondefinition` (`rules.DecisionDefinition`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `key` | varchar(100) |  |
| `version` | integer |  |
| `jdm` | text |  |
| `content_hash` | varchar(64) |  |
| `status` | varchar(12), ORM default `'draft'` | Choices: `draft`, `published`, `superseded`. |
| `created_at` | timestamptz, ORM default `now` |  |
| `updated_at` | timestamptz, ORM default `now` |  |
| `published_at` | timestamptz, null |  |
| `publisher` (`publisher_id`) | uuid, null | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |

- `CHECK (((content_hash)::text = encode(sha256(convert_to(jdm, 'UTF8'::name)), 'hex'::text)))`
- `CHECK (((key)::text ~ '^[a-z][a-z0-9_.-]{0,99}$'::text))`
- `UNIQUE (key, version)`
- `CHECK ((((status)::text = 'draft'::text) OR ((publisher_id IS NOT NULL) AND (published_at IS NOT NULL))))`
- `CHECK (((status)::text = ANY ((ARRAY['draft'::character varying, 'published'::character varying, 'superseded'::character varying])::text[])))`
- `CHECK ((version >= 1))`
- `CHECK ((version >= 0))`

### `units_container` (`units.Container`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `code` | varchar(32) |  |
| `name` | varchar(64) |  |
| `default_amount` | numeric(18,6) |  |
| `active` | boolean, ORM default `True` |  |
| `created_at` | timestamptz, ORM default `now` |  |
| `updated_at` | timestamptz, ORM default `now` |  |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |
| `unit` (`unit_id`) | bigint | ORM → `units.Unit.id` (PROTECT). FK → `units_unit(id)`. |

- `UNIQUE (tenant_id, code)`
- `CHECK ((default_amount >= (0)::numeric))`

### `units_pattern` (`units.Pattern`)

The format of one (context, unit[, container]). `context` is a free code naming where a quantity is entered or shown ("default", "fill", "threshold", "total"); a later module adds its own by authoring rows.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `context` | varchar(32) |  |
| `int_digits` | smallint |  |
| `scale` | smallint |  |
| `step` | numeric(18,6) |  |
| `min_value` | numeric(18,6) |  |
| `max_value` | numeric(18,6), null |  |
| `grouping` | boolean, ORM default `False` |  |
| `created_at` | timestamptz, ORM default `now` |  |
| `updated_at` | timestamptz, ORM default `now` |  |
| `container` (`container_id`) | bigint, null | ORM → `units.Container.id` (PROTECT). FK → `units_container(id)`. |
| `unit` (`unit_id`) | bigint | ORM → `units.Unit.id` (PROTECT). FK → `units_unit(id)`. |

- `CHECK ((int_digits >= 0))`
- `CHECK (((int_digits >= 1) AND (int_digits <= 12)))`
- `CHECK (((max_value IS NULL) OR (max_value >= min_value)))`
- `CHECK ((min_value >= (0)::numeric))`
- `CHECK ((scale >= 0))`
- `CHECK ((scale <= 6))`
- `CHECK ((step > (0)::numeric))`
- Partial unique index `(context, unit_id, container_id) WHERE (container_id IS NOT NULL)`
- Partial unique index `(context, unit_id) WHERE (container_id IS NULL)`

### `units_unit` (`units.Unit`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `code` | varchar(16) |  |
| `name` | varchar(64) |  |
| `name_plural` | varchar(64) |  |
| `symbol` | varchar(16) |  |
| `active` | boolean, ORM default `True` |  |
| `created_at` | timestamptz, ORM default `now` |  |
| `updated_at` | timestamptz, ORM default `now` |  |
| `tenant` (`tenant_id`) | uuid | ORM → `tenancy.Tenant.id` (PROTECT). FK → `tenancy_tenant(id)`. |

- `UNIQUE (tenant_id, code)`

### `workflow_advancereceipt` (`workflow.AdvanceReceipt`)

The recorded outcome of an idempotent advance, written in the advance's own transaction.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `scope` | varchar(16) |  |
| `key` | varchar(200) |  |
| `request_hash` | varchar(64) |  |
| `outcome` | jsonb |  |
| `created_at` | timestamptz, ORM default `now` |  |
| `instance` (`instance_id`) | uuid | ORM → `workflow.ProcessInstance.id` (PROTECT). FK → `workflow_processinstance(id)`. |

- `UNIQUE (scope, key)`

### `workflow_processdefinition` (`workflow.ProcessDefinition`)

One version of one BPMN process.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `key` | varchar(100) |  |
| `version` | integer |  |
| `process_id` | varchar(200) |  |
| `bpmn_xml` | text |  |
| `content_hash` | varchar(64) |  |
| `form_specs` | jsonb, blank, ORM default `dict` |  |
| `status` | varchar(12), ORM default `'draft'` | Choices: `draft`, `published`, `superseded`. |
| `created_at` | timestamptz, ORM default `now` |  |
| `published_at` | timestamptz, null |  |
| `publisher` (`publisher_id`) | uuid, null | ORM → `accounts.User.id` (PROTECT). FK → `accounts_user(id)`. |

- `CHECK (((content_hash)::text = encode(sha256(convert_to(bpmn_xml, 'UTF8'::name)), 'hex'::text)))`
- `UNIQUE (key, version)`
- `CHECK ((((status)::text = 'draft'::text) OR ((published_at IS NOT NULL) AND (NOT ((process_id)::text = ''::text)) AND (NOT (bpmn_xml = ''::text)))))`
- `CHECK ((version >= 1))`
- `CHECK ((version >= 0))`

### `workflow_processinstance` (`workflow.ProcessInstance`)

One running (or finished) process, pinned to a definition version at start. `state` is the serialized engine state (SpiffWorkflow 1.5 serializer, JSON text).

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `business_key` | varchar(200) |  |
| `state` | text |  |
| `pins` | jsonb, blank, ORM default `dict` |  |
| `formulation_pin` | jsonb, null |  |
| `version` | integer, ORM default `0` |  |
| `next_wake_at` | timestamptz, null |  |
| `status` | varchar(16), ORM default `'running'` | Choices: `running`, `waiting`, `needs_attention`, `completed`, `cancelled`. |
| `created_at` | timestamptz, ORM default `now` |  |
| `updated_at` | timestamptz, ORM default `now` |  |
| `definition` (`definition_id`) | bigint | ORM → `workflow.ProcessDefinition.id` (PROTECT). FK → `workflow_processdefinition(id)`. |
| `org_node` (`org_node_id`) | uuid | ORM → `tenancy.OrgNode.id` (PROTECT). FK → `tenancy_orgnode(id)`. |

- `CHECK ((version >= 0))`
- Partial unique index `(business_key) WHERE ((status)::text = ANY ((ARRAY['running'::character varying, 'waiting'::character varying, 'needs_attention'::character varying])::text[]))`

## Client intake

### `intake_clientrecord` (`intake.ClientRecord`)

One living client intake.

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `organization_name` | varchar(200), blank |  |
| `contact_name` | varchar(200), blank |  |
| `contact_email` | varchar(254), blank |  |
| `source` | varchar(16) | Choices: `self_serve`, `owner`, `julia`. |
| `start_key` | varchar(64), unique, null |  |
| `vapi_call_id` | varchar(200), unique, null |  |
| `token` | varchar(43), unique |  |
| `revision` | integer, ORM default `1` |  |
| `created_at` | timestamptz, ORM default `now` |  |
| `updated_at` | timestamptz | Updated on model save. |
| `archived_at` | timestamptz, null |  |
| `last_exported_at` | timestamptz, null |  |
| `contact_phone` | varchar(40), blank |  |
| `company_website_url` | varchar(2048), blank |  |
| `calendly_event_uri` | text, blank, ORM default `''` |  |
| `calendly_invitee_uri` | text, blank, ORM default `''` |  |
| `consultation_join_url` | varchar(2048), blank, ORM default `''` |  |
| `consultation_start_at` | timestamptz, null |  |
| `department_snapshot` | jsonb, ORM default `list` |  |

- `CHECK ((revision >= 0))`
- `CHECK (((source)::text = ANY ((ARRAY['self_serve'::character varying, 'owner'::character varying, 'julia'::character varying])::text[])))`

### `intake_departmentchoice` (`intake.DepartmentChoice`)

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `code` | varchar(32) |  |
| `name` | varchar(80) |  |
| `builtin` | boolean, ORM default `False` |  |
| `position` | integer, ORM default `0` |  |
| `record` (`record_id`) | uuid | ORM → `intake.ClientRecord.id` (CASCADE). FK → `intake_clientrecord(id)`. |

- `UNIQUE (record_id, code)`
- `CHECK (("position" >= 0))`

### `intake_integrationchoice` (`intake.IntegrationChoice`)

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `registry_key` | varchar(64), blank |  |
| `write_in_name` | varchar(80), blank |  |
| `label_snapshot` | varchar(200) |  |
| `position` | integer, ORM default `0` |  |
| `record` (`record_id`) | uuid | ORM → `intake.ClientRecord.id` (CASCADE). FK → `intake_clientrecord(id)`. |

- `CHECK (((NOT ((registry_key)::text = ''::text)) OR (NOT ((write_in_name)::text = ''::text))))`
- `CHECK (("position" >= 0))`
- Partial unique index `(record_id, registry_key) WHERE (NOT ((registry_key)::text = ''::text))`

### `intake_mutationreceipt` (`intake.MutationReceipt`)

One client mutation id per record, so a retry after a lost response does not add twice.

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `key` | varchar(80) |  |
| `record` (`record_id`) | uuid | ORM → `intake.ClientRecord.id` (CASCADE). FK → `intake_clientrecord(id)`. |

- `UNIQUE (record_id, key)`

### `intake_question` (`intake.Question`)

A client-authored question.

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `position` | integer, ORM default `0` |  |
| `prompt` | varchar(500), blank |  |
| `desired_response` | text, blank |  |
| `created_at` | timestamptz, ORM default `now` |  |
| `updated_at` | timestamptz | Updated on model save. |
| `integration` (`integration_id`) | uuid | ORM → `intake.IntegrationChoice.id` (CASCADE). FK → `intake_integrationchoice(id)`. |

- `CHECK (("position" >= 0))`

### `intake_ratehit` (`intake.RateHit`)

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK, ORM default `uuid4` |  |
| `scope` | varchar(32) |  |
| `key_hash` | varchar(64) |  |
| `at` | timestamptz, ORM default `now` |  |

### `intake_workflowdocument` (`intake.WorkflowDocument`)

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `name` | varchar(200) |  |
| `size_bytes` | bigint |  |
| `content` | bytea |  |
| `record` (`record_id`) | uuid | ORM → `intake.ClientRecord.id` (CASCADE). FK → `intake_clientrecord(id)`. |
| `logo_mode` | varchar(5), blank | Choices: `light`, `dark`. |

- `CHECK ((size_bytes >= 0))`
- Partial unique index `(record_id, logo_mode) WHERE (NOT ((logo_mode)::text = ''::text))`

## Moab analytics and shell

### `moab_local.shell_answervote` (`moab.AnswerVote`)

One viewer's vote on one Analytics answer.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `owner_sub` | varchar(64) | Agora user subject (logical reference, stored as a string). |
| `answer_key` | varchar(64) |  |
| `vote` | varchar(4), blank, ORM default `''` |  |
| `updated_at` | timestamptz | Updated on model save. |
| `categories` | jsonb, blank, ORM default `list` |  |
| `explanation` | text, blank, ORM default `''` |  |
| `history` | jsonb, blank, ORM default `list` |  |
| `interaction` | varchar(64), blank, ORM default `''` |  |
| `binding` | jsonb, blank, ORM default `dict` |  |
| `changed_at` | timestamptz, null |  |

- `UNIQUE (owner_sub, answer_key)`

### `moab_local.leaderboard_boardstate` (`moab.BoardState`)

The one row (pk=1): when this deployment's board was last published.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `published_on` | date, null | the date of the published board: the day of the last refresh (the board is always today's, #450) |
| `published_at` | timestamptz, null |  |

### `moab_local.shell_chessgame` (`moab.ChessGame`)

A networked chess game between two users of this deployment (#370; the Chess cartridge's "Vs Player").

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `challenger_sub` | varchar(64) | Agora user subject (logical reference, stored as a string). |
| `opponent_sub` | varchar(64) | Agora user subject (logical reference, stored as a string). |
| `challenger_color` | varchar(1) | Choices: `w`, `b`. |
| `state` | varchar(10), ORM default `'pending'` |  |
| `result` | varchar(5), blank, ORM default `''` |  |
| `reason` | varchar(12), blank, ORM default `''` |  |
| `moves` | jsonb, ORM default `list` |  |
| `draw_offer` | varchar(64), blank, ORM default `''` |  |
| `created_at` | timestamptz | Set on creation. |
| `active_at` | timestamptz |  |
| `finished_at` | timestamptz, null |  |

### `moab_local.documents_document` (`moab.Document`)

A file a person uploaded (#321): their own data source.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `owner_sub` | varchar(64) | Agora user subject (logical reference, stored as a string). |
| `name` | varchar(200) | the file's name as uploaded (display only, never a path) |
| `extension` | varchar(8) |  |
| `size_bytes` | bigint |  |
| `content` | bytea | the stored copy of the upload |
| `notes` | jsonb, blank, ORM default `list` | what staging left out or changed (a cut table, an unreadable part), said to the person on upload and to the model in the schema notes |
| `created_at` | timestamptz | Set on creation. |

- `CHECK ((size_bytes >= 0))`

### `moab_local.documents_documenttable` (`moab.DocumentTable`)

One staged table of a document: a sheet, a SQLite table, a JSON record list, or the `passage` table of a text document.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `position` | smallint |  |
| `name` | varchar(40) | the entity's name in the schema (lowercase letters and underscores) |
| `label` | varchar(200), blank | the sheet, table or section as the file names it |
| `columns` | jsonb, ORM default `list` | [{name, type, label}] in file order; the type is a schema type |
| `rows` | jsonb, ORM default `list` | [{column name: value}]: integers, decimal STRINGS, ISO dates, booleans and text, as the schema's types say |
| `row_count` | integer, ORM default `0` |  |
| `truncated` | boolean, ORM default `False` | the file had more rows than are staged |
| `document` (`document_id`) | bigint | ORM → `moab.Document.id` (CASCADE). FK → `moab_local.documents_document(id)`. |

- `CHECK (("position" >= 0))`
- `CHECK ((row_count >= 0))`
- `UNIQUE (document_id, name)`

### `moab_local.shell_pin` (`moab.Pin`)

A pinned view (#126): a saved QUESTION, never a saved answer.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `title` | varchar(120) |  |
| `lang` | text, blank |  |
| `curated` | boolean, ORM default `False` |  |
| `owner_sub` | varchar(64), blank, ORM default `''` | the owner's Agora `sub` Agora user subject (logical reference, stored as a string). |
| `created_at` | timestamptz | Set on creation. |
| `kind` | varchar(12), ORM default `'view'` | Choices: `view`, `board`, `integration`, `template`. |
| `sources` | jsonb, blank, ORM default `list` | The data-source selection set the question was asked under (integration keys); empty for a view asked of the composer |
| `spec` | jsonb, blank, ORM default `dict` | A view's durable query spec: {v, entities, refs, plan}. No scope, no values |
| `spec_key` | varchar(64), blank | The interpretation the view was served from (its eviction is what 'no longer resolves' reads) |
| `claimed` | boolean, ORM default `True` | The view rests on a model's claim (proposed, cached or matched), so the claim gate judges it on every open; False: the resolver proved it |
| `question` | text, blank | The wording the view was asked in: what the claim gate judges the spec against on every open |
| `board_id` | varchar(200), blank | A board pin's board id as the Canopy registry publishes it; never a URL |
| `template_key` | varchar(64), blank, ORM default `''` | Stable id of a dashboard template across versions; empty on a personal pin |
| `version` | integer, ORM default `0` | Template revision, counting up from 1 the way a policy version does; 0 on a personal pin |
| `binding` | varchar(8), blank, ORM default `''` | exact: the saved queries stay bound; open: the dataset is chosen when the template is loaded |
| `audience` | jsonb, blank, ORM default `list` | Org node ids that may load this template. Empty on a personal pin |
| `retired` | boolean, ORM default `False` |  |

- `CHECK ((version >= 0))`
- Partial unique index `(owner_sub, board_id) WHERE ((NOT ((board_id)::text = ''::text)) AND (NOT ((owner_sub)::text = ''::text)))`
- Partial unique index `(owner_sub, spec_key) WHERE ((NOT ((spec_key)::text = ''::text)) AND (NOT ((owner_sub)::text = ''::text)))`
- Partial unique index `(template_key, version) WHERE (NOT ((template_key)::text = ''::text))`

### `moab_pinnedviewshare` (`moab.PinnedViewShare`)

Share state on the audit connection, keyed by the pin's id across the database boundary.

| Field | Type | Meaning |
|---|---|---|
| `pin_id` | bigint, PK | Shared pin. Logical reference to `moab_local.shell_pin.id`. |
| `token` | varchar(43), unique, null |  |

### `moab_local.leaderboard_player` (`moab.Player`)

One row per profile that plays: the display attributes of a `sub`. `tag` is the gamer tag (empty: none, the board falls back to `initials`); `tag_key` is its case-folded form, unique per deployment (null while there is no tag). `initials` is derived from the account name when a score is recorded or the tag is set; the name itself is never kept.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `sub` | varchar(64), unique | The player's Agora `sub`: the permanent key; the tag hangs off it Agora user subject (logical reference, stored as a string). |
| `tag` | varchar(12), blank, ORM default `''` |  |
| `tag_key` | varchar(12), unique, null | the tag, case-folded: no two players share a tag in one deployment |
| `initials` | varchar(3), blank, ORM default `''` | the arcade initials shown when there is no tag |
| `updated_at` | timestamptz, ORM default `now` |  |

### `moab_local.shell_queryhistory` (`moab.QueryHistory`)

The most recent submitted questions for one viewer and source, oldest first.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `owner_sub` | varchar(64) | Agora user subject (logical reference, stored as a string). |
| `source` | varchar(64) |  |
| `questions` | jsonb, ORM default `list` |  |

- `UNIQUE (owner_sub, source)`

### `moab_local.shell_boardstate` (`moab.SavedBoardState`)

A board's state for one user (#362, WS10): what the person has done to the board they are looking at, kept so it survives a reload and follows the saved view.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `owner_sub` | varchar(64) | Agora user subject (logical reference, stored as a string). |
| `key` | varchar(64) |  |
| `params` | jsonb, blank, ORM default `dict` |  |
| `layout` | jsonb, blank, ORM default `list` |  |
| `updated_at` | timestamptz | Updated on model save. |

- `UNIQUE (owner_sub, key)`

### `moab_local.leaderboard_scoreevent` (`moab.ScoreEvent`)

One finished game: who, which game, the final score, the result (win or loss where the game has one), when.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `sub` | varchar(64), blank, ORM default `''` | the player's Agora `sub`; empty for a public-board (demo) entry Agora user subject (logical reference, stored as a string). |
| `initials` | varchar(3), blank, ORM default `''` | a demo entry's arcade initials (no account behind them); empty for an account's score |
| `game` | varchar(32) |  |
| `score` | bigint |  |
| `result` | varchar(4), blank, ORM default `''` | empty for a game with no win or loss Choices: `win`, `loss`. |
| `run` | uuid, unique | the client's id for this finished game: a retried post is the same event |
| `recorded_at` | timestamptz, ORM default `now` |  |

- `CHECK ((score >= 0))`
- `CHECK (((NOT ((sub)::text = ''::text)) OR (NOT ((initials)::text = ''::text))))`

### `moab_local.shell_selectedcontext` (`moab.SelectedContext`)

The Analytics sources one viewer last left selected.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `owner_sub` | varchar(64), unique | Agora user subject (logical reference, stored as a string). |
| `sources` | jsonb, ORM default `list` |  |
| `revision` | bigint, ORM default `0` |  |

### `moab_local.shell_selectedpolicyversion` (`moab.SelectedPolicyVersion`)

The Smart Board policy revision one viewer last chose.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `owner_sub` | varchar(64), unique | Agora user subject (logical reference, stored as a string). |
| `version` | integer |  |

- `CHECK ((version >= 0))`

### `moab_local.leaderboard_standing` (`moab.Standing`)

The published board of one game: a row per ranked player.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `game` | varchar(32) |  |
| `rank` | smallint |  |
| `name` | varchar(12) |  |
| `score` | bigint |  |
| `sub` | varchar(64), blank, ORM default `''` | Agora user subject (logical reference, stored as a string). |

- `CHECK ((rank >= 0))`
- `CHECK ((score >= 0))`
- `UNIQUE (game, rank)`

### `moab_local.shell_userpreference` (`moab.UserPreference`)

One preferences record per user (#53): the shell state that follows the user across sessions and devices. `values` holds only the preferences the user has actually set, keyed by name (the vocabulary and each value's shape live in `services.PREFERENCES`), so a new shell preference is a registry entry, not a migration, and "unset" is simply an absent key (the client then keeps its own default).

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `user_sub` | varchar(64), unique, null |  |
| `values` | jsonb, ORM default `dict` |  |
| `updated_at` | timestamptz | Updated on model save. |

### `moab_local.access_kiosksetting` (`SQL`)

Compatibility table retained for the old login door during rollout. The KioskSetting model was removed from Django state in [Moab migration 0006](../apps/moab/migrations/0006_delete_kiosksetting.py).

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `enabled` | boolean |  |
| `changed_by_sub` | varchar(64) | Agora user subject (logical reference, stored as a string). |
| `changed_at` | timestamptz |  |

## Canopy registry and control

### `control_command` (`canopy_registry.ControlCommand`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | uuid, PK |  |
| `device_id` | bigint | Composite FK (device_id, endpoint_key) → `control_endpoint(device_id, endpoint_key)`. |
| `endpoint_key` | text, ORM type varchar(64) | Composite FK (device_id, endpoint_key) → `control_endpoint(device_id, endpoint_key)`. |
| `actor_sub` | text |  |
| `topic` | text |  |
| `parameters` | jsonb |  |
| `pre_state_snapshot` | jsonb |  |
| `reason` | text |  |
| `status` | text, DB default `'draft'::text`, ORM type varchar(32), ORM default `'draft'` |  |
| `created_at` | timestamptz, DB default `now()` |  |
| `expires_at` | timestamptz, DB default `(now() + '00:15:00'::interval)` |  |
| `published_at` | timestamptz, null |  |
| `cancelled_at` | timestamptz, null |  |
| `dispatched_at` | timestamptz, null |  |
| `broker_acked_at` | timestamptz, null |  |
| `device_acked_at` | timestamptz, null |  |
| `last_error_class` | text, null |  |
| `retry_count` | integer, DB default `0`, ORM default `0` |  |

- `CHECK (((expires_at > created_at) AND (expires_at <= (created_at + '00:15:00'::interval))))`
- `CHECK ((retry_count >= 0))`
- `CHECK (((topic ~~ 'canopy/cmd/%'::text) AND (topic !~ '[+#]'::text)))`

### `control_command_audit` (`canopy_registry.ControlCommandAudit`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `command_id` | uuid | Audited command. Logical reference to `control_command.id`. |
| `event` | text, ORM type varchar(32) |  |
| `occurred_at` | timestamptz, DB default `now()` | Set on creation. |
| `actor_sub` | text, null |  |
| `authority_snapshot` | jsonb, DB default `'{}'::jsonb`, ORM default `dict` |  |
| `target_snapshot` | jsonb, DB default `'{}'::jsonb`, ORM default `dict` |  |
| `command_snapshot` | jsonb, DB default `'{}'::jsonb`, ORM default `dict` |  |
| `outcome` | jsonb, DB default `'{}'::jsonb`, ORM default `dict` |  |
| `error_class` | text, null |  |

- `CHECK ((event = ANY (ARRAY['drafted'::text, 'cancelled'::text, 'denied'::text, 'published'::text, 'dispatched'::text, 'broker_acked'::text, 'device_acked'::text, 'failed'::text, 'timeout'::text])))`

### `control_endpoint` (`canopy_registry.ControlEndpoint`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `device` (`device_id`) | bigint | ORM → `canopy_registry.Device.id` (PROTECT). FK → `registry_device(id)`. |
| `endpoint_key` | text, ORM type varchar(64) |  |
| `parameter_schema` | jsonb |  |
| `topic_template` | text, DB default `'canopy/cmd/{identifier}/{endpoint_slug}'::text`, ORM type varchar(255), ORM default `'canopy/cmd/{identifier}/{endpoint_slug}'` |  |
| `active` | boolean, DB default `false`, ORM default `False` |  |
| `min_tier` | text, ORM type varchar(32) |  |
| `step_up_required` | boolean, DB default `false`, ORM default `False` |  |
| `ack_timeout_seconds` | integer |  |

- `CHECK ((ack_timeout_seconds > 0))`
- `UNIQUE (device_id, endpoint_key)`
- `CHECK ((min_tier = ANY (ARRAY['tenant_admin'::text, 'tenant_owner'::text])))`

### `registry_device` (`canopy_registry.Device`)

One enrolled device. Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `device_type` (`device_type_id`) | bigint | ORM → `canopy_registry.DeviceType.id` (PROTECT). FK → `registry_device_type(id)`. |
| `gateway` (`gateway_id`) | bigint | ORM → `canopy_registry.Gateway.id` (PROTECT). FK → `registry_gateway(id)`. |
| `identifier` | text, unique, ORM type varchar(64) |  |
| `control_enabled` | boolean, DB default `false`, ORM default `False` |  |
| `name` | text, DB default `''::text`, ORM type varchar(120), blank, ORM default `''` |  |
| `transport` | text, DB default `'mqtt'::text`, ORM type varchar(16), ORM default `'mqtt'` |  |
| `offline_timeout_minutes` | integer, null |  |
| `active` | boolean, DB default `true`, ORM default `True` |  |

- `CHECK (((offline_timeout_minutes IS NULL) OR (offline_timeout_minutes >= 1)))`
- `CHECK ((transport = ANY (ARRAY['mqtt'::text, 'webhook'::text])))`

### `registry_device_credential` (`canopy_registry.DeviceCredential`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `device` (`device_id`) | bigint, PK | ORM → `canopy_registry.Device.id` (PROTECT). FK → `registry_device(id)`. |
| `credential_digest` | text |  |

### `registry_device_type` (`canopy_registry.DeviceType`)

A device family. Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `key` | text, unique, ORM type varchar(64) |  |
| `label` | text, ORM type varchar(120) |  |
| `role` | text, DB default `'gateway_sensor'::text`, ORM type varchar(16), ORM default `'gateway_sensor'` |  |
| `default_transport` | text, DB default `'mqtt'::text`, ORM type varchar(16), ORM default `'mqtt'` |  |
| `offline_timeout_minutes` | integer, DB default `15`, ORM default `15` |  |
| `topic_template` | text, DB default `'canopy/dev/{identifier}/#'::text`, ORM type varchar(255), ORM default `'canopy/dev/{identifier}/#'` |  |
| `active` | boolean, DB default `true`, ORM default `True` |  |

- `CHECK ((role = ANY (ARRAY['gateway'::text, 'sensor'::text, 'gateway_sensor'::text])))`
- `CHECK ((offline_timeout_minutes >= 1))`
- `CHECK ((default_transport = ANY (ARRAY['mqtt'::text, 'webhook'::text])))`

### `registry_gateway` (`canopy_registry.Gateway`)

Registry gateway plus the Minew inventory columns the management table shows. ``identifier`` stays the registry key. Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `location` (`location_id`) | uuid | ORM → `locations.Location.id` (PROTECT). FK → `locations_location(id)`. |
| `identifier` | text, unique, ORM type varchar(64) |  |
| `hostname` | text, DB default `''::text`, blank, ORM default `''` |  |
| `zone` | text, DB default `''::text`, blank, ORM default `''` |  |
| `name` | text, DB default `''::text`, blank, ORM default `''` |  |
| `last_seen_at` | text, DB default `''::text`, blank, ORM default `''` |  |
| `active` | boolean, DB default `true`, ORM default `True` |  |
| `offline_timeout_minutes` | integer, DB default `15`, ORM default `15` |  |
| `status_publish_topic` | text, DB default `''::text`, blank, ORM default `''` |  |

- `CHECK (((offline_timeout_minutes >= 1) AND (offline_timeout_minutes <= 720)))`
- Partial unique index `(hostname) WHERE (hostname <> ''::text)`

### `canopy_local.canopy_generated_dashboard` (`canopy_registry.GeneratedDashboard`)

Canopy-local ledger of dashboard uids the generator last emitted, so a removed twin becomes a delete tombstone. location_id keeps the tombstone inside the locations the actor can see.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `twin_id` | bigint, unique |  |
| `location_id` | uuid |  |
| `uid` | varchar(64) |  |

### `registry_metric` (`canopy_registry.Metric`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `device_type` (`device_type_id`) | bigint | ORM → `canopy_registry.DeviceType.id` (PROTECT). FK → `registry_device_type(id)`. |
| `key` | text, ORM type varchar(64) |  |
| `unit` | text, ORM type varchar(32) |  |

- `UNIQUE (device_type_id, key)`

### `registry_notification_route` (`canopy_registry.NotificationRoute`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `threshold` (`threshold_id`) | bigint | ORM → `canopy_registry.TwinThreshold.id` (PROTECT). FK → `registry_twin_threshold(id)`. |
| `target` (`target_id`) | bigint | ORM → `canopy_registry.NotificationTarget.id` (PROTECT). FK → `registry_notification_target(id)`. |

- `UNIQUE (threshold_id, target_id)`

### `registry_notification_target` (`canopy_registry.NotificationTarget`)

An alert address owned by one tenant. Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `address` | text, ORM type varchar(200) |  |
| `tenant_id` | uuid | FK → `tenancy_tenant(id)`. |

### `registry_sensor` (`canopy_registry.Sensor`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `device` (`device_id`) | bigint | ORM → `canopy_registry.Device.id` (PROTECT). FK → `registry_device(id)`. |
| `twin` (`twin_id`) | bigint, null | ORM → `canopy_registry.Twin.id` (PROTECT). FK → `registry_twin(id)`. |
| `key` | text, ORM type varchar(64) |  |

- `UNIQUE (device_id, key)`

### `registry_twin` (`canopy_registry.Twin`)

The observed thing. ``label`` is the display name; ``code`` is unique per location when set. Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `location` (`location_id`) | uuid | ORM → `locations.Location.id` (PROTECT). FK → `locations_location(id)`. |
| `label` | text, ORM type varchar(120) |  |
| `code` | text, DB default `''::text`, ORM type varchar(64), blank, ORM default `''` |  |
| `kind` | text, DB default `'generic'::text`, ORM type varchar(64), ORM default `'generic'` |  |
| `description` | text, DB default `''::text`, blank, ORM default `''` |  |
| `active` | boolean, DB default `true`, ORM default `True` |  |

- Partial unique index `(location_id, code) WHERE (code <> ''::text)`

### `registry_twin_threshold` (`canopy_registry.TwinThreshold`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `twin` (`twin_id`) | bigint | ORM → `canopy_registry.Twin.id` (PROTECT). FK → `registry_twin(id)`. |
| `metric` (`metric_id`) | bigint | ORM → `canopy_registry.Metric.id` (PROTECT). FK → `registry_metric(id)`. |
| `lower_bound` | numeric, null, ORM type numeric(18, 6) |  |
| `upper_bound` | numeric, null, ORM type numeric(18, 6) |  |

- `CHECK ((lower_bound <= upper_bound))`
- `UNIQUE (twin_id, metric_id)`

### `registry_webhook_source` (`canopy_registry.WebhookSource`)

Unmanaged Django mapping of a shared SQL table.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `device` (`device_id`) | bigint | ORM → `canopy_registry.Device.id` (PROTECT). FK → `registry_device(id)`. |
| `source_key` | text, unique, ORM type varchar(64) |  |
| `verification_digest` | text |  |

## Shared collector and facts

### `collector_capture_stat` (`SQL`)

Per-fact capture and compression counters.

| Field | Type | Meaning |
|---|---|---|
| `integration_key` | text, PK | FK → `collector_integration(integration_key)` (ON DELETE CASCADE). |
| `measured_at` | timestamptz, null |  |
| `captures` | bigint, null |  |
| `changes` | bigint, null |  |
| `records` | bigint, null |  |
| `history_rows` | bigint, null |  |
| `read_latency_ms` | integer, null |  |
| `read_measured_at` | timestamptz, null |  |
| `dittos` | bigint, null |  |
| `volatile_fields` | bigint, null |  |
| `staged_observations` | bigint, null |  |
| `full_writes` | bigint, DB default `0` |  |
| `stored_dittos` | bigint, DB default `0` |  |
| `skipped_full_writes` | bigint, DB default `0` |  |

- `CHECK ((captures >= 0))`
- `CHECK ((changes >= 0))`
- `CHECK ((dittos >= 0))`
- `CHECK ((full_writes >= 0))`
- `CHECK ((history_rows >= 0))`
- `CHECK ((read_latency_ms >= 0))`
- `CHECK ((records >= 0))`
- `CHECK ((skipped_full_writes >= 0))`
- `CHECK ((staged_observations >= 0))`
- `CHECK ((stored_dittos >= 0))`
- `CHECK ((volatile_fields >= 0))`

### `collector_compression_credit` (`SQL`)

Compression measurements credited to each integration and governing schedule.

| Field | Type | Meaning |
|---|---|---|
| `integration_key` | text | FK → `collector_integration(integration_key)` (ON DELETE CASCADE). |
| `endpoint_id` | bigint, part of PK | FK → `facts_endpoint(id)` (ON DELETE CASCADE). |
| `effective_at` | timestamptz, part of PK |  |
| `credits` | bigint |  |

- `CHECK ((credits >= 0))`
- `PRIMARY KEY (endpoint_id, effective_at)`

### `collector_credential` (`SQL`)

Collector credential record for a partner integration.

| Field | Type | Meaning |
|---|---|---|
| `integration_key` | text, part of PK | FK → `collector_integration(integration_key)` (ON DELETE CASCADE). |
| `name` | text, part of PK |  |
| `ciphertext` | bytea |  |
| `backported` | boolean, DB default `false` |  |

- `PRIMARY KEY (integration_key, name)`

### `collector_capture_state`

Capture bookkeeping lives on a separate row per integration. Settlement and retention check the
generation under a row lock at the end of their fact transaction. Binding and credential changes
increment the generation and clear capture evidence, cursors, and current facts in the same transaction.

| Field | Type | Meaning |
|---|---|---|
| `integration_key` | text, PK | FK → `collector_integration(integration_key)`. |
| `capture_generation` | bigint, DB default `0` | Binding revision checked by in-flight polls and retention. |
| `capture_evidence` | jsonb, DB default `'{}'::jsonb` | Capture binding and per-dataset compression evidence. |
| `capture_credential_digest` | text, null | Digest of the credentials resolved for the poll. |

### `collector_integration` (`SQL`)

Integration registry and capture configuration.

| Field | Type | Meaning |
|---|---|---|
| `integration_key` | text, PK |  |
| `enabled` | boolean, DB default `false` |  |
| `cadence_seconds` | integer, DB default `300` |  |
| `timeout_seconds` | integer, DB default `30` |  |
| `concurrency_limit` | integer, DB default `1` |  |
| `rate_limit_per_minute` | integer, null |  |
| `rbac_domain` | text |  |
| `public` | boolean, DB default `false` |  |
| `org_node_id` | uuid | Composite FK (org_node_id, department_tenant_id) → `tenancy_orgnode(id, tenant_id)`. FK → `tenancy_orgnode(id)`. |
| `target_scope` | jsonb, DB default `'{}'::jsonb` |  |
| `credential_env` | text[], null |  |
| `settings` | jsonb, DB default `'{}'::jsonb` |  |
| `demo_owner_sub` | text, null |  |
| `department_tenant_id` | uuid, null | Composite FK (org_node_id, department_tenant_id) → `tenancy_orgnode(id, tenant_id)`. Composite FK (department_tenant_id, department_code) → `tenant_department(tenant_id, code)`. |
| `department_code` | text, null | Composite FK (department_tenant_id, department_code) → `tenant_department(tenant_id, code)`. |
| `model_override` | text, null | Manual composer model. Unset integrations use `COMPOSER_MODEL`. |
| `tuned_model` | text, null | Legacy selection retained for rollout compatibility. |
| `tune_state` | text, DB default `'never'::text` |  |
| `tuned_at` | timestamptz, null |  |
| `tune_due_at` | timestamptz, null |  |
| `bakeoff` | jsonb, null |  |
| `tune_generation` | bigint, DB default `0` |  |
| `override_generation` | bigint, DB default `0` |  |
| `tune_clear_generation` | bigint, DB default `0` |  |
| `cadence_mode` | text, DB default `'auto'::text` |  |
| `aligned_beat_seconds` | integer, DB default `300` |  |
| `run_order` | integer, DB default `2147483647` |  |
| `request_budget` | integer, DB default `60` |  |

- `CHECK ((aligned_beat_seconds > 0))`
- `CHECK (((bakeoff IS NULL) OR (jsonb_typeof(bakeoff) = 'object'::text)))`
- `CHECK ((cadence_mode = ANY (ARRAY['auto'::text, 'manual'::text])))`
- `CHECK ((cadence_seconds >= 0))`
- `CHECK (((rbac_domain = ANY (ARRAY['operations'::text, 'operational'::text])) OR (NOT public)))`
- `CHECK ((concurrency_limit > 0))`
- `CHECK (((array_position(credential_env, NULL::text) IS NULL) AND (array_to_string(credential_env, ','::text) ~ '^([A-Z_][A-Z0-9_]*(,[A-Z_][A-Z0-9_]*)*)?$'::text)))`
- `CHECK (((model_override IS NULL) OR ((char_length(model_override) >= 1) AND (char_length(model_override) <= 200))))`
- `CHECK ((rate_limit_per_minute > 0))`
- `CHECK ((rbac_domain = ANY (ARRAY['operations'::text, 'finance'::text, 'human_resources'::text, 'customer_service'::text, 'sales_marketing'::text, 'operational'::text, 'financial'::text, 'people'::text])))`
- `CHECK (((request_budget >= 1) AND (request_budget <= 1000000)))`
- `CHECK ((run_order > 0))`
- `CHECK ((jsonb_typeof(settings) = 'object'::text))`
- `CHECK ((timeout_seconds > 0))`
- `CHECK ((tune_state = ANY (ARRAY['never'::text, 'tuning'::text, 'tuned'::text])))`
- `CHECK (((tuned_model IS NULL) OR ((char_length(tuned_model) >= 1) AND (char_length(tuned_model) <= 200))))`

### `collector_run` (`SQL`)

Capture run ledger.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `integration_key` | text | FK → `collector_integration(integration_key)`. |
| `started_at` | timestamptz |  |
| `finished_at` | timestamptz, null |  |
| `outcome` | text, null |  |
| `error_class` | text, null |  |
| `staged_observations` | bigint, null |  |

- `CHECK ((finished_at >= started_at))`
- `CHECK ((outcome = ANY (ARRAY['settled'::text, 'failed'::text, 'skipped'::text])))`
- `CHECK ((staged_observations >= 0))`

### `collector_schedule_revision` (`SQL`)

Integration schedule revision history.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `integration_key` | text | FK → `collector_integration(integration_key)` (ON DELETE CASCADE). |
| `effective_at` | timestamptz |  |
| `mode` | text |  |
| `cadence_seconds` | integer |  |
| `due_at` | timestamptz, null |  |
| `last_fire_mark` | timestamptz, null |  |
| `partial_retries` | integer, DB default `0` |  |
| `server_wait` | boolean, DB default `false` |  |

- `CHECK ((cadence_seconds >= 1))`
- `CHECK ((partial_retries >= 0))`

### `collector_secret.oauth_token` (`SQL`)

Collector-owned OAuth token state for an integration.

| Field | Type | Meaning |
|---|---|---|
| `integration_key` | text, PK | FK → `collector_integration(integration_key)`. |
| `ciphertext` | bytea |  |
| `updated_at` | timestamptz, DB default `now()` |  |

### `collector_snapshot_schedule` (`SQL`)

Capture snapshot schedule.

| Field | Type | Meaning |
|---|---|---|
| `singleton` | boolean, PK, DB default `true` |  |
| `daily` | boolean, DB default `true` |  |
| `weekdays` | smallint[], DB default `ARRAY[(0)::smallint, (1)::smallint, (2)::smallint, (3)::smallint, (4)::smallint, (5)::smallint, (6)::smallint]` |  |
| `anchor_utc` | timestamptz, null |  |
| `zone_name` | text, null |  |
| `next_due` | timestamptz, null |  |
| `revision` | bigint, DB default `0` |  |

- `CHECK (((anchor_utc IS NULL) = (zone_name IS NULL)))`
- `CHECK (singleton)`
- `CHECK (((cardinality(weekdays) > 0) AND (weekdays <@ ARRAY[(0)::smallint, (1)::smallint, (2)::smallint, (3)::smallint, (4)::smallint, (5)::smallint, (6)::smallint])))`

### `collector_state` (`SQL`)

Current scheduler state for each integration.

| Field | Type | Meaning |
|---|---|---|
| `integration_key` | text, PK | FK → `collector_integration(integration_key)`. |
| `due_at` | timestamptz, null |  |
| `cursor` | jsonb, null |  |
| `last_success_at` | timestamptz, null |  |
| `consecutive_failures` | integer, DB default `0` |  |
| `last_error_class` | text, null |  |
| `throttle_streak` | integer, DB default `0` |  |
| `resolved_credential_names` | text[], null |  |
| `partial_retries` | integer, DB default `0` |  |
| `rate_limit` | jsonb, null |  |
| `paced_continuation` | boolean, DB default `false` |  |
| `consecutive_dittos` | integer, DB default `0` |  |
| `last_fire_mark` | timestamptz, null |  |
| `cadence_anchor` | timestamptz, null |  |
| `skipped_full_writes` | bigint, DB default `0` |  |
| `compression_accounted` | timestamptz, null |  |
| `backoff_until` | timestamptz, null |  |

- `CHECK ((consecutive_failures >= 0))`
- `CHECK ((partial_retries >= 0))`
- `CHECK ((skipped_full_writes >= 0))`
- `CHECK ((throttle_streak >= 0))`

### `composer_model` (`SQL`)

Composer model registry.

| Field | Type | Meaning |
|---|---|---|
| `model_id` | text, PK |  |
| `label` | text |  |
| `light_fill` | text |  |
| `light_ink` | text |  |
| `dark_fill` | text |  |
| `dark_ink` | text |  |
| `added_at` | timestamptz, DB default `now()` |  |

- `CHECK ((dark_fill ~ '^#[0-9A-F]{6}$'::text))`
- `CHECK ((dark_ink ~ '^#[0-9A-F]{6}$'::text))`
- `CHECK (((char_length(label) >= 1) AND (char_length(label) <= 80)))`
- `CHECK ((light_fill ~ '^#[0-9A-F]{6}$'::text))`
- `CHECK ((light_ink ~ '^#[0-9A-F]{6}$'::text))`
- `CHECK (((char_length(model_id) >= 1) AND (char_length(model_id) <= 200)))`

### `facts_endpoint` (`SQL`)

Source stream and reference to its latest settled fact.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity | Composite FK (id, latest_settled_fact_id, latest_fact_state) → `facts_fact(endpoint_id, id, state)`. |
| `integration_key` | text | FK → `collector_integration(integration_key)`. |
| `dataset` | text |  |
| `org_node_id` | uuid | FK → `tenancy_orgnode(id)`. |
| `rbac_domain` | text |  |
| `public` | boolean, DB default `false` |  |
| `category` | text |  |
| `history_days` | integer, DB default `30` |  |
| `keep_snapshots` | integer, null |  |
| `latest_settled_fact_id` | bigint, null | Composite FK (id, latest_settled_fact_id, latest_fact_state) → `facts_fact(endpoint_id, id, state)`. |
| `latest_fact_state` | text, null, DB default `'settled'::text` | Composite FK (id, latest_settled_fact_id, latest_fact_state) → `facts_fact(endpoint_id, id, state)`. |

- `CHECK (((rbac_domain = ANY (ARRAY['operations'::text, 'operational'::text])) OR (NOT public)))`
- `CHECK ((history_days > 0))`
- `UNIQUE (integration_key, dataset, org_node_id, rbac_domain)`
- `CHECK ((keep_snapshots > 0))`
- `CHECK ((rbac_domain = ANY (ARRAY['operations'::text, 'finance'::text, 'human_resources'::text, 'customer_service'::text, 'sales_marketing'::text, 'operational'::text, 'financial'::text, 'people'::text])))`

### `facts_fact` (`SQL`)

Capture facts and their settlement state.

| Field | Type | Meaning |
|---|---|---|
| `id` | bigint, PK, generated identity |  |
| `endpoint_id` | bigint | FK → `facts_endpoint(id)`. |
| `source_record` | text |  |
| `source_revision` | text, null |  |
| `observed_at` | timestamptz |  |
| `staged_at` | timestamptz, DB default `now()` |  |
| `state` | text |  |
| `payload` | jsonb, null |  |
| `error_class` | text, null |  |
| `marker` | text, DB default `''::text` |  |
| `clock_fields` | text[], DB default `ARRAY[]::text[]` |  |
| `retained_anchor` | boolean, DB default `false` |  |
| `is_change` | boolean, DB default `true` |  |

- `CHECK ((((state = 'failed'::text) AND (marker = ''::text) AND (payload IS NULL) AND (error_class IS NOT NULL)) OR ((state = 'settled'::text) AND (error_class IS NULL) AND (((marker = ''::text) AND (payload IS NOT NULL)) OR ((marker = ANY (ARRAY['ditto'::text, 'tombstone'::text])) AND (payload IS NULL) AND (cardinality(clock_fields) = 0))))))`
- `UNIQUE (endpoint_id, id, state)`
- `CHECK ((state = ANY (ARRAY['settled'::text, 'failed'::text])))`
- Partial unique index `(endpoint_id, source_record, observed_at) WHERE (source_revision IS NULL)`
- Partial unique index `(endpoint_id, source_record, source_revision) WHERE (source_revision IS NOT NULL)`

### `facts_record_current` (`SQL`)

Current source records keyed by endpoint and source record identity.

| Field | Type | Meaning |
|---|---|---|
| `endpoint_id` | bigint, part of PK | Composite FK (endpoint_id, fact_id, fact_state) → `facts_fact(endpoint_id, id, state)` (ON DELETE CASCADE). FK → `facts_endpoint(id)` (ON DELETE CASCADE). |
| `source_record` | text, part of PK |  |
| `fact_id` | bigint | Composite FK (endpoint_id, fact_id, fact_state) → `facts_fact(endpoint_id, id, state)` (ON DELETE CASCADE). |
| `fact_state` | text, null, DB default `'settled'::text` | Composite FK (endpoint_id, fact_id, fact_state) → `facts_fact(endpoint_id, id, state)` (ON DELETE CASCADE). |
| `payload_hash` | text, null |  |
| `last_seen` | timestamptz, null |  |
| `last_staged_at` | timestamptz, null |  |

- `PRIMARY KEY (endpoint_id, source_record)`

### `registry_device_seen` (`SQL`)

Collector-owned last-seen timestamp per device.

| Field | Type | Meaning |
|---|---|---|
| `device_id` | bigint, PK | FK → `registry_device(id)`. |
| `last_seen_at` | timestamptz |  |

### `telemetry_measurement` (`SQL`)

TimescaleDB hypertable partitioned on `ts` into seven-day chunks. Sensor and twin IDs are logical references.

| Field | Type | Meaning |
|---|---|---|
| `sensor_id` | bigint, part of PK | Sampled sensor. Logical reference to `registry_sensor.id`. |
| `metric` | varchar(64), part of PK |  |
| `ts` | timestamptz, part of PK |  |
| `twin_id` | bigint, null | Observed twin. Logical reference to `registry_twin.id`. |
| `value` | double precision |  |
| `received_at` | timestamptz, DB default `statement_timestamp()` |  |

- `CHECK (((metric)::text <> ''::text))`
- `PRIMARY KEY (sensor_id, metric, ts)`

### `tenant_department` (`SQL`)

Tenant department catalog used for integration scoping.

| Field | Type | Meaning |
|---|---|---|
| `tenant_id` | uuid, part of PK | FK → `tenancy_tenant(id)` (ON DELETE CASCADE). |
| `code` | text, part of PK |  |
| `name` | text |  |

- `CHECK ((code ~ '^[a-z0-9_]{1,32}$'::text))`
- `PRIMARY KEY (tenant_id, code)`

## Model notes

- **Scope and access.** A tenant owns an org tree. A location is attached to a site node. Active membership gates direct grants, and inherited grants are resolved from the tree when read. [RBAC](rbac.md)
- **Emergency access and logs.** Access audit entries and break-glass events are append-only. The operational log has its own retention guard. [Break glass](breakglass.md) and [audit migration](../apps/access/migrations/0002_audit_append_only.py).
- **Decisions and processes.** Published definitions are versioned and protected by database guards. A process instance is pinned to its definition version. Advance receipts capture the committed outcome of an idempotent advance. [Workflow](workflow.md) and [engine execution spec](planning/engines-execution-spec.md).
- **Database boundaries.** The [router](../config/db_router.py) selects the configured runtime connection by app and table. `PinnedViewShare` is on the Agora audit connection and references a Moab pin by ID. String subject IDs in Moab refer to Agora users at the application layer. The SQL migrations provision the shared registry, control and fact relations, including the read views for consumers. The [registry and facts baseline](../apps/commondata/migrations/0001_structures.sql) and [heartbeat view](../apps/commondata/migrations/0022_system_heartbeat.py) define their projections.
- **Storage and model declarations.** Several unmanaged Canopy fields declare a bounded Django type over a PostgreSQL `text` or unconstrained `numeric` column. The generated group-permission join declares an integer ID in runtime metadata over a migrated bigint ID. The dictionary records both sides.
- **Telemetry.** The [telemetry migration](../apps/commondata/migrations/0002_telemetry.py) requires TimescaleDB and creates the measurement hypertable and its twin/metric/time index.

## Floorplan blueprint

**Placeholder — pending the settled Floorplan generation method.** Fill this section once the STEMcell Floorplan trial has established the method required by STD-DOC-11. [Trial definition](https://github.com/junglestem/jstem-devops/blob/main/dashboard/build-brief-2026-11-22.md#tool-trials-after-thanksgiving-before-phase-2) and [STD-DOC-11 adoption record](https://github.com/junglestem/jstem-devops/issues/4).
