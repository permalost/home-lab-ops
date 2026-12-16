# ks-qmd

Shared QMD (Quick Markdown Search) index for the `ks` knowledge system, on orion
(ks ADR 0005). Serves the `ks/knowledge` records plus the other allowlisted
repos over QMD's MCP protocol, so agents on the cluster and the Mac search one
index instead of repeating research.

## Shape

- **qmd** — `node:22-bookworm` running `npx @tobilu/qmd@2.9.0 mcp --http` on
  port 8181. CPU-only (orion has no GPU); if query latency is too high, fall
  back to BM25 (`qmd search`) per ADR 0005.
- **npm cache on the data PVC** — both the qmd and refresh containers set
  `HOME=/tmp` (writable, for `git config --global`) and
  `npm_config_cache=/data/cache/npm`. npm resolves its cache to `$HOME/.npm`
  regardless of `XDG_CACHE_HOME`, and the cache is ~735 MB unpacked
  (node-llama-cpp prebuilt binaries), so it must not sit in the Deployment's
  256Mi tmp emptyDir; on the PVC it survives restarts and is shared with the
  CronJob. Both container commands `mkdir -p /data/cache` before any `npx`.
- **git-sync init containers** — one per allowlisted Forgejo repo, cloning
  `--depth 1` into `/srv/repos/<name>` with the read-only `ks-ops-indexer`
  credential. The repo list mirrors `registry.yaml` in ks/knowledge; adding a
  registry entry means adding a sidecar here (and, when it exists on Forgejo,
  nothing else). `home-lab-ops` itself is indexed from its GitHub mirror
  through a later change — it is not on Forgejo.
- **ks-qmd-refresh CronJob** — `qmd update && qmd embed` every 30 minutes.
  Its pods require pod affinity to the qmd pod (the data PVC is RWO, so a
  cross-node run cannot attach it), and a run is killed after 1h
  (`activeDeadlineSeconds`) so a stuck job cannot block
  `concurrencyPolicy: Forbid`.
- **CiliumNetworkPolicy** — the entire auth layer: QMD's HTTP server has **no
  authentication** (ks REF-0001), so it is ClusterIP-only and admitted to
  hermes-agents, hermes-hearth and paperclip namespaces. No HTTPRoute, ever.

## Collections

On first start the refresh job's collections must exist. Seeding is done once
by the pod (a `collection add` per `/srv/repos/*` entry); the PVC holds the
index and the ~2 GB of models, both rebuildable (ADR 0005: nothing canonical
lives here).

## Before merge (Jon)

1. Create Forgejo user `ks-ops-indexer` (read-only on the listed repos).
2. Put `ks-ops-indexer-FORGEJO_TOKEN` into Bitwarden orion-apps; ESO syncs it
   into `ks-qmd-git-token` (the sops placeholder covers first boot only).
3. Rotate the sops placeholder: `sops kubernetes/apps/ks-qmd/secret.yaml`.

## Latency measurement (Phase 2 acceptance)

After first embed, time `qmd search`, `vsearch` and `query` against the seed
records and record results in a ks research record; see
`docs/plans` of ks/knowledge for the acceptance checks.
