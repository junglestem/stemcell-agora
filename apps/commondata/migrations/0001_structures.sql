CREATE SCHEMA operational;
CREATE SCHEMA financial;
CREATE SCHEMA people;
CREATE SCHEMA moab_local;
CREATE SCHEMA canopy_local;
CREATE SCHEMA collector_secret;

CREATE TABLE collector_integration (
    integration_key text PRIMARY KEY,
    enabled boolean NOT NULL DEFAULT false,
    cadence_seconds integer NOT NULL DEFAULT 300 CHECK (cadence_seconds >= 0),
    timeout_seconds integer NOT NULL DEFAULT 30 CHECK (timeout_seconds > 0),
    concurrency_limit integer NOT NULL DEFAULT 1 CHECK (concurrency_limit > 0),
    rate_limit_per_minute integer CHECK (rate_limit_per_minute > 0),
    rbac_domain text NOT NULL CHECK (rbac_domain IN ('operational', 'financial', 'people')),
    public boolean NOT NULL DEFAULT false CHECK (rbac_domain = 'operational' OR NOT public),
    org_node_id uuid NOT NULL REFERENCES tenancy_orgnode,
    target_scope jsonb NOT NULL DEFAULT '{}',
    credential_env text CHECK (credential_env ~ '^[A-Z_][A-Z0-9_]*$')
);
CREATE TABLE collector_state (
    integration_key text PRIMARY KEY REFERENCES collector_integration,
    due_at timestamptz,
    cursor jsonb,
    last_success_at timestamptz,
    consecutive_failures integer NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    last_error_class text
);
CREATE TABLE collector_run (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    integration_key text NOT NULL REFERENCES collector_integration,
    started_at timestamptz NOT NULL,
    finished_at timestamptz CHECK (finished_at >= started_at),
    outcome text CHECK (outcome IN ('settled', 'failed', 'skipped')),
    error_class text
);
CREATE TABLE collector_secret.oauth_token (
    integration_key text PRIMARY KEY REFERENCES collector_integration,
    ciphertext bytea NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE facts_endpoint (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    integration_key text NOT NULL REFERENCES collector_integration,
    dataset text NOT NULL,
    org_node_id uuid NOT NULL REFERENCES tenancy_orgnode,
    rbac_domain text NOT NULL CHECK (rbac_domain IN ('operational', 'financial', 'people')),
    public boolean NOT NULL DEFAULT false CHECK (rbac_domain = 'operational' OR NOT public),
    category text NOT NULL,
    history_days integer NOT NULL DEFAULT 30 CHECK (history_days > 0),
    keep_snapshots integer CHECK (keep_snapshots > 0),
    latest_settled_fact_id bigint,
    latest_fact_state text GENERATED ALWAYS AS ('settled'::text) STORED,
    UNIQUE (integration_key, dataset, org_node_id, rbac_domain)
);
CREATE TABLE facts_fact (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    endpoint_id bigint NOT NULL REFERENCES facts_endpoint,
    source_record text NOT NULL,
    source_revision text,
    observed_at timestamptz NOT NULL,
    staged_at timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL CHECK (state IN ('settled', 'failed')),
    payload jsonb,
    error_class text,
    CHECK ((state = 'settled' AND payload IS NOT NULL AND error_class IS NULL)
        OR (state = 'failed' AND payload IS NULL AND error_class IS NOT NULL)),
    UNIQUE (endpoint_id, id, state)
);
CREATE UNIQUE INDEX facts_fact_revision ON facts_fact (endpoint_id, source_record, source_revision)
    WHERE source_revision IS NOT NULL;
CREATE UNIQUE INDEX facts_fact_observation ON facts_fact (endpoint_id, source_record, observed_at)
    WHERE source_revision IS NULL;
CREATE INDEX facts_fact_history ON facts_fact (endpoint_id, staged_at);
ALTER TABLE facts_endpoint ADD FOREIGN KEY (id, latest_settled_fact_id, latest_fact_state)
    REFERENCES facts_fact (endpoint_id, id, state);

-- Bind request claims through transaction-local settings when the Moab port lands.
-- An unbound login sees no fact rows. The view checks current_user because base
-- relation privileges and RLS inside an owner-executed view use the view owner.
CREATE FUNCTION facts_scope_allows(domain text, node_id uuid, published boolean)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
    SELECT domain = ANY(string_to_array(current_setting('app.allowed_domains', true), ','))
       AND node_id::text = ANY(string_to_array(current_setting('app.allowed_nodes', true), ','))
       AND (current_setting('app.public_only', true) = 'false'
            OR (current_setting('app.public_only', true) = 'true' AND published AND domain = 'operational'))
$$;
ALTER TABLE facts_endpoint ENABLE ROW LEVEL SECURITY;
ALTER TABLE facts_fact ENABLE ROW LEVEL SECURITY;
CREATE POLICY facts_endpoint_moab ON facts_endpoint
    USING (current_user <> 'moab_ro' OR facts_scope_allows(rbac_domain, org_node_id, public));
CREATE POLICY facts_fact_moab ON facts_fact
    USING (current_user <> 'moab_ro' OR EXISTS (
        SELECT FROM facts_endpoint e WHERE e.id = endpoint_id
            AND facts_scope_allows(e.rbac_domain, e.org_node_id, e.public)
    ));

CREATE VIEW v_shared_facts WITH (security_barrier = true) AS
SELECT f.id, e.id AS endpoint_id, e.integration_key, e.dataset, e.org_node_id, e.rbac_domain,
       e.public, e.category, f.source_record, f.observed_at, f.staged_at, f.payload,
       f.id = e.latest_settled_fact_id AS is_current
FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
WHERE f.state = 'settled'
  AND (current_user <> 'moab_ro' OR facts_scope_allows(e.rbac_domain, e.org_node_id, e.public));
CREATE VIEW v_operational_facts WITH (security_barrier = true) AS
SELECT * FROM v_shared_facts WHERE rbac_domain = 'operational';

CREATE TABLE registry_device_type (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key text NOT NULL UNIQUE,
    label text NOT NULL
);
CREATE TABLE registry_gateway (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    location_id uuid NOT NULL REFERENCES locations_location,
    identifier text NOT NULL UNIQUE
);
CREATE TABLE registry_device (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_type_id bigint NOT NULL REFERENCES registry_device_type,
    gateway_id bigint NOT NULL REFERENCES registry_gateway,
    identifier text NOT NULL UNIQUE,
    control_enabled boolean NOT NULL DEFAULT false
);
CREATE TABLE registry_twin (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    location_id uuid NOT NULL REFERENCES locations_location,
    label text NOT NULL
);
CREATE TABLE registry_sensor (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_id bigint NOT NULL REFERENCES registry_device,
    twin_id bigint REFERENCES registry_twin,
    key text NOT NULL,
    UNIQUE (device_id, key)
);
CREATE TABLE registry_metric (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_type_id bigint NOT NULL REFERENCES registry_device_type,
    key text NOT NULL,
    unit text NOT NULL,
    UNIQUE (device_type_id, key)
);
CREATE TABLE registry_twin_threshold (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    twin_id bigint NOT NULL REFERENCES registry_twin,
    metric_id bigint NOT NULL REFERENCES registry_metric,
    lower_bound numeric,
    upper_bound numeric,
    CHECK (lower_bound <= upper_bound),
    UNIQUE (twin_id, metric_id)
);
CREATE TABLE registry_device_seen (
    device_id bigint PRIMARY KEY REFERENCES registry_device,
    last_seen_at timestamptz NOT NULL
);
CREATE TABLE registry_device_credential (
    device_id bigint PRIMARY KEY REFERENCES registry_device,
    credential_digest text NOT NULL
);
CREATE TABLE registry_webhook_source (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_id bigint NOT NULL REFERENCES registry_device,
    source_key text NOT NULL UNIQUE,
    verification_digest text NOT NULL
);
CREATE TABLE registry_notification_target (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    address text NOT NULL
);
CREATE TABLE registry_notification_route (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    threshold_id bigint NOT NULL REFERENCES registry_twin_threshold,
    target_id bigint NOT NULL REFERENCES registry_notification_target,
    UNIQUE (threshold_id, target_id)
);
CREATE TABLE control_endpoint (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_id bigint NOT NULL REFERENCES registry_device,
    endpoint_key text NOT NULL,
    parameter_schema jsonb NOT NULL,
    topic_template text NOT NULL DEFAULT 'canopy/cmd/{identifier}/{endpoint_slug}',
    active boolean NOT NULL DEFAULT false,
    min_tier text NOT NULL CHECK (min_tier IN ('tenant_admin', 'tenant_owner')),
    step_up_required boolean NOT NULL DEFAULT false,
    ack_timeout_seconds integer NOT NULL CHECK (ack_timeout_seconds > 0),
    UNIQUE (device_id, endpoint_key)
);
CREATE TABLE control_command (
    id uuid PRIMARY KEY,
    device_id bigint NOT NULL,
    endpoint_key text NOT NULL,
    FOREIGN KEY (device_id, endpoint_key) REFERENCES control_endpoint (device_id, endpoint_key),
    actor_sub text NOT NULL,
    topic text NOT NULL CHECK (topic LIKE 'canopy/cmd/%' AND topic !~ '[+#]'),
    parameters jsonb NOT NULL,
    pre_state_snapshot jsonb NOT NULL,
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'draft',
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '15 minutes'),
    published_at timestamptz,
    cancelled_at timestamptz,
    dispatched_at timestamptz,
    broker_acked_at timestamptz,
    device_acked_at timestamptz,
    last_error_class text,
    retry_count integer NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    CHECK (expires_at > created_at AND expires_at <= created_at + interval '15 minutes')
);
CREATE TABLE control_command_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    command_id uuid NOT NULL,
    event text NOT NULL CHECK (event IN ('drafted', 'cancelled', 'denied', 'published',
        'dispatched', 'broker_acked', 'device_acked', 'failed', 'timeout')),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    actor_sub text,
    authority_snapshot jsonb NOT NULL DEFAULT '{}',
    target_snapshot jsonb NOT NULL DEFAULT '{}',
    command_snapshot jsonb NOT NULL DEFAULT '{}',
    outcome jsonb NOT NULL DEFAULT '{}',
    error_class text
);
CREATE FUNCTION guard_control_command() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'draft' AND NEW.published_at IS NULL AND NEW.cancelled_at IS NULL
            AND NEW.dispatched_at IS NULL AND NEW.broker_acked_at IS NULL
            AND NEW.device_acked_at IS NULL AND NEW.last_error_class IS NULL AND NEW.retry_count = 0 THEN
            RETURN NEW;
        END IF;
    ELSIF current_user = 'canopy_app' THEN
        IF OLD.status = 'draft' AND
            ((NEW.status = 'published' AND statement_timestamp() < OLD.expires_at
                AND NEW.published_at IS NOT NULL AND NEW.cancelled_at IS NULL
                AND EXISTS (SELECT 1 FROM public.control_endpoint e JOIN public.registry_device d ON d.id = e.device_id
                    WHERE e.device_id = OLD.device_id AND e.endpoint_key = OLD.endpoint_key
                      AND e.active AND e.topic_template <> '' AND d.control_enabled))
             OR (NEW.status = 'cancelled' AND NEW.cancelled_at IS NOT NULL AND NEW.published_at IS NULL)) THEN
            RETURN NEW;
        END IF;
    ELSIF current_user = 'agora_collector' AND
        ((OLD.status = 'published' AND NEW.status IN ('dispatched', 'failed', 'timeout'))
         OR (OLD.status = 'dispatched' AND NEW.status IN ('broker_acked', 'device_acked', 'failed', 'timeout'))
         OR (OLD.status = 'broker_acked' AND NEW.status IN ('device_acked', 'failed', 'timeout'))) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'invalid control command transition' USING ERRCODE = 'check_violation';
END $$;
CREATE TRIGGER control_command_transition BEFORE INSERT OR UPDATE ON control_command
    FOR EACH ROW EXECUTE FUNCTION guard_control_command();
CREATE TRIGGER control_command_no_delete BEFORE DELETE ON control_command
    FOR EACH ROW EXECUTE FUNCTION agora_forbid_delete();
CREATE TRIGGER control_command_no_truncate BEFORE TRUNCATE ON control_command
    FOR EACH STATEMENT EXECUTE FUNCTION agora_forbid_delete();
CREATE TRIGGER control_audit_append_only BEFORE UPDATE OR DELETE ON control_command_audit
    FOR EACH ROW EXECUTE FUNCTION agora_forbid_change();
CREATE TRIGGER control_audit_no_truncate BEFORE TRUNCATE ON control_command_audit
    FOR EACH STATEMENT EXECUTE FUNCTION agora_forbid_change();
CREATE VIEW v_registry_metric WITH (security_barrier = true) AS
    SELECT id, device_type_id, key, unit FROM registry_metric;
CREATE VIEW v_registry_device_type WITH (security_barrier = true) AS
    SELECT id, key, label FROM registry_device_type;
CREATE VIEW v_registry_device WITH (security_barrier = true) AS
    SELECT id, device_type_id, gateway_id, identifier, control_enabled FROM registry_device;
CREATE VIEW v_registry_gateway WITH (security_barrier = true) AS
    SELECT id, location_id, identifier FROM registry_gateway;
CREATE VIEW v_registry_sensor WITH (security_barrier = true) AS
    SELECT id, device_id, twin_id, key FROM registry_sensor;
CREATE VIEW v_registry_twin WITH (security_barrier = true) AS
    SELECT id, location_id, label FROM registry_twin;
CREATE VIEW v_registry_twin_threshold WITH (security_barrier = true) AS
    SELECT id, twin_id, metric_id, lower_bound, upper_bound FROM registry_twin_threshold;
