"""Write the gateway's HERMES_HOME: one root profile and four named profiles.

Cluster version of hermes/seed.py in the local stm repo (branch rehearsal). Runs as an init
container of the stm-hermes Deployment on every start, so it must be safe to run again:
configs, souls and plugins are rewritten from the mounted recipe, and the managed keys of each
profile's .env are rewritten from the mounted secrets. Every profile gets the full tool
lock-down (no terminal, file, code, browser, delegation or schedule tool, whatever its role);
the only tools are the paperclip-bridge plugin's.

Differences from the rehearsal: the model is the cluster's Spark endpoint (no fake model), keys
come from mounted Secret files, and each agent's bridge key (written by the provisioning Job
into Secret stm-bridge-keys) is copied into its own profile .env when present.
"""
import json
import os
import shutil
from pathlib import Path

HOME = Path(os.environ.get("HERMES_HOME", "/opt/data"))
SRC = Path("/stm/hermes")
KEYS = Path("/run/stm/keys")
BRIDGE = Path("/run/stm/bridge")
PROFILES = ["snotra", "brokkr", "eitri", "forseti"]
PAPERCLIP_URL = os.environ["PAPERCLIP_API_URL"]
MODEL_BASE_URL = os.environ["STM_MODEL_BASE_URL"]
MODEL = os.environ["STM_MODEL"]

LOCKED = [
    "terminal", "browser", "file", "code_execution", "delegation", "computer_use", "cronjob",
    "messaging", "web", "search", "skills", "memory", "session_search", "connections", "kanban",
    "image_gen", "video", "video_gen", "tts", "vision", "x_search", "clarify", "project",
    "desktop_ui", "catalog", "onboarding",
]


def read(path: Path) -> str:
    return path.read_text().strip() if path.exists() else ""


def config(root: bool) -> dict:
    cfg = {
        "_config_version": 54,
        # max_tokens: the endpoint 400s a request without a cap (apps/hermes-agents snotra config).
        "model": {"provider": "custom", "default": MODEL, "base_url": MODEL_BASE_URL,
                  "api_key": "no-key-required", "context_length": 1000000, "max_tokens": 8192},
        "approvals": {"mode": "manual"},
        "platform_toolsets": {"api_server": ["no_mcp"], "cron": ["no_mcp"]},
        "agent": {"disabled_toolsets": LOCKED},
        "onboarding": {"profile_build": "off"},
        "tools": {"tool_search": {"enabled": "off"}},
    }
    if root:
        cfg["gateway"] = {"multiplex_profiles": True}
    else:
        cfg["plugins"] = {"enabled": ["paperclip-bridge"]}
    return cfg


def merge_env(path: Path, managed: dict[str, str]) -> None:
    """Rewrite the managed keys; keep every other line."""
    kept = []
    if path.exists():
        kept = [line for line in path.read_text().splitlines()
                if line.partition("=")[0].strip() not in managed]
    path.write_text("\n".join(kept + [f"{k}={v}" for k, v in managed.items()]) + "\n")
    path.chmod(0o600)


def write_profile(home: Path, profile: str, root: bool) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(json.dumps(config(root), indent=2) + "\n")
    key = read(KEYS / f"HERMES_API_KEY_{profile.upper()}")
    if not key:
        raise SystemExit(f"no API key for profile {profile}: Secret stm-hermes-keys is incomplete")
    managed = {"API_SERVER_KEY": key, "HERMES_MODEL": MODEL, "HERMES_MODEL_BASE_URL": MODEL_BASE_URL,
               "HERMES_MODEL_API_KEY": "no-key-required"}
    if root:
        managed |= {"API_SERVER_ENABLED": "true", "API_SERVER_HOST": "0.0.0.0", "API_SERVER_PORT": "8642"}
    else:
        managed |= {"PAPERCLIP_API_URL": PAPERCLIP_URL}
        for name, source in (("PAPERCLIP_API_KEY", f"PAPERCLIP_API_KEY_{profile.upper()}"),
                             ("PAPERCLIP_AGENT_ID", f"PAPERCLIP_AGENT_ID_{profile.upper()}"),
                             ("PAPERCLIP_COMPANY_ID", "PAPERCLIP_COMPANY_ID")):
            value = read(BRIDGE / source)
            if value:
                managed[name] = value
    merge_env(home / ".env", managed)
    if not root:
        (home / "SOUL.md").write_text((SRC / "souls" / f"{profile}.md").read_text())
        plugin = home / "plugins" / "paperclip-bridge"
        shutil.copytree(SRC / "plugins" / "paperclip-bridge", plugin, dirs_exist_ok=True)


def main() -> None:
    write_profile(HOME, "root", root=True)
    for profile in PROFILES:
        write_profile(HOME / "profiles" / profile, profile, root=False)
    for path in [HOME, *HOME.rglob("*")]:
        os.chown(path, 10000, 10000)


if __name__ == "__main__":
    main()
