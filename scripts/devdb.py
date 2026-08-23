"""Local-only fallback: runs a real embedded PostgreSQL 16 (via the `pgserver`
package) as a plain user process, no admin rights and no Docker required.

This exists solely because Docker Desktop needs an interactive admin (UAC)
prompt to install, which isn't available in an unattended environment. It is
NOT part of the shipped stack — docker-compose.yml + real Postgres 16 remains
the source of truth for dev/CI/prod per the architecture doc. Delete this file
once Docker Desktop is available; nothing else in the codebase imports it.

Usage: python scripts/devdb.py [data_dir]
Prints DEVDB_URI=<connection string> then blocks, keeping the server alive
until Ctrl+C / process kill.
"""
import sys
import time

import pgserver

data_dir = sys.argv[1] if len(sys.argv) > 1 else ".devdb"

srv = pgserver.get_server(data_dir)
print(f"DEVDB_URI={srv.get_uri()}", flush=True)

try:
    while True:
        time.sleep(3600)
except KeyboardInterrupt:
    pass
finally:
    srv.cleanup()
