"""Write the gateway's HERMES_HOME: one root profile and one profile per role in roles.yaml.

Cluster version of hermes/seed.py in the local stm repo (branch roles, commit 5f9fd7a). Runs as
an init container of the stm-hermes Deployment on every start, so it must be safe to run again:
configs, souls and plugins are rewritten from the mounted recipe and roster, and the managed
keys of each profile's .env are rewritten from the mounted secrets. A profile id is its role id.
SOUL.md is the holder's persona plus the role's charter (roles.py). Every profile gets the full
tool lock-down (no terminal, file, code, browser, delegation or schedule tool, whatever its
role); the only tools are the paperclip-bridge plugin's.

Differences from the rehearsal: the model is the cluster's Spark endpoint (no fake model), keys
come from mounted Secret files, each role's bridge key (written by the provisioning Job into
Secret stm-bridge-keys as `<role-id>-BRIDGE_KEY`) is copied into its profile .env when present,
and the previous holder's personal memory is cleared here when the holder changed (the rehearsal
does it as a separate step of its hand-over task).
A role's workspace (`workspaces/<role-id>/handoff.md`) is created once and never overwritten.
"""
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import roles  # noqa: E402

HOME = Path(os.environ.get("HERMES_HOME", "/opt/data"))
SRC = Path("/stm/hermes")
KEYS = Path("/run/stm/keys")
BRIDGE = Path("/run/stm/bridge")
ROSTER = roles.load()
PROFILES = list(ROSTER.roles)  # a profile id is its role id
ROOT_KEY = "stm-HERMES_ROOT_API_KEY"
PAPERCLIP_URL = os.environ["PAPERCLIP_API_URL"]
MODEL_BASE_URL = os.environ["STM_MODEL_BASE_URL"]
MODEL = os.environ["STM_MODEL"]
PERSONAL = ["memories", "sessions"]            # emptied, kept as directories
PERSONAL_GLOBS = ["state.db*", "logs"]         # removed (Hermes recreates them)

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
        # max_tokens: the endpoint 400s a request without a cap (the existing hermes-agents CEO config).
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


def reset_if_new_holder(home: Path, profile: str) -> None:
    """Clear the previous holder's personal memory and sessions when the role's holder changed.

    The holder is recorded in the profile (`.holder`). No record means a profile from before this
    marker existed: record it and clear nothing. The role's workspace is not under the profile.
    """
    marker = home / ".holder"
    holder = ROSTER.roles[profile].persona
    if marker.exists() and marker.read_text().strip() != holder:
        removed = 0
        for name in PERSONAL:
            target = home / name
            if target.is_dir():
                for child in target.iterdir():
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
                    removed += 1
        for pattern in PERSONAL_GLOBS:
            for target in home.glob(pattern):
                shutil.rmtree(target) if target.is_dir() else target.unlink()
                removed += 1
        print(f"{profile}: holder changed, {removed} personal memory and session entries removed")
    marker.write_text(holder + "\n")


def write_profile(home: Path, profile: str, root: bool) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(json.dumps(config(root), indent=2) + "\n")
    key = read(KEYS / (ROOT_KEY if root else f"{profile}-HERMES_API_KEY"))
    if not key:
        raise SystemExit(f"no API key for profile {profile}: Secret stm-hermes-keys is incomplete")
    managed = {"API_SERVER_KEY": key, "HERMES_MODEL": MODEL, "HERMES_MODEL_BASE_URL": MODEL_BASE_URL,
               "HERMES_MODEL_API_KEY": "no-key-required"}
    if root:
        managed |= {"API_SERVER_ENABLED": "true", "API_SERVER_HOST": "0.0.0.0", "API_SERVER_PORT": "8642"}
    else:
        managed |= {"PAPERCLIP_API_URL": PAPERCLIP_URL, "STM_ROLE_ID": profile}
        for name, source in ((f"{profile}-BRIDGE_KEY", f"{profile}-BRIDGE_KEY"),
                             ("PAPERCLIP_AGENT_ID", f"{profile}-AGENT_ID"),
                             ("PAPERCLIP_COMPANY_ID", "PAPERCLIP_COMPANY_ID")):
            value = read(BRIDGE / source)
            if value:
                managed[name] = value
    merge_env(home / ".env", managed)
    if not root:
        reset_if_new_holder(home, profile)
        (home / "SOUL.md").write_text(roles.compose_soul(ROSTER, profile))
        workspace = HOME / "workspaces" / profile
        workspace.mkdir(parents=True, exist_ok=True)
        if not (workspace / "handoff.md").exists():
            (workspace / "handoff.md").write_text(
                f"# Hand-off notes for {profile}\n\nOwned by the role, not the holder. The departing holder "
                "writes here what the next holder needs: open work, decisions, traps.\n")
        plugin = home / "plugins" / "paperclip-bridge"
        shutil.copytree(SRC / "plugins" / "paperclip-bridge", plugin, dirs_exist_ok=True)


def main() -> None:
    errors = roles.validate(ROSTER)
    if errors:
        raise SystemExit("roles.yaml is not valid:\n" + "\n".join(errors))
    write_profile(HOME, "root", root=True)
    for profile in PROFILES:
        write_profile(HOME / "profiles" / profile, profile, root=False)
    for path in [HOME, *HOME.rglob("*")]:
        os.chown(path, 10000, 10000)


if __name__ == "__main__":
    main()
