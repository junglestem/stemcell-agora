# Integration packs

One directory per prepared integration. The GitHub pack is the pattern. A later pack is the same shape and needs no new emitter code, as long as its datasets are the read catalog in `apps/moab/read_models/staged.py`.

```
integrations/<integration>/
  raw/PIN.txt          vendor docs pin: source URL, version, date
  raw/*.txt            that version's vendor documentation, text only
  wiki/index.md        what this pack is, and anything staged but not in the read catalog
  wiki/<dataset>.md    one page per read-catalog dataset
```

`emit_ossie <integration>` compiles the wiki into Apache Ossie YAML. The YAML is not stored. The wiki is the source of the descriptions, the preferred labels, the synonyms, and any broader, narrower, or alignment line the page states. The read catalog is the check that every dataset and field is one this codebase stages. A missing dataset page, a page for a dataset the catalog does not have, a field the catalog does not project, or a term with no preferred label fails the command.

Bottom-up, a page is drafted from the staged schema, the pinned vendor text in `raw/`, and the questions this codebase already asks. Top-down, the page cites a standard term where one exists: Schema.org for this GitHub pack, Dublin Core for document-like packs, FIBO for finance packs. The emitter copies those lines. It does not invent them.

A dataset page has this shape:

```
# <dataset>

What the row is, in sentences. Name the staged payload and the raw extract. Cite a standard term in the prose where one exists.

Preferred label: the one name for this concept
Synonyms: natural phrase, another phrase
Broader: a broader concept, only when the page states one
Alignment: https://schema.org/Example

## Fields

### source_record

What the collector uses as the record key.

Preferred label: a phrase a person would say
Synonyms: another phrase

### <field>

What the staged value means.

Preferred label: a phrase a person would say
Synonyms: another phrase
Alignment: https://schema.org/name

## Notes

Optional. Caveats that are not fields. They are exported as instructions, not as terms.
```

`Broader`, `Narrower`, and `Alignment` are optional. `Preferred label` and `Synonyms` are required on the index, on every dataset, and on every field. `coverage.toml` names every other staged integration and why it has no pack yet.
