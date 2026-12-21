# gate

A required merge check staged for junglestem/stemcell-canopy and junglestem/stemcell-moab. Each row names one of the five factory checks: contracts, tests, sec-gitleaks, sec-pip-audit, or sec-semgrep.

Preferred label: required merge check
Synonyms: merge gate, named check

## Fields

### source_record

The collector record key combines the repository slug and check name.

Preferred label: check record key
Synonyms: gate record identifier

### check

The name of the required check.

Preferred label: check name
Synonyms: required check name

## Notes

The staged payload also contains per-pull check states under `pulls`. Analytics projects the check name only.
