"""Non-interactive ZCode invocation with per-job model configuration."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def has_local_model():
    base = Path(os.environ.get("ZCODE_DATA_BASE_DIR") or Path.home() / ".zcode")
    path = Path(os.environ.get("ZCODE_PERSONAL_PROVIDER_CONFIG_FILE") or base / "v2" / "provider_config.json")
    try:
        with path.expanduser().open(encoding="utf-8") as file:
            selection = json.load(file)["config"]["defaultModelSelection"]
        return all(isinstance(selection[key], str) and selection[key].strip() for key in ("providerId", "modelId"))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def provider_environment(env, resources, engine, service, model, key):
    private = Path(resources.enter_context(TemporaryDirectory(prefix="qa-provider-")))
    provider = {
        "providerId": engine,
        "providerName": service["name"],
        "config": {
            "group": "standard-personal",
            "access": {"type": "api-key", "apiKey": key},
            "api": {"type": service["protocol"], "baseUrl": service["base"]},
            "personalModelIds": [model],
        },
    }
    settings = {"schemaVersion": 1, "config": {
        "providerConfigRules": {"providerRules": [provider]},
        "modelConfigRules": {"providerModelRules": [], "manualProviderModelRules": []},
        "defaultModelSelection": {"providerId": engine, "modelId": model},
    }}
    path = private / "provider.json"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
        json.dump(settings, file)
    return env | {"ZCODE_PERSONAL_PROVIDER_CONFIG_FILE": str(path), "ZCODE_DATA_BASE_DIR": str(private)}


def command(binary, root, instructions, review_only, browser, *, page_driver="agent"):
    # Noninteractive edit mode can write its own workspace and retains tool permission checks.
    args = [binary, "--prompt", instructions, "--cwd", str(root), "--mode", "edit",
            "--output-format", "stream-json", "--no-color"]
    if review_only and page_driver != "playwright":
        args.extend(["--disallowed-tools", "Bash WebSearch Agent Task"])
    if page_driver == "agent" and (review_only or browser):
        args.extend(["--browser-use=headless", "--no-browser-state"])
    return args
