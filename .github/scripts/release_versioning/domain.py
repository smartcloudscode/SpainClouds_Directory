from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import re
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
    """Normalized release note entry combining commit and optional PR data."""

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


@dataclass(frozen=True)
class SubmoduleDiff:
    """Submodule pointer movement detected between two git revisions."""

    path: str
    repo_slug: str
    old_sha: str
    new_sha: str
    compare_url: str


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
            clean = line.strip().lstrip("-* ").strip()
            if clean:
                return clean
    return ""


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
    stripped = raw.strip()
    if not stripped:
        return ""
    lowered = stripped.lower()
    if lowered in {"n/a", "none", "no", "none.", "n/a."}:
        return ""
    if len(stripped) > 140:
        return stripped[:137].rstrip() + "..."
    return stripped


def _clean_bounded_context(raw: str) -> str:
    stripped = raw.strip()
    if not stripped:
        return ""
    if len(stripped) > 80:
        return stripped[:77].rstrip() + "..."
    return stripped


def build_release_change(
    commit: CommitInfo,
    pr: PrMetadata | None,
    redact_internal_links: bool = False,
) -> ReleaseChange:
    """Normalize a commit and optional PR into a ReleaseChange entry."""
    source_title = pr.title if pr and pr.title.strip() else commit.subject
    commit_type, scope, subject_breaking, description = parse_conventional_subject(source_title)
    combined_body = "\n".join(part for part in (commit.body, pr.body if pr else "") if part)
    is_breaking = subject_breaking or has_breaking_footer(combined_body)
    bounded_context = _clean_bounded_context(
        extract_markdown_section(pr.body if pr else "", "Bounded Context")
    )
    rollback_note = _clean_rollback_note(
        extract_markdown_section(pr.body if pr else "", "Rollback/Side-Effect check")
    )
    if redact_internal_links:
        airtable_urls: tuple[str, ...] = ()
    else:
        airtable_urls = extract_airtable_urls(combined_body)
    labels = pr.labels if pr else ()
    head_ref = pr.head_ref if pr else ""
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
        pr_number=pr.number if pr else None,
        pr_url=pr.url if pr else None,
        author=commit.author,
    )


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


def is_madrid_target_hour(now_utc: datetime, target_hour: int = 6) -> bool:
    """Return True when now_utc converts to target_hour in Europe/Madrid."""
    local_dt = now_utc.astimezone(MADRID_TZ)
    return local_dt.hour == target_hour


def format_release_title(tag: str, madrid_date: date) -> str:
    """Format the GitHub Release display title with SemVer tag and Madrid date."""
    return f"{tag} ({madrid_date.isoformat()})"


def _format_change_bullet(repo: str, change: ReleaseChange) -> str:
    parts: list[str] = []
    if change.is_overnight:
        parts.append("[Overnight AGY]")
    prefix = f"**{change.scope}:** " if change.scope else ""
    ref = (
        f"[#{change.pr_number}]({change.pr_url})"
        if change.pr_number and change.pr_url
        else f"[`{change.sha[:7]}`](https://github.com/{repo}/commit/{change.sha})"
    )
    parts.append(f"{prefix}{change.description} ({ref})")
    meta_bits: list[str] = []
    if change.bounded_context:
        meta_bits.append(f"Context: {change.bounded_context}")
    if change.airtable_urls:
        links = ", ".join(
            f"[Airtable]({url})" if len(change.airtable_urls) == 1 else f"[Airtable {idx + 1}]({url})"
            for idx, url in enumerate(change.airtable_urls)
        )
        meta_bits.append(links)
    if change.rollback_note:
        meta_bits.append(f"Rollback: {change.rollback_note}")
    line = "- " + " ".join(parts)
    if meta_bits:
        line += " — " + " · ".join(meta_bits)
    return line


def render_release_notes(
    repo: str,
    prev_tag: str | None,
    next_tag: str,
    bump_level: str,
    madrid_date: date,
    changes: tuple[ReleaseChange, ...] | list[ReleaseChange],
    submodule_diffs: tuple[SubmoduleDiff, ...] | list[SubmoduleDiff] = (),
) -> str:
    """Render structured deterministic Markdown release notes."""
    overnight_count = sum(1 for c in changes if c.is_overnight)
    other_count = len(changes) - overnight_count
    lines = [
        f"**{len(changes)} changes** ({overnight_count} Overnight AGY · {other_count} daytime/sync) · Bump: `{bump_level}` · Date: `{madrid_date.isoformat()}`",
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
            "Other & Zite Sync Updates",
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

    if submodule_diffs:
        lines.append("## Submodule Updates")
        for sub in submodule_diffs:
            lines.append(
                f"- `{sub.path}` (`{sub.old_sha[:7]}` → `{sub.new_sha[:7]}`): [compare `{sub.repo_slug}`]({sub.compare_url})"
            )
        lines.append("")

    if prev_tag:
        lines.append(
            f"**Full Changelog**: https://github.com/{repo}/compare/{prev_tag}...{next_tag}"
        )

    return "\n".join(lines).strip() + "\n"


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

    changes = tuple(
        build_release_change(
            commit,
            pr_by_sha.get(commit.sha),
            redact_internal_links=redact_internal_links,
        )
        for commit in commits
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
