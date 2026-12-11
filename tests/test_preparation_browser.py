import ctypes
from types import SimpleNamespace

import pytest

from backend import preparation_browser as browser


def test_macos_launch_checks_required_services(monkeypatch):
    checked = []
    denied = None

    def sandbox_check(pid, operation, filter_type, service):
        checked.append((operation, filter_type, service.value))
        return service.value == denied

    monkeypatch.setattr(browser.sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda _: SimpleNamespace(sandbox_check=sandbox_check))
    browser.check_host()
    assert checked == [
        (b"mach-lookup", 2, b"com.apple.coreservices.launchservicesd"),
        (b"mach-lookup", 2, b"com.apple.windowserver.active"),
        (b"mach-register", 2, f"org.chromium.Chromium.MachPortRendezvousServer.{browser.os.getpid()}".encode()),
    ]
    denied = b"com.apple.coreservices.launchservicesd"
    with pytest.raises(RuntimeError, match="标准权限评审"):
        browser.check_host()


def test_denied_browser_host_does_not_execute_preparation_script(tmp_path, monkeypatch, capsys):
    script = tmp_path / "prepare.py"
    script.write_text("raise AssertionError('script must not execute')\n")
    monkeypatch.setattr(browser, "__file__", str(tmp_path / "qa_playwright.py"))
    monkeypatch.setattr(browser.sys, "argv", ["qa-playwright", str(script)])

    def deny():
        raise RuntimeError(browser.APPROVAL_REQUIRED)

    monkeypatch.setattr(browser, "check_host", deny)
    with pytest.raises(SystemExit) as result:
        browser.main()

    assert result.value.code == 2
    assert browser.APPROVAL_REQUIRED in capsys.readouterr().err
    assert not list(tmp_path.glob(".browser-*"))
