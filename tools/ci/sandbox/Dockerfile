# CI job image for the tests job (container tier, jstem-devops #54).
# Python 3.12, git, and CA certs are baked in so the job installs nothing as root.
# The image is tagged by the hash of this file (see run-job.sh), so editing it builds a new tag.
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# The job copies the checkout in here (docker cp) and runs as the runner's uid; /work is the only writable project path.
RUN mkdir /work && chmod 1777 /work
WORKDIR /work
