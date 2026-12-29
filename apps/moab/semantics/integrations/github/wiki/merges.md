# merges

Display count of recent merges into the repository default branch, capped at ten for the existing roster metric. The collector stages the complete closed pull listing separately. Sum `count` to aggregate the display metric.

This dataset cites no schema.org type. The count is the collector's, and it stops at ten.

Preferred label: recent merge count
Synonyms: recent merges, merge count

## Fields

### source_record

The repository slug, the name without the owner.

Preferred label: repository slug
Synonyms: repo slug, record key

### count

How many recent merges into the default branch the collector proved. The value is from zero through ten. It is not a count of every merged pull request, and it is not a property of one pull object in `raw/list-pull-requests.txt`. This field cites no standard term.

Preferred label: recent merges proved
Synonyms: recent merge count, number of merges

## Notes

A failed pull listing produces a failed summary row.
