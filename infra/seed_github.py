"""Seed a GitHub repository with the dataset's issues, preserving original authors and dates in a header.

    python infra/seed_github.py --repo owner/name --dry-run     # no GitHub calls; prints the plan
    python infra/seed_github.py --repo owner/name               # needs GITHUB_TOKEN in the environment

Each body and comment gets `<!-- echo:key=... author=... created=... -->` above the original text, which follows
byte-identically. Re-running is safe: existing issues are found by their key marker and comments by their header.
Requests are paced at about one per second; 403/429 rate limits honour Retry-After (see GitHubClient.request).
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.connectors.github_issues import GitHubClient, GitHubError, header, split_header  # noqa: E402

SEEDS = ROOT / "dataset" / "seeds" / "github" / "issues.json"


def issue_body(seed: dict) -> str:
    return header(key=seed["key"], author=(seed.get("user") or {}).get("login"), created=seed.get("created_at")) \
        + (seed.get("body") or "")


def comment_body(seed: dict, index: int, comment: dict) -> str:
    return header(key=f"{seed['key']}:c{index}", author=(comment.get("user") or {}).get("login"),
                  created=comment.get("created_at")) + (comment.get("body") or "")


def labels_of(seed: dict) -> list[str]:
    return [label["name"] if isinstance(label, dict) else str(label) for label in seed.get("labels") or []]


def plan(seeds: list[dict]) -> dict:
    return {"issues": len(seeds), "comments": sum(len(s.get("comments") or []) for s in seeds),
            "closed": sum(1 for s in seeds if s.get("state") == "closed"),
            "labels": sorted({name for s in seeds for name in labels_of(s)})}


def seed(client: GitHubClient, repo: str, seeds: list[dict], log=print) -> dict:
    counts = {"issues_created": 0, "issues_existing": 0, "comments_created": 0, "comments_existing": 0,
              "labels_created": 0, "closed": 0}
    existing_labels = {row["name"] for row in client.pages(f"/repos/{repo}/labels")}
    for name in plan(seeds)["labels"]:
        if name not in existing_labels:
            check(client.request("POST", f"/repos/{repo}/labels", json={"name": name, "color": "8a8f98"}))
            counts["labels_created"] += 1
    by_key = {}
    for issue in client.issues(repo):
        key = split_header(issue.get("body"))[0].get("key")
        if key:
            by_key[key] = issue
    for row in seeds:
        issue = by_key.get(row["key"])
        if issue is None:
            issue = check(client.request("POST", f"/repos/{repo}/issues", json={
                "title": row["title"], "body": issue_body(row), "labels": labels_of(row)})).json()
            counts["issues_created"] += 1
            log(f"created #{issue['number']} {row['key']}")
        else:
            counts["issues_existing"] += 1
        number = issue["number"]
        have = {split_header(c.get("body"))[0].get("key") for c in client.comments(repo, number)} \
            if issue.get("comments") else set()
        for index, comment in enumerate(row.get("comments") or []):
            if f"{row['key']}:c{index}" in have:
                counts["comments_existing"] += 1
                continue
            check(client.request("POST", f"/repos/{repo}/issues/{number}/comments",
                                 json={"body": comment_body(row, index, comment)}))
            counts["comments_created"] += 1
        if row.get("state") == "closed" and issue.get("state") != "closed":
            check(client.request("PATCH", f"/repos/{repo}/issues/{number}", json={"state": "closed"}))
            counts["closed"] += 1
    return counts


def check(response):
    if not response.is_success:
        raise GitHubError(response.status_code, response.text[:200])
    return response


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPO"), help="owner/name (default $GITHUB_REPO)")
    parser.add_argument("--dry-run", action="store_true", help="print the plan without calling GitHub")
    parser.add_argument("--seeds", type=Path, default=SEEDS)
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo or GITHUB_REPO is required")
    seeds = json.loads(args.seeds.read_text(encoding="utf-8"))
    if args.dry_run:
        print(json.dumps({"repo": args.repo, "dry_run": True, **plan(seeds)}, indent=2))
        return 0
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    print(json.dumps({"repo": args.repo, **seed(GitHubClient(token, pause=1.0), args.repo, seeds)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
