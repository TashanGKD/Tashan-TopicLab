#!/usr/bin/env bash
# Run from the TopicLab root. Only the locked private gitlinks use SSH.
set -euo pipefail
umask 077
mode=${1:-backend}
case "$mode" in backend|skills) ;; *) echo "Expected backend or skills" >&2; exit 2 ;; esac
: "${RESONNET_DEPLOY_KEY_B64:?Resonnet read access required; use a trusted workflow}"
if [[ $mode == skills ]]; then
  : "${RESEARCH_DREAM_DEPLOY_KEY_B64:?Research-Dream read access required}"
fi

# Do not pass either encoded key to git, SSH, or the public skill checkouts.
export -n RESONNET_DEPLOY_KEY_B64 RESEARCH_DREAM_DEPLOY_KEY_B64
keydir=$(mktemp -d)
trap 'rm -rf -- "$keydir"' EXIT
# GitHub's published Ed25519 host key, also available at https://api.github.com/meta
echo 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' > "$keydir/known_hosts"

checkout_private() {
  local parent=$1 path=$2 repo=$3 key_var=$4
  local url="https://github.com/TashanGKD/$repo.git"
  local expected
  expected=$(git -C "$parent" rev-parse "HEAD:$path")
  [[ $(git -C "$parent" config -f .gitmodules --get "submodule.$path.url") == "$url" ]] || {
    echo "Unexpected submodule URL for $path" >&2
    exit 1
  }
  printf '%s' "${!key_var}" | base64 --decode > "$keydir/key"
  git -C "$parent" submodule sync -- "$path"
  GIT_SSH_COMMAND="ssh -F /dev/null -i '$keydir/key' -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o StrictHostKeyChecking=yes -o UserKnownHostsFile='$keydir/known_hosts'" \
    git -C "$parent" -c "url.git@github.com:TashanGKD/$repo.git.insteadOf=$url" \
      submodule update --init --checkout -- "$path"
  rm -f -- "$keydir/key"
  test "$(git -C "$parent/$path" rev-parse HEAD)" = "$expected"
  echo "$repo checked out at $expected"
}

checkout_private . backend Resonnet RESONNET_DEPLOY_KEY_B64
if [[ $mode == skills ]]; then
  skills=libs/assignable_skills/_submodules
  checkout_private backend "$skills/research-dream" Research-Dream RESEARCH_DREAM_DEPLOY_KEY_B64
  git -C backend -c url.https://github.com/.insteadOf=git@github.com: \
    submodule update --init --recursive -- "$skills/ai-research" "$skills/anthropics" "$skills/claude-scientific"
fi
