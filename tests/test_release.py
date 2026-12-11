import json
import subprocess

import pytest

from tools import release


def git(repository, *args):
    subprocess.run(["git", *args], cwd=repository, check=True, capture_output=True)


def test_git_release_export_uses_committed_files(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    git(repository, "init")
    (repository / "CHANGELOG.md").write_text("原变更记录", encoding="utf-8")
    (repository / "app.py").write_text("original", encoding="utf-8")
    git(repository, "add", "CHANGELOG.md", "app.py")
    git(repository, "-c", "user.name=QA", "-c", "user.email=qa@example.test", "commit", "-m", "first")
    commit = release.resolve_commit(repository, "HEAD")
    (repository / "app.py").write_text("dirty", encoding="utf-8")
    (repository / "scratch.py").write_text("untracked", encoding="utf-8")
    exported = tmp_path / "exported"

    release.export_source(repository, commit, exported)

    assert (exported / "app.py").read_text(encoding="utf-8") == "original"
    assert not (exported / "scratch.py").exists()
    assert (exported / "CHANGELOG.md").read_text(encoding="utf-8") == "原变更记录"


def test_release_records_commit_only_after_service_validation(tmp_path, monkeypatch):
    commit = "a" * 40
    releases = tmp_path / "releases"
    source = releases / commit
    (source / "dist").mkdir(parents=True)
    (source / "dist" / "index.html").touch()
    release.write_json(source / "dist" / "release.json", {"commit": commit})
    python = release.python_at(source)
    python.parent.mkdir(parents=True)
    python.touch()

    class Process:
        def poll(self):
            return 0

        def wait(self):
            return 0

    def start(command, *, cwd, env):
        assert command[0] == str(python)
        assert cwd == source
        assert env["CHUANGLIAN_DATA_DIR"] == str(tmp_path)
        return Process()

    def failed_check(*_):
        raise release.ReleaseError("verification failed")

    monkeypatch.setattr(release.subprocess, "Popen", start)
    monkeypatch.setattr(release, "verify_service", failed_check)
    with pytest.raises(release.ReleaseError, match="verification failed"):
        release.serve(releases, tmp_path, commit, None, 0, publish=True)
    assert not (releases / "current.json").exists()
    assert not (releases / "history.jsonl").exists()

    monkeypatch.setattr(release, "verify_service", lambda *_: None)
    assert release.serve(releases, tmp_path, commit, None, 0, publish=True) == 0
    assert release.serve(releases, tmp_path, commit, None, 0, publish=False) == 0
    entries = (releases / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(entries) == 1
    assert json.loads(entries[0])["commit"] == commit
    assert json.loads((releases / "current.json").read_text(encoding="utf-8"))["commit"] == commit
