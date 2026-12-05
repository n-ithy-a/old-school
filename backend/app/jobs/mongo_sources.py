"""Supervise MongoDB sync: follow every approved MongoDB source in every workspace (used by docker compose)."""
import subprocess
import sys
import time

from sqlalchemy import select

from app.config import get_settings
from app.db.evidence import Source
from app.db.session import SessionLocal


def approved() -> set[tuple[str, str]]:
    with SessionLocal() as session:
        rows = session.scalars(select(Source).where(Source.kind == "mongodb")).all()
        configured = get_settings().echo_mongo_uris
        return {(row.workspace_id, row.id) for row in rows if row.workspace_id in configured}


def main() -> None:
    running: dict[tuple[str, str], subprocess.Popen] = {}
    announced = False
    while True:
        try:
            wanted = approved()
        except Exception as error:  # database not ready yet
            print(f"Waiting for the database ({type(error).__name__})", flush=True)
            time.sleep(5)
            continue
        if not wanted and not announced:
            print("No approved MongoDB sources yet. Approve a mapping on /sources; it is picked up within 15s.", flush=True)
            announced = True
        for key in wanted:
            process = running.get(key)
            if process is None or process.poll() is not None:
                workspace, source = key
                print(f"Following MongoDB source {source} for workspace {workspace}", flush=True)
                running[key] = subprocess.Popen([sys.executable, "-m", "app.jobs.mongo_sync", "--workspace", workspace,
                                                 "--source", source, "--follow"])
        time.sleep(15)


if __name__ == "__main__":
    main()
