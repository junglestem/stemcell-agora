# In-app self-description implementation spec

Bundle [#719](https://github.com/junglestem/stemcell-agora/issues/719). Build in this order: data dictionary, schema, floorplan, wiki. This is a read-only Help bundle for the jungleSTEM deployment. Staged rows, samples, user documents, and raw files are outside its scope. Moab projections and Analytics remain the governed doors for staged data.
Build issues in sequence: [#720](https://github.com/junglestem/stemcell-agora/issues/720) data dictionary, [#721](https://github.com/junglestem/stemcell-agora/issues/721) schema, [#722](https://github.com/junglestem/stemcell-agora/issues/722) floorplan, [#723](https://github.com/junglestem/stemcell-agora/issues/723) wiki.

## Reference renderings from one source

| Definition | Technical source | Plain metadata authored beside it |
| --- | --- | --- |
| Product model | Django model and `_meta` (label, table and relations) | `plain_description` on the model class beside its fields; optional `plain_label` overrides `verbose_name`. Use the model's own declaration rather than inheriting another model's prose. |
| Product field | Django field declaration (name, type, nullability, target and existing `help_text`) | Optional `plain_label` and `plain_description` in a model-local `field_documentation` mapping keyed by declared field name, including many-to-many fields. Validate keys against model metadata. No migration for documentation. |
| Integration, dataset, field and declared relationship | Adapter's `Integration` and `Schema` declarations in `apps/moab/integrations/` or the registering adapter. Existing `description`, field types, enums, references, relationships and caveats remain authoritative. | Add optional `plain_label` and `plain_description` to `Integration`, `Entity` and `Field`, and `plain_description` to `Relationship`. Default to empty and retain existing constructor compatibility. These are Help metadata. Preserve the query/model serialization contract in `Schema.describe()`. |
| Floorplan | The deployment's architecture document delivered under #95, with references to live components and declared flows | Put optional `plain_label` and `plain_description` beside each component or flow in that document's source definition. See F1 for the source format decision. |

Treat plain text as a gloss on the same definition. Keep identifiers, typed facts and relationships in their existing technical declarations. Review changes to the definition and its gloss together. Reject dangling field annotations and malformed metadata in checks. Existing definitions without annotations continue to render.

Full uses the existing technical labels and descriptions, with any available plain gloss as context. Plain uses an explicit plain label or the existing human-facing label (Django verbose name, integration display name). Never generate an audience-safe label from an internal table name, key, or path. For a missing or blank plain description, retain a safe labeled item without the description. Omit plain items with neither an approved readable label nor a safe default, and omit relationship text or edges when the corresponding gloss or a visible endpoint is missing. Review plain coverage for useful user tasks before release. Never fall back to technical prose, schema notes.

Resolve deployment and audience on every request before loading content. Follow the existing `config.shell_urls` versus `config.client_shell_urls` deployment composition (the `build_patterns(intake=...)` precedent in `config/shell_patterns.py`). Apply the deployment decision to the guide, reference routes, document links and content providers together. This is deployment composition and leaves app presence tied to `INSTALLED_APPS`. Mount the reference views, including the wiki reader, only in jungleSTEM and package the floorplan and wiki sources only in its deployment content. A future deployment must opt in with its own sources and catalog, with no fallback to jungleSTEM. Keep a client deployment's existing local dictionary behavior and model inventory where it already ships.

On each eligible deployment, require an authenticated active member of the active deployment tenant with Help entitlement. Use the suite access service for tenant scope and effective permissions, with the same exact tenant-owner check as the current Style Guide in `apps/console/views.py` and its Help placement issue [#716](https://github.com/junglestem/stemcell-agora/issues/716). The Help guide URL selects the System Guide for tenant owners and the User Guide for other entitled users. Require tenant ownership before loading any System Guide reference, including direct URLs, fragments and legacy redirects. Ignore client tier overrides. Tenant admin, site admin, staff and break-glass status do not confer owner access. Preserve source-level grants through Moab’s scoped catalog and omit inaccessible entities and relationship endpoints from both owner-only renderings. See Q1 for the Help entitlement boundary.

Apply the same access checks to Help discoverability, direct URLs and any fragment. Pass only the authorized projection to templates. Keep technical-only content out of plain HTML, attributes, scripts and preload payloads. Use private, non-stored responses and compute the projection from the current request. Verify anonymous, owner, entitled non-owner, denied and client deployment cases, revoked membership and source grants, and direct requests bypassing Help navigation.

## One guide in Help

The all-users Help menu contains exactly three items: **User Guide**, **Business Runbooks**, and **Privacy Policy**. It contains nothing else. For tenant owners, the guide entry is **System Guide**. Business Runbooks and Privacy Policy retain their current access rules.

The tenant-owner System Guide is the sole navigation entry for Help reference material. Its seven reference links are **Data dictionary**, **Dashboard examples**, **Component library**, **Style guide**, **Schema maps**, **Floorplans**, and **Wiki**. Their routes and all renderings require tenant ownership.

| Existing material | System Guide (tenant owners) | User Guide (all-users tier) |
| --- | --- | --- |
| Agora User guide in `apps/core/templates/core/help.html` | Include everyday task guidance and technical reference material such as MQTT broker files and credential handling, webhook source keys, and deployment and integration details. | Retain rail and task guidance for Analytics and pinned views, documents, logs, health and events, devices and connections, organizations, and account and security. Describe configuration tasks in plain language and within existing permissions. |
| Moab User Guide and System Overview in `apps/moab/templates/shell/guide_fragment.html` | Include Moab task guidance and carry System Overview's entitled integration and dataset descriptions into the linked schema reference. | Include Moab source selection, asking questions and display theme guidance. |

Verify the exact menu and link sets, removal of the independent System Overview menu entry, and tenant-owner authorization on every reference route and legacy URL.

## Shared Help patterns and LUX measurement

Canopy is the reference stack. Its `apps/pages/views.py::app_help_view`, `templates/pages/application/help/view.html` and `docs/help/` establish the source-backed signed-in Help pattern. Agora mounts these references in its existing Help shell (`apps/core/templates/core/help.html` and `core/base.html`). Moab supplies the closest sibling metadata pattern, its System Overview, carried in Agora at `apps/moab/entry.py::guide_viewer` and `apps/moab/templates/shell/guide_fragment.html`.

Measure on the DEFAULT ABOS color theme, using the standard palette approach from `apps/console/views.py::style_guide`. Use the [LUX register E1–E24 and adopted Laws of UX A1–A10](https://github.com/junglestem/jstem-devops/blob/main/docs/standards/register.md). This is a design-level review. Capture rendered measurements for both Help tiers and the owner-only reference renderings in build review.

| Element and shared implementation | LUX clauses and build evidence |
| --- | --- |
| Help navigation and existing Help content links | E22 shell navigation and E23 ancestor link treatment. Verify keyboard order, visible focus and accessible names. Measure A1 24 × 24 CSS px minimum targets without overlap, 44 × 44 on touch layouts, and A2 text contrast 4.5:1 (3:1 for large text), control/focus contrast 3:1 and a second cue for selection. |
| Breadcrumb, H1 and one muted subtitle in the existing shell, with native section headings and prose from Help/System Overview | E23 hierarchy and typography. Verify the root crumb and a single H1, including when reusing the Overview fragment. A7 groups long content by product area or integration. |
| Dictionary field tables in the shared `.list-card` / `.list-table` construction | E16 header band, separators, spacing and card geometry, E24 code-like identifiers only in monospace. Verify A6 readable values and retained headers where tables scroll, and A7 grouping by model/dataset. Use semantic headers and keep related fields in the same group. |
| Empty state via `core/empty_state.html`, recoverable errors via shared `.callout` | E18 with the amended bare glyph, E19 semantic callout and A5 populated, empty, partial/unavailable and error states. Keep table headings for empty field tables. Use text alongside any color cue and avoid an action that cannot advance a read-only task. |
| Read-only request navigation | A3 measure visible acknowledgment within 400 ms using existing shell feedback and time to readable content under representative catalog sizes. Preserve useful page context during longer waits per A3. A10 resolves conflicts by task completion, predictability, effort and motivation in that order. A4, A8 and A9 have no applicable forms, multi-step flow, or consent/purchase actions. |

Remaining E clauses cover controls this spec does not introduce. Any added toolbar, pagination, or interaction must use the applicable register entry and repeat these checks. Uncodified presentation decisions are listed under Owner questions.

## Deviations from the reference pattern

- **Audience and content selection.** Canopy assembles Help Markdown files into one reader. Agora selects the guide by tenant-owner status and checks deployment, ownership and source grants on reference routes. Q1 covers Help entitlement.
- **Generated metadata.** Dictionary and schema follow the existing Agora/Moab request-time metadata pattern. Canopy Help is the shell/source-reader reference. No sibling relationship-graph or deployment floorplan renderer was identified for reuse. Any visual divergence goes through Q2 and F1–F4.

## 1. Data dictionary

**First in build sequence.** Extend `help/data-dictionary/` in `apps/core/views.py::schema_dictionary` and `apps/core/guides.py::schema_dictionary`, preserving the legacy `help/schema/` redirect. Keep the current installed product model walk, concrete and many-to-many fields, and exclusion of reverse relations. Add a Moab metadata-only service in `apps/moab/services.py` over the same user scope and declared catalog as System Overview. Keep cross-app imports on services seams. Use `catalog(scope)` with dynamic sources off and no unscoped fallback.

Render one dictionary using the index shared with Schema. Start with ABOS data (the platform's own data), grouped by model, followed by one section per integration enabled in the current deployment, grouped by dataset. Omit disabled or absent integrations and preserve source-level access checks. Use the same index structure in the owner-only full and plain-language renderings. Keep stable keys based on model label or integration/entity/field tuple, so collisions between data families or integrations cannot merge entries. Build both projections from each loaded definition. Full includes model labels, table names, model field types, nullability and declared targets, and integration dataset and field names, descriptions, types, enum vocabularies, references and declared qualifiers. Plain leads with human labels and glosses and excludes storage keys, internal targets and type syntax. Use the shared Help heading, table and empty patterns above.

Acceptance checks cover ABOS data first, followed by the deployment's enabled and accessible integrations in both renderings, omission of disabled or absent integrations, both families in one response, metadata from a newly installed model or registered dataset without a copy step, separate keys for colliding names, sparse metadata defaults, one empty family with the other still readable, and restricted integrations absent even from markup. Assert the metadata path neither reads staged rows nor calls a reader, adapter poller or model.

## 2. Schema

Extend the request-time producer used by `help/moab/overview/` (`apps/moab/entry.py::guide_viewer`, `document_views.scope_for`, `integrations.catalog`) through the dictionary's metadata service. Reuse Overview’s metadata and presentation in the schema reference linked from the guide. Preserve legacy Overview URL access subject to deployment, tenant ownership and source checks. Remove the independent Overview menu entry and expose schema maps through the guide document. Use the installed-model metadata and the same authorized declared integration catalog for the whole deployment view. Identify entities with the dictionary's namespaced keys. Full lists entities and their declared links: Django forward relations and Moab field refs and explicit `Schema.relationships`; preserve direction and derivation meaning, deduplicating repeated refs only where meaning is identical. Avoid guessed joins from matching names. Plain describes kinds of information and how they relate through the reviewed labels and glosses. Restrict both ends before emitting a link or relationship.

Use the dictionary's shared index for schema maps in both the owner-only full and plain-language renderings. List ABOS data (the platform's own data) first, followed by each integration enabled in the current deployment and accessible to the viewer. Omit disabled or absent integrations. Reuse Overview's grouped definition lists, shared shell and empty state for the schema browser. A diagram is an open design decision (Q2). Generate the whole-system projection per authorized request in memory. Exclude static generated files, durable snapshots, exports, download routes, raw schema API and staged data. The existing repo schema notes remain documentation references and do not supply a whole-system artifact.

Acceptance checks cover matching index structure and integration exclusions with the dictionary in both renderings, traversal through visible groups, relationship directions, suppressed inaccessible endpoints, no inferred cross-source joins, no download path, and a declaration change appearing on the next request in each rendering.

## 3. Floorplan

Carry the [blueprint placeholder](schema.md#floorplan-blueprint) introduced in #642 forward as the seed for [#95](https://github.com/junglestem/stemcell-agora/issues/95). Under the [#719 reconciliation](https://github.com/junglestem/stemcell-agora/issues/719#issuecomment-8227093601), finish that seed as #95's single current-state architecture document, index it in `docs/index.md`, and link to it from the blueprint section. Build on the [FCO design discussion](fluid-contextual-ontology-design.md), which places floorplan, schema, and dictionary in signed-in Help with view-time rendering and no exportable file. The nightly FCO metadata cadence does not determine when the floorplan response is generated. Current main has the blueprint and FCO discussion, with no dedicated in-app floorplan surface or floorplan file.

Use one architecture source describing components, data flows and deployment shape. On request, resolve its stable component references against live deployment composition and source entitlement, and retain declared flows whose endpoints are both present and visible. Treat the architecture document as the source for authored topology and explanations, and deployment services as the source for active component presence. Full shows the complete authorized current topology. Plain shows the approved labeled functional groups and plain flow descriptions derived from the same component and flow definitions. Do not place credentials, tenant records or internal endpoint values in plain descriptions. No stored or downloadable map and no second floorplan document. Follow STD-DOC-11 through the [standards process](https://github.com/junglestem/jstem-devops/blob/main/docs/design-standards-governance.md) before visual build. Reuse only the shared Help shell, heading and states pending F1–F4.

Acceptance checks cover #95 as the sole source, a disabled or missing component and its incident flows disappearing from both renderings, readable empty or unavailable states, client exclusion, and owner-approved visual evidence against the DEFAULT theme for both renderings. Visual implementation depends on F1–F4.

## 4. Wiki reader

Keep #723 in the #719 build sequence after Floorplans. Link the wiki reader as **Wiki** in the tenant-owner System Guide. Mount it with the other System Guide reference routes and apply the same deployment and tenant-owner authorization checks to the link, direct requests and fragments.

The bundle retains a read-only reader for deployment-local Markdown rendered on request from the deployed revision. Preserve safe Markdown, scoped link and path resolution, a successful empty state for seed-only content, and an unavailable state for source read failures. Q3 covers reader formatting and dependencies.

## Owner questions

- **Q1 — Help entitlement.** Which existing deployment access predicate defines membership for the all-users Help menu, including client-side accounts on jungleSTEM and members without Moab entitlement? Preserve source-specific Moab grants regardless of the answer.
- **Q2 — Schema visualization.** Does the grouped metadata browser satisfy the schema requirement, or should a relationship diagram be added after its visual pattern and accessible equivalent are adopted?
- **Q3 — Wiki reader.** Which Canopy article conventions beyond ordinary Help prose and links should Agora adopt (contents navigation, Markdown tables, code blocks, images), and is use of Canopy's Markdown dependency approved on Agora with safe rendering constraints? Keep unsupported presentation out of build until resolved.
- **F1 — Architecture source and live binding.** Which STD-DOC-11 trial outcome governs the #95 source format, component identifiers, and live deployment bindings?
- **F2 — Floorplan information hierarchy.** Which components, deployment boundaries and flows should users recognize first, and which approved groupings and glosses belong in the plain view?
- **F3 — Floorplan visual grammar.** Which standard governs layout, symbols, edge direction, boundary marks, legend and responsive behavior on the default theme? What equivalent should keyboard and screen-reader users use?
- **F4 — Floorplan interaction.** Is the map read-only with no diagram controls, or should it offer navigation or inspection after the relevant controls and interaction have been adopted?
