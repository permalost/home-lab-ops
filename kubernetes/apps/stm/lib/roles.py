"""Read roles.yaml, the single source of truth for S.T.M. identities, and derive from it.

Cluster copy of stm/roles.py in the local stm repo (branch roles, commit 5f9fd7a). Differences:
miniyaml is imported from this directory, and a ConfigMap is flat, so a repository path such as
personas/<key>/persona.md is the ConfigMap key with "/" turned into "." (see _file).

Everything that needs a role id, a holder, a title, a secret name or the text a profile is
told is asked here; nothing else in the repository writes a role or holder name.

CLI (standard library only, runs in the tools image):
  roles.py secrets        the secret names to create, one per line
  roles.py validate       check roles.yaml and the files it points at
"""
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import miniyaml  # noqa: E402

ROOT = Path(os.environ.get("STM_ROOT") or "/stm/roster")
ROLE_ID = re.compile(r"stm-[a-z]+(-[a-z]+)*")
PAPERCLIP_ROLES = {"ceo", "cto", "cmo", "cfo", "engineer", "designer", "pm", "qa", "devops", "researcher", "general"}


def _file(root: Path, rel: str) -> Path:
    """A repository path as it is mounted from the flat ConfigMap."""
    return Path(root) / rel.replace("/", ".")


@dataclass(frozen=True)
class Role:
    id: str
    department: str
    persona: str          # holder's persona key
    display_name: str     # holder's Norse name, what humans see
    paperclip_role: str
    title: str            # readable label, shown next to the name
    reports_to: str | None
    persona_file: str


@dataclass(frozen=True)
class Roster:
    company: dict
    departments: dict
    roles: dict           # role id -> Role, parents before children
    root: Path

    def children(self, role_id: str) -> list[str]:
        return [r.id for r in self.roles.values() if r.reports_to == role_id]

    def scope(self, role_id: str) -> list[str]:
        """Departments a role's bridge key covers: its own and those of everyone below it."""
        ids, todo = [], [role_id]
        while todo:
            current = todo.pop(0)
            if self.roles[current].department not in ids:
                ids.append(self.roles[current].department)
            todo += self.children(current)
        return ids

    def top(self) -> Role:
        return next(r for r in self.roles.values() if r.reports_to is None)

    def role_marker_key(self, role_id: str) -> str:
        return marker_key(role_id)


def marker_key(role_id: str) -> str:
    return role_id.upper().replace("-", "_")


def _ordered(raw: dict) -> dict:
    """Roles with every boss before the people who report to them."""
    done: dict = {}
    pending = dict(raw)
    while pending:
        ready = [k for k, v in pending.items() if v["reports_to"] is None or v["reports_to"] in done]
        if not ready:
            raise ValueError("reports_to has a cycle or names an unknown role: " + ", ".join(pending))
        for key in ready:
            done[key] = pending.pop(key)
    return done


def load(root: Path | None = None) -> Roster:
    root = Path(root or ROOT)
    data = miniyaml.loads(_file(root, "roles.yaml").read_text())
    raw = _ordered(data["roles"])
    roles = {}
    for rid, v in raw.items():
        roles[rid] = Role(rid, v["department"], v["holder"]["persona"], v["holder"]["display_name"],
                          v["paperclip_role"], v["title"], v["reports_to"], v["persona_file"])
    return Roster(data["company"], data["departments"], roles, root)


def validate(roster: Roster) -> list[str]:
    errors = []
    root = roster.root
    for rid, r in roster.roles.items():
        if not ROLE_ID.fullmatch(rid):
            errors.append(f"{rid}: a role id is stm-<lowercase words joined by ->")
        if r.department not in roster.departments:
            errors.append(f"{rid}: unknown department {r.department}")
        if r.paperclip_role not in PAPERCLIP_ROLES:
            errors.append(f"{rid}: Paperclip role {r.paperclip_role} is not one of Paperclip's roles")
        if not r.title or r.title.strip().lower() == r.display_name.strip().lower():
            errors.append(f"{rid}: the title must be a readable label, not blank and not the name")
        if r.reports_to is not None and r.reports_to not in roster.roles:
            errors.append(f"{rid}: reports to unknown role {r.reports_to}")
        if r.persona_file != f"personas/{r.persona}/persona.md":
            errors.append(f"{rid}: persona_file must be personas/{r.persona}/persona.md")
        for path in (r.persona_file, f"roles/{rid}/charter.md", f"roles/{rid}/role-text.md"):
            if not _file(root, path).is_file():
                errors.append(f"{rid}: missing file {path}")
        try:
            meta, _ = persona(r.persona, root)
            if meta.get("display_name") != r.display_name:
                errors.append(f"{rid}: display_name does not match personas/{r.persona}/persona.md")
        except (OSError, ValueError) as err:
            errors.append(f"{rid}: persona unreadable: {err}")
    if sum(1 for r in roster.roles.values() if r.reports_to is None) != 1:
        errors.append("exactly one role must report to nobody")
    held = [r.persona for r in roster.roles.values()]
    if len(held) != len(set(held)):
        errors.append("a persona holds more than one role")
    for did, d in roster.departments.items():
        if d.get("lead") and d["lead"] not in roster.roles:
            errors.append(f"department {did}: unknown lead {d['lead']}")
    return errors


def persona(key: str, root: Path | None = None) -> tuple[dict, str]:
    meta, body = miniyaml.front_matter(_file(Path(root or ROOT), f"personas/{key}/persona.md").read_text())
    if not meta.get("display_name"):
        raise ValueError(f"personas/{key}/persona.md has no display_name")
    return meta, body.strip()


def _header(roster: Roster, role: Role) -> str:
    boss = roster.roles.get(role.reports_to) if role.reports_to else None
    line = f"You are {role.display_name}, holding the role {role.id} ({role.title}) at {roster.company['name']}."
    if boss:
        line += f" You report to {boss.id} ({boss.title})."
    return line


def compose_soul(roster: Roster, role_id: str) -> str:
    """SOUL.md: header, then the holder's persona, then the role's charter (what the job is)."""
    role = roster.roles[role_id]
    _, voice = persona(role.persona, roster.root)
    charter = _file(roster.root, f"roles/{role_id}/charter.md").read_text().strip()
    return f"{_header(roster, role)}\n\n{voice}\n\n{charter}\n"


def compose_role_text(roster: Roster, role_id: str) -> str:
    """The Paperclip adapter `instructions`: header, persona, then the role's own task text."""
    role = roster.roles[role_id]
    _, voice = persona(role.persona, roster.root)
    text = _file(roster.root, f"roles/{role_id}/role-text.md").read_text().strip()
    return f"{_header(roster, role)}\n\n{voice}\n\n{text}\n"


def secret_names(roster: Roster) -> list[str]:
    """Every secret to create: company-wide stm-<PURPOSE>, the board login, one Hermes key per role."""
    names = [f"stm-{p}" for p in roster.company["secrets"]]
    board = roster.company["board_role"]
    names += [f"{board}-EMAIL", f"{board}-PASSWORD"]
    names += [f"{rid}-HERMES_API_KEY" for rid in roster.roles]
    return names


def main(argv: list[str]) -> int:
    roster = load()
    if argv[:1] == ["secrets"]:
        print("\n".join(secret_names(roster)))
        return 0
    if argv[:1] == ["validate"]:
        errors = validate(roster)
        print("\n".join(errors) or f"roles.yaml ok: {len(roster.roles)} roles")
        return 1 if errors else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
