#!/usr/bin/env bash
# Configure the live Forgejo over its API (org, bot users, scoped tokens,
# branch protection). Admin credentials come from the sops secret; nothing
# secret is printed or left on disk unencrypted.
#
# Usage:
#   forgejo.sh bootstrap            # org + team + bot users (idempotent)
#   forgejo.sh tokens [BOT=<agent-...>] [OUT=<path>]  # mint all bot tokens, or rotate one, in the sops secret
#   forgejo.sh protect REPO=<name> TIER=auto|gated|human [CHECKS=<ctx,ctx>]
#   forgejo.sh merge-style [REPO=<name>]  # squash merges + rebase updates, all repos if no REPO
#   forgejo.sh runner-token         # org runner registration token -> sops secret
#   forgejo.sh runner-token-ks      # create org ks + its runner registration token -> ks sops secret
#   forgejo.sh token-copy BOT=<agent-...>  # copy a bot token to the clipboard (never printed)
#   forgejo.sh migrate PROJECT=<dir under ~/code> [TIER=auto|human] [DRY_RUN=1]

set -o errexit
set -o nounset
set -o pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECRET="$REPO_ROOT/kubernetes/apps/forgejo/secret.yaml"
DOMAIN="$(sed -n 's/^  domain: //p' "$REPO_ROOT/kubernetes/settings/orion/cluster-settings.yaml")"
BASE="${FORGEJO_URL:-https://git.$DOMAIN}/api/v1"
ORG="wdo"
ADMIN="$(sops -d --extract '["stringData"]["username"]' "$SECRET")"
ADMIN_PW="$(sops -d --extract '["stringData"]["password"]' "$SECRET")"

# bot -> token scopes
BOTS="agent-dev agent-review agent-review-2 agent-docs agent-chief agent-research"
scopes() {
  case "$1" in
    # researchers are read-only: they read repos/PRs/issues but never push or post
    agent-research) echo "read:repository,read:organization,read:user" ;;
    *) echo "write:repository,write:issue,read:organization,read:user" ;;
  esac
}

# api <user> <password> <method> <path> [json]; prints body, fails on HTTP >= 400
api() {
  local user="$1" pw="$2" method="$3" path="$4" body="${5:-}" out code
  out="$(mktemp)"
  code="$(curl -sS -o "$out" -w '%{http_code}' -u "$user:$pw" -X "$method" \
    -H 'Content-Type: application/json' ${body:+-d "$body"} "$BASE$path")"
  cat "$out"; rm -f "$out"
  [ "$code" -lt 400 ] || { echo "HTTP $code on $method $path" >&2; return 1; }
}
admin() { api "$ADMIN" "$ADMIN_PW" "$@"; }
exists() { [ "$(curl -s -o /dev/null -w '%{http_code}' -u "$ADMIN:$ADMIN_PW" "$BASE$1")" = 200 ]; }
rand() { openssl rand -base64 33 | tr -d '/+=' | cut -c1-32; }

bootstrap() {
  exists "/orgs/$ORG" || admin POST /orgs "{\"username\":\"$ORG\",\"visibility\":\"private\"}" >/dev/null
  echo "org $ORG ok"

  local team_id
  team_id="$(admin GET "/orgs/$ORG/teams/search?q=agents" | jq -r '.data[]? | select(.name=="agents") | .id')"
  if [ -z "$team_id" ]; then
    team_id="$(admin POST "/orgs/$ORG/teams" '{"name":"agents","permission":"write","includes_all_repositories":true,"can_create_org_repo":false,"units":["repo.code","repo.issues","repo.pulls","repo.releases","repo.packages"]}' | jq -r .id)"
  fi
  echo "team agents ok"

  for bot in $BOTS; do
    exists "/users/$bot" || admin POST /admin/users \
      "{\"username\":\"$bot\",\"email\":\"$bot@noreply.$DOMAIN\",\"password\":\"$(rand)\",\"must_change_password\":false,\"visibility\":\"private\"}" >/dev/null
    admin PUT "/teams/$team_id/members/$bot" >/dev/null
    echo "user $bot ok"
  done
}

# Mint (replace) a bot's "paperclip" token; prints it. Uses a throwaway password for the bot.
mint_token() {
  local bot="$1" pw tok
  pw="$(rand)"
  admin PATCH "/admin/users/$bot" "{\"login_name\":\"$bot\",\"source_id\":0,\"password\":\"$pw\",\"must_change_password\":false}" >/dev/null
  api "$bot" "$pw" DELETE "/users/$bot/tokens/paperclip" >/dev/null 2>&1 || true
  tok="$(api "$bot" "$pw" POST "/users/$bot/tokens" \
    "{\"name\":\"paperclip\",\"scopes\":[\"$(scopes "$bot" | sed 's/,/","/g')\"]}" | jq -r .sha1)"
  admin PATCH "/admin/users/$bot" "{\"login_name\":\"$bot\",\"source_id\":0,\"password\":\"$(rand)\",\"must_change_password\":false}" >/dev/null
  printf '%s' "$tok"
}

# With BOT=<name>: rotate only that bot's token inside the existing sops file (others untouched).
# Without: mint all bots and write a fresh file (revokes every previous token).
tokens() {
  local out="${OUT:-$REPO_ROOT/kubernetes/apps/paperclip/forgejo-tokens.sops.yaml}" tmp bot tok key
  if [ -n "${BOT:-}" ]; then
    [ -f "$out" ] || { echo "$out does not exist; run tokens without BOT first" >&2; exit 1; }
    key="$(echo "$BOT" | tr a-z- A-Z_)_TOKEN"
    mint_token "$BOT" | jq -Rs . | sops set --value-stdin "$out" "[\"stringData\"][\"$key\"]"
    echo "rotated $BOT in $out (other tokens unchanged; update any Paperclip secret that used it)"
    return
  fi
  tmp="$(mktemp)"
  printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: forgejo-bot-tokens\ntype: Opaque\nstringData:\n' > "$tmp"
  for bot in $BOTS; do
    tok="$(mint_token "$bot")"
    printf '  %s: %s\n' "$(echo "$bot" | tr a-z- A-Z_)_TOKEN" "$tok" >> "$tmp"
    echo "token $bot minted"
  done
  mkdir -p "$(dirname "$out")"
  sops --encrypt --filename-override "$out" --input-type yaml --output-type yaml "$tmp" > "$out"
  rm -f "$tmp"
  echo "wrote $out (sops-encrypted)"
}

runner_token() {
  local out="$REPO_ROOT/kubernetes/apps/forgejo-runner/secret.yaml" tmp tok
  tok="$(admin GET "/orgs/$ORG/actions/runners/registration-token" | jq -r .token)"
  tmp="$(mktemp)"
  printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: runner-registration\ntype: Opaque\nstringData:\n  token: %s\n' "$tok" > "$tmp"
  sops --encrypt --filename-override "$out" --input-type yaml --output-type yaml "$tmp" > "$out"
  rm -f "$tmp"
  echo "wrote $out (sops-encrypted)"
}

# The ks organization (ks/knowledge) has its own runner. Create the org if the
# bootstrap above has not run for it, then mint its registration token.
runner_token_ks() {
  local out="$REPO_ROOT/kubernetes/apps/forgejo-runner/runner-ks.sops.yaml" tmp tok
  exists "/orgs/ks" || admin POST /orgs '{"username":"ks","visibility":"private"}' >/dev/null
  echo "org ks ok"
  tok="$(admin GET "/orgs/ks/actions/runners/registration-token" | jq -r .token)"
  tmp="$(mktemp)"
  printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: runner-registration-ks\ntype: Opaque\nstringData:\n  token: %s\n' "$tok" > "$tmp"
  sops --encrypt --filename-override "$out" --input-type yaml --output-type yaml "$tmp" > "$out"
  rm -f "$tmp"
  echo "wrote $out (sops-encrypted)"
}

# Squash only, so each merge commit is the PR title (conventional commits).
# "Update branch" rebases instead of adding a merge commit.
merge_style() {
  admin PATCH "/repos/$ORG/$1" '{"default_merge_style":"squash","allow_squash_merge":true,"allow_merge_commits":false,"allow_rebase":false,"allow_rebase_explicit":false,"default_update_style":"rebase","allow_rebase_update":true,"default_delete_branch_after_merge":true}' >/dev/null
  echo "$ORG/$1 merge style: squash, update by rebase"
}

# merge-style for REPO, or for every repo in the org when REPO is empty.
merge_style_all() {
  local repo
  for repo in ${1:-$(admin GET "/orgs/$ORG/repos?limit=100" | jq -r '.[].name')}; do merge_style "$repo"; done
}

# tier/auto: agent-review's approval merges (Reviewer 2 / agent-review-2 was
# terminated 2026-11-28; agent-playbook ADR-0003). tier/human: only the admin approves and merges.
protect() {
  local repo="$1" tier="$2" body
  case "$tier" in
    auto)  body='{"approvals_whitelist_username":["agent-review"],"required_approvals":1,"merge_whitelist_usernames":["agent-dev"]}' ;;
    # gated: needs agent-review (lgtm) AND the admin (approve). agent-dev, the author, schedules the
    # auto-merge when it opens the PR; Forgejo only runs it once both approvals exist.
    gated) body='{"approvals_whitelist_username":["agent-review","'"$ADMIN"'"],"merge_whitelist_usernames":["agent-dev"],"required_approvals":2}' ;;
    human) body='{"approvals_whitelist_username":["'"$ADMIN"'"],"merge_whitelist_usernames":["'"$ADMIN"'"]}' ;;
    *) echo "TIER must be auto, gated or human" >&2; exit 1 ;;
  esac
  body="$(jq -c '{required_approvals:1} + . + {rule_name:"main",enable_push:false,enable_approvals_whitelist:true,enable_merge_whitelist:true,block_on_rejected_reviews:true,dismiss_stale_approvals:true}' <<<"$body")"
  if [ -n "${CHECKS:-}" ]; then
    body="$(jq -c --arg c "$CHECKS" '. + {enable_status_check:true, status_check_contexts:($c|split(","))}' <<<"$body")"
  fi
  admin DELETE "/repos/$ORG/$repo/branch_protections/main" >/dev/null 2>&1 || true
  admin POST "/repos/$ORG/$repo/branch_protections" "$body" >/dev/null
  merge_style "$repo"
  echo "$ORG/$repo main protected (tier/$tier)"
}

# Put one bot's token on the clipboard, to paste into that agent's secret in Paperclip.
token_copy() {
  local bot="$1" key tok
  key="$(echo "$bot" | tr a-z- A-Z_)_TOKEN"
  tok="$(sops -d --extract "[\"stringData\"][\"$key\"]" "$REPO_ROOT/kubernetes/apps/paperclip/forgejo-tokens.sops.yaml")"
  printf '%s' "$tok" | pbcopy
  echo "$bot token copied to clipboard (${#tok} characters)"
}

# Copy ~/code/<project> through a deny-list, secret-scan it, push it to wdo/<project>,
# then protect main. Refuses to touch a repo that already exists.
migrate() {
  local project="$1" tier="$2" src="${SRC:-$HOME/code/$1}" stage askpass size
  [ -d "$src" ] || { echo "no such directory: $src" >&2; exit 1; }
  stage="$(mktemp -d)"; askpass="$(mktemp)"
  # shellcheck disable=SC2064
  trap "rm -rf '$stage' '$askpass'" EXIT
  rsync -a --filter=':- .gitignore' \
    --exclude='.git/' --exclude='.env*' --exclude='secrets/' --exclude='*.pem' --exclude='*.key' \
    --exclude='*.crt' --exclude='auth.json' --exclude='*.sops.*' --exclude='.venv/' --exclude='venv/' \
    --exclude='env/' --exclude='node_modules/' --exclude='__pycache__/' --exclude='.claude/' \
    --exclude='reports/' --exclude='data/' --exclude='*.log' --exclude='.DS_Store' "$src/" "$stage/"
  size="$(du -sk "$stage" | cut -f1)"
  [ "$size" -lt 51200 ] || { echo "staged copy is ${size}K (>50M); aborting" >&2; exit 1; }
  echo "files to push ($size K):"; (cd "$stage" && find . -type f | sort | sed 's/^/  /')
  docker run --rm -v "$stage:/repo:ro" ghcr.io/gitleaks/gitleaks:v8.28.0 dir /repo --no-banner --redact \
    || { echo "gitleaks found secrets; nothing pushed" >&2; exit 1; }
  if [ "${DRY_RUN:-}" = 1 ]; then echo "dry run: nothing pushed"; return; fi
  ! exists "/repos/$ORG/$project" || { echo "$ORG/$project already exists; use the PR flow" >&2; exit 1; }

  admin POST "/orgs/$ORG/repos" "{\"name\":\"$project\",\"private\":true,\"default_branch\":\"main\"}" >/dev/null
  printf '#!/bin/sh\ncase "$1" in Username*) echo "$FORGEJO_GIT_USER";; *) echo "$FORGEJO_GIT_PW";; esac\n' > "$askpass"
  chmod +x "$askpass"
  git -C "$stage" init -q -b main
  git -C "$stage" add -A
  git -C "$stage" commit -q -m "Import $project from local"
  git -C "$stage" remote add origin "${BASE%/api/v1}/$ORG/$project.git"
  FORGEJO_GIT_USER="$ADMIN" FORGEJO_GIT_PW="$ADMIN_PW" GIT_ASKPASS="$askpass" GIT_TERMINAL_PROMPT=0 \
    git -C "$stage" push -q -u origin main
  echo "pushed $ORG/$project"
  protect "$project" "$tier"
}

cmd="${1:-}"; shift || true
REPO=""; BOT=""; TIER=""; CHECKS=""; OUT=""; PROJECT=""; SRC=""; DRY_RUN=""
for arg in "$@"; do
  case "$arg" in
    REPO=*) REPO="${arg#REPO=}" ;;
    BOT=*)  BOT="${arg#BOT=}" ;;
    CHECKS=*) CHECKS="${arg#CHECKS=}" ;;
    TIER=*) TIER="${arg#TIER=}" ;;
    OUT=*)  OUT="${arg#OUT=}" ;;
    PROJECT=*) PROJECT="${arg#PROJECT=}" ;;
    SRC=*)  SRC="${arg#SRC=}" ;;
    DRY_RUN=*) DRY_RUN="${arg#DRY_RUN=}" ;;
    *) echo "Unknown argument: $arg" >&2; exit 1 ;;
  esac
done
case "$cmd" in
  bootstrap) bootstrap ;;
  tokens)    tokens ;;
  runner-token) runner_token ;;
  runner-token-ks) runner_token_ks ;;
  token-copy) token_copy "${BOT:?BOT required}" ;;
  migrate)   migrate "${PROJECT:?PROJECT required}" "${TIER:-auto}" ;;
  merge-style) merge_style_all "$REPO" ;;
  protect)   protect "${REPO:?REPO required}" "${TIER:?TIER required}" ;;
  *) sed -n '2,11p' "${BASH_SOURCE[0]}"; exit 1 ;;
esac
