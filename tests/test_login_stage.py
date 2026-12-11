import json
import stat

from backend.run_access import run_access
from backend import qa_runtime


def test_private_login_handoff_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(qa_runtime, "__file__", str(tmp_path / "qa_runtime.py"))
    access = {"databases": [], "auth": None, "testLogins": [
        {"username": "fixture", "password": "fixture-secret", "role": "teacher", "organization": "fixture"}
    ]}
    with run_access(tmp_path, "http://fixture.test/login", access):
        path = qa_runtime.prepare_login("http://fixture.test/login")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert json.loads(path.read_text())["password"] == "fixture-secret"
        try:
            qa_runtime.prepare_login("http://other.test/login")
        except RuntimeError:
            pass
        else:
            raise AssertionError("Cross-origin credentials must be denied")
    assert not path.exists()
    assert not (tmp_path / ".qa-access.json").exists()
