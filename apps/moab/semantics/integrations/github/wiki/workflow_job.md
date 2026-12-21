# workflow_job

One GitHub Actions job the collector stored. Bottom-up, the payload is the workflow job object in `raw/list-jobs-for-a-workflow-run.txt` (`GET /repos/{owner}/{repo}/actions/runs/{run_id}/jobs`). Every repository contributes the jobs on its default-branch head. junglestem/stemcell-canopy and junglestem/stemcell-moab also contribute the jobs on each open pull request's head commit. The collector does not call the check-runs API. The roster asks "Is CI green?", "Which checks are failing?", and "What is the CI status?" against this job stream and the `main_ci` rollup.

This dataset cites no schema.org type.

Preferred label: workflow job
Synonyms: Actions job, CI job

## Fields

### source_record

The collector's record key: the repository slug, the commit SHA, and the job id, separated by colons.

Preferred label: job key
Synonyms: workflow job key, record key

### id

The job id. Bottom-up, it is the payload field `id` in `raw/list-jobs-for-a-workflow-run.txt`. This field cites no standard term.

Preferred label: job id
Synonyms: workflow job id, job number

### run_id

The workflow run this job belongs to. Bottom-up, it is the payload field `run_id` in `raw/list-jobs-for-a-workflow-run.txt`. Runs themselves are listed in `raw/list-workflow-runs-for-a-repository.txt`. This field cites no standard term.

Preferred label: workflow run
Synonyms: run id, workflow run id

### name

The job's name. Bottom-up, it is the payload field `name` in `raw/list-jobs-for-a-workflow-run.txt`. This field cites no standard term. The repository's own name is the `repository` dataset.

Preferred label: job name
Synonyms: check name, job title

### workflow_name

The workflow's name. Bottom-up, it is the payload field `workflow_name` in `raw/list-jobs-for-a-workflow-run.txt`. This field cites no standard term.

Preferred label: workflow name
Synonyms: workflow, pipeline name

### head_sha

The commit SHA the job ran. Bottom-up, it is the payload field `head_sha` in `raw/list-jobs-for-a-workflow-run.txt`. This field cites no standard term.

Preferred label: commit SHA
Synonyms: head commit, head SHA

### status

The job's lifecycle phase. Bottom-up, it is the payload field `status` in `raw/list-jobs-for-a-workflow-run.txt`. The pinned description lists `queued`, `in_progress`, `completed`, `waiting`, `requested`, and `pending`. This field cites no standard term.

Preferred label: job status
Synonyms: run status, lifecycle phase

### conclusion

The job's outcome once it has completed. Bottom-up, it is the payload field `conclusion` in `raw/list-jobs-for-a-workflow-run.txt`. The pinned description lists `success`, `failure`, `neutral`, `cancelled`, `skipped`, `timed_out`, and `action_required`. The staged text is empty when GitHub sends no conclusion. This is the vendor outcome, not the `main_ci` rollup. This field cites no standard term.

Preferred label: job result
Synonyms: job conclusion, job outcome

### started_at

When the job started. Bottom-up, it is the payload field `started_at` in `raw/list-jobs-for-a-workflow-run.txt`, an ISO 8601 timestamp staged as text. This field cites no standard term.

Preferred label: job start
Synonyms: started at, start time

### completed_at

When the job finished. Bottom-up, it is the payload field `completed_at` in `raw/list-jobs-for-a-workflow-run.txt`, an ISO 8601 timestamp staged as text. Empty while the job has not finished. This field cites no standard term.

Preferred label: job finish
Synonyms: completed at, finish time
