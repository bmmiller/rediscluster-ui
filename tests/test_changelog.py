"""Tests for scripts/changelog.py against a throwaway git repository."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("changelog", ROOT / "scripts" / "changelog.py")
cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cl)


def g(repo, *args):
    return subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    g(tmp_path, "init", "-q", "-b", "main")
    g(tmp_path, "config", "user.email", "t@example.com")
    g(tmp_path, "config", "user.name", "Tester")
    g(tmp_path, "remote", "add", "origin", "git@github.com:acme/widget.git")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
    (tmp_path / "Dockerfile").write_text('LABEL org.opencontainers.image.version="0.0.0"\n', encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  a:\n    image: ghcr.io/acme/widget:${RCM_VERSION:-0.0.0}\n  b:\n    image: redis:7.4-alpine\n")
    return tmp_path


def commit(repo, message, fname=None):
    fname = fname or f"f{len(list(repo.iterdir()))}.txt"
    (repo / fname).write_text(message, encoding="utf-8")
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", message)


def tag(repo, name):
    g(repo, "tag", "-a", name, "-m", name)


# ---------------------------------------------------------------- classification
@pytest.mark.parametrize("subject,section,desc,breaking", [
    ("feat: add widgets", "Added", "Add widgets", False),
    ("fix(api): handle nulls", "Fixed", "**api:** Handle nulls", False),
    ("feat!: drop python 3.10", "Added", "Drop python 3.10", True),
    ("docs: explain things", "Documentation", "Explain things", False),
    ("ci: run tests", "Maintenance", "Run tests", False),
    ("security: escape output", "Security", "Escape output", False),
    ("Add failover button", "Added", "Add failover button", False),
    ("Fix chart overflow", "Fixed", "Fix chart overflow", False),
    ("Remove old endpoint", "Removed", "Remove old endpoint", False),
    ("Improve error text", "Changed", "Improve error text", False),
    ("Initial version", "Added", "Initial version", False),
    ("Bump redis to 5.3", "Maintenance", "Bump redis to 5.3", False),
    ("Something else entirely", "Other", "Something else entirely", False),
    ("wip: thing", "Other", "wip: thing", False),  # unknown prefix → not treated as conventional
])
def test_classify(subject, section, desc, breaking):
    assert cl.classify(subject) == (section, desc, breaking)


def test_body_bullets():
    body = "Intro text\n\n- first item\n  continues here\n- second item\n\nCo-authored-by: x <y>\n"
    assert cl.body_bullets(body) == ["first item continues here", "second item"]
    assert cl.body_bullets("just prose\n") == []


@pytest.mark.parametrize("subject", ["Release v2026.12.1", "chore(release): release v1.2.3",
                                     "Merge branch 'x'"])
def test_skipped_commits(subject):
    assert cl.is_skipped(subject)


def test_repo_url_forms(repo, monkeypatch):
    assert cl.repo_url(repo) == "https://github.com/acme/widget"
    g(repo, "remote", "set-url", "origin", "https://github.com/acme/widget.git")
    assert cl.repo_url(repo) == "https://github.com/acme/widget"
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/other")
    assert cl.repo_url(repo) == "https://github.com/org/other"


# ---------------------------------------------------------------- history → changelog
def test_unreleased_only(repo):
    commit(repo, "Add first feature\n\n- detail one\n- detail two")
    text = cl.render_changelog(cwd=repo)
    assert "## Unreleased" in text and "### Added" in text
    assert "- Add first feature ([`" in text and "](https://github.com/acme/widget/commit/" in text
    assert "  - detail one\n  - detail two" in text


def test_releases_split_by_tag_newest_first(repo):
    commit(repo, "Add widgets")
    commit(repo, "Release v2026.11.1")
    tag(repo, "v2026.11.1")
    commit(repo, "fix: widget crash")
    commit(repo, "docs: usage")
    tag(repo, "v2026.12.1")
    commit(repo, "feat: gadgets")
    text = cl.render_changelog(cwd=repo)
    i_unrel, i_dec, i_nov = (text.index(h) for h in ("## Unreleased", "## v2026.12.1 — ", "## v2026.11.1 — "))
    assert i_unrel < i_dec < i_nov
    dec = text[i_dec:i_nov]
    assert "### Fixed\n\n- Widget crash" in dec and "### Documentation\n\n- Usage" in dec
    assert "Gadgets" not in dec and "Add widgets" not in dec
    assert "[v2026.11.1...v2026.12.1](https://github.com/acme/widget/compare/v2026.11.1...v2026.12.1)" in dec
    assert "Release v2026.11.1" not in text  # release commits are skipped
    assert "**Full history:** [v2026.11.1]" in text[i_nov:]


def test_version_tags_sorted_numerically_and_non_version_tags_ignored(repo):
    commit(repo, "Add a")
    tag(repo, "v2026.9.1")
    commit(repo, "Add b")
    tag(repo, "v2026.10.1")
    tag(repo, "nightly")
    assert cl.release_tags(repo) == ["v2026.9.1", "v2026.10.1"]


def test_notes_for_tag(repo):
    commit(repo, "Add widgets")
    tag(repo, "v2026.11.1")
    commit(repo, "Fix widget crash\n\n- null pointer in parser")
    tag(repo, "v2026.12.1")
    notes = cl.render_notes("v2026.12.1", cwd=repo)
    assert notes.startswith("## Fixed\n")
    assert "  - null pointer in parser" in notes and "Add widgets" not in notes
    assert "compare/v2026.11.1...v2026.12.1" in notes
    with pytest.raises(SystemExit):
        cl.render_notes("v9999.1.1", cwd=repo)


def test_pending_release_names_untagged_commits(repo):
    commit(repo, "Add widgets")
    text = cl.render_changelog(pending="v2026.12.1", cwd=repo)
    assert "## v2026.12.1 — " in text and "Unreleased" not in text
    tag(repo, "v2026.12.1")  # once tagged, the same output comes from the tag itself
    assert cl.render_changelog(pending="v2026.12.1", cwd=repo) == cl.render_changelog(cwd=repo)


def test_next_tag(repo):
    import datetime as dt
    dec = dt.date(2026, 12, 15)
    commit(repo, "Add a")
    assert cl.next_tag(repo, dec) == "v2026.12.1"
    tag(repo, "v2026.11.4")
    assert cl.next_tag(repo, dec) == "v2026.12.1"  # new month starts at 1
    commit(repo, "Add b")
    tag(repo, "v2026.12.1")
    commit(repo, "Add c")
    tag(repo, "v2026.12.10")
    assert cl.next_tag(repo, dec) == "v2026.12.11"
    assert cl.next_tag(repo, dt.date(2027, 1, 2)) == "v2027.1.1"


def test_no_version_to_bump_by_hand():
    """Releases need no file edits: the version comes from the tag at build time."""
    assert 'ARG VERSION=dev' in (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "APP_VERSION" in (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    for name in ("docker-compose.yml", "docker-compose.sqlite.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "ghcr.io/bmmiller/rediscluster-ui:${RCM_VERSION:-latest}" in text, name
        assert "build: ." not in text, name


def test_cli_release_check_and_errors(repo, monkeypatch):
    monkeypatch.setattr(cl, "ROOT", repo)
    commit(repo, "Add widgets")
    out = repo / "CHANGELOG.md"
    assert cl.main(["--release", "v2026.12.1", "--output", str(out)]) == 0
    assert "## v2026.12.1 — " in out.read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        cl.main(["--release", "2026.12.1"])  # missing v / bad format
    commit(repo, "Release v2026.12.1")
    tag(repo, "v2026.12.1")
    assert cl.main(["--check", "--output", str(out)]) == 0
    with pytest.raises(SystemExit):
        cl.main(["--release", "v2026.12.1"])  # already tagged
    commit(repo, "Add more")
    assert cl.main(["--check", "--output", str(out)]) == 1
