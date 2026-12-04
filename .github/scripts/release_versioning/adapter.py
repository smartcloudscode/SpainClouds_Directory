from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from typing import Any
import urllib.error
import urllib.request

from .domain import (
    CommitInfo,
    PrMetadata,
    SemVer,
    extract_changelog_manifest,
    parse_iso_utc,
    parse_release_entries,
)


def run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Execute a git command inside repo_root without raising on non-zero exit."""
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )


def get_head_sha(repo_root: Path) -> str:
    """Return the full commit SHA of HEAD."""
    proc = run_git(repo_root, "rev-parse", "HEAD")
    if proc.returncode != 0:
        raise RuntimeError(f"git rev-parse HEAD failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def list_semver_tags(repo_root: Path) -> list[tuple[SemVer, str]]:
    """Return all SemVer tags reachable from HEAD sorted highest-first."""
    proc = run_git(repo_root, "tag", "--merged", "HEAD")
    if proc.returncode != 0:
        raise RuntimeError(f"git tag --merged HEAD failed: {proc.stderr.strip()}")
    parsed: list[tuple[SemVer, str]] = []
    for line in proc.stdout.splitlines():
        tag_name = line.strip()
        if not tag_name:
            continue
        ver = SemVer.parse(tag_name)
        if ver is not None:
            parsed.append((ver, tag_name))
    parsed.sort(key=lambda item: item[0].as_tuple(), reverse=True)
    return parsed


def list_commits_since(repo_root: Path, prev_tag: str | None) -> list[CommitInfo]:
    """List first-parent commits on the default branch from prev_tag..HEAD."""
    rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    fmt = "%H%x1f%s%x1f%b%x1f%an%x1f%cI%x1e"
    proc = run_git(repo_root, "log", "--first-parent", f"--format={fmt}", rev_range)
    if proc.returncode != 0:
        raise RuntimeError(f"git log {rev_range} failed: {proc.stderr.strip()}")
    commits: list[CommitInfo] = []
    for record in proc.stdout.split("\x1e"):
        cleaned = record.strip("\n\r")
        if not cleaned:
            continue
        fields = cleaned.split("\x1f")
        if len(fields) < 5:
            continue
        commits.append(
            CommitInfo(
                sha=fields[0].strip(),
                subject=fields[1].strip(),
                body=fields[2].strip(),
                author=fields[3].strip(),
                committed_at=fields[4].strip(),
            )
        )
    return commits


def get_submodule_diff_raw(repo_root: Path, prev_tag: str | None) -> str:
    """Return raw git diff output between prev_tag and HEAD for gitlink inspection."""
    if not prev_tag:
        return ""
    proc = run_git(repo_root, "diff", "--raw", f"{prev_tag}..HEAD")
    if proc.returncode != 0:
        return ""
    return proc.stdout


def read_gitmodules(repo_root: Path) -> str:
    """Read .gitmodules from repo_root if present."""
    path = repo_root / ".gitmodules"
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def _github_headers(token: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "smartclouds-nightly-release",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _github_json_request(
    url: str,
    token: str | None,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: int = 20,
) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = _github_headers(token)
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def fetch_associated_pr(repo: str, sha: str, token: str | None) -> PrMetadata | None:
    """Lookup the merged PR associated with commit sha, returning None for direct commits."""
    if not token or not repo or not sha:
        return None
    url = f"https://api.github.com/repos/{repo}/commits/{sha}/pulls?per_page=20"
    try:
        pulls = _github_json_request(url, token)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(pulls, list) or not pulls:
        return None
    merged_pulls = [p for p in pulls if isinstance(p, dict) and p.get("merged_at")]
    if not merged_pulls:
        return None
    chosen = next(
        (p for p in merged_pulls if p.get("merge_commit_sha") == sha),
        merged_pulls[0],
    )
    labels = tuple(
        str(lbl.get("name", "")).strip()
        for lbl in (chosen.get("labels") or [])
        if isinstance(lbl, dict) and str(lbl.get("name", "")).strip()
    )
    head = chosen.get("head") or {}
    return PrMetadata(
        number=int(chosen.get("number") or 0),
        title=str(chosen.get("title") or "").strip(),
        url=str(chosen.get("html_url") or "").strip(),
        body=str(chosen.get("body") or ""),
        labels=labels,
        head_ref=str(head.get("ref") or "").strip(),
    )


def get_release_by_tag(repo: str, tag: str, token: str) -> dict[str, Any] | None:
    """Return existing GitHub Release JSON for tag, or None if not found."""
    url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    try:
        data = _github_json_request(url, token)
        return data if isinstance(data, dict) else None
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        raise RuntimeError(f"Failed checking release tag {tag} on {repo}: HTTP {err.code}") from err
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as err:
        raise RuntimeError(f"Failed checking release tag {tag} on {repo}: {err}") from err


def create_github_release(
    repo: str,
    tag: str,
    target_commitish: str,
    name: str,
    body: str,
    token: str,
) -> dict[str, Any]:
    """Idempotently create an annotated GitHub Release and underlying tag."""
    existing = get_release_by_tag(repo, tag, token)
    if existing is not None:
        return {
            "already_exists": True,
            "tag_name": existing.get("tag_name", tag),
            "html_url": existing.get("html_url", ""),
            "name": existing.get("name", name),
        }
    url = f"https://api.github.com/repos/{repo}/releases"
    payload = {
        "tag_name": tag,
        "target_commitish": target_commitish,
        "name": name,
        "body": body,
        "draft": False,
        "prerelease": False,
    }
    try:
        created = _github_json_request(url, token, method="POST", payload=payload)
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Failed creating release {tag} on {repo}: HTTP {err.code} {err_body}"
        ) from err
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as err:
        raise RuntimeError(f"Failed creating release {tag} on {repo}: {err}") from err
    return {
        "already_exists": False,
        "tag_name": created.get("tag_name", tag),
        "html_url": created.get("html_url", ""),
        "name": created.get("name", name),
    }


def list_github_releases(repo: str, token: str, limit: int = 10) -> list[dict[str, Any]]:
    """Fetch raw GitHub Releases from REST API, raising RuntimeError on failure."""
    url = f"https://api.github.com/repos/{repo}/releases?per_page={limit}"
    try:
        resp = _github_json_request(url, token)
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"Failed listing releases on {repo}: HTTP {err.code}") from err
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as err:
        raise RuntimeError(f"Failed listing releases on {repo}: {err}") from err
    if not isinstance(resp, list):
        raise RuntimeError(f"Unexpected releases payload for {repo}: expected list")
    return [item for item in resp if isinstance(item, dict)]


def notify_release_webhook(
    webhook_url: str,
    payload: dict[str, Any],
    webhook_secret: str | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Best-effort POST of release notification payload to an authenticated n8n webhook."""
    target = (webhook_url or "").strip()
    if not target:
        return {"sent": False, "reason": "webhook_not_configured"}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "smartclouds-nightly-release",
    }
    secret_value = (webhook_secret or "").strip()
    if secret_value:
        headers["X-Release-Webhook-Secret"] = secret_value
    req = urllib.request.Request(target, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"sent": True, "status": getattr(resp, "status", 200)}
    except urllib.error.HTTPError as err:
        return {"sent": False, "error": f"HTTP {err.code}"}
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        return {"sent": False, "error": str(err)}


def fetch_recent_releases(
    repo: str,
    since_utc: datetime | None = None,
    token: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Fetch non-draft GitHub Releases for repo with parsed PR and commit entries."""
    releases_raw: list[dict[str, Any]] = []
    if token:
        url = f"https://api.github.com/repos/{repo}/releases?per_page={limit}"
        try:
            resp = _github_json_request(url, token)
            if isinstance(resp, list):
                releases_raw = [r for r in resp if isinstance(r, dict)]
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            releases_raw = []
    else:
        try:
            proc = subprocess.run(
                ["gh", "api", f"repos/{repo}/releases?per_page={limit}"],
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parsed = json.loads(proc.stdout)
                if isinstance(parsed, list):
                    releases_raw = [r for r in parsed if isinstance(r, dict)]
        except (FileNotFoundError, OSError, subprocess.SubprocessError, json.JSONDecodeError):
            releases_raw = []

    since_norm: datetime | None = None
    if since_utc is not None:
        since_norm = (
            since_utc.replace(tzinfo=timezone.utc)
            if since_utc.tzinfo is None
            else since_utc.astimezone(timezone.utc)
        )
    results: list[dict[str, Any]] = []
    for item in releases_raw:
        if item.get("draft"):
            continue
        published_dt = parse_iso_utc(str(item.get("published_at") or item.get("created_at") or ""))
        if since_norm is not None and (published_dt is None or published_dt < since_norm):
            continue
        body_text = str(item.get("body") or "").strip()
        summary_line = body_text.splitlines()[0].strip() if body_text else ""
        manifest = extract_changelog_manifest(body_text)
        entries = parse_release_entries(body_text)
        results.append(
            {
                "repo": repo,
                "short_repo": repo.split("/", 1)[-1],
                "tag": str(item.get("tag_name") or ""),
                "name": str(item.get("name") or item.get("tag_name") or ""),
                "url": str(item.get("html_url") or ""),
                "published_at": published_dt.isoformat() if published_dt else "",
                "summary_line": summary_line,
                "counts": manifest.get("counts", {}) if manifest else {},
                "entries": entries,
                "submodules": manifest.get("submodules", []) if manifest else [],
            }
        )
    return results
