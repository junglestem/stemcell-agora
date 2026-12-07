"""Start a local PostgreSQL 16 for development on a machine with no Postgres server.

    .venv/bin/python tools/localdb.py          # starts (or reuses) the cluster, prints DATABASE_URL

Uses the pgserver wheel (the `localdb` extra in pyproject.toml). Data lives in ./.localdb (gitignored); the
server keeps running after this script exits and is reachable on a unix socket in that directory.
"""
from pathlib import Path

import pgserver

ROOT = Path(__file__).resolve().parents[1]
DATABASE = "agora"


def main() -> None:
    server = pgserver.get_server(ROOT / ".localdb", cleanup_mode=None)
    exists = server.psql(f"SELECT 1 FROM pg_database WHERE datname = '{DATABASE}';")
    if "1 row" not in str(exists):
        server.psql(f"CREATE DATABASE {DATABASE};")
    print(f"DATABASE_URL=postgres://postgres@/{DATABASE}?host={ROOT / '.localdb'}")


if __name__ == "__main__":
    main()
