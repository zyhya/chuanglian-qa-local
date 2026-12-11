from backend import cli_process


def test_windows_npm_shim_uses_sibling_powershell_script(monkeypatch):
    monkeypatch.setattr(cli_process.shutil, "which", lambda _: "powershell.exe")
    monkeypatch.setattr(
        cli_process.Path,
        "is_file",
        lambda path: str(path).lower() == r"c:\tools\zcode.ps1",
    )
    shim = r"C:\Tools\zcode.CMD"
    powershell_shim = r"C:\Tools\zcode.ps1"

    result = cli_process._command(shim, ["doctor", "--json"], windows=True)

    assert result == [
        "powershell.exe",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(powershell_shim),
        "doctor",
        "--json",
    ]


def test_native_executable_is_passed_through():
    binary = r"C:\Tools\codex.exe"

    assert cli_process._command(binary, ["exec", "--help"], windows=True) == [
        binary,
        "exec",
        "--help",
    ]


def test_non_windows_command_is_passed_through():
    binary = r"C:\Tools\codex.cmd"

    assert cli_process._command(binary, ["exec", "--help"], windows=False) == [
        binary,
        "exec",
        "--help",
    ]
