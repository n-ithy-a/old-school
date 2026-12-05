"""Echo ingest CLI. Runs with database administrator access; it does not check workspace membership.

    python -m app.ingest create-workspace "Example Company"
    python -m app.ingest folder ../dataset/artifacts --workspace ID [--exclude PATH]... [--no-embeddings]
    python -m app.ingest folder ../dataset/seeds/mongo --mongo-seeds --workspace ID
    python -m app.ingest folder ../dataset/artifacts --mongo-seeds ../dataset/seeds/mongo --workspace ID
    python -m app.ingest extract --workspace ID [--since 2026-01-01 --until 2026-02-01] [--no-embeddings]
"""
import argparse
import sys
from pathlib import Path

from app.connectors.folder import ALWAYS_EXCLUDED, FolderConnector, FolderImport, find_manifest


def _embedder(disabled: bool):
    if disabled:
        return None
    from app.ingest.embeddings import FastEmbedder

    return FastEmbedder()


def _date(value: str):
    from app.ingest.parse import timestamp

    parsed = timestamp(value)
    if parsed is None:
        raise argparse.ArgumentTypeError(f"not a date: {value}")
    return parsed


def create_workspace(name: str) -> str:
    from app.db.models import Workspace
    from app.db.session import SessionLocal

    with SessionLocal.begin() as session:
        workspace = Workspace(name=name)
        session.add(workspace)
        session.flush()
        return workspace.id


def import_folder(args) -> int:
    from app.db.session import SessionLocal
    from app.ingest.service import WorkspaceEvidence

    loads: list[tuple[str, FolderImport]] = []
    path = Path(args.path)
    if args.mongo_seeds is True:
        loads.append((str(path), FolderConnector(path, args.exclude).load_mongo_seeds()))
    else:
        loads.append((str(path), FolderConnector(path, args.exclude).load()))
        if args.mongo_seeds:
            # The evidence folder's manifest also describes seed records (identity, dates and ACLs).
            seeds = Path(args.mongo_seeds)
            loads.append((str(seeds), FolderConnector(seeds, args.exclude, manifest=find_manifest(path.resolve()))
                          .load_mongo_seeds()))

    embedder = _embedder(args.no_embeddings)
    for location, loaded in loads:
        with SessionLocal.begin() as session:
            result = WorkspaceEvidence(session, args.workspace).write(
                location=location, artifacts=loaded.artifacts, embedder=embedder, directory=loaded.directory)
        print(f"{location}")
        print(f"  files read: {len(loaded.files)}")
        print(f"  artifacts: {result.artifacts} new, {result.replaced} replaced, {result.unchanged} unchanged")
        print(f"  spans: {result.spans}" + (f" ({result.embedded} embedded)" if embedder else " (no embeddings)"))
        if result.people:
            print(f"  people: {result.people}")
        totals: dict[str, int] = {}
        for artifact in loaded.artifacts:
            totals[artifact.type] = totals.get(artifact.type, 0) + 1
        for kind in sorted(totals):
            print(f"    {kind}: {totals[kind]} artifacts, {sum(len(a.spans) for a in loaded.artifacts if a.type == kind)} spans")
        for skipped in loaded.skipped:
            print(f"  excluded: {skipped}")
        if loaded.unlisted:
            print(f"  not in manifest, imported as restricted: {', '.join(loaded.unlisted)}")
        for warning in loaded.warnings:
            print(f"  warning: {warning}")
    return 0


def extract(args) -> int:
    from app.db.session import SessionLocal
    from app.extract.extractor import run_workspace
    from app.llm.client import LLMClient

    client = LLMClient(SessionLocal)
    if client.sdk is None:
        print("Set GEMINI_API_KEY in .env before running extraction.", file=sys.stderr)
        return 2
    result = run_workspace(SessionLocal, args.workspace, client, _embedder(args.no_embeddings),
                           since=args.since, until=args.until)
    print(f"extracted: {result['extracted']}, unchanged: {result['unchanged']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.ingest", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create-workspace", help="create a workspace and print its ID")
    create.add_argument("name")

    folder = commands.add_parser("folder", help="import an evidence folder, Slack export or Mongo seed folder")
    folder.add_argument("path")
    folder.add_argument("--workspace", required=True)
    folder.add_argument("--exclude", action="append", default=[], metavar="RELATIVE_PATH",
                        help=f"skip a folder or file; {', '.join(sorted(ALWAYS_EXCLUDED))} are always skipped")
    folder.add_argument("--mongo-seeds", nargs="?", const=True, default=None, metavar="DIR",
                        help="treat PATH as Extended JSON Mongo seeds, or also import DIR as seeds")
    folder.add_argument("--no-embeddings", action="store_true")

    run = commands.add_parser("extract", help="extract graph records from imported evidence")
    run.add_argument("--workspace", required=True)
    run.add_argument("--since", type=_date, help="only artifacts dated on or after this date")
    run.add_argument("--until", type=_date, help="only artifacts dated before this date")
    run.add_argument("--no-embeddings", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "create-workspace":
        print(create_workspace(args.name))
        return 0
    if args.command == "folder":
        return import_folder(args)
    return extract(args)


if __name__ == "__main__":
    raise SystemExit(main())
