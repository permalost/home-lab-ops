# forgejo-runner

Forgejo Actions runner (org `wdo`) with a pod-private dind sidecar. Registers
once with the org token in `secret.yaml` (`task forgejo:runner-token`), state on
`runner-data`. Egress is limited to DNS, Forgejo and the internet (`network-policy.yaml`).
`register` is deprecated in runner v13 but is the only token-based path.

A second runner for the `ks` org lives beside it (`deployment-ks.yaml`, state
`runner-data-ks`, token `runner-ks.sops.yaml` via `task forgejo:runner-token-ks`).
It uses the same config and labels, so `ks/*` workflows get the same
`node:22-bookworm` job environment (ks LES-0005: org-scoped runners never pick
up another org's jobs).
