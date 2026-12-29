# branch

One branch the collector stored. Bottom-up, the payload is the branch detail in `raw/get-a-branch.txt` (`GET /repos/{owner}/{repo}/branches/{branch}`), including the tip commit and the branch protection object. The collector enumerates names with the branch list and fetches that detail for each reachable branch. The staged row is that detail.

Preferred label: GitHub branch
Synonyms: Git branch

## Fields

### source_record

Repository and record key.

Preferred label: Repository and record key
Synonyms: branch key

### name

Branch name.

Preferred label: Branch name
Synonyms: ref name

### sha

Commit SHA at the branch head.

Preferred label: Commit SHA at the branch head
Synonyms: branch head SHA

### protected

Whether GitHub reports the branch as protected.

Preferred label: Whether GitHub reports the branch as protected
Synonyms: branch protection flag
