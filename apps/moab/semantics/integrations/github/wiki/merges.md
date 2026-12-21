# merges

How many of the ten newest merges into the default branch the collector proved for one repository. Bottom-up, the collector walks closed pull requests from `raw/list-pull-requests.txt`, newest update first, and stops at ten merges or ten pages. This is the recent-merge count to display. Sum `count`. Each repository has one row, so counting rows is a different number.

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

When ten pages are not enough to prove the ten newest merges, the collector stores a failed row and there is no count.
