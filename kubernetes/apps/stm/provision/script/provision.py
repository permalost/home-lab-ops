"""Create the S.T.M. company in Paperclip and hire its agents through the API.

Cluster port of stm/provision.py in the local stm repo (branch rehearsal). Idempotent: run it
again and it reports what exists. Hires with POST /agent-hires (not the New Agent form), waits
for lifecycle `ready`, then creates one task-bridge key per agent, limited to its projects.

Paperclip shows a key once, so each key is stored in Secret stm-bridge-keys (created here on
first use; the only Secret this Job's ServiceAccount may read or change). When keys changed, the Job restarts the gateway so its
seed init container copies them into the profiles. No key or password is ever printed.

Everything secret comes from the environment (Secret references in the Job spec).
"""
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pc import ApiError, Board  # noqa: E402

COMPANY = "S.T.M."
ROLE_TEXT = Path("/stm/role-text")
NAMESPACE = os.environ.get("STM_NAMESPACE", "stm")
BRIDGE_SECRET = "stm-bridge-keys"
GATEWAY_DEPLOYMENT = "stm-hermes"
# Where Paperclip itself reaches the gateway: the loopback forwarder in its own pod. This is
# stored in each agent's adapterConfig and used by the Paperclip server, not by this Job.
GATEWAY = "http://127.0.0.1:8642"
PAPERCLIP_FOR_HERMES = "http://paperclip:3100"
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")

# name, Paperclip role, title, reports to, projects the bridge key may touch
AGENTS = [
    ("snotra", "ceo", "Chief orchestrator", None, ["office", "ivaldi"]),
    ("brokkr", "cto", "Lead, Ivaldi software division", "snotra", ["ivaldi"]),
    ("eitri", "engineer", "Builder, Ivaldi software division", "brokkr", ["ivaldi"]),
    ("forseti", "qa", "Reviewer, Ivaldi software division", "brokkr", ["ivaldi"]),
]
PROJECTS = {"ivaldi": ("Ivaldi", "Software division: Brokkr (lead), Eitri (builder), Forseti (reviewer)."),
            "office": ("Office of the CEO", "Work routed by Snotra."),
            "elsewhere": ("Elsewhere", "A project no agent key covers. Used to check the key's boundary.")}


def adapter_config(name: str) -> dict:
    return {
        "apiBaseUrl": f"{GATEWAY}/p/{name}",
        "apiKey": os.environ[f"HERMES_API_KEY_{name.upper()}"],
        "paperclipApiUrl": PAPERCLIP_FOR_HERMES,
        "sessionKeyStrategy": "issue",
        "timeoutSec": 300,
        "instructions": (ROLE_TEXT / f"{name}.md").read_text(),
    }


def kube(method: str, path: str, body: dict | None = None, content_type: str = "application/json",
         missing_ok: bool = False):
    """Minimal Kubernetes API client with the pod's own ServiceAccount."""
    host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT"]
    request = urllib.request.Request(
        f"https://{host}:{port}{path}", method=method,
        headers={"Authorization": f"Bearer {(SA / 'token').read_text()}", "Content-Type": content_type},
        data=json.dumps(body).encode() if body is not None else None)
    context = ssl.create_default_context(cafile=str(SA / "ca.crt"))
    try:
        with urllib.request.urlopen(request, timeout=30, context=context) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as err:
        if err.code == 404 and missing_ok:
            return None
        raise SystemExit(f"kubernetes API {method} {path}: HTTP {err.code}")


def stored_keys() -> dict[str, str]:
    import base64
    path = f"/api/v1/namespaces/{NAMESPACE}/secrets/{BRIDGE_SECRET}"
    secret = kube("GET", path, missing_ok=True)
    return {k: base64.b64decode(v).decode() for k, v in ((secret or {}).get("data") or {}).items()}


def store_keys(values: dict[str, str]) -> None:
    """Create Secret stm-bridge-keys on first use, otherwise merge into it."""
    base = f"/api/v1/namespaces/{NAMESPACE}/secrets"
    if kube("GET", f"{base}/{BRIDGE_SECRET}", missing_ok=True) is None:
        kube("POST", base, {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": BRIDGE_SECRET},
                            "type": "Opaque", "stringData": values})
    else:
        kube("PATCH", f"{base}/{BRIDGE_SECRET}", {"stringData": values}, "application/merge-patch+json")


def restart_gateway() -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    kube("PATCH", f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{GATEWAY_DEPLOYMENT}",
         {"spec": {"template": {"metadata": {"annotations": {"stm.provision/restartedAt": stamp}}}}},
         "application/strategic-merge-patch+json")


def wait_for_paperclip(board: Board, seconds: int = 600) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        status, _ = board.raw("GET", "/api/health")
        if status == 200:
            return
        time.sleep(5)
    raise SystemExit("Paperclip did not become healthy")


def ensure_company(board: Board) -> str:
    for company in board.call("GET", "/api/companies"):
        if company["name"] == COMPANY:
            return company["id"]
    return board.call("POST", "/api/companies", {"name": COMPANY})["id"]


def ensure_projects(board: Board, cid: str) -> dict[str, str]:
    existing = {p["name"]: p["id"] for p in board.call("GET", f"/api/companies/{cid}/projects")}
    ids = {}
    for key, (name, description) in PROJECTS.items():
        ids[key] = existing.get(name) or board.call(
            "POST", f"/api/companies/{cid}/projects", {"name": name, "description": description})["id"]
    return ids


def agents_by_name(board: Board, cid: str) -> dict[str, dict]:
    return {a["name"].lower(): a for a in board.call("GET", f"/api/companies/{cid}/agents")
            if a["status"] != "terminated"}


def wait_ready(board: Board, cid: str, name: str, seconds: int = 300) -> dict:
    """Wait for lifecycle `ready`. A failed verification is retried once (a start-up race), then reported."""
    deadline = time.time() + seconds
    retried = False
    while time.time() < deadline:
        agent = agents_by_name(board, cid)[name]
        if agent["lifecycleState"] == "ready":
            return agent
        if agent["lifecycleError"]:
            if retried:
                raise SystemExit(f"{name}: lifecycle {agent['lifecycleState']}: {agent['lifecycleError']}")
            board.call("POST", f"/api/agents/{agent['id']}/lifecycle/retry", {})
            retried = True
        time.sleep(2)
    raise SystemExit(f"{name}: not ready after {seconds}s")


def hire(board: Board, cid: str) -> dict[str, dict]:
    have = agents_by_name(board, cid)
    for name, role, title, reports_to, _ in AGENTS:
        if name in have:
            print(f"agent {name}: exists ({have[name]['lifecycleState']})")
            continue
        body = {"name": name.capitalize(), "role": role, "title": title, "adapterType": "hermes_gateway",
                "adapterConfig": adapter_config(name),
                "reportsTo": agents_by_name(board, cid)[reports_to]["id"] if reports_to else None}
        agent = board.call("POST", f"/api/companies/{cid}/agent-hires", body)["agent"]
        print(f"agent {name}: hired ({agent['id']}), lifecycle {agent['lifecycleState']}")
        have = agents_by_name(board, cid)
    return {name: wait_ready(board, cid, name) for name, *_ in AGENTS}


def environment_test(board: Board, cid: str, agent: dict) -> dict:
    return board.call("POST", f"/api/companies/{cid}/adapters/hermes_gateway/test-environment",
                      {"agentId": agent["id"], "adapterConfig": agent["adapterConfig"]})


def bridge_keys(board: Board, cid: str, agents: dict[str, dict], projects: dict[str, str]) -> bool:
    """Create the missing task-bridge keys and store them. Returns True when anything changed."""
    held = stored_keys()
    changed = {}
    for name, _, _, _, scope in AGENTS:
        agent = agents[name]
        live = [k for k in board.call("GET", f"/api/agents/{agent['id']}/keys")
                if k.get("name") == "task-bridge" and not k.get("revokedAt")]
        field = f"PAPERCLIP_API_KEY_{name.upper()}"
        if live and held.get(field):
            print(f"bridge key {name}: exists")
            continue
        for key in live:  # a key Paperclip holds but the Secret lost cannot be read back: replace it
            board.call("DELETE", f"/api/agents/{agent['id']}/keys/{key['id']}")
        created = board.call("POST", f"/api/agents/{agent['id']}/keys", {
            "name": "task-bridge",
            "scope": {"kind": "task_bridge", "projectIds": [projects[p] for p in scope]}})
        changed[field] = created["token"]
        changed[f"PAPERCLIP_AGENT_ID_{name.upper()}"] = agent["id"]
        print(f"bridge key {name}: created for projects {scope}")
    if changed:
        store_keys({**changed, "PAPERCLIP_COMPANY_ID": cid})  # one write, so a crash cannot split a key from its id
    elif held.get("PAPERCLIP_COMPANY_ID") != cid:
        store_keys({"PAPERCLIP_COMPANY_ID": cid})
        return True
    return bool(changed)


def main() -> None:
    board = Board(password=os.environ["STM_BOARD_PASSWORD"])
    wait_for_paperclip(board)
    board.sign_in()
    cid = ensure_company(board)
    print(f"company {COMPANY}: {cid}")
    projects = ensure_projects(board, cid)
    agents = hire(board, cid)
    for name, agent in agents.items():
        print(f"agent {name}: environment test {environment_test(board, cid, agent)['status']}, "
              f"lifecycle {agent['lifecycleState']}")
    ivaldi = board.call("GET", f"/api/projects/{projects['ivaldi']}")
    if ivaldi.get("leadAgentId") != agents["brokkr"]["id"]:
        board.call("PATCH", f"/api/projects/{projects['ivaldi']}", {"leadAgentId": agents["brokkr"]["id"]})
        print("project Ivaldi: lead set to brokkr")
    if bridge_keys(board, cid, agents, projects):
        restart_gateway()
        print("gateway restart requested so the profiles pick up the bridge keys")


if __name__ == "__main__":
    try:
        main()
    except ApiError as err:
        raise SystemExit(f"provision failed: {err}")
