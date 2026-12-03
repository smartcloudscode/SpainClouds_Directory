from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

from .adapter import (
    create_github_release,
    fetch_associated_pr,
    fetch_recent_releases,
    get_head_sha,
    get_submodule_diff_raw,
    list_commits_since,
    list_semver_tags,
    read_gitmodules,
)
from .domain import (
    MADRID_TZ,
    SemVer,
    compute_release_plan,
    format_release_title,
    is_madrid_target_hour,
    parse_gitmodules,
    parse_submodule_diffs,
    validate_pr_title,
)


def _require_github_token() -> str:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "GITHUB_TOKEN is required to publish GitHub Releases. Set it in environment or .env (see .env.example)."
        )
    return token


def _write_summary_file(summary_path: str | None, content: str) -> None:
    if not summary_path:
        return
    path = Path(summary_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(content.rstrip() + "\n")


def run_publish(
    repo: str,
    repo_root: Path,
    enforce_madrid_hour: int | None = None,
    dry_run: bool = False,
    redact_internal_links: bool = False,
    summary_file: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build and optionally publish the nightly SemVer GitHub Release."""
    utc_now = now_utc or datetime.now(timezone.utc)
    madrid_now = utc_now.astimezone(MADRID_TZ)

    if enforce_madrid_hour is not None and not is_madrid_target_hour(utc_now, enforce_madrid_hour):
        payload = {
            "action": "skipped",
            "reason": "outside_madrid_target_hour",
            "madrid_hour": madrid_now.hour,
            "target_hour": enforce_madrid_hour,
            "repo": repo,
        }
        _write_summary_file(
            summary_file,
            f"### Nightly Release Skipped (`{repo}`)\nCurrent Europe/Madrid hour `{madrid_now.hour:02d}` != target `{enforce_madrid_hour:02d}`.",
        )
        return payload

    tags = list_semver_tags(repo_root)
    latest_semver = tags[0][0] if tags else None
    latest_tag_name = tags[0][1] if tags else None
    head_sha = get_head_sha(repo_root)
    commits = list_commits_since(repo_root, latest_tag_name)

    token = os.getenv("GITHUB_TOKEN", "").strip() or None
    pr_by_sha = {
        commit.sha: fetch_associated_pr(repo, commit.sha, token)
        for commit in commits
    }
    gitmodules_map = parse_gitmodules(read_gitmodules(repo_root))
    raw_diff = get_submodule_diff_raw(repo_root, latest_tag_name)
    submodule_diffs = parse_submodule_diffs(raw_diff, gitmodules_map)

    plan = compute_release_plan(
        repo=repo,
        latest_tag=latest_semver,
        head_sha=head_sha,
        commits=commits,
        pr_by_sha=pr_by_sha,
        submodule_diffs=submodule_diffs,
        madrid_date=madrid_now.date(),
        redact_internal_links=redact_internal_links,
    )

    if not plan.should_release:
        payload = {
            "action": "skipped",
            "reason": plan.skip_reason,
            "repo": repo,
            "previous_tag": plan.previous_tag,
            "head_sha": head_sha,
        }
        _write_summary_file(
            summary_file,
            f"### Nightly Release Skipped (`{repo}`)\nNo new commits since `{plan.previous_tag or 'none'}`.",
        )
        return payload

    if dry_run:
        _write_summary_file(
            summary_file,
            f"### Nightly Release Dry Run: `{plan.release_title}` (`{repo}`)\n\n{plan.release_body}",
        )
        return {
            "action": "dry_run",
            "repo": repo,
            "previous_tag": plan.previous_tag,
            "next_tag": plan.next_tag,
            "bump_level": plan.bump_level,
            "release_title": plan.release_title,
            "release_body": plan.release_body,
            "change_count": len(plan.changes),
            "submodule_diff_count": len(plan.submodule_diffs),
            "head_sha": head_sha,
        }

    required_token = _require_github_token()
    created = create_github_release(
        repo=repo,
        tag=plan.next_tag,
        target_commitish=head_sha,
        name=plan.release_title,
        body=plan.release_body,
        token=required_token,
    )
    _write_summary_file(
        summary_file,
        f"### Published Release: [{plan.release_title}]({created.get('html_url', '')})\n\n{plan.release_body}",
    )
    return {
        "action": "already_exists" if created.get("already_exists") else "published",
        "repo": repo,
        "previous_tag": plan.previous_tag,
        "next_tag": plan.next_tag,
        "bump_level": plan.bump_level,
        "release_title": plan.release_title,
        "url": created.get("html_url", ""),
        "change_count": len(plan.changes),
        "submodule_diff_count": len(plan.submodule_diffs),
        "head_sha": head_sha,
    }


def run_bootstrap(
    repo: str,
    repo_root: Path,
    tag: str = "v0.1.0",
    dry_run: bool = False,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create the initial baseline SemVer release if the repository has no SemVer tags yet."""
    parsed_tag = SemVer.parse(tag)
    if parsed_tag is None:
        raise ValueError(f"Invalid SemVer baseline tag: {tag!r}")
    existing_tags = list_semver_tags(repo_root)
    if existing_tags:
        return {
            "action": "noop_already_tagged",
            "repo": repo,
            "latest_tag": existing_tags[0][1],
        }
    utc_now = now_utc or datetime.now(timezone.utc)
    madrid_date = utc_now.astimezone(MADRID_TZ).date()
    head_sha = get_head_sha(repo_root)
    canonical_tag = parsed_tag.format()
    title = f"{format_release_title(canonical_tag, madrid_date)} — Baseline"
    body = (
        f"Baseline SemVer release established at `{canonical_tag}` on `{madrid_date.isoformat()}`.\n"
        "Automated nightly changelogs will summarize every PR and commit landed after this baseline.\n"
    )
    if dry_run:
        return {
            "action": "dry_run",
            "repo": repo,
            "tag": canonical_tag,
            "release_title": title,
            "head_sha": head_sha,
        }
    token = _require_github_token()
    created = create_github_release(
        repo=repo,
        tag=canonical_tag,
        target_commitish=head_sha,
        name=title,
        body=body,
        token=token,
    )
    return {
        "action": "already_exists" if created.get("already_exists") else "bootstrapped",
        "repo": repo,
        "tag": canonical_tag,
        "release_title": title,
        "url": created.get("html_url", ""),
        "head_sha": head_sha,
    }


def run_recent(repo: str, limit: int = 5, token: str | None = None) -> list[dict[str, Any]]:
    """Fetch recent GitHub Releases with parsed one-line PR and commit entries."""
    resolved_token = token or os.getenv("GITHUB_TOKEN", "").strip() or None
    return fetch_recent_releases(repo, since_utc=None, token=resolved_token, limit=limit)


def format_recent_releases_text(releases: list[dict[str, Any]]) -> str:
    """Format recent releases as compact human-readable lines."""
    if not releases:
        return "No releases found."
    lines: list[str] = []
    for rel in releases:
        short_repo = str(rel.get("short_repo") or rel.get("repo") or "repo")
        tag = str(rel.get("tag") or "")
        summary_line = str(rel.get("summary_line") or "").replace("**", "").strip()
        header = f"{short_repo} {tag}".strip()
        if summary_line:
            header += f" — {summary_line}"
        lines.append(header)
        for entry in rel.get("entries") or []:
            entry_type = str(entry.get("type") or "")
            scope = entry.get("scope")
            prefix = ""
            if entry_type and entry_type not in ("zite", "other"):
                prefix = f"{entry_type}({scope}): " if scope else f"{entry_type}: "
            ref_label = str(entry.get("ref_label") or "")
            summary = str(entry.get("summary") or "")
            overnight = " [Overnight AGY]" if entry.get("overnight") else ""
            ref_part = f" ({ref_label})" if ref_label else ""
            lines.append(f"  - {prefix}{summary}{ref_part}{overnight}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Automated nightly SemVer release CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    pub = sub.add_parser("publish", help="Compute and publish nightly release if commits landed")
    pub.add_argument("--repo", required=True, help="GitHub owner/repo slug")
    pub.add_argument("--repo-root", default=".", help="Path to git repository root")
    pub.add_argument(
        "--enforce-madrid-hour",
        type=int,
        default=None,
        help="Skip unless current Europe/Madrid hour matches this integer (0-23)",
    )
    pub.add_argument("--dry-run", action="store_true")
    pub.add_argument("--redact-internal-links", action="store_true")
    pub.add_argument("--summary-file", default=None)
    pub.add_argument("--json", action="store_true", dest="as_json")

    boot = sub.add_parser("bootstrap", help="Create baseline SemVer release when no tags exist")
    boot.add_argument("--repo", required=True, help="GitHub owner/repo slug")
    boot.add_argument("--repo-root", default=".", help="Path to git repository root")
    boot.add_argument("--tag", default="v0.1.0")
    boot.add_argument("--dry-run", action="store_true")
    boot.add_argument("--json", action="store_true", dest="as_json")

    val = sub.add_parser("validate-pr-title", help="Validate Conventional Commit PR title")
    val.add_argument("--title", default=None, help="PR title (defaults to PR_TITLE env var)")

    rec = sub.add_parser("recent", help="Read recent GitHub Releases and one-line entries")
    rec.add_argument("--repo", required=True, help="GitHub owner/repo slug")
    rec.add_argument("--limit", type=int, default=5, help="Maximum releases to inspect")
    rec.add_argument("--json", action="store_true", dest="as_json")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate-pr-title":
        title = args.title if args.title is not None else os.getenv("PR_TITLE", "")
        errors = validate_pr_title(title)
        if errors:
            for err in errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(f"PR title gate passed: {title!r}")
        return 0

    if args.command == "publish":
        result = run_publish(
            repo=args.repo,
            repo_root=Path(args.repo_root).resolve(),
            enforce_madrid_hour=args.enforce_madrid_hour,
            dry_run=args.dry_run,
            redact_internal_links=args.redact_internal_links,
            summary_file=args.summary_file,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "bootstrap":
        result = run_bootstrap(
            repo=args.repo,
            repo_root=Path(args.repo_root).resolve(),
            tag=args.tag,
            dry_run=args.dry_run,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "recent":
        releases = run_recent(repo=args.repo, limit=max(1, args.limit))
        if args.as_json:
            print(json.dumps(releases, indent=2, ensure_ascii=False))
        else:
            print(format_recent_releases_text(releases))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
