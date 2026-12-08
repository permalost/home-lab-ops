// Usage-capture: one JSON snapshot per run to the fleet vault (wdo/fleet-vault,
// windows/). Model-free by spec: no agent run, no GLM stream, no tokens burned —
// a fetch against the OAuth usage endpoint plus a git push. The
// CLAUDE_CODE_OAUTH_TOKEN is the pod-token pattern's own credential (claude
// setup-token); the endpoint and response shape verified 2026-12-05 (HTTP 200;
// five_hour.utilization / five_hour.resets_at / seven_day...). Codex/ChatGPT
// capture remains NEEDS_VALIDATION — added as a second block when its endpoint
// is confirmed.
//
// House style: plain fetch (see paperclip/upgrade-checker.mjs), no shell-out,
// no secrets in argv or in the rendered ConfigMap — everything comes from env.

import { mkdirSync, writeFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { execFileSync } from "node:child_process";

const API_URL = "https://api.anthropic.com/api/oauth/usage?skip_spend=1";
const BETA = "oauth-2025-04-20";

const TOKEN = process.env.CLAUDE_CODE_OAUTH_TOKEN;
const VAULT_TOKEN = process.env.FLEET_VAULT_TOKEN;
const VAULT_HOST = process.env.FLEET_VAULT_HOST || "git.orion.norseamerican.com";
if (!TOKEN || !VAULT_TOKEN) {
  console.error("usage-capture: CLAUDE_CODE_OAUTH_TOKEN and FLEET_VAULT_TOKEN are required");
  process.exit(1);
}

async function capture() {
  const res = await fetch(API_URL, {
    headers: { Authorization: "Bearer " + TOKEN, "anthropic-beta": BETA },
  });
  if (!res.ok) {
    // Surface the API error body (error type/message, request id - no
    // credentials) so a failure is diagnosable from pod logs alone.
    const body = await res.text().catch(() => "");
    throw new Error("usage endpoint " + res.status + (body ? ": " + body.slice(0, 300) : ""));
  }
  return await res.json();
}

function push(snapshot) {
  const ts = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  // Workdir inside TMPDIR, not /tmp: the pod runs readOnlyRootFilesystem, so only
  // the kubelet's mounted tmp dir is writable. Never /tmp literally — that 403s
  // (EROFS) under the hardened securityContext.
  const base = process.env.TMPDIR || "/tmp";
  const dir = mkdirSync(join(base, "usage-" + ts), { recursive: true });
  try {
    const repo = join(dir, "fleet-vault");
    // Token via a credential helper that echoes it from env — nothing in argv.
    const helper = `!f() { echo "username=usage-capture"; echo "password=$FLEET_VAULT_TOKEN"; }; f`;
    execFileSync("git", ["clone", "--depth", "1", "https://" + VAULT_HOST + "/wdo/fleet-vault.git", repo],
      { env: { ...process.env, GIT_CONFIG_COUNT: "1", GIT_CONFIG_KEY_0: "credential.helper",
               GIT_CONFIG_VALUE_0: helper, FLEET_VAULT_TOKEN: VAULT_TOKEN } });
    writeFileSync(
      join(repo, "windows", "claude-" + ts + ".json"),
      JSON.stringify({ captured_at: new Date().toISOString(), source: "api.oauth/usage", snapshot }, null, 2) + "\n"
    );
    const git = (args) =>
      execFileSync("git", args, { cwd: repo, env: { ...process.env, GIT_CONFIG_COUNT: "1",
        GIT_CONFIG_KEY_0: "credential.helper", GIT_CONFIG_VALUE_0: helper, FLEET_VAULT_TOKEN: VAULT_TOKEN } });
    git(["add", "windows/"]);
    git(["-c", "user.name=usage-capture", "-c", "user.email=usage-capture@fleet.local",
         "commit", "-m", "chore(windows): claude snapshot " + ts]);
    git(["push", "origin", "main"]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

try {
  push(await capture());
  console.log("usage-capture: snapshot pushed");
} catch (err) {
  console.error("usage-capture failed: " + err.message);
  process.exit(1);
}
