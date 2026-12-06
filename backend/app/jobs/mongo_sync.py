"""Backfill and follow one approved MongoDB collection."""
import argparse
from datetime import datetime, timezone
import json
import time

from bson import json_util
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from sqlalchemy import select

from app.config import get_settings
from app.connectors.mongodb import Mapping, document_key, map_record
from app.db.evidence import Artifact, Source
from app.db.session import SessionLocal
from app.ingest.embeddings import FastEmbedder
from app.ingest.service import WorkspaceEvidence, stable_id


def connection(workspace):
    uri = get_settings().echo_mongo_uris.get(workspace)
    if not uri or not uri.startswith(("mongodb://", "mongodb+srv://")):
        raise ValueError("Configure a MongoDB URI for this workspace")
    return MongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=4000, timeoutMS=12000)


def collection(client, namespace):
    database, _, name = namespace.partition(".")
    return client[database][name].with_options(read_concern=ReadConcern("majority"))


def approved_source(session, workspace, mapping):
    source_id = stable_id(workspace, "mongodb", mapping.stream)
    found = session.get(Source, (workspace, source_id))
    if found is None:
        found = Source(workspace_id=workspace, id=source_id, kind="mongodb", location=mapping.stream, config={})
        session.add(found)
    payload = mapping.model_dump(mode="json", by_alias=True)
    if payload != found.config.get("mapping"):
        found.config = {**found.config, "mapping": payload, "reconcile": True}
    session.flush()
    return found


def _remove(evidence, source, artifact_id):
    artifact = evidence.session.get(Artifact, (source.workspace_id, artifact_id))
    if artifact is None or artifact.source_id != source.id:
        return None
    return evidence.delete(artifact)


def _sum(target, result):
    if result is None:
        return
    for name, count in result.items():
        target[name] = target.get(name, 0) + count
    target["artifacts"] = target.get("artifacts", 0) + 1


def sync_once(sessions, client, workspace, source_id, embedder, *, reconcile=False, limit=100):
    with sessions.begin() as session:
        evidence = WorkspaceEvidence(session, workspace)
        evidence.lock()
        source = session.get(Source, (workspace, source_id))
        if source is None or source.kind != "mongodb":
            raise ValueError("Approved MongoDB source not found in this workspace")
        state = dict(source.config)
        mapping = Mapping.model_validate(state["mapping"])
        records = collection(client, mapping.stream)
        result = {"upserts": 0, "events": 0, "removed": {}}
        if reconcile or state.get("reconcile") or not (state.get("resume") or state.get("started_at")):
            # Capture a starting point before reading the collection so concurrent writes replay afterward.
            handshake = client.admin.command("hello")
            start = handshake.get("operationTime") or handshake.get("$clusterTime", {}).get("clusterTime")
            if start is None:
                raise ValueError("MongoDB change streams require a replica set or a sharded cluster")
            seen = set()
            with records.find().batch_size(100) as cursor:
                batch = []
                for raw in cursor:
                    artifact = map_record(mapping, raw)
                    seen.add(evidence.artifact_id(source.id, artifact))
                    batch.append(artifact)
                    if len(batch) == 100:
                        _write(evidence, source, batch, embedder, result)
                        batch = []
                if batch:
                    _write(evidence, source, batch, embedder, result)
            ids = list(session.scalars(select(Artifact.id).where(
                Artifact.workspace_id == workspace, Artifact.source_id == source.id,
            )))
            for missing in set(ids) - seen:
                _sum(result["removed"], _remove(evidence, source, missing))
            state = {**source.config, "started_at": json_util.dumps(start), "resume": None, "reconcile": False}
        else:
            options = {"resume_after": json_util.loads(state["resume"])} if state.get("resume") else {
                "start_at_operation_time": json_util.loads(state["started_at"]),
            }
            with records.watch(max_await_time_ms=700, **options) as stream:
                for _ in range(limit):
                    event = stream.try_next()
                    if event is None:
                        break
                    result["events"] += 1
                    operation = event["operationType"]
                    if operation in {"drop", "rename", "dropDatabase", "invalidate"}:
                        ids = list(session.scalars(select(Artifact.id).where(
                            Artifact.workspace_id == workspace, Artifact.source_id == source.id,
                        )))
                        for artifact_id in ids:
                            _sum(result["removed"], _remove(evidence, source, artifact_id))
                        state["reconcile"] = True
                        break
                    if operation not in {"insert", "replace", "update", "delete"}:
                        continue
                    native = event["documentKey"]["_id"]
                    # Read the current majority-committed record. A replayed delete must not erase a replacement.
                    raw = records.find_one({"_id": native})
                    if raw is None:
                        artifact_id = stable_id(source.id, "mongodb", document_key(native))
                        _sum(result["removed"], _remove(evidence, source, artifact_id))
                    else:
                        _write(evidence, source, [map_record(mapping, raw)], embedder, result)
                if stream.resume_token is not None:
                    state["resume"] = json_util.dumps(stream.resume_token)

        source.config = {**state, "synced_at": datetime.now(timezone.utc).isoformat(),
                         "last_cascade": result["removed"] or state.get("last_cascade")}
        return result


def _write(evidence, source, artifacts, embedder, result):
    stats = evidence.write(location=source.location, artifacts=artifacts, embedder=embedder,
                           directory=[], source_kind="mongodb")
    result["upserts"] += stats.artifacts - stats.unchanged


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--reconcile", action="store_true", help="Compare a fresh collection snapshot with Echo")
    parser.add_argument("--no-embeddings", action="store_true")
    args = parser.parse_args()
    try:
        embedder = None if args.no_embeddings else FastEmbedder()
        with connection(args.workspace) as client:
            first = True
            while first or args.follow:
                try:
                    result = sync_once(SessionLocal, client, args.workspace, args.source, embedder,
                                       reconcile=first and args.reconcile)
                    if first or result["upserts"] or result["removed"]:
                        print(json.dumps(result), flush=True)
                    first = False
                except OperationFailure as error:
                    if error.code in {136, 237, 280, 286, 40573}:
                        parser.error("MongoDB cannot resume this checkpoint. Check the replica set and run --reconcile.")
                    raise
                except PyMongoError as error:
                    if not args.follow or isinstance(error, OperationFailure):
                        raise
                    print(f"MongoDB temporarily unavailable ({type(error).__name__}); retrying.", flush=True)
                    time.sleep(3)
                if args.follow:
                    time.sleep(0.5)
    except (ValueError, PyMongoError) as error:
        parser.error(str(error) if not isinstance(error, PyMongoError) else type(error).__name__)
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
