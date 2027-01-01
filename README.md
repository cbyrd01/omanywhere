# Omanywhere

Omanywhere runs an [Omarchy](https://omarchy.org) desktop in a Docker container. You
can try Omarchy on a Linux machine you already have, keep a separate desktop for testing,
or run several desktops on a home server and share one GPU between them.

You connect over SSH with [Gliff](https://github.com/omacom/gliff), which comes with Omarchy,
or [Glifftop](https://github.com/cbyrd01/glifftop) on a Mac. The host doesn't need a monitor
or even a GPU. The image uses Omarchy's packages with a few [changes to the default apps](#default-apps).

## Quick start

You can start a desktop from a [prebuilt image](https://github.com/cbyrd01/omanywhere/releases/latest).
On the Linux x86-64 host, you'll need Docker 29 or newer, curl,
[Cosign 3](docs/usage.md#using-a-published-image) and a key in your SSH agent.
Allow about 12 GB for the desktop. Omanywhere is experimental.

The commands below assume a [supported GPU](docs/usage.md#cpu-and-gpu-hosts).
For a CPU-only server or a different SSH key, see [other hosts and SSH keys](#other-hosts-and-ssh-keys).

### Install and start a desktop

```sh
curl -fsSL https://github.com/cbyrd01/omanywhere/releases/latest/download/run | bash
```

This runs a script from GitHub as your user. It installs the launcher at
`~/.local/bin/omanywhere` and starts a desktop named `desk`. It leaves your shell
configuration alone. See [SECURITY.md](SECURITY.md#verify-the-launcher) for how to
verify the launcher before running it.

### Clone and run

```sh
git clone https://github.com/cbyrd01/omanywhere.git && cd omanywhere && bin/omanywhere up desk
```

If you already downloaded the repo, run `bin/omanywhere up desk` in its directory.
Both methods use a local `omanywhere:dev` build if you have one. Otherwise, the
launcher verifies and downloads the [matching desktop](docs/usage.md#using-a-published-image).

### Connect

When the `desktop` line says `running`, print the SSH settings on the Linux host.
If it says `skipped`, see [Troubleshooting](#troubleshooting). By default, the
desktop uses [passwordless sudo](#security) and the idle lock is off.

```sh
omanywhere ssh-config desk
```

Use `~/.local/bin/omanywhere` if it isn't on your PATH, or `bin/omanywhere` in a checkout.

Copy the block into `~/.ssh/config` on the machine you'll connect from. If that's a
different machine, add `ProxyJump you@your-server` inside the block, using your usual SSH
login for the Linux host. The container listens on the host's `127.0.0.1` by default, so
you can [connect through the host](docs/usage.md#ssh) without opening another port.

- With Gliff, run `gliff --headless omanywhere-desk` to open the desktop in a window.
- In Glifftop, connect to `omanywhere-desk` and choose **Virtual Screen**.

## Advanced installation

### Build from source

With Git, `make` and about 30 GB free, you can build and start a desktop in one go.
The build verifies the Arch base image using Cosign in the project's tools
container, so you can skip installing Cosign on the host.

```sh
git clone https://github.com/cbyrd01/omanywhere.git && cd omanywhere && make image && bin/omanywhere up desk
```

### Docker Compose and Docker run

To manage the desktop yourself, use [Docker Compose](docs/usage.md#docker-compose)
or [Docker run](docs/usage.md#docker-run). Both use a local image, an SSH public
key file and the seccomp profile from this repo. You choose the GPU and SSH port.

### Other hosts and SSH keys

For a new Arch Linux cloud server, [cloud-init](docs/usage.md#a-new-cloud-host) can build
the image and start your first desktop on boot. For an existing Linux host, start with
a checkout.

```sh
git clone https://github.com/cbyrd01/omanywhere.git
cd omanywhere
```

On Arch Linux, `sudo bin/omanywhere-host setup` can install Docker and `make` and configure
the host for your hardware. It asks first. Installing packages runs a full system upgrade.
See [Setting up a host](docs/usage.md#setting-up-a-host) for Docker access and NVIDIA drivers.

With curl and [Cosign 3](docs/usage.md#using-a-published-image) installed, choose the command for your host.

- **AMD, Intel or NVIDIA (via CDI)**. Run `bin/omanywhere up desk`. If the GPU is on a server
  with no display of its own, see [DRM master](docs/usage.md#drm-master) for when to add
  `--drm-master allow`.
- **CPU-only Arch Linux host**. After host setup, give each desktop its own virtual display
  card (`vkms`).

  ```sh
  sudo bin/omanywhere-host vkms add desk
  bin/omanywhere up desk --gpu vkms
  ```

By default, `up` uses the public keys in the host's SSH agent. If you're connecting from
another machine, add `--key FILE` to the `up` command with a copy of that machine's public
key on the host, or use `--github USER` to get your public keys from GitHub.

## Default apps

New desktops use Chromium for browsing and web apps. Google Chrome, Obsidian and
Superwhisper are optional. To install any of them, run the corresponding command in
a terminal on the Omarchy desktop.

| App | Command |
|---|---|
| Google Chrome | `omarchy default browser chrome` installs Chrome and makes it the default |
| Obsidian | `omarchy pkg add obsidian` |
| Superwhisper | `omarchy install dictation superwhisper` |

If you're reusing a home directory, Omanywhere leaves your browser settings alone.
To switch to Chromium, run `omarchy default browser chromium`. Apps you install stay
until you [remove the container](#stop-or-recreate-a-desktop).

The Hackerman desktop theme is still available. Its Neovim plugin is an optional
download. To use it, run `omarchy theme set Hackerman` and reopen Neovim while
online. The theme asks lazy.nvim to install the plugin.

## Versions and updates

The [release tags](https://github.com/cbyrd01/omanywhere/releases) track Omarchy. In
`v4.6.3-r2`, `4.6.3` is the Omarchy version and `r2` is the Omanywhere revision.
This was the first release with a prebuilt desktop. To build an earlier release,
clone its tag first (for example, `git clone --branch v4.6.3-r1 https://github.com/cbyrd01/omanywhere.git`),
then run `make image` in the checkout.

Run `omanywhere status desk` to see which release you're running. A desktop keeps
its saved version across restarts. See [Using a published image](docs/usage.md#using-a-published-image)
for how to switch versions or select a release when you have a local build.

A fresh local build installs what Omarchy's stable channel ships on the day you build it.
Docker can reuse older packages from its cache. To build from the current channel and
check which version you got, run

```sh
make image FRESH=1
docker run --rm --entrypoint pacman omanywhere:dev -Q omarchy
```

To move an existing desktop to a new local build, [recreate the container](#stop-or-recreate-a-desktop)
and [select the local image](docs/usage.md#using-a-published-image).

## Stop or recreate a desktop

Closing the Gliff window leaves the desktop running. To stop it and keep the container,
run `docker stop omanywhere-desk`. Run `omanywhere up desk` to start it again, including
after a host reboot.

`omanywhere down desk` removes the container. The next `up` creates a new one from the
image. Your home directory and the desktop's SSH host key survive in Docker volumes.
System packages you installed in the container are gone.

To keep those volumes where your host's backups can reach them, use
[`--data DIR`](docs/usage.md#keeping-the-volumes-in-a-directory) on the first `up`. To
remove the volumes and settings too, see [`down --purge`](docs/usage.md#commands).

## Troubleshooting

Run these on the Linux host to check the desktop session and read the boot log.

```sh
omanywhere status desk
docker logs omanywhere-desk
```

The [troubleshooting guide](docs/usage.md#troubleshooting) covers skipped desktops, login
and lock screen problems, and how to check whether Gliff is using the GPU. The
[usage guide](docs/usage.md) lists all commands and options.

## Patched builds

Both images use Omarchy's Gliff package. Gliff 0.5.3 includes the
[fix for desktop size after a config reload](https://github.com/omacom/gliff/pull/92).

`make image PATCHES=1` adds a [wallpaper fix](patches/README.md) for
[the pinned Omarchy package](patches/omarchy/target). It keeps the wallpaper on screen while
you resize the desktop. If Omarchy has moved on, use the stock build until the
patch catches up.

To start a new desktop from the patched image, run
`OMANYWHERE_IMAGE=omanywhere:dev-patched bin/omanywhere up NAME`.

## Host size

These estimates are for one desktop. The lower limits haven't been tested.

| Host | Memory | CPU |
|---|---|---|
| With a GPU | 2 GB | 0.5 core |
| CPU-only (`vkms`) | 2 GB | 2 cores |

- An idle desktop with no client connected used 0.8 to 1.0 GiB of memory on both kinds of
  host. That leaves about 1 GiB for apps. A browser with many tabs needs more.
- With a GPU, rendering and encoding run on the GPU, and the idle container used under 1% of
  one core.
- CPU-only, in an active session at 1060x618, Hyprland (llvmpipe) used 0.4 to 2.3 cores and
  Gliff's encoder 0.1 to 0.15 cores. Allow [about 2.5 to 3.5 cores](docs/usage.md#cpu-and-gpu-hosts)
  for an active 1080p session.

## How it works

- A systemd unit starts Omarchy's Hyprland for the owner, under uwsm in a logind session,
  where a stock install would start its display manager (greetd, or sddm before 4.6).
- Hyprland needs a DRM card even with no screen. On a GPU, the card's connectors are the
  host's displays, so the session keeps Hyprland off them and draws on a headless output. On
  a CPU-only host, the container's `vkms` card is its monitor.
- `gliff-server`, from Omarchy's base packages, captures the desktop and injects input through
  Wayland. The container needs no input devices or seat. It sets Gliff's video and capture
  modes to match the card.
- SSH is the only way in. It takes keys, or only the password on a
  [password-only desktop](docs/usage.md#password-only-desktops).
- The container runs with no `--privileged`, no added capabilities, and no host network or
  cgroups. Its seccomp profile is Docker's default plus the namespaces Chromium's sandbox
  needs. [The run flags](docs/usage.md#the-run-flags) explains each one, and how to run the
  image without `bin/omanywhere`.

## Security

To set a password for sudo and the lock screen while keeping SSH key login, use
`--password --key FILE` or `--password --github USER` on the first `up`. On a new desktop,
`--password` alone selects [password-only SSH login](docs/usage.md#password-only-desktops)
and skips your SSH agent. For `desk`, the generated password is in
`~/.config/omanywhere/desk/password` on the host.

- With no password, any program running as the owner can become root in the container. With
  rootful Docker, that is uid 0 on the host, confined only by the container's limits. Use
  `--password` where that matters.
- On a GPU that the host's own display also uses, a process in the container can take DRM
  master while no host display server holds it (at a text console, or logged out), and lock
  the host's display out. Don't run untrusted code there. See
  [DRM master](docs/usage.md#drm-master).

Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes.

## Rules

1. **Omarchy stays stock.** Install the official `omarchy` packages from Omarchy's own signed
   repositories, unmodified. Choose the [default apps](#default-apps) at build time.
   Add one package of our own (`omanywhere`) and change no file
   Omarchy owns, as [try-omarchy](https://github.com/omacom/try-omarchy) does. The one
   exception is opt-in: the [patched build](#patched-builds) carries upstream fixes Omarchy
   hasn't released yet, and `make image` has none of them.
2. **Start from official images.** Arch Linux's official OCI image, pinned by digest and
   cosign-verified. Package signatures are always required.
3. **Container best practice.** No `privileged` mode, no host cgroups, no host keys baked into
   the image, state only in volumes, and systemd run as systemd documents for containers.
4. **The GPU is optional.** One image. It gets a render node when the host has a GPU and
   renders and encodes on the CPU when it doesn't.
5. **Fix things upstream first.** If Omarchy, Hyprland or gliff needs a change, propose it there
   before adding a workaround here. Write the reason next to any workaround.

[docs/differences.md](docs/differences.md) lists every place the image differs from Arch's
image and a stock Omarchy install, and why.

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers building, testing and sending a change.

## License and credits

Omanywhere is an unofficial community project based on Arch Linux. It is not affiliated with or
endorsed by Omacom, Omarchy, Arch Linux, Hyprland or Docker. Omarchy is a pending trademark of
its owners.

Omanywhere is under the MIT License ([LICENSE](LICENSE)). It is built on:

- [Omarchy](https://github.com/omacom/omarchy) (MIT);
- [gliff](https://github.com/omacom/gliff) (MIT);
- [Hyprland](https://github.com/hyprwm/Hyprland) (BSD-3-Clause);
- Arch Linux's official image.

The approach follows [try-omarchy](https://github.com/omacom/try-omarchy).
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) lists the third-party files in this
repository and their licenses.
