"""What a deployed web tune is allowed to report, and which row a first enable may use.

The management command runs on jungleSTEM's web process (or a one-off that inherited
that process's composer settings and staged reader). These helpers keep the report
to scores and decide the first-enable row without reading a credential value.
"""
SCORE_FIELDS = ("id", "label", "passes", "stability", "richness", "relevance", "cost")
AUTO_TUNE = ("plaid", "homeassistant")


def score_record(document):
    """Winner and candidate scores. Run text and staged rows stay out of the report."""
    document = document or {}
    candidates = []
    for item in document.get("candidates") or []:
        if not isinstance(item, dict):
            continue
        candidates.append({field: item.get(field) for field in SCORE_FIELDS})
    return {
        "winner": document.get("winner"),
        "applied": bool(document.get("applied")),
        "status": document.get("status") or "",
        "reason": document.get("reason") or "",
        "rationale": document.get("rationale") or "",
        "candidates": candidates,
    }


def readiness(key, stored_names, settings_doc):
    """Credential and setting names still required before a first enable.

    The names are the gap. The stored values are not returned.
    """
    from apps.commondata.collector import vault
    from apps.commondata.partner_integrations import CATALOG, OPTIONAL_SETTINGS, _credential_required

    credentials, fields, _domain = CATALOG[key]
    stored = set(stored_names)
    missing_credentials = [
        name for name in vault.credential_names(credentials)
        if _credential_required(key, name) and name not in stored
    ]
    if key == "unifi_home" and "UNIFI_HOME_API_KEY" not in stored and not {
        "UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD",
    } <= stored:
        missing_credentials = [
            name for name in ("UNIFI_HOME_API_KEY", "UNIFI_HOME_USERNAME", "UNIFI_HOME_PASSWORD")
            if name not in stored
        ]
    document = settings_doc or {}
    missing_settings = [
        name for name in fields
        if name not in OPTIONAL_SETTINGS and not str(document.get(name) or "").strip()
    ]
    return missing_credentials, missing_settings


def first_enable_choice(rows):
    """One disabled, never-tuned row that already has its credentials and settings.

    Square stays unset unless it is the only such row. A row that still needs a
    credential is not enabled from here.
    """
    ready = [
        row for row in rows
        if not row["enabled"] and row["tune_state"] == "never" and row["ready"]
    ]
    others = sorted((row["key"] for row in ready if row["key"] != "square"))
    if others:
        return others[0]
    if any(row["key"] == "square" for row in ready):
        return "square"
    return None


def never_tuned_gaps(rows):
    """Never-tuned disabled rows that cannot be enabled yet, with the missing names."""
    gaps = []
    for row in rows:
        if row["enabled"] or row["tune_state"] != "never" or row["ready"]:
            continue
        gaps.append({
            "integration": row["key"],
            "credentials": list(row["missing_credentials"]),
            "settings": list(row["missing_settings"]),
        })
    return gaps


def enable_payload(row):
    """The sidecar save body. Credential values are not copied into it.

    A row that already has a department keeps its stored settings. A row that
    does not would have those settings replaced by the save, so the stored
    non-secret settings are sent back with the department.
    """
    payload = {"department": row["department"] or row["catalog_department"]}
    if not row["department"]:
        settings_doc = row.get("settings") or {}
        for name in row.get("fields") or ():
            value = settings_doc.get(name)
            if value is not None and str(value).strip():
                payload[name] = value
    return payload
