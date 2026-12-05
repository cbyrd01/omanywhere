#!/bin/bash
# Desktop test: omanywhere-session.service runs Omarchy's Hyprland for the
# owner under uwsm, headless, on the DRM card the container is given, and never
# turns on a connector that belongs to the host.
#
# Usage: tests/desktop.sh (IMAGE defaults to omanywhere:dev).
#
# OMANYWHERE_TEST_DEVICES (required) holds extra docker run arguments, split
# on whitespace, that give the container its DRM card, so one test covers
# every leg:
#   --device nvidia.com/gpu=all  an NVIDIA GPU through CDI (the host needs
#                              nvidia-container-toolkit and its spec in
#                              /var/run/cdi); safe on a desktop host, whose
#                              display server holds DRM master and whose
#                              displays the test checks are never turned on
#   --device /dev/dri/cardN    in a KVM guest (tests/vm/guest), never on a
#                              desktop host: a vkms card, the CPU-only leg, or
#                              QEMU's bochs-display, a GPU nobody is master of
#                              (with -e OMANYWHERE_DRM_MASTER=allow to take it)
# The leg with no device is tests/boot.sh's.
#
# On a patched image (make image PATCHES=1), the wallpaper also stays on screen
# while an output changes size or scale (patches/omarchy).
#
# OMANYWHERE_TEST_EXPECT_SKIP, when set, is part of the line the session must
# skip with: the test checks that it was skipped and said so, and stops.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=tests/lib.sh
source "$here/lib.sh"

name=omanywhere-test-desktop-$$
tmp=$(mktemp -d)
trap 'cleanup "$name"; rm -rf "$tmp"' EXIT

docker image inspect "$IMAGE" >/dev/null 2>&1 || fail "image $IMAGE not found (run make image)"

read -ra devices <<<"${OMANYWHERE_TEST_DEVICES:-}"
((${#devices[@]})) || fail "OMANYWHERE_TEST_DEVICES is not set: give the container a DRM card (the no-device leg is tests/boot.sh)"
user=omarchy
uid=1000

# as_owner CMD...: run CMD in the container as the owner, with the session's
# runtime directory, where Hyprland's and Wayland's sockets are.
as_owner() {
  cexec "$name" runuser -u "$user" -- env XDG_RUNTIME_DIR="/run/user/$uid" "$@"
}

# physical_connectors: the connectors, as Hyprland names them, of every DRM
# card the container can see in sysfs (the host's, all of them) that is not
# virtual: vkms is a platform driver up to Linux 6.14 and a faux device after.
# None may ever be an enabled monitor of the container's Hyprland.
physical_connectors() {
  # shellcheck disable=SC2016 # the script runs, and expands, in the container
  cexec "$name" bash -c '
    shopt -s nullglob
    for connector in /sys/class/drm/card*-*; do
      card=${connector##*/}
      card=${card%%-*}
      driver=$(basename "$(readlink -f "/sys/class/drm/$card/device/driver")")
      bus=$(basename "$(readlink -f "/sys/class/drm/$card/device/subsystem")")
      [[ $driver == vkms || $bus == faux ]] && continue
      echo "${connector##*/"$card"-}"
    done'
}

# hyprctl ARGS...: hyprctl as the owner, on the session's Hyprland. Outside
# the session HYPRLAND_INSTANCE_SIGNATURE isn't set, and hyprctl then needs
# --instance (0: the first in hyprctl instances, the only one here).
hyprctl() {
  as_owner hyprctl --instance 0 "$@"
}

# hypr_json QUERY FILTER: hyprctl -j QUERY as the owner, through jq FILTER.
# QUERY is split into words ('monitors all').
hypr_json() {
  # shellcheck disable=SC2016 # the script expands its own $1 and $2
  as_owner bash -c 'hyprctl --instance 0 -j $1 | jq -r "$2"' bash "$1" "$2"
}

# check_no_physical WHEN: Hyprland's enabled monitors include no physical
# connector.
check_no_physical() {
  local monitors physical enabled_physical
  monitors=$(hypr_json monitors '.[].name') || fail "hyprctl -j monitors failed ($1)"
  physical=$(physical_connectors | sort)
  enabled_physical=$(comm -12 <(sort <<<"$monitors") <(echo "$physical") | sed '/^$/d')
  [[ -z $enabled_physical ]] || fail "SAFETY: the container's Hyprland enabled a physical connector: ${enabled_physical//$'\n'/ }"
  pass "$1: no physical connector enabled (monitors: ${monitors//$'\n'/ }; physical, all off: ${physical//$'\n'/ })"
}

test_key "$tmp"
start_container "$name" -e OMANYWHERE_AUTHORIZED_KEYS="$(cat "$tmp/id_ed25519.pub")" "${devices[@]}"
wait_running "$name" 120 >/dev/null || fail "systemd did not finish booting"
wait_settled "$name" 60 || fail "systemd still had jobs queued 60 s after boot"
cexec "$name" systemctl is-active --quiet omanywhere-owner.service || fail "omanywhere-owner.service is not active"

cards=$(cexec "$name" bash -c 'shopt -s nullglob; echo /dev/dri/card*')
[[ -n $cards ]] || fail "no DRM card in the container with: ${devices[*]}"

# --- A skip the leg expects: skipped, not failed, and said in the journal and
# in docker logs.
if [[ -n ${OMANYWHERE_TEST_EXPECT_SKIP:-} ]]; then
  session=$(cexec "$name" systemctl show -P ActiveState,Result omanywhere-session.service | paste -sd ' ')
  [[ $session == "inactive exec-condition" ]] ||
    fail "omanywhere-session.service is '$session', not 'inactive exec-condition' (skipped)"
  cexec "$name" journalctl -b -u omanywhere-session.service --no-pager | grep -F "$OMANYWHERE_TEST_EXPECT_SKIP" >/dev/null ||
    fail "the journal does not say: $OMANYWHERE_TEST_EXPECT_SKIP"
  docker logs "$name" 2>&1 | grep -F "$OMANYWHERE_TEST_EXPECT_SKIP" >/dev/null || fail "docker logs does not say: $OMANYWHERE_TEST_EXPECT_SKIP"
  pass "omanywhere-session.service skipped on $cards, and the journal and docker logs say: $OMANYWHERE_TEST_EXPECT_SKIP"
  out=$(cexec "$name" /usr/lib/omanywhere/health) && fail "the healthcheck passed with the desktop skipped on a card: $out"
  [[ $out == "the desktop is inactive" ]] || fail "the healthcheck said, with the desktop skipped: $out"
  pass "healthcheck fails: the container has a card and no desktop"
  check_failed "$name" "$here/allowed-failed.txt"
  echo "desktop test passed ($cards: skipped as expected)"
  exit 0
fi
pass "DRM card(s) in the container: $cards"

# --- A card: the owner can open the DRM nodes through their own groups,
# whatever PID 1's groups are.
owner_gids=" $(cexec "$name" id -G "$user") "
for node in $(cexec "$name" bash -c 'shopt -s nullglob; echo /dev/dri/card* /dev/dri/renderD*'); do
  read -r gid group mode < <(cexec "$name" stat -c '%g %G %a' "$node")
  if ((gid == 0)); then
    (((8#$mode & 8#006) == 8#006)) || fail "$node is in root's group with mode $mode, so $user can't open it"
    continue
  fi
  [[ $owner_gids == *" $gid "* ]] || fail "$user is not in gid $gid, the group of $node (groups:$owner_gids)"
  want=video
  [[ $node == */renderD* ]] && want=render
  [[ $group == "$want" ]] || fail "$node is in group $group, not the container's $want group"
done
pass "$user can open every DRM node: in its group, or the node is world read-write (gids:$owner_gids)"

# Hyprland answers as the owner within 60 s with at least one monitor, and
# never with a physical connector.
for ((i = 0; i < 120; i++)); do
  count=$(hypr_json monitors length 2>/dev/null) || count=0
  ((count > 0)) && break
  sleep 0.5
done
if ((count == 0)); then
  cexec "$name" systemctl status --no-pager --lines 30 omanywhere-session.service >&2 || true
  cexec "$name" journalctl -b --no-pager -n 60 _UID="$uid" >&2 || true
  echo "--- Hyprland's output" >&2
  cexec "$name" journalctl -b --no-pager -n 80 _UID="$uid" SYSLOG_IDENTIFIER=uwsm_hyprland.desktop >&2 || true
  fail "hyprctl -j monitors listed no monitor as $user within 60 s"
fi
pass "hyprctl -j monitors as $user: $count monitor(s) after $((i / 2)) s"
check_no_physical "at start"
cexec "$name" systemctl is-active --quiet omanywhere-session.service || fail "omanywhere-session.service is not active"

# What Hyprland renders with. When the owner can open a render node, the
# renderer must be hardware: a software one (llvmpipe, softpipe, lavapipe)
# there means the GPU is unused and the desktop is slow. The test asks the
# question the session's start asks, as the owner (any renderD* it can open;
# that is what decides LIBGL_ALWAYS_SOFTWARE), so it checks the outcome and
# doesn't depend on files the session writes. With none (vkms, bochs-display)
# the renderer is only reported: what Mesa falls back to isn't ours to assert.
log=$(cexec "$name" bash -c "cat /run/user/$uid/hypr/*/hyprland.log" 2>/dev/null | sed 's/\x1b\[[0-9;]*m//g') || log=
renderers=$(grep -E '\]: Renderer:' <<<"$log" | sed 's/^.*\] *: //' | sort -u) || renderers=
grep -E 'Starting backend for' <<<"$log" | sed 's/^.*\] *: //' | sort -u | sed 's/^/info: /' || true
# shellcheck disable=SC2016 # the script runs, and expands, in the container
render=$(as_owner bash -c 'for n in /dev/dri/renderD*; do [[ -r $n && -w $n ]] && { echo "$n"; exit 0; }; done; exit 1') || render=
if [[ -n $render ]]; then
  [[ -n $renderers ]] || fail "Hyprland's log has no 'Renderer:' line, so it can't be shown to use the GPU (render node $render)"
  if grep -qiE 'llvmpipe|softpipe|lavapipe' <<<"$renderers"; then
    echo "--- Hyprland's log lines about the backend and renderer" >&2
    grep -iE 'Starting backend|Creating CDRMRenderer|Renderer:|llvmpipe|softpipe|lavapipe' <<<"$log" | cut -c1-200 | head -20 >&2 || true
    fail "the owner can open the render node $render, but Hyprland renders in software: ${renderers//$'\n'/; }"
  fi
  pass "Hyprland renders on the GPU (render node $render): ${renderers//$'\n'/; }"
else
  [[ -z $renderers ]] || printf 'info: %s\n' "${renderers//$'\n'/; }"
  echo "info: no render node the owner can open: renderer not asserted"
fi

# A screenshot that isn't one flat colour: Omarchy's wallpaper or bar drew.
display=$(cexec "$name" bash -c "cd /run/user/$uid && ls wayland-[0-9]*" 2>/dev/null | grep -v lock | head -1) ||
  fail "no Wayland socket in /run/user/$uid"
for ((i = 0; i < 60; i++)); do
  colours=0
  if as_owner WAYLAND_DISPLAY="$display" grim /tmp/s.png 2>/dev/null; then
    colours=$(cexec "$name" magick /tmp/s.png -format %k info:)
  fi
  ((colours > 1)) && break
  sleep 1
done
((colours > 1)) || fail "grim's screenshot is one flat colour (or grim failed) after 60 s"
size=$(cexec "$name" magick /tmp/s.png -format '%wx%h' info:)
pass "grim: a ${size} PNG with $colours colours"

# A named headless output, the kind gliff makes for its client (gliff-N),
# stays on: the rules turn off host connectors only.
hyprctl output create headless gliff-test >/dev/null || fail "hyprctl output create headless gliff-test failed"
for ((i = 0; i < 20; i++)); do
  state=$(hypr_json 'monitors all' '.[] | select(.name == "gliff-test") | .disabled')
  [[ -n $state ]] && break
  sleep 0.5
done
[[ $state == false ]] || fail "the named headless output gliff-test is ${state:+disabled}${state:-missing} after it was made"
pass "a named headless output, gliff-test, stays on"

# Reloading keeps the container's monitor rules: the physical connectors stay
# off, and the desktop keeps a monitor. hyprctl reload answers ok once Hyprland
# has read the config again, but the monitor rules take effect at the next
# frame, so a screenshot, which waits for a frame, comes before the checks.
# (Waiting for configreloaded on the event socket instead raced: Hyprland
# only sends events to a client it has accepted, and a just-connected one may
# not be yet.)
[[ $(hyprctl reload) == ok ]] || fail "hyprctl reload failed"
as_owner WAYLAND_DISPLAY="$display" timeout 10 grim /tmp/s.png ||
  fail "grim failed, or got no frame in 10 s, after hyprctl reload"
count=$(hypr_json monitors length)
((count > 0)) || fail "no monitor after hyprctl reload"
check_no_physical "after hyprctl reload"
[[ $(hypr_json 'monitors all' '.[] | select(.name == "gliff-test") | .disabled') == false ]] ||
  fail "the named headless output gliff-test is off (or gone) after hyprctl reload"
hyprctl output remove gliff-test >/dev/null || fail "hyprctl output remove gliff-test failed"
errors=$(hypr_json configerrors '.[]' | sed '/^$/d') || fail "hyprctl -j configerrors failed"
[[ -z $errors ]] || fail "Hyprland reports config errors: $errors"
pass "hyprctl reload: $count monitor(s), gliff-test still on, no config errors"

# The wallpaper stays on screen while an output changes size or scale
# (patches/omarchy, omacom/omarchy#14084): a headless output switches between
# two modes 8 times, and grim samples it about every 70 ms for 2 s after each
# switch. No sample may be dark, under a tenth of the output's brightness
# before the first switch. Only on a patched image: a stock one goes dark for
# about 0.2 s after every switch in some boots, and after none in others.
if cexec "$name" test -d /usr/share/omanywhere/patches/omarchy; then
  # shellcheck disable=SC2016 # the script runs, and expands, in the container
  out=$(docker exec -i -u "$user" -e XDG_RUNTIME_DIR="/run/user/$uid" -e WAYLAND_DISPLAY="$display" "$name" bash -s <<'EOF'
hypr() { hyprctl --instance 0 "$@"; }
mode() {
  hypr eval "hl.monitor({ output = \"wallpaper-test\", mode = \"$1@60\", position = \"auto\", scale = $2 })" >/dev/null
}
brightness() {
  grim -o wallpaper-test -s 0.03 -t ppm - 2>/dev/null |
    magick - -colorspace gray -format '%[fx:mean]' info: 2>/dev/null
}
hypr output create headless wallpaper-test >/dev/null || exit 1
mode 1600x1000 2
sleep 8
base=$(brightness)
echo "base ${base:-none}"
for ((i = 1; i <= 8; i++)); do
  if ((i % 2)); then mode 1600x972 1.25; else mode 1600x1000 2; fi
  dark=0
  for ((s = 0; s < 30; s++)); do
    awk -v v="$(brightness)" -v b="${base:-0}" 'BEGIN { exit !(v == "" || v < b / 10) }' && ((++dark))
  done
  echo "switch $i dark $dark"
done
hypr output remove wallpaper-test >/dev/null
EOF
  ) || fail "the wallpaper check could not run: $out"
  base=$(sed -n 's/^base //p' <<<"$out")
  awk -v b="$base" 'BEGIN { exit !(b + 0 > 0.05) }' ||
    fail "the new output showed no wallpaper before the switches (brightness ${base:-none})"
  dark=$(awk '/^switch/ { n += $4 } END { print n + 0 }' <<<"$out")
  ((dark == 0)) ||
    fail "the output went dark in $dark of 240 samples after switches of size or scale: $(grep '^switch' <<<"$out" | paste -sd ' ')"
  pass "the wallpaper stayed on screen through 8 switches of size and scale (240 samples, brightness $base)"
else
  echo "skipped: the wallpaper check, which needs a patched image (patches/omarchy)"
fi

# The owner's user manager has no failed unit (package/omanywhere/
# container-units skips the user units that can't work here), and the system
# none beyond the allowed ones.
cexec "$name" timeout 60 bash -c "until [[ -z \$(systemctl --user -M $user@ list-jobs --no-legend 2>/dev/null) ]]; do sleep 1; done" || true
failed=$(cexec "$name" systemctl --user -M "$user@" list-units --all --plain --no-legend --full --state=failed,auto-restart |
  awk '{ print $1 }')
[[ -z $failed ]] || fail "user units of $user failed: ${failed//$'\n'/ }"
pass "no failed user units"
check_failed "$name" "$here/allowed-failed.txt"
check_no_physical "at the end"
out=$(cexec "$name" /usr/lib/omanywhere/health) || fail "the healthcheck failed with the desktop up: $out"
[[ $out == ok ]] || fail "the healthcheck said, with the desktop up: $out"
pass "healthcheck passes"

# The desktop shuts down cleanly with the container, before docker's SIGKILL.
start=$(date +%s%N)
docker stop -t 10 "$name" >/dev/null
elapsed_ms=$((($(date +%s%N) - start) / 1000000))
exit_code=$(docker inspect -f '{{.State.ExitCode}}' "$name")
((elapsed_ms < 10000)) || fail "docker stop with the desktop running took ${elapsed_ms} ms"
((exit_code != 137)) || fail "the container was killed (exit 137), not shut down"
pass "docker stop with the desktop running took ${elapsed_ms} ms (exit code $exit_code)"

echo "desktop test passed ($cards)"
