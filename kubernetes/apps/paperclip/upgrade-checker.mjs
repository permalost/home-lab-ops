// Weekly Paperclip upgrade check: compares the running version (CURRENT_VERSION env, bumped with the
// image tag per UPGRADING.md) against the latest GitHub release; files a WDO issue for Tracer Bullet
// when a newer release exists. Idempotent: skips if an open issue already names the tag.
// NOTE: no dollar-brace template literals — flux-build.sh envsubsts the rendered ConfigMap.
import { readFileSync } from "node:fs";

const URL = process.env.PAPERCLIP_URL || "http://paperclip:3100";
const CID = process.env.PAPERCLIP_COMPANY_ID;
const TOKEN = readFileSync(process.env.PAPERCLIP_TOKEN_FILE, "utf8").trim();
const TRACER = process.env.TRACER_AGENT_ID;
const CURRENT = process.env.CURRENT_VERSION;
const REPO = process.env.GITHUB_REPO || "paperclipai/paperclip";
const PROJECT = process.env.PROJECT_ID;
const cmp = (v) => v.split(".").map(Number);

async function api(path, opts = {}) {
  const res = await fetch(URL + "/api" + path, { ...opts,
    headers: { "content-type": "application/json", authorization: "Bearer " + TOKEN, ...(opts.headers || {}) } });
  if (!res.ok) throw new Error(path + ": HTTP " + res.status);
  return res.status === 204 ? null : res.json();
}

const latest = await fetch("https://api.github.com/repos/" + REPO + "/releases?per_page=10",
  { headers: { "user-agent": "wdo-upgrade-checker" } }).then(r => r.json());
const newest = latest.find(r => !r.draft && !r.prerelease);
if (!newest) { console.log("no releases found"); process.exit(0); }
const tag = newest.tag_name.replace(/^v/, "");
console.log("running: " + CURRENT + ", latest: " + tag + " (" + newest.published_at + ")");
if (cmp(tag) <= cmp(CURRENT)) { console.log("up to date"); process.exit(0); }

let issues = null;
try {
  issues = await api("/companies/" + CID + "/issues?status=todo&limit=500")
    .then(d => (Array.isArray(d) ? d : d.items ?? []));
} catch (err) {
  // The checker token may lack company-wide issue-read scope (HTTP 403); the
  // create below is idempotent per release tag, so read-based dedupe is optional.
  console.log("dedupe read unavailable, relying on create idempotency:", err.message ?? err);
}
if (issues) {
const dup = issues.find(i => /upgrade/i.test(i.title || "") && new RegExp(tag.replace(/\./g, "\\.")).test(i.title));
if (dup) { console.log("issue already open:", dup.identifier); process.exit(0); }
}

const body = [
  "Paperclip upgrade available: running " + CURRENT + ", latest release " + newest.tag_name + " (" + (newest.published_at || "").slice(0, 10) + ").",
  "",
  "Procedure (home-lab-ops kubernetes/apps/paperclip/UPGRADING.md):",
  "1. Read the release notes for breaking changes.",
  "2. Bump the image tag in deployment.yaml + bootstrap-job.yaml (+ nudger-cronjob.yaml and upgrade-checker-cronjob.yaml if present), and CURRENT_VERSION on the upgrade-checker.",
  "3. PR to home-lab-ops; wait for CI + Jon's approval (tier:human).",
  "4. After the new pod is up: in agent-playbook, `task upgrade-check` (on feat/upgrade-check) and walk the W1-W8 workaround re-tests in UPGRADING.md.",
  "",
  "Notes: " + (newest.body ? newest.body.slice(0, 1500) : "(none)"),
  "",
  "Also check hermes-agents for content updates (`git pull` in hermes-agents, then `task agent:sync` in agent-playbook).",
].join("\n");

const created = await api("/companies/" + CID + "/issues", { method: "POST",
  body: JSON.stringify({ projectId: PROJECT, title: "paperclip: upgrade " + CURRENT + " -> " + tag, description: body, assigneeAgentId: TRACER, priority: "medium", idempotencyKey: "upgrade-check:" + tag }) });
console.log("created:", created.identifier ?? created.id);
