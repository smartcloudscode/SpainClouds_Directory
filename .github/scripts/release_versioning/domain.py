from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import re
from typing import Any, Literal
from zoneinfo import ZoneInfo

MADRID_TZ = ZoneInfo("Europe/Madrid")

CONVENTIONAL_TYPES: tuple[str, ...] = (
    "feat",
    "fix",
    "refactor",
    "docs",
    "chore",
    "perf",
    "test",
    "ci",
    "build",
    "style",
    "revert",
)

_CONVENTIONAL_RE = re.compile(
    r"^(?P<type>[a-zA-Z]+)(?:\((?P<scope>[^()]*)\))?(?P<bang>!)?:\s*(?P<desc>.+)$"
)
_PR_SUFFIX_RE = re.compile(r"\s+\(#\d+\)\s*$")
_AIRTABLE_URL_RE = re.compile(r"https://airtable\.com/[^\s)\]>\"']+")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_DETAILS_BLOCK_RE = re.compile(r"<details>.*?</details>", re.DOTALL | re.IGNORECASE)
_MANIFEST_RE = re.compile(r"<!--\s*release-changelog-v1\s*\n(.*?)\n-->", re.DOTALL)
_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_BREAKING_FOOTER_RE = re.compile(r"^BREAKING[ -]CHANGE:\s*", re.MULTILINE)
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_GITHUB_URL_RE = re.compile(
    r"(?:https?://github\.com/|git@github\.com:)([^/\s]+/[^/\s.]+?)(?:\.git)?/?$"
)
_RAW_GITLINK_RE = re.compile(
    r"^:160000\s+160000\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+\S+\t(.+)$"
)
_ZERO_SHA_RE = re.compile(r"^0+$")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_DANGLING_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*$")
_LIST_PREFIX_RE = re.compile(r"^(?:[#>*+\-]+\s+)+")
_LEGACY_REF_RE = re.compile(r"\(\[(?:#(\d+)|`([0-9a-fA-F]+)`)\]\(([^)]+)\)\)")


@dataclass(frozen=True)
class SemVer:
    """Semantic version triple formatted as vMAJOR.MINOR.PATCH."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, raw: str) -> SemVer | None:
        match = _SEMVER_RE.fullmatch(raw.strip())
        if not match:
            return None
        return cls(
            major=int(match.group(1)),
            minor=int(match.group(2)),
            patch=int(match.group(3)),
        )

    def bump(self, level: str) -> SemVer:
        if level == "major":
            return SemVer(self.major + 1, 0, 0)
        if level == "minor":
            return SemVer(self.major, self.minor + 1, 0)
        if level == "patch":
            return SemVer(self.major, self.minor, self.patch + 1)
        raise ValueError(f"Unsupported SemVer bump level: {level!r}")

    def format(self) -> str:
        return f"v{self.major}.{self.minor}.{self.patch}"

    def as_tuple(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)


@dataclass(frozen=True)
class CommitInfo:
    """Single git commit metadata extracted from git log."""

    sha: str
    subject: str
    body: str
    author: str
    committed_at: str


@dataclass(frozen=True)
class PrMetadata:
    """GitHub Pull Request metadata associated with a commit."""

    number: int
    title: str
    url: str
    body: str
    labels: tuple[str, ...]
    head_ref: str


@dataclass(frozen=True)
class ReleaseChange:
    """Normalized release note entry representing one PR or direct commit."""

    sha: str
    commit_type: str
    scope: str | None
    description: str
    is_breaking: bool
    is_overnight: bool
    bounded_context: str
    rollback_note: str
    airtable_urls: tuple[str, ...]
    pr_number: int | None
    pr_url: str | None
    author: str
    source: Literal["pr", "commit"] = "commit"
    commit_count: int = 1


@dataclass(frozen=True)
class SubmoduleDiff:
    """Submodule pointer movement detected between two git revisions."""

    path: str
    repo_slug: str
    old_sha: str
    new_sha: str
    compare_url: str


@dataclass(frozen=True)
class ScheduleGateResult:
    """Decision from the scheduled release window and daily-dedup guard."""

    allowed: bool
    reason: str | None = None
    existing_tag: str | None = None
    existing_url: str | None = None


@dataclass(frozen=True)
class ReleasePlan:
    """Deterministic nightly release plan produced from git and GitHub state."""

    repo: str
    previous_tag: str | None
    next_tag: str
    bump_level: str
    release_title: str
    release_body: str
    head_sha: str
    changes: tuple[ReleaseChange, ...]
    submodule_diffs: tuple[SubmoduleDiff, ...]
    should_release: bool
    skip_reason: str | None = None


def sanitize_single_line(raw: str, max_len: int = 120) -> str:
    """Normalize text into one clean plain-text line truncated on word boundaries."""
    if not raw:
        return ""
    text = raw.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _DANGLING_MD_LINK_RE.sub(r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"\s+", " ", text).strip()
    while True:
        stripped = _LIST_PREFIX_RE.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    if max_len <= 0 or len(text) <= max_len:
        return text
    if max_len <= 3:
        return text[:max_len]
    cut = text[: max_len - 3]
    last_space = cut.rfind(" ")
    if last_space >= max_len // 2:
        cut = cut[:last_space]
    cut = cut.rstrip(" ,;:-.")
    return f"{cut}..." if cut else f"{text[: max_len - 3].rstrip()}..."


def parse_conventional_subject(subject: str) -> tuple[str, str | None, bool, str]:
    """Parse a commit or PR subject into (type, scope, is_breaking, description)."""
    cleaned = _PR_SUFFIX_RE.sub("", subject.strip()).strip()
    match = _CONVENTIONAL_RE.match(cleaned)
    if match:
        raw_type = match.group("type").lower()
        raw_scope = (match.group("scope") or "").strip() or None
        is_breaking = bool(match.group("bang"))
        desc = match.group("desc").strip()
        if raw_type in CONVENTIONAL_TYPES and desc:
            return (raw_type, raw_scope, is_breaking, desc)
    if "zite" in cleaned.lower():
        return ("zite", None, False, cleaned)
    return ("other", None, False, cleaned)


def validate_pr_title(title: str) -> list[str]:
    """Validate a PR title against Conventional Commits for CI enforcement."""
    stripped = (title or "").strip()
    if not stripped:
        return ["PR title cannot be empty."]
    if stripped.upper().startswith(("WIP", "[WIP]")):
        return ["PR title cannot start with WIP."]
    match = _CONVENTIONAL_RE.match(stripped)
    if not match:
        allowed = ", ".join(CONVENTIONAL_TYPES)
        return [f"PR title must follow '<type>(<scope>): <description>' using one of: {allowed}."]
    commit_type = match.group("type").lower()
    if commit_type not in CONVENTIONAL_TYPES:
        allowed = ", ".join(CONVENTIONAL_TYPES)
        return [f"Unsupported PR title type '{commit_type}'. Expected one of: {allowed}."]
    raw_scope = match.group("scope")
    if raw_scope is not None and not raw_scope.strip():
        return ["PR title scope parentheses cannot be empty ('type(): ...')."]
    desc = match.group("desc").strip()
    if not desc:
        return ["PR title description cannot be empty."]
    return []


def has_breaking_footer(text: str) -> bool:
    """Return True when commit or PR text includes a BREAKING CHANGE footer."""
    return bool(_BREAKING_FOOTER_RE.search(text or ""))


def determine_bump(changes: tuple[ReleaseChange, ...] | list[ReleaseChange]) -> str:
    """Compute SemVer bump level: breaking->major, feat->minor, else->patch."""
    if any(change.is_breaking for change in changes):
        return "major"
    if any(change.commit_type == "feat" for change in changes):
        return "minor"
    return "patch"


def extract_markdown_section(body: str, heading: str) -> str:
    """Extract the first concise non-comment line under a level-2 Markdown heading."""
    if not body:
        return ""
    normalized = body.replace("\r\n", "\n")
    matches = list(_HEADING_RE.finditer(normalized))
    target = heading.strip().lower()
    for index, match in enumerate(matches):
        if match.group(1).strip().lower() != target:
            continue
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(normalized)
        section_text = _HTML_COMMENT_RE.sub("", normalized[start:end]).strip()
        for line in section_text.splitlines():
            clean = re.sub(r"^\s*[-*+]\s+", "", line).strip()
            if clean:
                return clean
    return ""


def redact_airtable_urls(text: str) -> str:
    """Replace internal Airtable URLs in prose with a safe placeholder."""
    if not text:
        return ""
    scrubbed = _AIRTABLE_URL_RE.sub("[redacted-internal-link]", text)
    return re.sub(r"\s+", " ", scrubbed).strip()


def escape_slack_mrkdwn(text: str) -> str:
    """Escape &, <, and > so user text never breaks Slack mrkdwn links or tags."""
    if not text:
        return ""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def extract_airtable_urls(text: str) -> tuple[str, ...]:
    """Extract unique Airtable URLs preserving order."""
    if not text:
        return ()
    seen: list[str] = []
    for url in _AIRTABLE_URL_RE.findall(text):
        cleaned = url.rstrip(".,;:)")
        if cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


def detect_overnight(labels: tuple[str, ...], body: str, head_ref: str) -> bool:
    """Identify PRs produced by the autonomous AGY overnight runner."""
    if any(label.strip().lower() == "overnight-agy" for label in labels):
        return True
    if "overnight-agy" in (body or "").lower():
        return True
    lowered_ref = (head_ref or "").strip().lower()
    return lowered_ref.startswith(("overnight/", "agy/"))


def _clean_rollback_note(raw: str) -> str:
    sanitized = sanitize_single_line(raw, max_len=160)
    if not sanitized:
        return ""
    if sanitized.lower() in {"n/a", "none", "no", "none.", "n/a."}:
        return ""
    return sanitized


def _clean_bounded_context(raw: str) -> str:
    return sanitize_single_line(raw, max_len=80)


def build_release_change(
    commit: CommitInfo,
    pr: PrMetadata | None,
    redact_internal_links: bool = False,
    commit_count: int = 1,
) -> ReleaseChange:
    """Normalize a commit and optional PR into a ReleaseChange entry."""
    has_pr = pr is not None and pr.number > 0
    source: Literal["pr", "commit"] = "pr" if has_pr else "commit"
    source_title = pr.title if has_pr and pr and pr.title.strip() else commit.subject
    commit_type, scope, subject_breaking, raw_description = parse_conventional_subject(source_title)
    description = sanitize_single_line(raw_description, max_len=120)
    combined_body = "\n".join(part for part in (commit.body, pr.body if has_pr and pr else "") if part)
    is_breaking = subject_breaking or has_breaking_footer(combined_body)
    bounded_context = _clean_bounded_context(
        extract_markdown_section(pr.body if has_pr and pr else "", "Bounded Context")
    )
    rollback_note = _clean_rollback_note(
        extract_markdown_section(pr.body if has_pr and pr else "", "Rollback/Side-Effect check")
    )
    if redact_internal_links:
        description = redact_airtable_urls(description)
        bounded_context = redact_airtable_urls(bounded_context)
        rollback_note = redact_airtable_urls(rollback_note)
        airtable_urls: tuple[str, ...] = ()
    else:
        airtable_urls = extract_airtable_urls(combined_body)
    labels = pr.labels if has_pr and pr else ()
    head_ref = pr.head_ref if has_pr and pr else ""
    is_overnight = detect_overnight(labels, combined_body, head_ref)
    return ReleaseChange(
        sha=commit.sha,
        commit_type=commit_type,
        scope=scope,
        description=description,
        is_breaking=is_breaking,
        is_overnight=is_overnight,
        bounded_context=bounded_context,
        rollback_note=rollback_note,
        airtable_urls=airtable_urls,
        pr_number=pr.number if has_pr and pr else None,
        pr_url=pr.url if has_pr and pr else None,
        author=commit.author,
        source=source,
        commit_count=max(1, commit_count),
    )


def consolidate_release_changes(
    commits: list[CommitInfo],
    pr_by_sha: dict[str, PrMetadata | None],
    redact_internal_links: bool = False,
) -> tuple[ReleaseChange, ...]:
    """Collapse multiple commits belonging to one PR and keep each direct commit."""
    pr_groups: dict[int, list[CommitInfo]] = {}
    ordered_items: list[tuple[str, int | CommitInfo]] = []
    for commit in commits:
        pr = pr_by_sha.get(commit.sha)
        if pr is not None and pr.number > 0:
            if pr.number not in pr_groups:
                pr_groups[pr.number] = []
                ordered_items.append(("pr", pr.number))
            pr_groups[pr.number].append(commit)
        else:
            ordered_items.append(("commit", commit))

    consolidated: list[ReleaseChange] = []
    for kind, ref in ordered_items:
        if kind == "commit" and isinstance(ref, CommitInfo):
            consolidated.append(
                build_release_change(
                    ref,
                    None,
                    redact_internal_links=redact_internal_links,
                    commit_count=1,
                )
            )
            continue
        if kind == "pr" and isinstance(ref, int):
            group = pr_groups[ref]
            rep_commit = group[0]
            pr = pr_by_sha.get(rep_commit.sha)
            base = build_release_change(
                rep_commit,
                pr,
                redact_internal_links=redact_internal_links,
                commit_count=len(group),
            )
            any_breaking = base.is_breaking or any(
                parse_conventional_subject(c.subject)[2] or has_breaking_footer(c.body)
                for c in group
            )
            any_overnight = base.is_overnight or any(
                detect_overnight((), c.body, "") for c in group
            )
            if redact_internal_links:
                merged_urls: tuple[str, ...] = ()
            else:
                seen_urls: list[str] = []
                for c in group:
                    for url in extract_airtable_urls(c.body):
                        if url not in seen_urls:
                            seen_urls.append(url)
                if pr and pr.body:
                    for url in extract_airtable_urls(pr.body):
                        if url not in seen_urls:
                            seen_urls.append(url)
                merged_urls = tuple(seen_urls)
            consolidated.append(
                ReleaseChange(
                    sha=base.sha,
                    commit_type=base.commit_type,
                    scope=base.scope,
                    description=base.description,
                    is_breaking=any_breaking,
                    is_overnight=any_overnight,
                    bounded_context=base.bounded_context,
                    rollback_note=base.rollback_note,
                    airtable_urls=merged_urls,
                    pr_number=base.pr_number,
                    pr_url=base.pr_url,
                    author=base.author,
                    source="pr",
                    commit_count=len(group),
                )
            )
    return tuple(consolidated)


def parse_gitmodules(content: str) -> dict[str, str]:
    """Parse .gitmodules content into a mapping of submodule path -> GitHub owner/repo."""
    mapping: dict[str, str] = {}
    current_path = ""
    current_url = ""
    for line in (content or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("[submodule "):
            if current_path and current_url:
                slug = _extract_github_slug(current_url)
                if slug:
                    mapping[current_path] = slug
            current_path = ""
            current_url = ""
        elif stripped.startswith("path ="):
            current_path = stripped.split("=", 1)[1].strip()
        elif stripped.startswith("url ="):
            current_url = stripped.split("=", 1)[1].strip()
    if current_path and current_url:
        slug = _extract_github_slug(current_url)
        if slug:
            mapping[current_path] = slug
    return mapping


def _extract_github_slug(url: str) -> str:
    match = _GITHUB_URL_RE.match(url.strip())
    return match.group(1) if match else ""


def parse_submodule_diffs(raw_diff: str, gitmodules_map: dict[str, str]) -> list[SubmoduleDiff]:
    """Extract 160000 gitlink pointer movements and build clickable compare URLs."""
    diffs: list[SubmoduleDiff] = []
    for line in (raw_diff or "").splitlines():
        match = _RAW_GITLINK_RE.match(line.strip())
        if not match:
            continue
        old_sha, new_sha, path = match.group(1), match.group(2), match.group(3).strip()
        if _ZERO_SHA_RE.fullmatch(old_sha) or _ZERO_SHA_RE.fullmatch(new_sha):
            continue
        slug = gitmodules_map.get(path)
        if not slug:
            continue
        diffs.append(
            SubmoduleDiff(
                path=path,
                repo_slug=slug,
                old_sha=old_sha,
                new_sha=new_sha,
                compare_url=f"https://github.com/{slug}/compare/{old_sha[:7]}...{new_sha[:7]}",
            )
        )
    return diffs


def parse_iso_utc(raw: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if not raw:
        return None
    normalized = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_at_or_after_madrid_hour(now_utc: datetime, min_hour: int = 6) -> bool:
    """Return True when now_utc converts to at or after min_hour in Europe/Madrid."""
    local_dt = now_utc.astimezone(MADRID_TZ)
    return local_dt.hour >= min_hour


def find_release_for_madrid_date(
    releases: list[dict[str, Any]],
    target_date: date,
) -> dict[str, Any] | None:
    """Return the first non-draft release published on target_date in Europe/Madrid."""
    target_iso = target_date.isoformat()
    for item in releases:
        if not isinstance(item, dict) or item.get("draft") is True or item.get("prerelease") is True:
            continue
        published_dt = parse_iso_utc(str(item.get("published_at") or item.get("created_at") or ""))
        if published_dt is not None:
            if published_dt.astimezone(MADRID_TZ).date() == target_date:
                return item
            continue
        manifest = extract_changelog_manifest(str(item.get("body") or ""))
        if manifest is not None and manifest.get("date") == target_iso:
            return item
    return None


def evaluate_schedule_gate(
    now_utc: datetime,
    min_madrid_hour: int | None,
    once_per_madrid_day: bool,
    recent_releases: list[dict[str, Any]] | None = None,
) -> ScheduleGateResult:
    """Evaluate the minimum Madrid hour and once-per-day deduplication guards."""
    if min_madrid_hour is not None and not is_at_or_after_madrid_hour(now_utc, min_madrid_hour):
        return ScheduleGateResult(allowed=False, reason="before_madrid_target_hour")
    if once_per_madrid_day:
        madrid_date = now_utc.astimezone(MADRID_TZ).date()
        existing = find_release_for_madrid_date(recent_releases or [], madrid_date)
        if existing is not None:
            tag = str(existing.get("tag_name") or existing.get("tag") or "") or None
            url = str(existing.get("html_url") or existing.get("url") or "") or None
            return ScheduleGateResult(
                allowed=False,
                reason="already_released_today",
                existing_tag=tag,
                existing_url=url,
            )
    return ScheduleGateResult(allowed=True)


def format_release_title(tag: str, madrid_date: date) -> str:
    """Format the GitHub Release display title with SemVer tag and Madrid date."""
    return f"{tag} ({madrid_date.isoformat()})"


def _format_change_bullet(repo: str, change: ReleaseChange) -> str:
    if change.commit_type in ("zite", "other"):
        prefix = ""
    elif change.scope:
        prefix = f"`{change.commit_type}({change.scope})`: "
    else:
        prefix = f"`{change.commit_type}`: "
    ref = (
        f"[#{change.pr_number}]({change.pr_url})"
        if change.pr_number and change.pr_url
        else f"[`{change.sha[:7]}`](https://github.com/{repo}/commit/{change.sha})"
    )
    badges: list[str] = []
    if change.is_overnight:
        badges.append("`[Overnight AGY]`")
    if change.airtable_urls:
        links = ", ".join(
            f"[Airtable]({url})" if len(change.airtable_urls) == 1 else f"[Airtable {idx + 1}]({url})"
            for idx, url in enumerate(change.airtable_urls)
        )
        badges.append(links)
    suffix = f" {' · '.join(badges)}" if badges else ""
    return f"- {prefix}{change.description} ({ref}){suffix}"


def _build_manifest_json(
    repo: str,
    prev_tag: str | None,
    next_tag: str,
    bump_level: str,
    madrid_date: date,
    changes: tuple[ReleaseChange, ...] | list[ReleaseChange],
    submodule_diffs: tuple[SubmoduleDiff, ...] | list[SubmoduleDiff],
) -> str:
    pr_count = sum(1 for c in changes if c.source == "pr")
    commit_count = len(changes) - pr_count
    overnight_count = sum(1 for c in changes if c.is_overnight)
    entries = []
    for item in changes:
        ref_label = f"#{item.pr_number}" if item.pr_number else item.sha[:7]
        ref_url = (
            item.pr_url
            if item.pr_number and item.pr_url
            else f"https://github.com/{repo}/commit/{item.sha}"
        )
        entries.append(
            {
                "source": item.source,
                "commit_count": item.commit_count,
                "type": item.commit_type,
                "scope": item.scope,
                "summary": item.description,
                "breaking": item.is_breaking,
                "overnight": item.is_overnight,
                "pr_number": item.pr_number,
                "sha": item.sha[:7],
                "ref_label": ref_label,
                "ref_url": ref_url,
                "airtable_urls": list(item.airtable_urls),
                "rollback_note": item.rollback_note,
            }
        )
    manifest = {
        "schema": "release-changelog/v1",
        "repo": repo,
        "tag": next_tag,
        "previous_tag": prev_tag,
        "date": madrid_date.isoformat(),
        "bump": bump_level,
        "counts": {
            "total": len(changes),
            "prs": pr_count,
            "commits": commit_count,
            "overnight": overnight_count,
        },
        "entries": entries,
        "submodules": [
            {
                "path": sub.path,
                "repo": sub.repo_slug,
                "old_sha": sub.old_sha[:7],
                "new_sha": sub.new_sha[:7],
                "compare_url": sub.compare_url,
            }
            for sub in submodule_diffs
        ],
    }
    return json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).replace(
        "-->", "--\\u003e"
    )


def render_release_notes(
    repo: str,
    prev_tag: str | None,
    next_tag: str,
    bump_level: str,
    madrid_date: date,
    changes: tuple[ReleaseChange, ...] | list[ReleaseChange],
    submodule_diffs: tuple[SubmoduleDiff, ...] | list[SubmoduleDiff] = (),
) -> str:
    """Render concise Markdown release notes with a hidden JSON manifest."""
    total = len(changes)
    pr_count = sum(1 for c in changes if c.source == "pr")
    commit_count = total - pr_count
    overnight_count = sum(1 for c in changes if c.is_overnight)

    change_word = "change" if total == 1 else "changes"
    summary_bits: list[str] = []
    if pr_count:
        summary_bits.append(f"{pr_count} {'PR' if pr_count == 1 else 'PRs'}")
    if commit_count:
        summary_bits.append(f"{commit_count} {'commit' if commit_count == 1 else 'commits'}")
    if overnight_count:
        summary_bits.append(f"{overnight_count} Overnight AGY")
    breakdown = f" ({' · '.join(summary_bits)})" if summary_bits else ""

    lines = [
        f"**{total} {change_word}**{breakdown} · Bump: `{bump_level}` · Date: `{madrid_date.isoformat()}`",
        "",
    ]

    buckets: list[tuple[str, list[ReleaseChange]]] = [
        ("Breaking Changes", [c for c in changes if c.is_breaking]),
        ("Features", [c for c in changes if not c.is_breaking and c.commit_type == "feat"]),
        ("Fixes", [c for c in changes if not c.is_breaking and c.commit_type in ("fix", "revert")]),
        (
            "Refactors",
            [c for c in changes if not c.is_breaking and c.commit_type in ("refactor", "perf")],
        ),
        (
            "Docs & Chores",
            [
                c
                for c in changes
                if not c.is_breaking and c.commit_type in ("docs", "chore", "ci", "test", "build", "style")
            ],
        ),
        (
            "Other & Direct Commits",
            [c for c in changes if not c.is_breaking and c.commit_type in ("zite", "other")],
        ),
    ]

    for heading, items in buckets:
        if not items:
            continue
        lines.append(f"## {heading}")
        for item in items:
            lines.append(_format_change_bullet(repo, item))
        lines.append("")

    detail_items = [c for c in changes if c.bounded_context or c.rollback_note]
    if detail_items:
        lines.append("<details><summary>Operational details (context & rollback notes)</summary>")
        lines.append("")
        for item in detail_items:
            ref_label = f"#{item.pr_number}" if item.pr_number else item.sha[:7]
            bits: list[str] = []
            if item.bounded_context:
                bits.append(f"Context: {item.bounded_context}")
            if item.rollback_note:
                bits.append(f"Rollback: {item.rollback_note}")
            lines.append(f"- **{ref_label}:** {' · '.join(bits)}")
        lines.append("")
        lines.append("</details>")
        lines.append("")

    if submodule_diffs:
        lines.append("## Submodule Updates")
        for sub in submodule_diffs:
            lines.append(
                f"- `{sub.path}` (`{sub.old_sha[:7]}` -> `{sub.new_sha[:7]}`): [compare `{sub.repo_slug}`]({sub.compare_url})"
            )
        lines.append("")

    if prev_tag:
        lines.append(
            f"**Full Changelog**: https://github.com/{repo}/compare/{prev_tag}...{next_tag}"
        )
        lines.append("")

    manifest_json = _build_manifest_json(
        repo=repo,
        prev_tag=prev_tag,
        next_tag=next_tag,
        bump_level=bump_level,
        madrid_date=madrid_date,
        changes=changes,
        submodule_diffs=submodule_diffs,
    )
    lines.append(f"<!-- release-changelog-v1\n{manifest_json}\n-->")

    return "\n".join(lines).strip() + "\n"


def render_slack_release_message(
    plan: ReleasePlan,
    release_url: str,
    max_entries: int = 12,
    max_chars: int = 3800,
) -> str:
    """Render a valid Slack mrkdwn release notification bounded under Slack's split limit."""
    short_repo = plan.repo.split("/", 1)[-1]
    total = len(plan.changes)
    pr_count = sum(1 for c in plan.changes if c.source == "pr")
    commit_count = total - pr_count
    overnight_count = sum(1 for c in plan.changes if c.is_overnight)

    change_word = "change" if total == 1 else "changes"
    summary_bits: list[str] = []
    if pr_count:
        summary_bits.append(f"{pr_count} {'PR' if pr_count == 1 else 'PRs'}")
    if commit_count:
        summary_bits.append(f"{commit_count} {'commit' if commit_count == 1 else 'commits'}")
    if overnight_count:
        summary_bits.append(f"{overnight_count} Overnight AGY")
    breakdown = f" ({' · '.join(summary_bits)})" if summary_bits else ""

    title_label = escape_slack_mrkdwn(f"{short_repo} {plan.release_title or plan.next_tag}".strip())
    header_link = f"<{release_url}|{title_label}>" if release_url else f"`{title_label}`"
    header = f"*{header_link}* · {total} {change_word}{breakdown} · Bump: `{plan.bump_level}`"

    def _build(entry_limit: int, rollback_limit: int) -> str:
        lines = [header]
        for item in plan.changes[:entry_limit]:
            if item.commit_type in ("zite", "other"):
                prefix = ""
            elif item.scope:
                prefix = f"`{escape_slack_mrkdwn(item.commit_type)}({escape_slack_mrkdwn(item.scope)})`: "
            else:
                prefix = f"`{escape_slack_mrkdwn(item.commit_type)}`: "
            ref = (
                f"<{item.pr_url}|#{item.pr_number}>"
                if item.pr_number and item.pr_url
                else f"<https://github.com/{plan.repo}/commit/{item.sha}|`{item.sha[:7]}`>"
            )
            badges: list[str] = []
            if item.is_overnight:
                badges.append("`[AGY]`")
            if item.airtable_urls:
                links = ", ".join(
                    f"<{url}|Airtable>" if len(item.airtable_urls) == 1 else f"<{url}|Airtable {idx + 1}>"
                    for idx, url in enumerate(item.airtable_urls)
                )
                badges.append(links)
            suffix = f" {' · '.join(badges)}" if badges else ""
            lines.append(f"• {prefix}{escape_slack_mrkdwn(item.description)} ({ref}){suffix}")

        if total > entry_limit:
            remaining = total - entry_limit
            more_link = f"<{release_url}|view full release>" if release_url else "view full release"
            lines.append(f"• ... and {remaining} more ({more_link})")

        if plan.submodule_diffs:
            lines.append("*Submodule Updates:*")
            for sub in plan.submodule_diffs:
                lines.append(
                    f"• `{escape_slack_mrkdwn(sub.path)}` (<{sub.compare_url}|`{sub.old_sha[:7]}` → `{sub.new_sha[:7]}`>)"
                )

        rollback_items = [c for c in plan.changes if c.rollback_note]
        if rollback_items and rollback_limit > 0:
            lines.append("*Rollback / Ops notes:*")
            for item in rollback_items[:rollback_limit]:
                ref_label = f"#{item.pr_number}" if item.pr_number else item.sha[:7]
                lines.append(f"• *{ref_label}:* {escape_slack_mrkdwn(item.rollback_note)}")
            if len(rollback_items) > rollback_limit:
                extra = len(rollback_items) - rollback_limit
                lines.append(f"• ... and {extra} more rollback notes in release details")
        elif rollback_items:
            lines.append(f"*Rollback / Ops notes:* {len(rollback_items)} note(s) in release details")

        return "\n".join(lines)

    rendered = _build(max_entries, 5)
    if len(rendered) <= max_chars:
        return rendered
    for entry_cap, rb_cap in ((max_entries, 2), (8, 2), (6, 1), (4, 0), (3, 0)):
        rendered = _build(min(max_entries, entry_cap), rb_cap)
        if len(rendered) <= max_chars:
            return rendered
    footer = f"\n… (<{release_url}|view full release>)" if release_url else "\n…"
    budget = max(120, max_chars - len(footer))
    return rendered[:budget].rstrip() + footer


def extract_changelog_manifest(release_body: str) -> dict[str, Any] | None:
    """Extract the embedded release-changelog-v1 JSON manifest from a release body."""
    if not release_body:
        return None
    match = _MANIFEST_RE.search(release_body)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(1).strip())
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or parsed.get("schema") != "release-changelog/v1":
        return None
    return parsed


def parse_release_entries(release_body: str) -> list[dict[str, Any]]:
    """Return structured PR/commit entries from manifest or legacy Markdown bullets."""
    manifest = extract_changelog_manifest(release_body)
    if manifest is not None and isinstance(manifest.get("entries"), list):
        return [entry for entry in manifest["entries"] if isinstance(entry, dict)]

    if not release_body:
        return []
    cleaned_body = _HTML_COMMENT_RE.sub("", _DETAILS_BLOCK_RE.sub("", release_body))
    entries: list[dict[str, Any]] = []
    in_submodules = False
    for raw_line in cleaned_body.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            in_submodules = line[3:].strip().lower() == "submodule updates"
            continue
        if in_submodules or not line.startswith("- "):
            continue
        ref_match = _LEGACY_REF_RE.search(line)
        if not ref_match:
            continue
        pr_num_str, sha_str, ref_url = ref_match.group(1), ref_match.group(2), ref_match.group(3)
        ref_label = f"#{pr_num_str}" if pr_num_str else (sha_str or "")[:7]
        source = "pr" if pr_num_str else "commit"
        overnight = "[Overnight AGY]" in line
        text_part = line[2 : ref_match.start()].replace("[Overnight AGY]", "").strip()
        scope_match = re.match(r"^\*\*([^:*]+):\*\*\s*(.+)$", text_part)
        scope: str | None = None
        if scope_match:
            scope = scope_match.group(1).strip()
            summary = scope_match.group(2).strip()
        else:
            summary = text_part
        entries.append(
            {
                "source": source,
                "commit_count": 1,
                "type": "other",
                "scope": scope,
                "summary": sanitize_single_line(summary, 120),
                "breaking": False,
                "overnight": overnight,
                "pr_number": int(pr_num_str) if pr_num_str else None,
                "sha": sha_str[:7] if sha_str else None,
                "ref_label": ref_label,
                "ref_url": ref_url,
                "airtable_urls": [],
            }
        )
    return entries


def compute_release_plan(
    repo: str,
    latest_tag: SemVer | None,
    head_sha: str,
    commits: list[CommitInfo],
    pr_by_sha: dict[str, PrMetadata | None],
    submodule_diffs: list[SubmoduleDiff],
    madrid_date: date,
    redact_internal_links: bool = False,
) -> ReleasePlan:
    """Build a deterministic ReleasePlan from repository history and PR metadata."""
    prev_tag_str = latest_tag.format() if latest_tag else None
    if not commits:
        return ReleasePlan(
            repo=repo,
            previous_tag=prev_tag_str,
            next_tag=prev_tag_str or "v0.1.0",
            bump_level="none",
            release_title="",
            release_body="",
            head_sha=head_sha,
            changes=(),
            submodule_diffs=tuple(submodule_diffs),
            should_release=False,
            skip_reason="no_new_commits",
        )

    changes = consolidate_release_changes(
        commits,
        pr_by_sha,
        redact_internal_links=redact_internal_links,
    )
    if latest_tag is None:
        next_tag = SemVer(0, 1, 0).format()
        bump_level = "baseline"
    else:
        bump_level = determine_bump(changes)
        next_tag = latest_tag.bump(bump_level).format()

    title = format_release_title(next_tag, madrid_date)
    body = render_release_notes(
        repo=repo,
        prev_tag=prev_tag_str,
        next_tag=next_tag,
        bump_level=bump_level,
        madrid_date=madrid_date,
        changes=changes,
        submodule_diffs=submodule_diffs,
    )
    return ReleasePlan(
        repo=repo,
        previous_tag=prev_tag_str,
        next_tag=next_tag,
        bump_level=bump_level,
        release_title=title,
        release_body=body,
        head_sha=head_sha,
        changes=changes,
        submodule_diffs=tuple(submodule_diffs),
        should_release=True,
        skip_reason=None,
    )
