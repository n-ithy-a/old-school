import argparse
import json
from dataclasses import asdict
from pathlib import Path

from app.connectors.folder import FolderConnector
from app.db.models import Workspace
from app.db.session import SessionLocal
from app.engines.premise_monitor import monitor
from app.extract.extractor import run_workspace
from app.ingest.embeddings import FastEmbedder
from app.ingest.service import WorkspaceEvidence
from app.llm.client import LLMClient


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage Echo workspaces and import evidence")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-workspace")
    create.add_argument("name")
    ensure = commands.add_parser("ensure-workspace", help="Print the ID of the named workspace, creating it if missing")
    ensure.add_argument("name")
    ingest = commands.add_parser("folder")
    ingest.add_argument("path", type=Path)
    ingest.add_argument("--workspace", required=True)
    ingest.add_argument("--exclude", action="append", default=[])
    ingest.add_argument("--no-embeddings", action="store_true")
    ingest.add_argument("--mongo-seeds", action="store_true", help="Import one evidence artifact per Extended JSON record")
    ingest.add_argument("--monitor", action="store_true", help="Check imported evidence against existing premises")
    extract = commands.add_parser("extract", help="Build graph records from imported evidence")
    extract.add_argument("--workspace", required=True)
    extract.add_argument("--no-embeddings", action="store_true")
    extract.add_argument("--artifact", action="append", default=[], help="Limit extraction to an artifact ID/native ID; repeat as needed")
    repair = commands.add_parser("repair", help="Re-extract pending evidence and recompute premise checks")
    repair.add_argument("--workspace", required=True)
    repair.add_argument("--no-embeddings", action="store_true")
    repair.add_argument("--artifact", action="append", default=[], help="Limit re-extraction to an artifact ID/native ID; repeat as needed")
    repair.add_argument("--force", action="store_true", help="Re-extract even artifacts already processed by an earlier model")
    check = commands.add_parser("monitor", help="Check newer evidence for changes to existing premises")
    check.add_argument("--workspace", required=True)
    check.add_argument("--artifact", help="Limit scanning to one imported artifact ID or native ID")
    check.add_argument("--max-batches", type=int, default=50, help="Maximum evidence batches sent to the model")
    github = commands.add_parser("github", help="Sync GitHub issues (GITHUB_REPO) into a workspace")
    github.add_argument("--workspace", required=True)
    github.add_argument("--full", action="store_true", help="Ignore the stored cursor and re-read every issue")
    github.add_argument("--no-follow-up", action="store_true", help="Skip extraction and the premise monitor")
    github.add_argument("--no-embeddings", action="store_true")
    args = parser.parse_args()

    if args.command == "github":
        from app.jobs.github_sync import sync_workspace

        print(json.dumps(sync_workspace(args.workspace, full=args.full, follow_up=not args.no_follow_up,
                                        embedder=None if args.no_embeddings else FastEmbedder()), default=str))
        return

    if args.command == "monitor" or (args.command == "folder" and args.monitor):
        client = LLMClient(SessionLocal)
        if not client.settings.llm_api_key:
            parser.error("GROQ_API_KEY is required for premise checks")
        if args.command == "monitor":
            if args.max_batches < 1:
                parser.error("--max-batches must be positive")
            print(json.dumps(monitor(SessionLocal, args.workspace, client, artifact=args.artifact,
                                     max_calls=args.max_batches)))
            return

    if args.command in {"extract", "repair"}:
        client = LLMClient(SessionLocal)
        if not client.settings.llm_api_key:
            parser.error("GROQ_API_KEY is required for extraction")
        result = run_workspace(SessionLocal, args.workspace, client,
                               None if args.no_embeddings else FastEmbedder(), selectors=args.artifact,
                               force=args.command == "repair" and args.force)
        if args.command == "repair":
            result["monitor"] = monitor(SessionLocal, args.workspace, client)
        print(json.dumps(result))
        return

    with SessionLocal.begin() as session:
        if args.command == "create-workspace":
            workspace = Workspace(name=args.name)
            session.add(workspace)
            session.flush()
            result = {"workspace_id": workspace.id}
        elif args.command == "ensure-workspace":
            from sqlalchemy import select

            workspace = session.scalars(select(Workspace).where(Workspace.name == args.name)
                                        .order_by(Workspace.created_at)).first()
            if workspace is None:
                workspace = Workspace(name=args.name)
                session.add(workspace)
                session.flush()
            result = {"workspace_id": workspace.id}
        else:
            connector = FolderConnector(args.path, exclude=tuple(args.exclude), mongo_seeds=args.mongo_seeds)
            artifacts = connector.read()
            directory = connector.directory(artifacts)
            stats = WorkspaceEvidence(session, args.workspace).write(
                location=str(connector.root), artifacts=artifacts,
                embedder=None if args.no_embeddings else FastEmbedder(),
                directory=directory, exclude=tuple(args.exclude),
            )
            result = {**asdict(stats), "warnings": connector.warnings}
    if args.command == "folder" and args.monitor:
        result["monitor"] = monitor(SessionLocal, args.workspace, client, source_location=str(connector.root))
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
