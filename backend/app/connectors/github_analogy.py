"""Explicit GitHub delivery configuration and small REST client."""
import html
import re

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9_.-]{1,100}")
SOURCE_URL = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/(?:issues|pull)/[1-9][0-9]*(?:#issuecomment-[0-9]+)?")


class RepositoryPolicy(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    repository_id: int = Field(gt=0, le=2**63 - 1)
    source_links: dict[str, str] = Field(default_factory=dict)
    delivery_enabled: bool = False

    @field_validator("source_links")
    @classmethod
    def validate_source_links(cls, links):
        if any(not key or not SOURCE_URL.fullmatch(value) for key, value in links.items()):
            raise ValueError("Source links must be explicitly approved GitHub issue or pull request URLs")
        return links


def policy_for(repositories: dict, repo: str) -> RepositoryPolicy | None:
    value = repositories.get(repo)
    if not value or not REPO.fullmatch(repo) or repo.split("/")[1] in {".", ".."}:
        return None
    try:
        policy = RepositoryPolicy.model_validate(value)
    except ValidationError:
        return None
    return policy if policy.delivery_enabled else None


def marker(job_id: str) -> str:
    return f"<!-- echo-analogy:{job_id} -->"


def comment_text(job_id: str, result: dict) -> str:
    def plain(text):
        safe = html.escape(text, quote=False).replace("@", "&#64;")
        return re.sub(r"([\\`*_[\]{}()])", r"\\\1", safe).replace("\r", " ").replace("\n", " ")

    sources = list(dict.fromkeys(citation["url"] for citation in result["citations"] if citation.get("url")))
    if not sources or not all(SOURCE_URL.fullmatch(value) for value in sources):
        raise ValueError("A GitHub suggestion requires approved source links")
    links = ", ".join(f"[Source {i}]({url})" for i, url in enumerate(sources, 1))
    return "\n\n".join([
        marker(job_id),
        "**Possible related incident**",
        plain(result["title"]),
        f"**Why it might match:** {plain(result['reason'])}",
        f"**Documented past fix:** {plain(result['past_fix'])}",
        f"**Differences to check:** {plain(result['differences'])}",
        f"Match score: {result['score']:.0%}. {links}",
        "React 👍 if this helped or 👎 if it missed the mark.",
    ])


class GitHubClient:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(
            base_url="https://api.github.com", timeout=12.0, transport=transport,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Echo-Analogy"},
        )
        self.account_id = None

    def __enter__(self):
        self.client.__enter__()
        return self

    def __exit__(self, *args):
        return self.client.__exit__(*args)

    def _request(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        response.raise_for_status()
        return response

    def _account(self):
        if self.account_id is None:
            self.account_id = self._request("GET", "/user").json()["id"]
        return self.account_id

    def repository_matches(self, repo: str, repository_id: str) -> bool:
        actual = self._request("GET", f"/repos/{repo}").json()
        return str(actual.get("id")) == repository_id and str(actual.get("full_name", "")).casefold() == repo

    def find_comment(self, repo: str, issue: int, job_id: str) -> str | None:
        author = self._account()
        path = f"/repos/{repo}/issues/{issue}/comments"
        for page in range(1, 11):
            response = self._request("GET", path, params={"per_page": 100, "page": page})
            comments = response.json()
            for comment in comments:
                if (comment.get("user") or {}).get("id") == author and str(comment.get("body") or "").startswith(marker(job_id) + "\n"):
                    return str(comment["id"])
            if "next" not in response.links:
                return None
        # If we cannot inspect the full history, do not risk posting a duplicate.
        raise ValueError("Issue comment history exceeds the delivery scan limit")

    def post_comment(self, repo: str, issue: int, body: str) -> str:
        return str(self._request("POST", f"/repos/{repo}/issues/{issue}/comments", json={"body": body}).json()["id"])

    def reactions(self, repo: str, comment_id: str) -> dict[str, bool]:
        positive = {}
        for page in range(1, 11):
            response = self._request("GET", f"/repos/{repo}/issues/comments/{comment_id}/reactions",
                                     params={"per_page": 100, "page": page})
            for item in response.json():
                user = item.get("user") or {}
                vote = item.get("content")
                if vote in {"+1", "-1"} and user.get("id") and user.get("type") == "User" and user["id"] != self._account():
                    positive[str(user["id"])] = vote == "+1"
            if "next" not in response.links:
                return positive
        raise ValueError("Reaction history exceeds the feedback scan limit")
