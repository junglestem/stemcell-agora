# Fluid Contextual Ontology — Design Record

*Owner: Charlie Waters, jungleSTEM. Design sessions Dec 19–22, 2026. Status: design LOCKED by the owner Dec 22, 2026; build HELD until core Analytics fixes settle (owner's standing hold on the Asql layer). Pack preparation (#326) proceeds and conforms to this structure.*

## What it is

The Fluid Contextual Ontology is ABOS's semantics layer: the machinery that lets a plain-language question resolve to the right data, in the right app, with the right meaning — without the user pre-selecting a context. **Asql** (Ask Query Language) is how you ask; the **Fluid Contextual Ontology** is the layer underneath that makes the asking resolve.

It is *fluid* because meaning is not fixed in one vocabulary — it resolves at the layer matching the question's breadth. It is *contextual* because context is resolved from the question itself, not chosen in advance. It is an *ontology* because it connects one corporate schema across every integration in the deployment.

## The three layers

Semantics live in three layers. A term is defined in exactly one place; narrower layers reference the wider layer's terms, never restate them.

- **Macro** — the shared business vocabulary. The borrowed public collections (SKOS-shaped synonyms; Schema.org entity nouns; Dublin Core document terms; FIBO core for finance) plus the common business objects — invoice, payment, client, organization, site, device — each defined exactly once.
- **Mecro** — the domain layer (the name is the owner's coinage, from "medium"). Domain packs — finance, operations, PRISM aviation — hold the meaning a domain shares across its apps: what an invoice is across both QuickBooks and Square.
- **Micro** — the per-integration layer. Each integration's pack documents its STAGED schema, maps its vendor field names TO the Macro/Mecro terms, and records its nuances (states, quirks, vendor language). A Micro pack that needs a term no wider layer defines proposes it upward; it is added once, at the widest layer it belongs to.

**Define-once is a rail, not a convention:** CI fails any pack that defines a term a wider layer already defines.

## Folder structure: the tree IS the layers (owner, Dec 22, 2026)

The packs are organized as a literal folder tree of the layers:

- **Top level = Macro** — the shared vocabulary, the borrowed collections, the thesaurus.
- **Domain subfolders = Mecro** — one subfolder per domain (finance, operations, …).
- **App-specific folders inside their domain = Micro** — one folder per integration, inside the one domain it belongs to (an integration maps to exactly one department, so every Micro pack has exactly one Mecro home).

You can literally walk up and down the folder structure to know which layer you are in — the path IS the layer. The structure is not cosmetic; the machinery reads it: routing up the layers is walking up the tree; the define-once check is "no term defined twice along any root-to-leaf path"; a Micro pack proposing a term upward is a definition moving up a folder, reviewed once at its new level.

Three placement rules complete the layout (owner, Dec 22, 2026). Each artifact has one home:

- **The general thesaurus and the cross-domain ontology spine live in Macro**, at the top level — they are the shared vocabulary and the shared connections, so they sit where every layer below can reach them.
- **A business-domain ontology lives in that domain's Mecro folder** — the finance ontology in finance, the operations ontology in operations. Placement follows scope at every level of the design: terms, thesauri, and ontologies alike.
- **App docs live in the app's own folder under Micro** — each integration's raw vendor documentation, wiki, descriptors, and synonyms stay inside that integration's Micro folder, the pack pattern as piloted in #282.

## Per-layer thesauri, tenant-relative senses

Each layer carries its own thesaurus (SKOS-shaped: prefLabel / altLabels, broader / narrower where stated). A word may be a synonym at one layer and a distinct concept at another; no flat thesaurus forces one meaning everywhere.

A general thesaurus is loaded into the Macro pack (a freely licensed source, pinned in the pack's raw/ like every other pack source). Its senses are NOT pruned: they are **ranked by tenant evidence**. Every deployment is one tenant's own stack, so resolution is tenant-relative — if the client is an animal rescue facility, "bill" should mean beak. A sense competes only when it has a footprint in this tenant's staged data and packs; a sense with no footprint sits dormant, available if the tenant grows into it, never confusing resolution meanwhile. The tenant's data nouns have natural breaks — integrations and departments partition the staged vocabulary into domain clusters — and the resolver reads which cluster the question's other nouns stand in.

## Resolution: assessment, then weighted upward routing

1. **Assessment.** The question is scored for scope: an app named, or an app-specific object, points Micro; a domain object held by several apps points Mecro; a business-general object or state question ("anything down today?") points Macro. The assessment is deterministic: same question + same applied ontology version → same layer.
2. **Weighted routing.** Candidate meanings are scored with weights MEASURED from the tenant's own enterprise — its schema, its data dictionary, and the nouns in its staged data (how often a term is used, in which datasets, in which domain). The more "bill" is used as a finance term in the client's context, the higher the finance sense scores. Resolution starts at the narrowest layer and routes up Micro → Mecro → Macro until a meaning clears the bar; the question's scope is the ceiling.
3. **Inspectability.** Because the weights are measured rather than trained, the system can show its work — the winning term appears N times in these datasets and zero in those. No black box. The dataset references and counts a viewer sees are subject to that viewer's department access before display. The nightly ontology run recomputes the weights as data changes; they version with the ontology.

## Clarification, never guessing

When no meaning clears the bar, or two meanings score too close to call — the classic case is a Mecro-layer collision, "invoices" in both QuickBooks and Square — the system does not guess and does not push the user back to pre-selecting a source. It asks ONE clarifying question naming the candidate sources, and the answer sets the context for the conversation that follows. (Owner ruling, Dec 22, 2026.) Candidate names in that question are subject to the viewer's department access before display.

## The layer tag

A small visual tag shows which layer mapped the semantics for the answer. It rides the existing context-tag element (E8b — the tag family that already carries integration/dataset and the beat tags; no new control). The tag doubles as the override: tapping it lets the user change the layer. Context selection survives only as this override; it is never a prerequisite.

## RBAC

Semantics carry no RBAC. Resolution happens over the whole ontology; results are filtered by the viewer's department access after resolution. Viewer-facing candidate names, dataset references, and counts are subject to the viewer's department access before display. That is the visibility boundary Analytics source selection already keeps: an integration is scoped before it is exposed (`apps/moab/selected_context.py`, `_clean`). An unassigned or inaccessible integration's data simply does not appear.

## Drafting: Auto Ontology and the packs

NVIDIA Auto Ontology is the drafting engine, run nightly; its diffs land as DRAFT registry changes. The integration packs (#282 pilot, #326 fleet) are its legwork, done in advance: each pack's wiki documents the STAGED schema (drafts come out shaped like our data, with our names), and its descriptors and synonyms borrow shared terms, pre-aligning vocabularies across integrations so the drafter half-makes the cross-schema connections. What remains human is review at the apply gate, plus genuine identity judgments (is Square's customer the same object as QuickBooks' customer).

Authority never sits with the drafter: at the audited upstream commit, Auto Ontology's "certified" flag is never read on its query path — definitions enter the prompt as guidance and the model still writes its own SQL. Applied-version enforcement therefore lives in OUR composer and read path.

Top-down / bottom-up (owner's principle): experts define entities, properties, relations and constraints; extraction from docs and reviews drafts from below. Bottom-up drafts are never authoritative alone; the version/apply gate is the top-down step.

## Versioning (settled Dec 20, 2026)

The ontology is versioned like the Smart Board policy: a sidecar version selector with apply / test / roll back, and removable versions. The nightly run lands a DRAFT; Analytics consumes only the APPLIED version. Change detection hashes the METADATA LAYER ONLY — never record data, never field names. Turning the layer off (the per-user Asql Search toggle) falls back to traditional keyword/literal methods. The nightly floorplan / schema map and data dictionary render in system docs via Help, in-app behind sign-in at view time — never as an exportable file.

## Why this shape

- **Business application glue.** ABOS connects what clients already run rather than replacing it. The ontology is what makes the connections answer questions.
- **No context prerequisite.** With connections built across schema, the question carries its own context; the composer stops needing the user to aim it.
- **Trust through inspectability.** Measured weights, visible layer tags, and clarifying questions instead of silent guesses — the system shows its reasoning at exactly the points a business owner would ask.

## Refinements (owner, Dec 22, 2026)

Two rules settled after the first draft of this record; both are part of the design.

### Routing weights are tabulated counts

Every semantics map at every layer tabulates the word and synonym counts in its mappings. Those counts ARE the routing weights — measured from the enterprise's own schema, data dictionary, and the nouns in its data, never trained and never hand-tuned. Confidence is weight dominance: when one route's weights dominate, resolution snaps to it; when weights are fairly even across candidate routes, no route dominates and the clarifying question fires (a threshold on measured evenness, not a judgment call). The weights are inspectable — the counts can be shown — and deterministic for a given applied ontology version. The nightly run recomputes them.

### Ontology placement follows scope

A business domain's ontology lives in that domain's Mecro folder; only the cross-domain spine sits in Macro. An app's own material — raw vendor docs, wiki, descriptors, synonyms — lives in the app's Micro folder. Placement follows scope at every level, and the define-once rule holds along any root-to-leaf path: no term is defined twice on the path, and a Micro pack references a wider layer's term rather than restating it.
