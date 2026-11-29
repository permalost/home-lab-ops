# Upgrading Paperclip

Several things here work around gaps in the Paperclip version we run. After a version bump, re-test
each one and remove the workarounds that are no longer needed.

**Validated against:** `2026.1005.0` (2026-10-12). The image now runs `2026.1023.0`
(bumped 2026-10-24 for the eMudhra trust-store fix); the workaround re-test is pending.

Run the automated part (in the `wdo/agent-playbook` checkout, after the new pod is up; `upgrade-check` is on branch `feat/upgrade-check`, not yet merged):

```sh
task upgrade-check                # read-only checks, a few seconds
task upgrade-check HANDOFF=1      # also the end-to-end handoff test (one local run + maybe one short Claude run)
```

Then do the manual checks below, update the version above, and remove whatever turned out unnecessary.

| # | Workaround | Why | Re-test | If fixed |
|---|---|---|---|---|
| W1 | Reviewer safety-net timer (4 h, `skipTimerWhenNoActionableWork: false`, `agents/<Susie>` runtimeConfig) | The review stage did not wake the reviewer at the handoff (no run is created). Keep the skip flag off: the timer counts only `todo`/`in_progress` as work, so with it on a pending `in_review` is never picked up (WDO-23 sat 46 h) | `task upgrade-check HANDOFF=1` | Disable the reviewer's heartbeat (`enabled: false`). The 30 min timer was ~70% of Claude usage; 4 h is ~6 runs a day. With W8 running, the timer can go to 24 h or off |
| W2 | Agents hired through the API (`task agent`) | The New agent form forces an OpenRouter connection onto OpenCode agents and has no env editor | Manual: `/agents/new`, OpenCode, type model `spark/GLM-5.3-Flash-EXL3`; does Test pass and can you save? | Hiring in the UI becomes possible; the API route still works, so this is optional |
| W3 | `CLAUDE_CODE_OAUTH_TOKEN` from the pod env | The connect step rejects the `setup-token` OAuth token | Automated: `claude_oauth_token_configured`. Manual: does the connect step now accept it? | Could use a managed connection instead of the env token |
| W4 | "Require board approval for new agents" turned on | Off by default; the stock CEO hires on its own | Automated | Nothing to remove; confirm it is still on |
| W5 | `PAPERCLIP_OPENCODE_PROVIDERS` in `deployment.yaml` | Custom OpenCode providers cannot be set in the UI; model discovery ignores them | Automated: `opencode_hello_probe_passed` | If the UI gains custom providers, move it there |
| W6 | Master key and database not backed up | Not a Paperclip gap, an open task here | Check that backups exist | n/a |
| W7 | `task agent:sync` writes through `PUT .../instructions-bundle/file` | Paperclip keeps its own copy of agent instructions | Automated: the sync check runs clean | n/a |
| W8 | `paperclip-nudger` CronJob (`nudger.mjs`, every 2 min) | The handoff wake is skipped when it races the sender's lease release (upstream #13532, #18315); it wakes the reviewer of an `in_review` issue that has no run since the handoff. `task paperclip:nudge` dry-runs it | After the handoff test, `task paperclip:nudge` lists nothing to wake and the reviewer started on its own | Delete `nudger.mjs`, `nudger-cronjob.yaml`, `nudger-token.sops.yaml` and revoke the `paperclip-nudger` board key |

Also glance at the release notes for breaking changes (the 2026.1005.0 notes listed three), and run one
real task through Developer and Reviewer afterwards (the WDO-3/WDO-4 flow) before trusting the upgrade.

If the image tag lives in both `deployment.yaml` and `bootstrap-job.yaml`, bump both.

## Upgrade checker

`upgrade-checker-cronjob.yaml` + `upgrade-checker.mjs` run weekly (Mondays 07:10 America/Boise) and
file a WDO issue for Tracer Bullet when a newer release exists, so an upgrade is never missed again
(added 2026-11-29 after the fleet sat on 2026.1023.0 while 2026.1117.0 was out). When you bump the
image, also bump `CURRENT_VERSION` on the checker's CronJob or it re-files the same issue.

The checker's board key lives in `upgrade-checker-token.sops.yaml` and **expires** (minted
2026-11-29, expires 2027-11-29). Rotate before then:

1. `POST /api/board-api-keys` with `{"name": "upgrade-checker", "expiresAt": "<+1y>"}` → new token.
2. Update the token in `upgrade-checker-token.sops.yaml` (sops-encrypt), commit, reconcile.
3. Revoke the old key (`DELETE /api/board-api-keys/{id}`).
4. Also verify hermes-agents content (`git pull` in hermes-agents + `task agent:sync` in
   agent-playbook) — the checker's issue reminds Tracer Bullet of this too.
