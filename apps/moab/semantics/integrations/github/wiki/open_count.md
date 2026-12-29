# open_count

How many open pull requests the collector saw for one repository. Bottom-up, the collector reads all pages of open pull requests from `raw/list-pull-requests.txt` and stores the total on `number`. This is the open-pull count to display. Sum `number`. Each repository has one row, so counting rows is a different number. The operations lexicon maps the concept "open pull requests" (open prs, open pr, pull requests, pull request, prs) to this count, and the roster asks "How many open PRs are there?" and "How many pull requests are open?"

This dataset cites no schema.org type. The count is the collector's count, not a vendor property.

Preferred label: open pull request count
Synonyms: open pull requests, open PR count

## Fields

### source_record

The repository slug, the name without the owner. Filter on it for one repository's open count.

Preferred label: repository slug
Synonyms: repo slug, record key

### number

The count of open pull requests across all pages the collector read. Sum this field to show the count. The value is the count the collector stored, not a property of one pull request in `raw/list-pull-requests.txt`. This field cites no standard term.

Preferred label: open count
Synonyms: number of open pull requests, open PR total
