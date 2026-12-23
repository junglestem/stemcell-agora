# diagnostics

The runtime diagnostics report. The collector stores one row, with record key `diagnostics`, when `GET /diagnostics` returns 200. The payload is the JSON object from `raw/diagnostics.txt`. The pinned page says this read is available only when `diagnostics` is `enabled: true` in `settings.js`. A 404 stages no row.

Preferred label: runtime diagnostics
Synonyms: diagnostics report, instance diagnostics

## Fields

### source_record

The collector's record key for this single object: the literal `diagnostics`. The read catalog adds this key beside the payload.

Preferred label: diagnostics record key
Synonyms: staged diagnostics key, singleton key

### runtime_version

The Node-RED version in the diagnostics report. Bottom-up, it is `runtime.version` in `raw/diagnostics.txt`. The pinned field table describes `runtime` as the current Node-RED runtime information. The example shows `3.0.2`. The read catalog projects that path as `runtime_version`. Top-down, that string is the schema.org softwareVersion (https://schema.org/softwareVersion).

Preferred label: diagnostics runtime version
Synonyms: reported Node-RED version, runtime version string
Alignment: https://schema.org/softwareVersion

### node_version

The Node.js version under the runtime. Bottom-up, it is `nodejs.version` in `raw/diagnostics.txt`. The pinned field table describes `nodejs` as the NodeJS version for the underlying architecture and platform. The example shows `v16.16.0`. The read catalog projects that path as `node_version`. Top-down, that string is the schema.org softwareVersion (https://schema.org/softwareVersion).

Preferred label: Node.js version
Synonyms: node version, nodejs version
Alignment: https://schema.org/softwareVersion

### platform

The operating-system platform. Bottom-up, it is `os.platform` in `raw/diagnostics.txt`. The pinned field table describes `os` as operating system information. The example shows `linux`. The read catalog projects `os.platform`, not `nodejs.platform`. Top-down, that text is the schema.org operatingSystem (https://schema.org/operatingSystem).

Preferred label: operating system
Synonyms: OS platform, host platform
Alignment: https://schema.org/operatingSystem

### architecture

The operating-system architecture. Bottom-up, it is `os.arch` in `raw/diagnostics.txt`. The example shows `x64` on both `os` and `nodejs`. The read catalog projects `os.arch`. The pinned field table does not describe `arch` on its own. This field cites no standard term.

Preferred label: CPU architecture
Synonyms: machine architecture, os arch

## Notes

`intl`, `modules`, memory figures, load averages, and the settings echo stay on the stored object and are not projected. A 404 stages no row. Any other non-200 fails the poll.
