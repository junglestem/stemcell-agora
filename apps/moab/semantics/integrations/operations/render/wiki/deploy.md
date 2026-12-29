# deploy

The collector stages this data as `deploy`. Each `deploy` object from `raw/list-deploys.txt` (GET /v1/services/{serviceId}/deploys). Pages continue until the API returns a short page. An empty response adds no deploy.

Preferred label: Render deploy
Synonyms: service deployment, Render rollout

## Fields

### source_record

Service id, a colon, and deploy id. The service id is reused in the last segment if the deploy lacks an id.

Preferred label: Render deploy record key
Synonyms: collector key, staged identifier

### id

`id` supplies this projection. Render identifier of the deployment.

Preferred label: deploy identifier
Synonyms: deployment id
Alignment: https://schema.org/identifier

### status

`status` supplies this projection. Render lifecycle status such as live or build_failed.

Preferred label: deploy status
Synonyms: deployment state

### created_at

`createdAt` supplies this projection. When Render created the deploy.

Preferred label: deploy creation time
Synonyms: deployment start record

### finished_at

`finishedAt` supplies this projection. When the deploy finished, when reported.

Preferred label: deploy finish time
Synonyms: deployment completion time

### commit

`commit.id` supplies this projection. Commit id when the response has a Git commit object.

Preferred label: deploy commit
Synonyms: commit SHA
