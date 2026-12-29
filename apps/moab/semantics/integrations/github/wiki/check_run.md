# check_run

One check execution for a staged repository ref, including earlier executions. When a ref has more than 1,000 check suites, the collector lists check runs by suite to cover the full history.

Preferred label: GitHub check run
Synonyms: check execution

## Fields

### source_record

Repository and record key.

Preferred label: Repository and record key
Synonyms: check run key

### id

GitHub check run ID.

Preferred label: GitHub check run ID
Synonyms: check run identifier

### name

Check name.

Preferred label: Check name
Synonyms: check label

### head_sha

Commit associated with the check.

Preferred label: Commit associated with the check
Synonyms: check commit SHA

### status

Execution state.

Preferred label: Execution state
Synonyms: check state

### conclusion

Result after completion.

Preferred label: Result after completion
Synonyms: check result

### started_at

When the check started.

Preferred label: When the check started
Synonyms: check start time

### completed_at

When the check finished.

Preferred label: When the check finished
Synonyms: check completion time

### details_url

URL provided by the check for its details.

Preferred label: URL provided by the check for its details
Synonyms: check details link
