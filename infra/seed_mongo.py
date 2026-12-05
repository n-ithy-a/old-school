"""Load a dataset's MongoDB seeds into MongoDB.

    python infra/seed_mongo.py dataset/seeds/mongo [--uri mongodb://localhost:27018]

`README.json` lists the collections as `<db>.<collection>`; each is read from `<db>.<collection>.json`, an Extended
JSON array. Without a README every `<db>.<collection>.json` file is loaded. Each collection is replaced, so running
the script again leaves the same data. Requires pymongo (in backend/requirements.txt).
"""
import argparse
import json
import os
import sys
from pathlib import Path

from bson import json_util
from pymongo import MongoClient


def collections(seeds: Path) -> list[str]:
    readme = seeds / "README.json"
    if readme.is_file():
        names = json.loads(readme.read_text(encoding="utf-8")).get("collections") or []
        if names:
            return [str(name) for name in names]
    return sorted(path.stem for path in seeds.glob("*.json") if path.name != "README.json" and "." in path.stem)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("seeds", type=Path)
    parser.add_argument("--uri", default=os.environ.get("MONGO_URL", "mongodb://localhost:27018"))
    args = parser.parse_args(argv)
    if not args.seeds.is_dir():
        print(f"{args.seeds} is not a folder", file=sys.stderr)
        return 2
    client = MongoClient(args.uri, serverSelectionTimeoutMS=5000)
    server = client.admin.command("serverStatus")
    # Show where the seeds go, so a different MongoDB answering on the same port is obvious.
    print(f"MongoDB {server.get('version')} on host {server.get('host')} via {args.uri}")
    status = 0
    for name in collections(args.seeds):
        database, _, collection = name.partition(".")
        path = args.seeds / f"{name}.json"
        if not collection or not path.is_file():
            print(f"skipped {name}: expected <db>.<collection> and {path.name}", file=sys.stderr)
            status = 1
            continue
        documents = json_util.loads(path.read_text(encoding="utf-8"))
        documents = documents if isinstance(documents, list) else [documents]
        target = client[database][collection]
        target.drop()
        if documents:
            target.insert_many(documents)
        print(f"{name}: {len(documents)} documents")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
