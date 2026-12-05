"""Echo dataset and workspace CLI. Runs with database administrator access; it does not check membership.

Datasets (format: docs/DATASET_CONTRACT.md)
    python -m app.ingest validate-dataset ../dataset
    python -m app.ingest import ../dataset --workspace ID [--mongo-files | --no-mongo] [--dry-run] [--no-embeddings]
    python -m app.ingest folder ../dataset/artifacts --workspace ID [--exclude PATH]... [--no-embeddings]
    python -m app.ingest folder ../dataset/seeds/mongo --mongo-seeds --workspace ID
    python -m app.ingest mongo --workspace ID [--uri URI] [--manifest ../dataset/artifacts/_manifest.jsonl]

Workspaces
    python -m app.ingest create-workspace "Example Company"
    python -m app.ingest list-workspaces
    python -m app.ingest reset-workspace --workspace ID [--yes]     # drop records and glossary, keep evidence
    python -m app.ingest delete-workspace --workspace ID [--yes]    # drop the workspace and everything it owns

Extraction
    python -m app.ingest extract --workspace ID [--since 2026-08-01 --until 2026-09-01] [--retry-failed]

Imports are incremental: only new or changed artifacts are written, so running an import again is safe.
"""
import argparse
import sys
from collections import Counter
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


def _session():
    from app.db.session import SessionLocal

    return SessionLocal


def _workspace_or_exit(session, workspace_id: str):
    from app.db.models import Workspace

    workspace = session.get(Workspace, workspace_id)
    if workspace is None:
        print(f"No workspace {workspace_id}. Run list-workspaces to see them.", file=sys.stderr)
        raise SystemExit(2)
    return workspace


def create_workspace(name: str) -> str:
    from app.db.models import Workspace

    with _session().begin() as session:
        workspace = Workspace(name=name)
        session.add(workspace)
        session.flush()
        return workspace.id


def write(loads: list[tuple[str, FolderImport]], workspace_id: str, no_embeddings: bool, dry_run: bool) -> None:
    from app.ingest.service import WorkspaceEvidence

    embedder = None if dry_run else _embedder(no_embeddings)
    for location, loaded in loads:
        session = _session()()
        try:
            _workspace_or_exit(session, workspace_id)
            result = WorkspaceEvidence(session, workspace_id).write(
                location=location, artifacts=loaded.artifacts, embedder=embedder, directory=loaded.directory)
            session.rollback() if dry_run else session.commit()
        finally:
            session.close()
        print(f"{location}" + (" (dry run: nothing written)" if dry_run else ""))
        print(f"  files read: {len(loaded.files)}")
        print(f"  artifacts: {result.artifacts} new, {result.replaced} changed, {result.unchanged} unchanged")
        print(f"  spans: {result.spans}" + (f" ({result.embedded} embedded)" if embedder else " (no embeddings)"))
        if result.people:
            print(f"  people: {result.people}")
        totals: Counter[str] = Counter(artifact.type for artifact in loaded.artifacts)
        for kind in sorted(totals):
            spans = sum(len(a.spans) for a in loaded.artifacts if a.type == kind)
            print(f"    {kind}: {totals[kind]} artifacts, {spans} spans")
        for skipped in loaded.skipped:
            print(f"  excluded: {skipped}")
        if loaded.unlisted:
            print(f"  not in manifest, imported as restricted: {', '.join(loaded.unlisted)}")
        for warning in loaded.warnings:
            print(f"  warning: {warning}")


def import_folder(args) -> int:
    path = Path(args.path)
    loads: list[tuple[str, FolderImport]] = []
    if args.mongo_seeds is True:
        loads.append((str(path), FolderConnector(path, args.exclude).load_mongo_seeds()))
    else:
        loads.append((str(path), FolderConnector(path, args.exclude).load()))
        if args.mongo_seeds:
            # The evidence folder's manifest also describes seed records (identity, dates and ACLs).
            seeds = Path(args.mongo_seeds)
            loads.append((str(seeds), FolderConnector(seeds, manifest=find_manifest(path.resolve()))
                          .load_mongo_seeds()))
    write(loads, args.workspace, args.no_embeddings, args.dry_run)
    return 0


def _mongo_load(uri: str, manifest: Path | None, databases: list[str] | None,
                collections: list[str] | None = None) -> tuple[str, FolderImport]:
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError

    from app.connectors.mongo import MongoConnector

    try:
        client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        return f"mongodb ({uri})", MongoConnector(client, manifest, databases, collections).load()
    except PyMongoError as error:
        print(f"Could not read MongoDB at {uri}: {error.__class__.__name__}. Seed it with infra/seed_mongo.py, "
              "or use the seed files offline with --mongo-files.", file=sys.stderr)
        raise SystemExit(2) from error


def import_mongo(args) -> int:
    from app.config import get_settings

    manifest = Path(args.manifest) if args.manifest else None
    write([_mongo_load(args.uri or get_settings().mongo_url, manifest, args.database or None)],
          args.workspace, args.no_embeddings, args.dry_run)
    return 0


def import_dataset(args) -> int:
    from app.config import get_settings
    from app.ingest.validate import validate_dataset

    root = Path(args.dataset)
    report = validate_dataset(root)
    print(report.render())
    if not report.ok:
        print("Fix the errors above before importing.", file=sys.stderr)
        return 1
    artifacts = root / "artifacts"
    manifest = find_manifest(artifacts.resolve())
    loads = [(str(artifacts), FolderConnector(artifacts, args.exclude).load())]
    seeds = root / "seeds" / "mongo"
    if args.mongo_files and seeds.is_dir():
        loads.append((str(seeds), FolderConnector(seeds, manifest=manifest).load_mongo_seeds()))
    elif not args.no_mongo and seeds.is_dir():
        # Only the collections this dataset declares: the server may hold other datasets too.
        from app.connectors.mongo import seed_collections
        names = [name for name, _ in seed_collections(seeds)]
        loads.append(_mongo_load(args.mongo_uri or get_settings().mongo_url, manifest, None, names))
    write(loads, args.workspace, args.no_embeddings, args.dry_run)
    return 0


def validate(args) -> int:
    from app.ingest.validate import validate_dataset

    report = validate_dataset(Path(args.dataset))
    print(report.render())
    return 0 if report.ok else 1


def list_workspaces(_args) -> int:
    from sqlalchemy import func, select

    from app.db.evidence import Artifact, Person, Span
    from app.db.graph import ExtractionFailure, ExtractionRun, Node
    from app.db.models import Workspace

    with _session()() as session:
        workspaces = session.scalars(select(Workspace).order_by(Workspace.created_at)).all()
        if not workspaces:
            print("No workspaces. Create one with create-workspace NAME.")
        for workspace in workspaces:
            def count(model, ws=workspace.id):
                return session.scalar(select(func.count()).select_from(model).where(model.workspace_id == ws))

            print(f"{workspace.id}  {workspace.name}  (created {workspace.created_at:%Y-%m-%d})")
            print(f"  artifacts {count(Artifact)}, spans {count(Span)}, people {count(Person)}, "
                  f"extracted {count(ExtractionRun)}, records {count(Node)}, dropped {count(ExtractionFailure)}")
    return 0


def _confirm(action: str, workspace, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print(f"Refusing to {action} without confirmation. Pass --yes to proceed.", file=sys.stderr)
        return False
    answer = input(f"{action.capitalize()} workspace {workspace.name} ({workspace.id})? Type the name to confirm: ")
    return answer.strip() == workspace.name


def reset_workspace(args) -> int:
    from app.ingest.service import reset_workspace as reset

    with _session()() as session:
        workspace = _workspace_or_exit(session, args.workspace)
        if not _confirm("reset", workspace, args.yes):
            return 1
        counts = reset(session, args.workspace)
        session.commit()
    print("Removed " + ", ".join(f"{count} {table}" for table, count in counts.items()) + "; evidence kept.")
    return 0


def delete_workspace(args) -> int:
    from app.ingest.service import delete_workspace as delete

    with _session()() as session:
        workspace = _workspace_or_exit(session, args.workspace)
        if not _confirm("delete", workspace, args.yes):
            return 1
        counts = delete(session, args.workspace)
        session.commit()
    print("Deleted " + ", ".join(f"{count} {table}" for table, count in counts.items()) + ".")
    return 0


def extract(args) -> int:
    from sqlalchemy import func, select

    from app.db.graph import ExtractionFailure, Node
    from app.extract.extractor import run_workspace
    from app.llm.client import LLMClient, is_rate_limited

    session_factory = _session()
    client = LLMClient(session_factory)
    if client.sdk is None:
        print("Set GEMINI_API_KEY in .env before running extraction.", file=sys.stderr)
        return 2
    with session_factory() as session:
        _workspace_or_exit(session, args.workspace)
    try:
        result = run_workspace(session_factory, args.workspace, client, _embedder(args.no_embeddings),
                               since=args.since, until=args.until, retry_failed=args.retry_failed)
        status = 0
        print(f"extracted: {result['extracted']}, unchanged: {result['unchanged']}")
    except Exception as error:
        if not is_rate_limited(error):
            raise
        status = 3
        print("Stopped: the Gemini quota is exhausted. Completed artifacts are saved; run the same command "
              "again later to resume.", file=sys.stderr)
    with session_factory() as session:
        ws = args.workspace
        kinds = session.execute(select(Node.kind, func.count()).where(Node.workspace_id == ws)
                                .group_by(Node.kind).order_by(Node.kind)).all()
        dropped = session.execute(select(ExtractionFailure.reason, func.count())
                                  .where(ExtractionFailure.workspace_id == ws).group_by(ExtractionFailure.reason)).all()
    print("records: " + (", ".join(f"{kind} {count}" for kind, count in kinds) or "none"))
    print("dropped: " + (", ".join(f"{count} ({reason})" for reason, count in dropped) or "none"))
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.ingest", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("create-workspace", help="create a workspace and print its ID").add_argument("name")
    commands.add_parser("list-workspaces", help="list workspaces with evidence and record counts")
    for name, help_text in [("reset-workspace", "delete records, glossary and extraction runs; keep evidence"),
                            ("delete-workspace", "delete a workspace and everything it owns")]:
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--workspace", required=True)
        command.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    check = commands.add_parser("validate-dataset", help="check a dataset's layout and manifest")
    check.add_argument("dataset")

    dataset = commands.add_parser("import", help="validate and import a dataset's artifacts and Mongo seeds")
    dataset.add_argument("dataset")
    dataset.add_argument("--workspace", required=True)
    seeds = dataset.add_mutually_exclusive_group()
    seeds.add_argument("--mongo-uri", help="MongoDB to read seeds from (default MONGO_URL)")
    seeds.add_argument("--mongo-files", action="store_true", help="read seeds/mongo files instead of MongoDB")
    seeds.add_argument("--no-mongo", action="store_true", help="skip Mongo records")

    folder = commands.add_parser("folder", help="import an evidence folder, Slack export or Mongo seed folder")
    folder.add_argument("path")
    folder.add_argument("--workspace", required=True)
    folder.add_argument("--mongo-seeds", nargs="?", const=True, default=None, metavar="DIR",
                        help="treat PATH as Mongo seed files, or also import DIR as seed files")

    mongo = commands.add_parser("mongo", help="import documents from MongoDB")
    mongo.add_argument("--workspace", required=True)
    mongo.add_argument("--uri", help="default MONGO_URL")
    mongo.add_argument("--manifest", help="the dataset's artifacts/_manifest.jsonl")
    mongo.add_argument("--database", action="append", default=[])

    for command in (dataset, folder, mongo):
        command.add_argument("--no-embeddings", action="store_true")
        command.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    for command in (dataset, folder):
        command.add_argument("--exclude", action="append", default=[], metavar="RELATIVE_PATH",
                             help=f"skip a folder or file; {', '.join(sorted(ALWAYS_EXCLUDED))} are always skipped")

    run = commands.add_parser("extract", help="extract graph records from imported evidence")
    run.add_argument("--workspace", required=True)
    run.add_argument("--since", type=_date, help="only artifacts dated on or after this date")
    run.add_argument("--until", type=_date, help="only artifacts dated before this date")
    run.add_argument("--retry-failed", action="store_true", help="re-extract artifacts that had dropped records")
    run.add_argument("--no-embeddings", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "create-workspace":
        print(create_workspace(args.name))
        return 0
    return {
        "list-workspaces": list_workspaces, "reset-workspace": reset_workspace, "delete-workspace": delete_workspace,
        "validate-dataset": validate, "import": import_dataset, "folder": import_folder, "mongo": import_mongo,
        "extract": extract,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
