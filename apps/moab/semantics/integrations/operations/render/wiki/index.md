# Render

The collector reads Render REST v1 for the configured owner. It lists services with previews excluded and requests one deploy per service. Owner scope comes from the request. A conflicting owner on the payload fails the poll. The service list is a complete snapshot after successful pagination. Deploy records are retained by deploy key and the read is limited to the first deploy returned per service on each poll.

Both staged payloads are the objects inside the list wrappers. Pagination cursors stay with the API response. See the two pinned extracts in `raw/`. The Schema.org alignments borrow shared terms. These wiki pages are draft material.

Bottom-up, the wiki uses the staged payload and the pinned vendor reference. Top-down, field mappings reference shared terms and borrow standard alignments where they fit.

Preferred label: Render
Synonyms: Render hosting, Render workspace
