# Grafana

Grafana alerting for the token this collector holds. The Micro pack sits under Operations. Vendor extracts for the alerting routes and the folder list are under `raw/`. Airport language stays in `semantics/packs/prism-aviation.toml`. Dictionary ids such as `prism.grafana.rule_state` stay. These descriptors are drafts.

The token is the gate. Every folder, dashboard, alert rule, rule state, alert instance, silence, annotation, and history page the token can read is staged. A project allow-list is not a staging cut. GrafanaCloud and PRISM Dashboards are stored with the airport folders. History walks from the unix epoch until a short page. A page that does not move the window records a failed `TruncatedHistory`. Influx is not read.

`airport` on each row is an explicit airport label when the payload carried one, otherwise the Grafana folder title, otherwise the rule name. Read-time filters narrow what Analytics shows.

Bottom-up, the wiki uses the staged payload and the pinned vendor reference. Top-down, field mappings reference shared terms and borrow standard alignments where they fit.

Preferred label: Grafana alerting
Synonyms: airport alert workspace, alerting folders
