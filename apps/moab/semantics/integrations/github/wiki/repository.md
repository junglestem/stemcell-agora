# repository

One GitHub repository the collector token can read. Bottom-up, the payload is the repository object in `raw/get-a-repository.txt` (`GET /repos/{owner}/{repo}`), and the fields below are the ones the read catalog projects. The operations lexicon calls this kind repo, repos, repository, repositories, or github, and the roster asks "What's the status of active repos?" and "What's the latest on GitHub?"

Top-down, schema.org's type for a body of source code is SoftwareSourceCode (https://schema.org/SoftwareSourceCode). This row is the repository that type records with its codeRepository property, so the borrowed type is SoftwareSourceCode. The page states no broader or narrower relation: the row is the repository, and SoftwareSourceCode is the code.

Preferred label: repository
Synonyms: repo, codebase
Alignment: https://schema.org/SoftwareSourceCode

## Fields

### source_record

The collector's record key for this repository: the repository slug, the name without the owner. Filter on it to keep a list or a count to one repository. The read catalog adds this key beside the payload. It is not a field in `raw/get-a-repository.txt`.

Preferred label: repository slug
Synonyms: repo slug, record key

### name

The repository's short name. Bottom-up, it is the payload field `name` in `raw/get-a-repository.txt`. Top-down, that value is the schema.org name (https://schema.org/name).

Preferred label: repository name
Synonyms: repo name, short name
Alignment: https://schema.org/name

### full_name

The owner and the repository name together, as GitHub stores them. Bottom-up, it is the payload field `full_name` in `raw/get-a-repository.txt`. Top-down, that string is the schema.org identifier (https://schema.org/identifier). The owner appears only inside this value.

Preferred label: repository identifier
Synonyms: full name, owner and repository
Alignment: https://schema.org/identifier

### description

The repository's description text. Bottom-up, it is the payload field `description` in `raw/get-a-repository.txt`, empty when GitHub has no description. Top-down, that text is the schema.org description (https://schema.org/description).

Preferred label: repository description
Synonyms: repo description, about text
Alignment: https://schema.org/description

### default_branch

The repository's default branch name. Bottom-up, it is the payload field `default_branch` in `raw/get-a-repository.txt`. This field cites no standard term.

Preferred label: default branch
Synonyms: main branch, trunk

### private

Whether the repository is private. Bottom-up, it is the payload field `private` in `raw/get-a-repository.txt`, true or false. This field cites no standard term.

Preferred label: private repository
Synonyms: visibility, hidden repository
