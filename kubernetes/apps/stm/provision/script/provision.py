"""Create the S.T.M. company in Paperclip and hire its agents through the API.

Cluster port of stm/provision.py in the local stm repo (branch roles, commit 5f9fd7a). Everything
about who is hired comes from roles.yaml (roles.py); no role or holder name is written here.
Idempotent: run it again and it reports what exists. Hires with POST /agent-hires (not the New
Agent form), waits for lifecycle `ready`, then creates one task-bridge key per agent, limited to
its departments (Paperclip projects).

In Paperclip the agent's `name` is the holder's display name and its `title` the readable label.
The role id is the machine handle: it is the profile id in the adapter's `apiBaseUrl`, which maps
an agent back to its role even after a rename.

Cluster differences from the rehearsal:
- Paperclip shows a key once, so each bridge key is stored in Secret stm-bridge-keys as
  `<role-id>-BRIDGE_KEY` (created here on first use; the only Secret this Job's ServiceAccount may
  read or change). When keys changed, the Job restarts the gateway so its seed init container
  copies them into the profiles. No key or password is ever printed.
- An existing agent whose holder changed in roles.yaml is re-pointed (what the rehearsal's
  `task handover` does in its apply phase): same agent record, new name, title, instructions and
  Hermes key, runtime session reset, bridge key revoked and replaced.

Everything secret comes from the environment (Secret references in the Job spec).
"""
import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import roles  # noqa: E402
from pc import ApiError, Board  # noqa: E402

ROSTER = roles.load()
COMPANY = ROSTER.company["name"]
NAMESPACE = os.environ.get("STM_NAMESPACE", "stm")
BRIDGE_SECRET = "stm-bridge-keys"
GATEWAY_DEPLOYMENT = "stm-hermes"
# Where Paperclip itself reaches the gateway: the loopback forwarder in its own pod. This is
# stored in each agent's adapterConfig and used by the Paperclip server, not by this Job.
GATEWAY = "http://127.0.0.1:8642"
PAPERCLIP_FOR_HERMES = "http://paperclip:3100"
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def adapter_config(role_id: str) -> dict:
    return {
        "apiBaseUrl": f"{GATEWAY}/p/{role_id}",
        "apiKey": os.environ[f"{role_id}-HERMES_API_KEY"],
        "paperclipApiUrl": PAPERCLIP_FOR_HERMES,
        "sessionKeyStrategy": "issue",
        "timeoutSec": 300,
        "instructions": roles.compose_role_text(ROSTER, role_id),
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
    """Department id -> Paperclip project id (the project's name is the department's display name)."""
    existing = {p["name"]: p["id"] for p in board.call("GET", f"/api/companies/{cid}/projects")}
    ids = {}
    for key, dept in ROSTER.departments.items():
        ids[key] = existing.get(dept["name"]) or board.call(
            "POST", f"/api/companies/{cid}/projects", {"name": dept["name"], "description": dept["description"]})["id"]
    return ids


def role_of(agent: dict) -> str | None:
    """The role id of an agent: the profile id its adapter points at (survives a rename)."""
    base = (agent.get("adapterConfig") or {}).get("apiBaseUrl", "")
    return base.rstrip("/").rpartition("/p/")[2] or None


def agents_by_role(board: Board, cid: str) -> dict[str, dict]:
    return {role_of(a): a for a in board.call("GET", f"/api/companies/{cid}/agents")
            if a["status"] != "terminated" and role_of(a) in ROSTER.roles}


def wait_ready(board: Board, cid: str, role_id: str, seconds: int = 300) -> dict:
    """Wait for lifecycle `ready`. A failed verification is retried once (a start-up race), then reported."""
    deadline = time.time() + seconds
    retried = False
    while time.time() < deadline:
        agent = agents_by_role(board, cid)[role_id]
        if agent["lifecycleState"] == "ready":
            return agent
        if agent["lifecycleError"]:
            if retried:
                raise SystemExit(f"{role_id}: lifecycle {agent['lifecycleState']}: {agent['lifecycleError']}")
            board.call("POST", f"/api/agents/{agent['id']}/lifecycle/retry", {})
            retried = True
        time.sleep(2)
    raise SystemExit(f"{role_id}: not ready after {seconds}s")


def repoint(board: Board, role: roles.Role, agent: dict) -> bool:
    """Make an existing agent match roles.yaml. Returns True when the holder changed (name differs).

    The adapter config (Hermes key, instructions) is always refreshed: the API may not return the
    key, so a rotated key cannot be detected, only written. A holder change also resets the runtime
    session; the caller replaces the bridge key.
    """
    changed_holder = agent["name"] != role.display_name
    patch = {"title": role.title, "adapterConfig": {**agent["adapterConfig"], **adapter_config(role.id)}}
    if changed_holder:
        patch["name"] = role.display_name
    board.call("PATCH", f"/api/agents/{agent['id']}", patch)
    if changed_holder:
        board.call("POST", f"/api/agents/{agent['id']}/runtime-state/reset-session", {})
        print(f"agent {role.id}: same agent {agent['id']} re-pointed from {agent['name']} to {role.display_name}, "
              "runtime session reset")
    else:
        print(f"agent {role.id}: exists as {agent['name']}, adapter config refreshed")
    return changed_holder


def hire(board: Board, cid: str) -> tuple[dict[str, dict], set[str]]:
    """Hire the missing agents, re-point the existing ones. Returns the agents and the roles whose holder changed."""
    have = agents_by_role(board, cid)
    new_holder: set[str] = set()
    for role in ROSTER.roles.values():
        if role.id in have:
            if repoint(board, role, have[role.id]):
                new_holder.add(role.id)
            continue
        body = {"name": role.display_name, "role": role.paperclip_role, "title": role.title,
                "adapterType": "hermes_gateway", "adapterConfig": adapter_config(role.id),
                "reportsTo": agents_by_role(board, cid)[role.reports_to]["id"] if role.reports_to else None}
        agent = board.call("POST", f"/api/companies/{cid}/agent-hires", body)["agent"]
        print(f"agent {role.id}: hired as {role.display_name} ({agent['id']}), lifecycle {agent['lifecycleState']}")
        have = agents_by_role(board, cid)
    return {rid: wait_ready(board, cid, rid) for rid in ROSTER.roles}, new_holder


def environment_test(board: Board, cid: str, agent: dict) -> dict:
    return board.call("POST", f"/api/companies/{cid}/adapters/hermes_gateway/test-environment",
                      {"agentId": agent["id"], "adapterConfig": agent["adapterConfig"]})


def bridge_keys(board: Board, cid: str, agents: dict[str, dict], projects: dict[str, str],
                renew: set[str]) -> bool:
    """Create the missing task-bridge keys (and replace those of `renew`) and store them.

    Returns True when anything changed.
    """
    held = stored_keys()
    changed = {}
    for role_id, agent in agents.items():
        live = [k for k in board.call("GET", f"/api/agents/{agent['id']}/keys")
                if k.get("name") == "task-bridge" and not k.get("revokedAt")]
        field = f"{role_id}-BRIDGE_KEY"
        if live and held.get(field) and role_id not in renew:
            print(f"bridge key {role_id}: exists")
            continue
        for key in live:  # a key Paperclip holds but the Secret lost cannot be read back: replace it
            board.call("DELETE", f"/api/agents/{agent['id']}/keys/{key['id']}")
        scope = ROSTER.scope(role_id)
        created = board.call("POST", f"/api/agents/{agent['id']}/keys", {
            "name": "task-bridge", "scope": {"kind": "task_bridge", "projectIds": [projects[d] for d in scope]}})
        changed[field] = created["token"]
        changed[f"{role_id}-AGENT_ID"] = agent["id"]
        print(f"bridge key {role_id}: created for departments {scope}")
    if changed:
        store_keys({**changed, "PAPERCLIP_COMPANY_ID": cid})  # one write, so a crash cannot split a key from its id
    elif held.get("PAPERCLIP_COMPANY_ID") != cid:
        store_keys({"PAPERCLIP_COMPANY_ID": cid})
        return True
    return bool(changed)


def main() -> None:
    errors = roles.validate(ROSTER)
    if errors:
        raise SystemExit("roles.yaml is not valid:\n" + "\n".join(errors))
    board = Board()
    wait_for_paperclip(board)
    board.sign_in()
    cid = ensure_company(board)
    print(f"company {COMPANY}: {cid}")
    projects = ensure_projects(board, cid)
    agents, new_holder = hire(board, cid)
    for role_id, agent in agents.items():
        print(f"agent {role_id}: environment test {environment_test(board, cid, agent)['status']}, "
              f"lifecycle {agent['lifecycleState']}")
    for dept_id, dept in ROSTER.departments.items():
        lead = dept.get("lead")
        if lead and board.call("GET", f"/api/projects/{projects[dept_id]}").get("leadAgentId") != agents[lead]["id"]:
            board.call("PATCH", f"/api/projects/{projects[dept_id]}", {"leadAgentId": agents[lead]["id"]})
            print(f"project {dept['name']}: lead set to {lead}")
    if bridge_keys(board, cid, agents, projects, new_holder):
        restart_gateway()
        print("gateway restart requested so the profiles pick up the bridge keys")


if __name__ == "__main__":
    try:
        main()
    except ApiError as err:
        raise SystemExit(f"provision failed: {err}")
