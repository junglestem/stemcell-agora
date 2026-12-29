# pull

One open or closed pull request from the paginated repository listing. Closed pulls include merged and unmerged requests. Use `open_count` for the open count and `merges` for the recent default-branch merge count.

This dataset cites no schema.org type. A pull request has no borrowed entity noun here.

Preferred label: pull request
Synonyms: PR, change request

## Fields

### source_record

The collector's record key: the repository slug, a hash sign, and the pull request number. The read catalog adds this key beside the payload.

Preferred label: pull request key
Synonyms: PR key, pull key

### number

The pull request number. Bottom-up, it is the payload field `number` in `raw/list-pull-requests.txt`. This field cites no standard term.

Preferred label: pull request number
Synonyms: PR number, pull number

### title

The pull request title. Bottom-up, it is the payload field `title` in `raw/list-pull-requests.txt`. Top-down, that text is the schema.org name (https://schema.org/name).

Preferred label: pull request title
Synonyms: PR title, pull title
Alignment: https://schema.org/name

### state

The pull request state GitHub stored. Bottom-up, it is the payload field `state` in `raw/list-pull-requests.txt`. An open pull request is `open`. A merged pull request is `closed`. This field cites no standard term.

Preferred label: pull request state
Synonyms: PR state, pull state

### created_at

When the pull request was opened. Bottom-up, it is the payload field `created_at` in `raw/list-pull-requests.txt`, an ISO 8601 timestamp staged as text. Top-down, that instant is schema.org dateCreated (https://schema.org/dateCreated).

Preferred label: opened at
Synonyms: creation time, date opened
Alignment: https://schema.org/dateCreated

### merged_at

When the pull request was merged. Bottom-up, it is the payload field `merged_at` in `raw/list-pull-requests.txt`, an ISO 8601 timestamp staged as text. Empty when the pull request is not merged. This field cites no standard term.

Preferred label: merged at
Synonyms: merge time, date merged

### body

Pull request description as Markdown.

Preferred label: Pull request description as Markdown
Synonyms: PR Markdown body

### body_text

Rendered plain-text pull request description.

Preferred label: Rendered plain-text pull request description
Synonyms: PR text body

### body_html

Rendered HTML pull request description.

Preferred label: Rendered HTML pull request description
Synonyms: PR HTML body
