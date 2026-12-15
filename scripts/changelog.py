#!/usr/bin/env python3
"""Generate CHANGELOG.md and release notes from git history.

Commits are grouped per release tag (v*) into sections. Conventional Commit
prefixes are honoured (feat:, fix:, docs:, ...); otherwise the first word of
the subject decides ("Add" -> Added, "Fix" -> Fixed, ...). Bullet lines in
a commit body ("- ...") are kept as sub-items. Merge commits and
"Release vX" commits are left out.

Usage:
  python scripts/changelog.py                     # rewrite CHANGELOG.md
  python scripts/changelog.py --release v2026.12.2
        # set the version to 2026.12.2 in app/__init__.py and Dockerfile, and
        # write CHANGELOG.md with the untagged commits under v2026.12.2
  python scripts/changelog.py --notes v2026.12.1  # print one release's notes (stdout)
  python scripts/changelog.py --check             # exit 1 if CHANGELOG.md is stale
"""
import argparse
import datetime as dt
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
CONVENTIONAL_RE = re.compile(r"^(?P<type>[a-zA-Z]+)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$")
RELEASE_COMMIT_RE = re.compile(r"^(chore(\(release\))?:\s*)?release v\d", re.I)

SECTIONS = ["Security", "Added", "Changed", "Fixed", "Removed", "Documentation", "Tests", "Maintenance", "Other"]
TYPE_MAP = {
    "feat": "Added", "feature": "Added", "add": "Added",
    "fix": "Fixed", "bugfix": "Fixed", "hotfix": "Fixed",
    "perf": "Changed", "refactor": "Changed", "change": "Changed", "style": "Changed",
    "security": "Security", "sec": "Security",
    "docs": "Documentation", "doc": "Documentation",
    "test": "Tests", "tests": "Tests",
    "build": "Maintenance", "ci": "Maintenance", "chore": "Maintenance", "deps": "Maintenance",
    "remove": "Removed", "revert": "Removed",
}
VERB_MAP = [
    (("add", "adds", "added", "implement", "introduce", "support", "create", "initial", "new"), "Added"),
    (("fix", "fixes", "fixed", "correct", "resolve", "repair", "handle"), "Fixed"),
    (("remove", "removes", "removed", "delete", "drop", "deprecate", "revert"), "Removed"),
    (("secure", "harden", "sanitize", "escape"), "Security"),
    (("doc", "docs", "document", "readme"), "Documentation"),
    (("test", "tests"), "Tests"),
    (("bump", "upgrade", "ci", "build", "chore", "dockerize"), "Maintenance"),
    (("update", "change", "improve", "refactor", "rename", "enforce", "move", "make", "use",
      "speed", "simplify", "clean", "tweak", "reword", "allow", "prepare"), "Changed"),
]
HEADER = """# Changelog

All notable changes to this project are listed here. This file is generated
from the git history by `scripts/changelog.py`; do not edit it by hand.
Versions follow calendar versioning: `vYYYY.MM.N`.
"""


# ------------------------------------------------------------------ git helpers
def git(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def version_key(tag: str):
    m = TAG_RE.match(tag)
    return tuple(int(x) for x in m.groups()) if m else None


def release_tags(cwd: Path = ROOT) -> list[str]:
    """Version tags reachable from HEAD, oldest first."""
    tags = [t for t in git("tag", "--merged", "HEAD", cwd=cwd).split() if version_key(t)]
    return sorted(tags, key=version_key)


def tag_date(tag: str, cwd: Path = ROOT) -> str:
    out = git("for-each-ref", f"refs/tags/{tag}", "--format=%(creatordate:short)", cwd=cwd).strip()
    return out or git("log", "-1", "--format=%cs", tag, cwd=cwd).strip()


def repo_url(cwd: Path = ROOT) -> str | None:
    if os.getenv("GITHUB_REPOSITORY"):
        return f"{os.getenv('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}"
    try:
        url = git("remote", "get-url", "origin", cwd=cwd).strip()
    except subprocess.CalledProcessError:
        return None
    m = re.match(r"^(?:https?://|git@)([^/:]+)[/:](.+?)(?:\.git)?/?$", url)
    return f"https://{m.group(1)}/{m.group(2)}" if m else None


def commits(rev_range: str, cwd: Path = ROOT) -> list[dict]:
    raw = git("log", "--no-merges", "--format=%H%x1f%h%x1f%s%x1f%b%x1e", rev_range, cwd=cwd)
    out = []
    for rec in raw.split("\x1e"):
        rec = rec.strip("\n")
        if not rec.strip():
            continue
        full, short, subject, body = (rec.split("\x1f") + ["", "", "", ""])[:4]
        out.append({"hash": full, "short": short, "subject": subject.strip(), "body": body})
    return out


# ------------------------------------------------------------------ classification
def body_bullets(body: str) -> list[str]:
    bullets: list[str] = []
    for line in body.splitlines():
        if re.match(r"^\s*[-*]\s+", line) and not line.startswith(("  ", "\t")):
            bullets.append(re.sub(r"^\s*[-*]\s+", "", line).strip())
        elif bullets and line.startswith(("  ", "\t")) and line.strip():
            bullets[-1] += " " + line.strip()
        elif bullets and not line.strip():
            continue
        elif bullets:
            break  # prose / trailers after the list end it
    return bullets


def classify(subject: str) -> tuple[str, str, bool]:
    """Return (section, cleaned description, breaking)."""
    m = CONVENTIONAL_RE.match(subject)
    if m and m.group("type").lower() in TYPE_MAP:
        desc = m.group("desc").strip()
        desc = desc[0].upper() + desc[1:]
        if m.group("scope"):
            desc = f"**{m.group('scope')}:** {desc}"
        return TYPE_MAP[m.group("type").lower()], desc, bool(m.group("bang"))
    first = re.split(r"[\s:/]+", subject.strip(), maxsplit=1)[0].lower()
    for verbs, section in VERB_MAP:
        if first in verbs:
            return section, subject, False
    return "Other", subject, False


def is_skipped(subject: str) -> bool:
    return bool(RELEASE_COMMIT_RE.match(subject)) or subject.lower().startswith("merge ")


def group(commit_list: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {s: [] for s in SECTIONS}
    for c in reversed(commit_list):  # oldest first within a section
        if is_skipped(c["subject"]):
            continue
        section, desc, breaking = classify(c["subject"])
        groups[section].append({**c, "desc": desc, "breaking": breaking,
                                "bullets": body_bullets(c["body"])})
    return {s: items for s, items in groups.items() if items}


# ------------------------------------------------------------------ rendering
def render_items(groups: dict[str, list[dict]], url: str | None, heading: str = "###") -> str:
    if not groups:
        return "_No changes._\n"
    lines = []
    for section, items in groups.items():
        lines.append(f"{heading} {section}\n")
        for it in items:
            ref = f"[`{it['short']}`]({url}/commit/{it['hash']})" if url else f"`{it['short']}`"
            flag = "**BREAKING:** " if it["breaking"] else ""
            lines.append(f"- {flag}{it['desc']} ({ref})")
            lines.extend(f"  - {b}" for b in it["bullets"])
        lines.append("")
    return "\n".join(lines)


def compare_link(url: str | None, prev: str | None, cur: str) -> str:
    if not url:
        return ""
    if prev:
        return f"**Full diff:** [{prev}...{cur}]({url}/compare/{prev}...{cur})\n"
    return f"**Full history:** [{cur}]({url}/commits/{cur})\n"


def releases(pending: str | None = None, cwd: Path = ROOT) -> list[dict]:
    """Newest first. `pending` names the untagged commits as an upcoming release."""
    tags = release_tags(cwd)
    if pending and pending in tags:
        pending = None  # already tagged
    out, prev = [], None
    for tag in tags:
        rng = f"{prev}..{tag}" if prev else tag
        out.append({"version": tag, "date": tag_date(tag, cwd), "prev": prev, "commits": commits(rng, cwd)})
        prev = tag
    head_commits = commits(f"{prev}..HEAD" if prev else "HEAD", cwd)
    if any(not is_skipped(c["subject"]) for c in head_commits) or pending:
        out.append({"version": pending or "Unreleased", "date": None if not pending else
                    dt.date.today().isoformat(), "prev": prev, "commits": head_commits,
                    "unreleased": not pending})
    return list(reversed(out))


def render_changelog(pending: str | None = None, cwd: Path = ROOT) -> str:
    url = repo_url(cwd)
    parts = [HEADER]
    for rel in releases(pending, cwd):
        title = rel["version"] if rel.get("unreleased") else f"{rel['version']} — {rel['date']}"
        parts.append(f"## {title}\n")
        parts.append(render_items(group(rel["commits"]), url))
        if not rel.get("unreleased"):
            link = compare_link(url, rel["prev"], rel["version"])
            if link:
                parts.append(link)
    return "\n".join(p.rstrip("\n") + "\n" for p in parts)


def render_notes(tag: str, cwd: Path = ROOT) -> str:
    rel = next((r for r in releases(None, cwd) if r["version"] == tag), None)
    if rel is None:
        raise SystemExit(f"Tag {tag} not found (or not reachable from HEAD)")
    url = repo_url(cwd)
    body = render_items(group(rel["commits"]), url, heading="##")
    return body.rstrip("\n") + "\n\n" + compare_link(url, rel["prev"], tag)


def set_version(version: str, root: Path = ROOT) -> None:
    init = root / "app" / "__init__.py"
    s = init.read_text(encoding="utf-8")
    init.write_text(re.sub(r'__version__ = "[^"]*"', f'__version__ = "{version}"', s),
                    encoding="utf-8", newline="\n")
    dockerfile = root / "Dockerfile"
    s = dockerfile.read_text(encoding="utf-8")
    dockerfile.write_text(re.sub(r'(org\.opencontainers\.image\.version=)"[^"]*"', rf'\1"{version}"', s),
                          encoding="utf-8", newline="\n")
    # Compose files pin the released GHCR image: ...:${RCM_VERSION:-<version>}
    for compose in sorted(root.glob("docker-compose*.yml")):
        s = compose.read_text(encoding="utf-8")
        new = re.sub(r"(\$\{RCM_VERSION:-)[^}]*(\})", rf"\g<1>{version}\g<2>", s)
        if new != s:
            compose.write_text(new, encoding="utf-8", newline="\n")


def current_version(root: Path = ROOT) -> str:
    m = re.search(r'__version__ = "([^"]+)"', (root / "app" / "__init__.py").read_text(encoding="utf-8"))
    return m.group(1) if m else ""


# ------------------------------------------------------------------ CLI
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--release", metavar="TAG", help="prepare release TAG: bump version and write CHANGELOG.md")
    g.add_argument("--notes", metavar="TAG", help="print release notes for an existing TAG")
    g.add_argument("--check", action="store_true", help="fail if CHANGELOG.md is not up to date")
    p.add_argument("--output", default=None, help="changelog path (default: CHANGELOG.md in the repo)")
    args = p.parse_args(argv)
    args.output = args.output or str(ROOT / "CHANGELOG.md")

    root = ROOT  # looked up at call time so tests can point it at another repo
    if args.notes:
        sys.stdout.write(render_notes(args.notes, root))
        return 0
    if args.release:
        if not TAG_RE.match(args.release):
            p.error("release tag must look like vYYYY.MM.N, e.g. v2026.12.2")
        if args.release in release_tags(root):
            p.error(f"{args.release} is already tagged")
        set_version(args.release[1:], root)
    text = render_changelog(pending=args.release, cwd=root)
    out = Path(args.output)
    if args.check:
        current = out.read_text(encoding="utf-8") if out.exists() else ""
        if current != text:
            print(f"{out.name} is out of date: run python scripts/changelog.py", file=sys.stderr)
            return 1
        return 0
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {out}" + (f" (version {args.release[1:]})" if args.release else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
