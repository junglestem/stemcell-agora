# PRISM

PRISM uses Grafana alerting and InfluxDB OSS v2. The Micro pack sits under Operations, the staged read catalog's default department. Its vendor extracts are under `raw/`. The aviation terms and rule vocabulary are defined in `semantics/packs/prism-aviation.toml`. The wiki maps the staged fields to those terms. These descriptors are drafts.

Grafana selection uses a configured folder-qualified rule group or stable rule UIDs. Folder titles, paths, and UIDs resolve through the Grafana folder list. Group names repeat across airports, so matching uses the folder UID together with the group. The Influx project is the configured bucket and is excluded from Grafana selection. A failure on one side can leave records from the other side staged. The readings cursor advances only when the poll settles successfully.

The Influx `prism_sensor` measurement has six collector-selected fields. `LOW_LOC` and `LOC_POWER` are localizer series, `LOW_GLS` and `GLS_POWER` are glide-slope series, and `LOW_DME` and `DME_POWER` are distance measuring equipment series. The series map to `prism.sensor.field` in `semantics/packs/prism-aviation.toml`. Their units and threshold meanings are absent from the collector's schema.

The collector also stages two diagnostic records outside the read catalog. `influx_newest`, key `newest`, contains `time`, `field` and `device` from the latest measurement point in the last 24 hours, or `empty: true`. `influx_readings`, key `window`, contains `start`, `count` and `skipped` for the readings query. On failure the corresponding key can carry a failed record. Alert episodes are not derived.

Bottom-up, the wiki uses the staged payload and the pinned vendor reference. Top-down, field mappings reference shared terms and borrow standard alignments where they fit.

Preferred label: PRISM
Synonyms: PRISM aviation, airfield monitoring
