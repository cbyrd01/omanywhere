#!/bin/bash
# Exercise signature failures, exact pulls and reuse without a network or registry.
set -euo pipefail
unset OMANYWHERE_IMAGE
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export OMANYWHERE_CONFIG_DIR=$tmp
# shellcheck source=bin/omanywhere
source "$(dirname "$0")/../bin/omanywhere"
set_name trial
mkdir "$config"
tag=v4.6.3-r2
good=sha256:$(printf '%064d' 1)
pinned=ghcr.io/cbyrd01/omanywhere@$good
curl() {
  echo curl >>"$tmp/events"
  [[ ${!#} == "https://github.com/cbyrd01/omanywhere/releases/download/$tag/image.digest" ]] || return 1
  echo "${answer:-$good}"
}
cosign() {
  echo verify >>"$tmp/events"
  [[ $* == "verify --certificate-identity https://github.com/cbyrd01/omanywhere/.github/workflows/release.yml@refs/heads/main --certificate-oidc-issuer https://token.actions.githubusercontent.com -a version=$tag $pinned" && -z ${bad:-} ]]
}
# shellcheck disable=SC2032 # These test paths never invoke timeout.
docker() {
  case "$*" in
    "image inspect $pinned") [[ -e $tmp/cached ]] ;;
    "pull $pinned") echo pull >>"$tmp/events"; touch "$tmp/cached" ;;
    "image inspect custom") return 0 ;;
    *) echo "unexpected docker call $*" >>"$tmp/events"; return 1 ;;
  esac
}
reject() {
  if ( "$@" ) >/dev/null 2>&1; then echo "unexpected success: $*" >&2; exit 1; fi
}
reject cmd_up trial --release latest
reject cmd_up trial --release v4.6.3-r0
reject cmd_up trial --release ../bad
OMANYWHERE_IMAGE=local reject cmd_up trial --release "$tag"
answer=broken reject select_image "$tag"
bad=1 reject select_image "$tag"
[[ $(cat "$tmp/events") == $'curl\ncurl\nverify' ]]
: >"$tmp/events"
select_image "$tag"
[[ $image == "$pinned" && $(cat "$tmp/events") == $'curl\nverify\npull' ]]
save_settings
: >"$tmp/events"
load_settings
select_image ''
[[ $image == "$pinned" && $release == "$tag" && $digest == "$good" ]]
container_state() { echo running; }
cmd_up trial --release "$tag"
reject cmd_up trial --release v4.6.3-r3
container_state() { echo exited; }
volume_dir() { return 1; }
out=$(cmd_status trial)
[[ $out == *"$tag"* && $out == *"$good"* && ! -s $tmp/events ]]
image=custom OMANYWHERE_IMAGE=custom
select_image ''
[[ -z $release$digest ]]
printf 'release=%s\ndigest=invalid\n' "$tag" >"$settings"
reject load_settings
echo 'release launcher test passed'
