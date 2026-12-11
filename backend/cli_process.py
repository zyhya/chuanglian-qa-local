"""Build subprocess arguments for installed CLI launchers."""

import shutil
import sys
from pathlib import Path


def command(binary, args):
    """Run Windows npm command shims through their sibling PowerShell shim."""
    return _command(binary, args, windows=sys.platform == "win32")


def _command(binary, args, *, windows):
    path = Path(binary)
    if windows and path.suffix.lower() in {".cmd", ".bat"}:
        powershell_shim = path.with_suffix(".ps1")
        powershell = shutil.which("powershell.exe") or shutil.which("powershell")
        if powershell and powershell_shim.is_file():
            return [
                powershell,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(powershell_shim),
                *args,
            ]
    return [binary, *args]
