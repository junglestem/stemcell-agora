# GitHub

Staged GitHub records for every repository the collector token can read. Bottom-up, the pages in this wiki are the read catalog: the datasets and fields Analytics can query, drafted from those staged records, from the pinned vendor text in `raw/`, and from questions the operations lexicon already asks. There is no query-history extract in this pack. Query history is per-person runtime data. Synonyms on these pages are the names a question may use.

The collector lists the token's repositories, then reads each repository, one page of its open pull requests, the recent merges into its default branch, and the Actions jobs on that default-branch head. It sends `Accept: application/vnd.github+json` and `X-GitHub-Api-Version: 2022-11-28`.

Top-down, this pack borrows Schema.org terms where a term exists, and states no Dublin Core or FIBO term. Those vocabularies land with the packs they belong to. A borrowed term is an alignment on the page that uses it. The export copies the wiki.

Preferred label: GitHub
Synonyms: source control, Git repositories

## Outside the read catalog

The collector also stages a `gate` dataset, and only for junglestem/stemcell-canopy and junglestem/stemcell-moab. Each gate row is one named check: `contracts`, `tests`, `sec-gitleaks`, `sec-pip-audit`, or `sec-semgrep`. The payload is `check` and `pulls`, one state per open pull request: pending, success, failure, or missing. The read catalog does not project `gate`, so the export has no gate term. The saved question "What is blocking merges?" is about that gate on the factory repository.

A `main_ci` payload also carries `failing_names` and `pending_names`. The read catalog projects `conclusion` and `total` only, so those two names are not terms.

The collector never calls the check-runs API. A repository whose payload `owner.login` is not the owner in the repository path is rejected and not staged. A row is stored only when the integration's target scope names that owner account.

## How a term is certified

Bottom-up drafts the term from the staged schema, the matching extract under `raw/`, and the operations lexicon (kind words for a repo, the "open pull requests" concept, and the roster questions about repos, open PRs, and CI). Top-down, Schema.org constrains the draft where it has a term. The wiki states the preferred label, the alternate labels, any broader or narrower relation, and any alignment. The emitter copies those lines and invents none of them. A page that omits its preferred label fails the export.
