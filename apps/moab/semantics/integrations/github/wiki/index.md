# GitHub

Staged GitHub records for every repository the collector token can read. Bottom-up, the pages in this wiki are the read catalog: the datasets and fields Analytics can query, drafted from those staged records, from the pinned vendor text in `raw/`, and from questions the operations lexicon already asks. There is no query-history extract in this pack. Query history is per-person runtime data. Synonyms on these pages are the names a question may use.

The collector pages through repositories, open and closed pull requests, branch names, branch commit histories, repository workflow runs, all workflow job attempts, and check runs for discovered commits and heads. Each staged branch is the detail read for that name. Pull requests use the full JSON media type for Markdown, plain-text, and HTML descriptions.

Top-down, this pack borrows Schema.org terms where a term exists, and states no Dublin Core or FIBO term. Those vocabularies land with the packs they belong to. A borrowed term is an alignment on the page that uses it. The export copies the wiki.

Preferred label: GitHub
Synonyms: source control, Git repositories

## Outside the read catalog

A `main_ci` payload also carries `failing_names` and `pending_names`. The read catalog projects `conclusion` and `total` only, so those two names are not terms.

A repository whose payload `owner.login` is not the owner in the repository path is rejected and not staged. The collector stages rows across owner accounts. Analytics applies the integration’s account filter alongside the org node and domain read grants.

## How a term is certified

Bottom-up drafts the term from the staged schema, the matching extract under `raw/`, and the operations lexicon (kind words for a repo, the "open pull requests" concept, and the roster questions about repos, open PRs, and CI). Top-down, Schema.org constrains the draft where it has a term. The wiki states the preferred label, the alternate labels, any broader or narrower relation, and any alignment. The emitter copies those lines and invents none of them. A page that omits its preferred label fails the export.
