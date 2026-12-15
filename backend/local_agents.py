"""Local CLI discovery and non-interactive command adapters."""
import os
from pathlib import Path
import shutil

NAMES = {"codex": "Codex", "zcode": "ZCode", "opencode": "OpenCode",
         "claude": "Claude Code", "geminicli": "Gemini CLI"}
NEW = ("opencode", "claude", "geminicli")


def executable(agent):
    configured = os.getenv(f"CHUANGLIAN_{agent.upper()}_BIN", agent)
    configured = "gemini" if configured == "geminicli" else configured
    found = shutil.which(configured)
    if found or configured != ("gemini" if agent == "geminicli" else agent):
        return found
    home = Path.home()
    for directory in (home / ".opencode/bin", home / ".local/bin", home / ".npm-global/bin",
                      Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        found = shutil.which(str(directory / configured))
        if found:
            return found
    return None


def command(agent, binary, model, instructions, *, review_only=False, instruction_file=None):
    """Keep prompts off the command line and use each CLI's native permissions."""
    if agent == "opencode":
        args = [binary, "run", "--format", "json"]
        if model:
            args += ["--model", model]
        if not instruction_file:
            raise ValueError("OpenCode 需要任务说明文件")
        return args + ["--file", str(instruction_file), "Read the attached task instructions and execute them."], None
    if agent == "claude":
        args = [binary, "--print", "--output-format", "stream-json", "--verbose"]
        if model:
            args += ["--model", model]
        args += ["--permission-mode", "acceptEdits"]
        return args, instructions.encode()
    if agent == "geminicli":
        args = [binary, "--output-format", "stream-json", "--prompt",
                "Follow the task instructions provided on standard input."]
        if model:
            args += ["--model", model]
        args += ["--approval-mode", "auto_edit"]
        return args, instructions.encode()
    raise ValueError("未知的本机 Agent")


def has_error(path):
    """Some CLIs emit a structured error even when their process exits successfully."""
    import json
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and (event.get("type") == "error" or event.get("is_error") is True):
                    return True
    except OSError:
        pass
    return False
