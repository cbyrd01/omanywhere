# How Omanywhere differs from Arch and Omarchy

This is every place the image or a running container differs from its two baselines:

- **Arch:** Arch Linux's official `archlinux:base` image, at the digest the Containerfile pins.
- **Omarchy:** a stock Omarchy install, the `omarchy` packages plus `omarchy-apply-system`.

Read with `pacman -Qkk`, `pacman -Qo`, `systemctl list-unit-files` and `diff` in the built image,
on 2026-11-24.

## The short version

- **Default apps.** New homes use Chromium. Google Chrome, Obsidian and Superwhisper
  are [optional installs](../README.md#default-apps).
- **One package of our own.** `omanywhere` adds only new files and drop-ins, and
  `pacman -Qkk omanywhere` finds none altered. None replaces a file another package owns.
- **Neovim.** The image omits the cached `hackerman.nvim` plugin and its entries
  in the default plugin list and lockfile. The Hackerman desktop theme remains available.
- **Pacman.** `/etc/pacman.conf` gets `DisableSandboxFilesystem`
  ([Packages](#packages)). pacman has no drop-in directory.
- **Everything else** that `pacman -Qkk` reports as changed (PAM, cups, ufw, plymouth, sddm,
  faillock, skel `.bashrc`, `/etc/passwd`) is changed by Omarchy's own `omarchy-apply-system`
  or first login, as on any Omarchy install.
- **Units Omarchy enables but a container can't run** are skipped by a drop-in
  (`ConditionVirtualization=!container`), so the same package runs unchanged on a real machine.
- The [optional wallpaper patch](#the-patched-image) changes two Omarchy shell
  files when you run `make image PATCHES=1`.
- **Workarounds** for upstream bugs, each meant to go once upstream fixes the cause (README
  rule 5):
  - pacman: `DisableSandboxFilesystem` ([Packages](#packages))
  - Omarchy: the empty snapper config and the deferred provisioning manifest ([Packages](#packages))
  - systemd: polkit's `SystemCallFilter` ([systemd](#systemd))
  - gliff: `GLIFF_VIDEO` and `GLIFF_CAPTURE` for sshd ([ssh](#ssh))
  - logind with no udev: `LIBSEAT_BACKEND=noop` ([Desktop session](#desktop-session-and-hyprland))

## Base image

| Change | From | Why |
|---|---|---|
| Arch's base image, pinned by digest and cosign-verified (`make verify-base`) | Arch | Official images only. Its date must not be after Omarchy's stable snapshot. |
| The final image is `FROM scratch` plus a copy of the built root, with `container=docker`, `STOPSIGNAL SIGRTMIN+3` and systemd as the command | Arch | systemd as PID 1, as systemd's container interface documents. No build layers ship. |
| A `HEALTHCHECK` that runs `/usr/lib/omanywhere/health` | Arch | `docker ps` shows when systemd, sshd or the desktop is down ([Health](usage.md#health)). |
| Arch's second `[options]` block (the `NoExtract` of docs, locales and man pages) removed, and every package reinstalled | Arch | The desktop gets the files Arch's image strips. |
| `/etc/pacman.d/gnupg` removed | Arch and Omarchy | No pacman master key shared by every container. Omarchy's first boot makes a new keyring. |
| `/etc/ssh/ssh_host_*` removed | Arch | No host keys baked in. Each state volume gets its own on first boot. |
| `/etc/machine-id` links to `/var/lib/omanywhere/machine-id` | Arch | The machine-id lives in the state volume and survives a recreate. |
| `/tmp` and `/var/tmp` emptied, `.pacnew` files for pacman.conf and the mirrorlist removed | Arch | Nothing machine-specific in the image. |

## Packages

| Change | From | Why |
|---|---|---|
| `omarchy` and its x86 defaults with Chromium in place of Google Chrome, omitting Obsidian and Superwhisper | Omarchy | Leave the three proprietary apps to the user. The build filters the output of `omarchy-pkg-defaults x86` without editing the package list. Reinstalling all upstream defaults can bring them back. |
| `omarchy-nvim` without the cached `hackerman.nvim` checkout | Omarchy | The plugin has no license statement in the packaged revision. The build removes its Git checkout and edits `all-themes.lua` and `lazy-lock.json` in both config templates. Expect these differences in `pacman -Qkk omarchy-nvim`. A package update can restore the templates and cache. Existing home volumes are left alone. |
| Arch packages come from Omarchy's stable mirror, as on Omarchy, and the build fails if any package is newer than its repository | Arch | The base image must match Omarchy's snapshot, which can lag Arch (Hyprland, for one). |
| Omarchy's signing key imported from `image/keys/`, checked by sha256 and fingerprint | Arch | `SigLevel` stays `Required DatabaseOptional`. |
| `DisableSandboxFilesystem` added to `/etc/pacman.conf`, and put back by a hook in the owner's `~/.config/omarchy/hooks/pre-refresh-pacman.d/` when `omarchy-refresh-pacman` or `omarchy-channel-set` rewrite the file | Omarchy | **Workaround.** pacman's download sandbox applies Landlock before it sets `no_new_privs`, which the kernel refuses to root without `CAP_SYS_ADMIN`. Arch's official image sets the same line. Signature checks are unaffected. The owner may remove the hook. |
| `mesa`, `vulkan-radeon`, `vulkan-intel`, `intel-media-driver`, `libva-mesa-driver`, `libva-nvidia-driver`, `vulkan-icd-loader` | Omarchy | Omarchy picks these per detected GPU. The image doesn't know the host's GPU, so it has all of them. |
| No `nvidia-utils` or NVIDIA kernel modules | Omarchy | The NVIDIA userspace comes from the host through CDI, matching the host's kernel module. |
| No kernel. Omarchy's boot stack (`limine`, `snapper`) is installed but its units are skipped | Omarchy | The container runs on the host's kernel. |
| An empty `/etc/snapper/configs/root` during the build | Omarchy | **Workaround.** Omarchy's `snapper.sh` aborts `omarchy-apply-system` on a root that isn't btrfs. Omarchy then installs its own file over it, so the shipped file is stock. |
| Omarchy's image manifest set to defer provisioning, with an empty hardware queue | Omarchy | **Workaround.** A container has no hardware to set up. First boot only makes the pacman keyring. A container image target in Omarchy would replace this. |

## systemd

Every drop-in below comes from the `omanywhere` package.

Skipped in a container (`ConditionVirtualization=!container`), unchanged elsewhere:

| Unit | Why |
|---|---|
| `bluetooth` | The host owns the radios. |
| `docker.service`, `docker.socket` | Docker can't run in an unprivileged container. |
| `greetd` (Omarchy 4.6 on), `sddm` (before) | `omanywhere-session` starts the desktop instead. greetd's start waits for a DRM driver to take over and never ends; sddm would wait for a seat it can't see. |
| `limine-snapper-sync`, `snapper-cleanup` (service and timer) | No boot menu, and the root is overlayfs. |
| `linux-modules-cleanup` | No kernel in the image. |
| `power-profiles-daemon`, `upower` | The host manages power. upower's sandbox also needs a user namespace. |
| `rtkit-daemon` (Omarchy 4.6 on) | Realtime scheduling needs `CAP_SYS_NICE`, which Docker's default capabilities leave out. Its clients run without realtime priority. |
| `systemd-oomd` (service and socket) | The host's OOM killer covers the container. |
| `systemd-resolved` (service and sockets) | Docker supplies `/etc/resolv.conf`. |
| `ufw` | The host's firewall governs, and netfilter needs `NET_ADMIN`. |
| `xdg-document-portal` (user unit) | Its FUSE mount needs `/dev/fuse` and `CAP_SYS_ADMIN`. |

Changed or added:

| Change | From | Why |
|---|---|---|
| polkit gets `SystemCallFilter=~capset` | Arch | **Workaround** for systemd#34565: a unit with `User=` and a syscall filter fails without `CAP_SYS_ADMIN`, so polkit wouldn't start. The line only tightens polkit's filter. |
| man-db gets `SystemCallFilter=~capset` | Arch | **Workaround** for systemd#34565, as for polkit: the daily man page index rebuild would fail, leaving systemd degraded and the container unhealthy a day after it starts. The line only tightens man-db's filter. |
| journald forwards warnings and errors to the console (`ForwardToConsole=yes`, `MaxLevelConsole=warning`) | Arch | The console is `docker logs`, so failures show there without the desktop's info noise. The session unit logs at warning, and the owner script marks its warnings and failures, so theirs show too. |
| sshd requires and starts after `omanywhere-owner` | Arch | ssh starts once the owner exists. |
| `sshdgenkeys` makes one ed25519 key in `/var/lib/omanywhere/ssh` | Arch | The host key lives in the state volume. |
| `omanywhere-owner.service` | new | Makes the owner account each boot (see [Accounts](#accounts-sudo-and-polkit)). |
| `omanywhere-session.service` | new, in the display manager's place | The desktop: Hyprland under uwsm, in a logind session on seat0. `Restart=always`, at most 5 starts a minute. Each start restarts a running sshd so new logins get the card's gliff settings. |
| A preset enables those two units and sshd | Arch | Arch packages don't enable their units. |
| tmpfiles makes `/var/lib/omanywhere` and an empty machine-id | Arch | A state volume can start empty. |

## Accounts, sudo and polkit

| Change | From | Why |
|---|---|---|
| The owner account (`omarchy`, uid 1000 by default) is made each boot from the container's inputs, with its home in a volume | Omarchy | There's no installer in an image. |
| `omarchy-provision-user --first-install` runs as the owner the first time a home volume is used | Omarchy | It's Omarchy's own user setup, which its installer runs. |
| The owner unit sets the five browser MIME handlers to `chromium.desktop` after first install | Omarchy | Omarchy 4.6.3 sets them to Chrome even when it's absent. Hyprland still routes links through Omarchy's launcher. Later boots keep the user's choice. |
| The owner's groups: `wheel`, the groups Omarchy records, less `docker`, and `input` only when a package needs it | Omarchy | No Docker socket in the container. |
| Each DRM node runc made in the container's `/dev` moves to the image's `video` (card) or `render` (renderD) group, and the owner joins those | Omarchy | Hyprland opens the card through the owner's groups, with no logind device handoff. The node's host gid could be any group here, such as `empower`. |
| `/etc/sudoers.d/00-omanywhere-wheel`: `%wheel ALL=(ALL:ALL) ALL` | Omarchy | Omarchy's installer writes its own copy. Sorting first keeps Omarchy's narrower `NOPASSWD` rules in force. |
| The password is optional, and comes only from a secret file, `/run/secrets/OMANYWHERE_PASSWORD` or `/run/secrets/password`. With none, the account is locked | Omarchy | A password in the environment shows in `docker inspect`. `omanywhere up` makes none unless asked (`--password`). |
| With no password, `/etc/sudoers.d/90-omanywhere-nopasswd` (`USER ALL=(ALL:ALL) NOPASSWD: ALL`) and `/etc/polkit-1/rules.d/49-omanywhere-nopasswd.rules` (the owner is always authorized). With a password, each boot removes both | Omarchy | A prompt for a password that doesn't exist is a dead end, for sudo and for the pkexec that Omarchy uses for DNS, locale and more. |
| `TZ` sets the timezone through `systemd-firstboot` | Arch | Opt-in. |

## ssh

| Change | From | Why |
|---|---|---|
| `/etc/ssh/sshd_config.d/10-omanywhere.conf`: keys only, never root. It includes `/run/omanywhere/sshd/password.conf` before its own lines | Arch | ssh is the only way in. sshd allows passwords by default, and keeps the first value it reads, so this file sorts first. |
| `/run/omanywhere/sshd/password.conf` (`AllowUsers` the owner, `PasswordAuthentication yes`, `AuthenticationMethods password`), written each boot only when there is a password and no key, and removed otherwise | Arch | A password-only desktop (`up --password` with no key). It sits first because sshd keeps the first value it reads. With any key, ssh stays keys only, and root never logs in. |
| `AuthorizedKeysFile` adds `/run/omanywhere/authorized_keys/%u`, rewritten each boot from the container's keys | Arch | The container's keys sit beside the owner's own file. |
| `HostKey /var/lib/omanywhere/ssh/ssh_host_ed25519_key` | Arch | The host key survives a recreate. |
| `Include /run/omanywhere/sshd/*.conf`, which sets `GLIFF_VIDEO` and `GLIFF_CAPTURE` for the card in use | Arch | **Workaround.** gliff-server's default `--video gpu` errors on a card with no render node instead of falling back to the CPU. |

## Desktop session and Hyprland

| Change | From | Why |
|---|---|---|
| `omanywhere-session` picks a DRM card: a real GPU first, else a vkms card no other process holds | Omarchy | Hyprland needs a DRM card even with no monitor. |
| It refuses a GPU no display server is DRM master of, unless `OMANYWHERE_DRM_MASTER=allow` | Omarchy | Taking master would blank the host's outputs ([DRM master](usage.md#drm-master)). |
| `AQ_DRM_DEVICES` names that card. `LIBGL_ALWAYS_SOFTWARE=1` when no render node is usable | Omarchy | Hyprland would open every card. Mesa needs a render node for GPU GL. |
| `LIBSEAT_BACKEND=noop` | Omarchy | **Workaround.** With no udev in the container, logind's `TakeDevice` answers `ENODEV`. |
| `HYPRLAND_CONFIG` points at `/usr/share/omanywhere/hypr/hyprland.lua`, which loads the owner's `~/.config/hypr/hyprland.lua` and then the container's rules | Omarchy | The owner's and Omarchy's files stay unedited. |
| On a GPU, the container's rules turn off every connector of the card and draw on a headless output. They read the card's connectors from sysfs at each config load. A `monitor.added` handler turns off an output that appears later, matched by connector type and number, after its first modeset | Omarchy | Those connectors are the host's monitors. A reload clears Hyprland's rules, so the connectors are read again. |
| With no password, `.idle.lock` is set to `0` in the owner's `~/.config/omarchy/shell.json` at each boot, and logged when it changes. A marker, `~/.local/state/omanywhere/idle-lock-off`, records it, so a later boot with a password deletes the line again (unless the owner changed it) | Omarchy | Omarchy's shell locks the screen after `idle.lock` seconds (300 by default), and with no password nothing can unlock it. The owner may change the value back. The screensaver and the file's other settings are unchanged, and the file is left alone when there is a password. |
| No udev, input devices or `uinput`, which a container doesn't get | Omarchy | gliff sends input through Wayland. |

## Run flags

[The run flags](usage.md#the-run-flags) explains each flag. Compared with a plain `docker run`:

- systemd gets a console (`--tty`), a private cgroup namespace whose subtree it can write, and
  tmpfs at `/run`, `/run/lock`, `/tmp` and a root-only `/run/secrets`.
- The seccomp profile is Docker's default plus namespaces for Chromium's sandbox, less
  netfilter netlink sockets and the i386 `socketcall` ([seccomp and namespaces](usage.md#seccomp-and-namespaces)).
- `up` adds the volumes, the secrets, one GPU, the ssh port and the opt-ins.
- Never used: `--privileged`, `--cap-add`, host networking or cgroups, or a restart policy.

## The patched image

Only in `make image PATCHES=1`: upstream fixes Omarchy hasn't released yet
([patches/README.md](../patches/README.md)).

| Change | From | Why |
|---|---|---|
| `/usr/share/omarchy/shell/Ui/BackgroundMedia.qml` and `shell/plugins/background/Background.qml` edited in place: `retainWhileLoading` on the desktop background (omacom/omarchy#14084, in part) | Omarchy | The wallpaper goes black for about 0.2 s on each change of size or scale. `pacman -Qkk omarchy` lists both files as modified. |
| `/usr/share/omanywhere/patches`, a copy of `patches/` | Omanywhere | What the image carries, for `bin/omanywhere status` and `tests/boot.sh`. |
