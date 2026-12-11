# snotra (coordinator)

The fleet coordinator (ADR-0004 order item 2, wdo/hermes-agents#50): plans and
records routing decisions, triages `[alert]` tasks, escalates to Jon. Replaces
Spiff at the board level after the shadow proof (wdo/agent-playbook ADR-0007);
Spiff is Paperclip-native and has no pod. Sibling of `truenas/` — the hermes-agents
README covers the shared pattern (read-only recipe checkout via git-sync at a
pinned SHA, no cluster credentials, egress allowlist).

## What differs from truenas

- **Recipe pin**: `patches/deploy-git-sync.yaml` pins its own commit — the Snotra
  recipe merge (wdo/hermes-agents PR #56). Bump it in a PR; a pod restart applies.
- **Secrets are the ESO pilot** (ADR-0004 supersedes SOPS for new agents):
  `externalsecret.yaml` pulls agent-owned credentials from Bitwarden
  (`hermes-snotra-eso` target) while `secret.yaml` (SOPS) keeps the
  cluster-generated ones (`API_SERVER_KEY`, git-sync's `FORGEJO_READ_TOKEN`).
  No `hermesWebhookSecret`: Snotra is invoked through its API server (`:8642`,
  `adapterConfig.agentDefaultsPayload`), not the webhook platform — see the
  Paperclip deployment allowlist comment. Fallback if ESO/Bitwarden is down at
  rollout: add the ESO keys to `secret.yaml` with `sops set` and point the env
  patch at `hermes-secrets`.
- **Write-back**: `PAPERCLIP_API_KEY` is a task_bridge-scoped board key (Cluster
  Alerts + agent-work routing projects) — not the agent's claimed key, per
  design-0002. Minted per migration-runbook step 5 after the hire.
- **Usage capture** (`usage-capture-cronjob.yaml` + `usage-capture.mjs`): hourly
  model-free snapshot of the Claude subscription windows into `wdo/fleet-vault`
  `windows/`. Uses the OAuth usage endpoint directly with the pod-token credential
  (verified 2026-12-05); `FLEET_VAULT_TOKEN` is a Forgejo token scoped to
  `wdo/fleet-vault` write. Codex/ChatGPT capture is NEEDS_VALIDATION.
  **Suspended since 2026-12-10** (`suspend: true`): the endpoint requires the `user:profile`
  scope. A `claude setup-token` credential was rejected with 403 for lacking it, and the earlier
  credentials that worked were later rejected as revoked (401), cause not confirmed. To resume,
  get a credential that holds that scope and stays valid (for example a full OAuth login that
  the pod refreshes itself), store it as `snotra-CLAUDE_CODE_OAUTH_TOKEN`, remove `suspend`, and
  check two consecutive runs succeed. The ESO key and the script stay in place.
- **Egress**: model endpoints, in-cluster Forgejo (git-sync + the agent's own git
  writes to the fleet vault), Paperclip :3100 (bridge write-back), and public
  web. No cluster API, no NAS, no UniFi.

## Secrets

| Key | Where | What |
|---|---|---|
| `API_SERVER_KEY` | `hermes-secrets` (SOPS) | Bearer key for this pod's API server (`:8642`) — the Paperclip hire uses it |
| `FORGEJO_READ_TOKEN` | `hermes-secrets` (SOPS) | git-sync init container (recipe checkout, read-only) |
| `FORGEJO_TOKEN` | `hermes-snotra-eso` (Bitwarden) | agent-chief's token (ADR-0007 move, fresh mint) |
| `PAPERCLIP_API_KEY` | `hermes-snotra-eso` (Bitwarden) | task_bridge-scoped bridge key |
| `TELEGRAM_BOT_TOKEN` | `hermes-snotra-eso` (Bitwarden) | Snotra's own bot; `TELEGRAM_ALLOWED_USERS`/`HOME_CHANNEL` are env in deploy-add-env (Jon's id, load-bearing) |
| `CLAUDE_CODE_OAUTH_TOKEN` | `hermes-snotra-eso` (Bitwarden) | pod-token credential; usage-capture CronJob (and any Claude-auth skill) |
| `FLEET_VAULT_TOKEN` | `hermes-snotra-eso` (Bitwarden) | `wdo/fleet-vault` write token for usage-capture |

Set SOPS values without opening the file: `sops set kubernetes/apps/hermes-agents/snotra/secret.yaml '["stringData"]["KEY"]' '"<value>"'`.
Bitwarden values live in the orion-apps project as `snotra-<KEY>` items.
