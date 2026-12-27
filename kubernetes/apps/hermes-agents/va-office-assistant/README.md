# va-office-assistant (Huginn)

Jon's front-door assistant. Role id `va-office-assistant` in every machine-facing name (Deployment,
Service, PVC, Secret, Bitwarden items, Telegram bot username, labels); "Huginn" is the display name only.
Design, role mapping and the source of truth for `config/` live in the `virtual-assistant` repo
(`SPEC.md`, `roles.yaml`, `va-office-assistant/`). Sibling of `snotra/`; the hermes-agents README covers the shared pattern.

## What differs from snotra

- **Image**: Hermes **v1.1.1** by digest (the other Hermes pods run v0.23.5), for built-in A2A later.
  Tool calling on this digest against the shared GLM was checked in virtual-assistant spike 01.
- **Config is seeded, not mounted.** v1.1.1 rewrites `config.yaml` at start, so a `subPath` mount
  fails. The `seed-config` init container copies `config.yaml` and `SOUL.md` from the ConfigMap into
  the PVC on every start (`patches/deploy-add-config-init.yaml`). A change here applies on the next restart.
- **No recipe checkout, no git-sync, no Forgejo token.** Rules are `config/SOUL.md`.
- **Secrets are ESO only** (`externalsecret.yaml`), no SOPS file.
- **Nothing is downloaded at start.** `security.allow_lazy_installs: false` stops the default plugin
  fetch; Telegram is bundled in the image.
- **Egress is a strict allowlist**: DNS, the model endpoints, and `api.telegram.org:443` by hostname
  (`toFQDNs`, a first in this cluster). No public-internet rule. The Telegram adapter's fallback-IP
  path (DNS-over-HTTPS discovery, then raw IPs) is switched off, since the policy would drop it. Later capabilities (Home Assistant,
  Paperclip, Calendar, A2A peers) each add their destination with the change that adds their tools.
- **Health means the API server is up.** Readiness and liveness probe `GET /health` on 8642 (no key
  needed), because v1.1.1 can leave the API server off while the gateway runs (`patches/deploy-probes.yaml`).
- **Approvals are manual**, but no terminal, file or web toolset is enabled yet: Telegram and the API
  server get `memory`, `todo` and `session_search` only.

## Secrets (Bitwarden orion-apps project, store `bitwarden-orion`)

Create both items **before merging**. Until they exist the ExternalSecret does not sync and the
pod waits in `CreateContainerConfigError`.

| Bitwarden item | Secret key | What |
|---|---|---|
| `va-office-assistant-API_SERVER_KEY` | `API_SERVER_KEY` | Bearer key for the API server. At least 16 characters, or v1.1.1 silently does not start it. Generate: `openssl rand -hex 32` |
| `va-office-assistant-TELEGRAM_BOT_TOKEN` | `TELEGRAM_BOT_TOKEN` | Token of a **new** bot from @BotFather: username `va_office_assistant_bot` (or the nearest free variant; Telegram forbids `-`), display name `Huginn`, description "Assistant" |

`TELEGRAM_ALLOWED_USERS` (Jon's id, `8852997015`) is plain env in `patches/deploy-add-env.yaml`.
It is what limits the bot to Jon: strangers are ignored, with no reply and no pairing code.
Rotate either value by editing it in Bitwarden, then `kubectl -n hermes-agents rollout restart deploy/va-office-assistant-deploy`.

## Checks after merge

From the virtual-assistant repo (read-only):

```bash
task status                                # pod Ready (readiness = the API server answers /health)
task logs                                  # gateway log; look for the Telegram platform connecting
task va-office-assistant:check-live        # keyed request answered, unkeyed and wrong key rejected, model reply
task va-office-assistant:check-egress      # from the pod: Telegram and model connect; example.com, 1.1.1.1,
                                           # dns.google and the cluster API are blocked
```

Manual, on Telegram:

1. Text the bot from Jon's account: a model-written reply arrives.
2. Text it from any other account: no reply at all.

Drops after boot, to confirm nothing expected is being blocked (on the Cilium pod on the agent's node):

```bash
kubectl -n cilium exec <cilium pod> -c cilium-agent -- \
  hubble observe --namespace hermes-agents --label app=va-office-assistant --verdict DROPPED --last 100
```

The only drops should be the ones `check-egress` caused. A drop to `api.telegram.org` means the DNS rule did not feed the FQDN rule. Check that the pod's DNS
goes through kube-dns and that the `rules.dns` block is present.

Never dump the container environment: it holds the keys.

## Known limits

- Not in the restic tier-1 backup yet (`../backup/` covers truenas only). Memory and sessions on the
  PVC are lost if the volume is.
- `check-live` and `check-egress` need a port-forward and an exec into the pod; both are read-only.
- Ingress allows only pods in this namespace (with the bearer key). The Dots voice path and Paperclip
  get their own rules when those tickets land.
- Root and a writable root filesystem, as with the other Hermes pods (s6-overlay, PUID remap).
