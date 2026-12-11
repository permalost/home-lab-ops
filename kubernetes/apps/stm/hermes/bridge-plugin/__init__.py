"""The only way a locked-down profile reaches Paperclip: four narrow tools.

The profile has no terminal, file or browser tool, so it cannot call Paperclip by
itself. These tools use the profile's own task-bridge key from its own `.env`
(PAPERCLIP_API_URL, STM_ROLE_ID, the key named `<role-id>-BRIDGE_KEY`, and optionally PAPERCLIP_HOST). The key is read at call time, never put in
a tool result, and a failure message never contains it. A task-bridge key is scoped
by Paperclip to one project, so a call outside it is refused by Paperclip, not by us.
"""
import json
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path(__file__).resolve().parents[2]  # the profile's home
TOOLSET = "paperclip-bridge"
ISSUE = {"type": "string", "description": "The issue id (a UUID) from the wake text."}
RUN = {"type": "string", "description": "The Run ID from the wake text, when you have one."}


def _env() -> dict[str, str]:
    values = {}
    try:
        for line in (HOME / ".env").read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.startswith("#"):
                values[key.strip()] = value.strip()
    except OSError:
        pass
    return values


def _call(method: str, path: str, body: dict | None = None, run_id: str = "") -> str:
    env = _env()
    role = env.get("STM_ROLE_ID", "")
    base, key = env.get("PAPERCLIP_API_URL", ""), env.get(f"{role}-BRIDGE_KEY", "") if role else ""
    if not base or not key:
        return json.dumps({"error": "no Paperclip bridge key is configured for this profile"})
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    if env.get("PAPERCLIP_HOST"):  # Paperclip's hostname guard wants the public Host when called by service name
        headers["Host"] = env["PAPERCLIP_HOST"]
    if run_id and method != "GET":
        headers["X-Paperclip-Run-Id"] = run_id
    request = urllib.request.Request(
        base.rstrip("/") + path, method=method, headers=headers,
        data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode()
            status = response.status
    except urllib.error.HTTPError as err:
        status, text = err.code, err.read().decode(errors="replace")
    except OSError as err:
        return json.dumps({"error": f"Paperclip unreachable: {type(err).__name__}"})
    return json.dumps({"http_status": status, "body": text.replace(key, "[redacted]")[:6000]})


def register(ctx):
    def add(name, description, properties, required, handler):
        ctx.register_tool(
            name=name, toolset=TOOLSET, handler=handler,
            schema={"name": name, "description": description,
                    "parameters": {"type": "object", "properties": properties, "required": required}})

    add("paperclip_issue_read", "Read one Paperclip issue, with its title and description.",
        {"issue_id": ISSUE}, ["issue_id"],
        lambda args, **kw: _call("GET", f"/api/issues/{args.get('issue_id', '')}"))
    add("paperclip_issue_comment", "Add a comment to a Paperclip issue.",
        {"issue_id": ISSUE, "body": {"type": "string", "description": "The comment, in Markdown."}, "run_id": RUN},
        ["issue_id", "body"],
        lambda args, **kw: _call("POST", f"/api/issues/{args.get('issue_id', '')}/comments",
                                 {"body": str(args.get("body", ""))}, str(args.get("run_id", ""))))
    add("paperclip_issue_status", "Set the status of a Paperclip issue.",
        {"issue_id": ISSUE, "status": {"type": "string", "enum": ["in_progress", "in_review", "blocked", "done"]},
         "run_id": RUN},
        ["issue_id", "status"],
        lambda args, **kw: _call("PATCH", f"/api/issues/{args.get('issue_id', '')}",
                                 {"status": str(args.get("status", ""))}, str(args.get("run_id", ""))))
    add("paperclip_issue_create", "File a sub-task under an issue and assign it to a named agent.",
        {"parent_id": ISSUE, "title": {"type": "string"}, "description": {"type": "string"},
         "assignee_agent_id": {"type": "string"}, "run_id": RUN},
        ["parent_id", "title", "description"],
        lambda args, **kw: _call("POST", "/api/companies/" + _env().get("PAPERCLIP_COMPANY_ID", "") + "/issues",
                                 {k: v for k, v in {
                                     "title": args.get("title"), "description": args.get("description"),
                                     "parentId": args.get("parent_id"),
                                     "assigneeAgentId": args.get("assignee_agent_id")}.items() if v},
                                 str(args.get("run_id", ""))))
