"""Entry point for a batch's approved Playwright preparation script."""

import argparse
import ctypes
import os
from pathlib import Path
import runpy
import shlex
import shutil
import sys
import tempfile


APPROVAL_REQUIRED = (
    "当前 macOS 执行进程无法启动 Chromium。请仅为本批 ./qa-playwright 准备命令申请标准权限评审。"
)


def check_host():
    if sys.platform != "darwin":
        return
    sandbox_check = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    sandbox_check.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
    sandbox_check.restype = ctypes.c_int
    checks = (
        (b"mach-lookup", b"com.apple.coreservices.launchservicesd"),
        (b"mach-lookup", b"com.apple.windowserver.active"),
        (b"mach-register", f"org.chromium.Chromium.MachPortRendezvousServer.{os.getpid()}".encode()),
    )
    # SANDBOX_FILTER_GLOBAL_NAME is 2. Inspect the current policy without contacting those services.
    if any(sandbox_check(os.getpid(), operation, 2, ctypes.c_char_p(name))
           for operation, name in checks):
        raise RuntimeError(APPROVAL_REQUIRED)


def stage(root, browser_cache):
    module = root / "qa_playwright.py"
    shutil.copyfile(__file__, module)
    command = [sys.executable, "-I", "-B", str(module)]
    if browser_cache:
        command.append(f"--browser-cache={browser_cache}")
    launcher = root / "qa-playwright"
    launcher.write_text(f'#!/bin/sh\nexec {shlex.join(command)} "$@"\n', encoding="utf-8")
    launcher.chmod(0o700)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-cache", help=argparse.SUPPRESS)
    parser.add_argument("script", type=Path)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    root = Path(__file__).resolve().parent
    script = options.script.resolve()
    if not script.is_relative_to(root) or script.suffix != ".py" or not script.is_file():
        parser.error("请选择当前批次目录内的 Python 准备脚本。")
    try:
        check_host()
    except RuntimeError as exc:
        parser.exit(2, f"{exc}\n")
    if options.browser_cache:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = options.browser_cache
    else:
        os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
    os.environ.pop("PW_TEST_CONNECT_WS_ENDPOINT", None)
    os.environ.pop("PWDEBUG", None)
    with tempfile.TemporaryDirectory(prefix=".browser-", dir=root) as scratch:
        os.environ.update(TMPDIR=scratch, TMP=scratch, TEMP=scratch)
        tempfile.tempdir = scratch
        sys.argv = [str(script), *options.args]
        sys.path[:0] = [str(script.parent), str(root)]
        runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
