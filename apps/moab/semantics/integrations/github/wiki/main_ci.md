# main_ci

The collector's summary of Actions jobs on the default-branch head. Bottom-up, only junglestem/stemcell-canopy and junglestem/stemcell-moab get a row. Other repositories have no `main_ci` row. `conclusion` is the collector's rollup of the jobs in `raw/list-jobs-for-a-workflow-run.txt`, not a value GitHub returns on its own. The roster asks "Is CI green?", "What is the CI status?", and "CI status".

This dataset cites no schema.org type. The rollup is this collector's.

Preferred label: main CI
Synonyms: default branch CI, CI status

## Fields

### source_record

The repository slug. Only the two factory repositories have a row.

Preferred label: repository slug
Synonyms: repo slug, record key

### conclusion

The collector's rollup of the distinct job names on the default-branch head. `failure` when any job failed or completed with an outcome other than success, neutral, or skipped. `pending` when none failed and a job has not completed. `success` when every job completed as success, neutral, or skipped. `none` when the head has no jobs. This field cites no standard term.

Preferred label: CI result
Synonyms: build result, CI conclusion

### total

How many distinct job names that rollup considered. This field cites no standard term.

Preferred label: job count
Synonyms: number of jobs, CI job total

## Notes

The staged payload also has `failing_names` and `pending_names`. The read catalog does not project them, so they are not terms.
