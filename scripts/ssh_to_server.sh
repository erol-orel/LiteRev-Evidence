#!/bin/bash
# The SSH setup of the workflows that reach the production server (deploy.yml,
# server-command.yml): the deploy key, the server's host key, and one `Host literev` entry
# the later steps use (`ssh literev ...`), with the keepalives the deploy needs.
#
# The host key comes from DEPLOY_HOST_KEY (a secret or a variable of the environment: a public
# key, as `ssh-keyscan -t ed25519 <host>` prints it from a trusted machine, with or without its
# host field, one line per key). With it, a server that answers with another key is refused
# (StrictHostKeyChecking yes). Without it, the first key met is accepted, as the workflows did
# before (accept-new), with a warning that prints its fingerprint, to compare and set. A runner
# starts with no known_hosts, so accept-new verifies nothing, and the deploy then sends the
# production keys over that connection: the warning is repeated in the run's summary, and
# REQUIRE_HOST_KEY=1 (the variable DEPLOY_REQUIRE_HOST_KEY of the environment) turns the
# missing key into a failure before anything is sent. It is not the default yet because the
# repository cannot tell whether "production" holds DEPLOY_HOST_KEY today: a hard failure would
# stop every deploy (docs/ops-runbook.md, section 24).
#
# Inputs (environment): SSH_KEY, DEPLOY_HOST, DEPLOY_USER, HOST_KEY (optional),
# REQUIRE_HOST_KEY (optional, 1 to refuse without HOST_KEY), SSH_DIR (default ~/.ssh, for the
# tests). Prints no secret: the host name stays out of every line.
set -euo pipefail

: "${SSH_KEY:?SSH_KEY (secret DEPLOY_SSH_KEY) is empty}"
: "${DEPLOY_HOST:?DEPLOY_HOST is empty}"
: "${DEPLOY_USER:?DEPLOY_USER is empty}"
D="${SSH_DIR:-$HOME/.ssh}"
ALIAS="literev-prod"
KNOWN="$D/known_hosts_literev"

mkdir -p "$D"
chmod 700 "$D"
printf '%s\n' "$SSH_KEY" > "$D/deploy_key"
chmod 600 "$D/deploy_key"

: > "$KNOWN"
if [ -n "${HOST_KEY:-}" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line//$'\r'/}
    read -r a b c _ <<< "$line" || true
    case "$a" in
      ''|\#*) continue ;;
      ssh-*|ecdsa-*|sk-*) [ -n "$b" ] && printf '%s %s %s\n' "$ALIAS" "$a" "$b" >> "$KNOWN" ;;
      *) [ -n "$c" ] && printf '%s %s %s\n' "$ALIAS" "$b" "$c" >> "$KNOWN" ;;
    esac
  done <<< "$HOST_KEY"
  if ! [ -s "$KNOWN" ] || ! ssh-keygen -lf "$KNOWN" >/dev/null 2>&1; then
    echo "::error::DEPLOY_HOST_KEY holds no readable host key line (expected: ssh-ed25519 AAAA...)"
    exit 1
  fi
  checking=yes
  echo "Host key pinned from DEPLOY_HOST_KEY: $(ssh-keygen -lf "$KNOWN" | awk '{print $2, $NF}' | paste -sd ' ')"
else
  if [ "${REQUIRE_HOST_KEY:-}" = 1 ]; then
    echo "::error::DEPLOY_HOST_KEY is not set and DEPLOY_REQUIRE_HOST_KEY=1: the server's host key cannot be checked, so nothing is sent (docs/ops-runbook.md, section 24)."
    exit 1
  fi
  checking=accept-new
  seen=$(ssh-keyscan -T 10 -t ed25519 "$DEPLOY_HOST" 2>/dev/null | ssh-keygen -lf - 2>/dev/null \
    | awk '{print $2, $NF}' | paste -sd ' ' || true)
  echo "::warning::DEPLOY_HOST_KEY is not set: the server's host key is accepted on first sight. Key seen now: ${seen:-none read}. Compare it with the server's own (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub) and set DEPLOY_HOST_KEY to its public line (docs/ops-runbook.md, section 24)."
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    {
      echo "### The server's host key was not checked"
      echo ""
      echo "DEPLOY_HOST_KEY is not set in this environment: this run accepted whatever host key answered (key seen: ${seen:-none read}) and sent its secrets over that connection. Set DEPLOY_HOST_KEY, then DEPLOY_REQUIRE_HOST_KEY=1 (docs/ops-runbook.md, section 24)."
    } >> "$GITHUB_STEP_SUMMARY"
  fi
fi

cat > "$D/config" <<EOF
Host literev
  HostName $DEPLOY_HOST
  User $DEPLOY_USER
  IdentityFile $D/deploy_key
  IdentitiesOnly yes
  HostKeyAlias $ALIAS
  UserKnownHostsFile $KNOWN
  StrictHostKeyChecking $checking
  ConnectTimeout 15
  ServerAliveInterval 30
  ServerAliveCountMax 20
EOF
chmod 600 "$D/config"
echo "SSH ready: Host literev, StrictHostKeyChecking $checking"
