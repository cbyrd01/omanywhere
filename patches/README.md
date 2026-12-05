# Patches

`make image` builds stock Omarchy. `make image PATCHES=1` builds `omanywhere:dev-patched`:
the same image plus fixes that Omarchy's projects have under review but haven't released.
Each is an open upstream pull request, applied to the exact release Omarchy ships, and each
goes once Omarchy ships a release that has it. README rule 5 still holds: a fix goes upstream
first, and only a fix that is already there is carried here.

| Patch | Upstream | Fixes | Drop when |
|---|---|---|---|
| [`gliff/0001`](gliff/0001-resize-a-headless-output-on-hyprland-0.57.patch) | [omacom/gliff#110](https://github.com/omacom/gliff/pull/110) | gliff 0.4.3 can't resize its headless output on Hyprland 0.57 (`keyword monitor` is an "unknown request" there): the desktop keeps the size it started at, whatever the client's window. | Omarchy ships a gliff with #110 or [#165](https://github.com/omacom/gliff/pull/165) |
| [`gliff/0002`](gliff/0002-restore-a-headless-outputs-mode-after-a-reload.patch) | [omacom/gliff#92](https://github.com/omacom/gliff/pull/92) | A config reload (`hyprctl reload`, which a theme change runs) puts the headless output back to its default mode, and the picture stays that size. | Omarchy ships a gliff with #92 |
| [`omarchy/0001`](omarchy/0001-keep-the-wallpaper-while-it-is-decoded-again.patch) | [omacom/omarchy#14084](https://github.com/omacom/omarchy/pull/14084), in part | The desktop goes black for about 0.2 s on each change of size or scale, as when a gliff window is resized, while the wallpaper is decoded again. | Omarchy ships `retainWhileLoading` on the desktop background |

Each patch file starts with where it came from: the pull request, its author, the commit it
was taken from, and why.

## How the build applies them

- **gliff** (`gliff/`): the build downloads the release archive of the gliff Omarchy ships,
  checks it against the sum in `gliff/target`, applies the patches with no fuzz, and builds it
  with gliff's own `pkgbuild/PKGBUILD`, as Omarchy's package is built, with `pkgrel` 1.1.
  pacman installs it over Omarchy's `gliff 0.4.3-1` and owns its files; `pacman -Q gliff`
  shows `0.4.3-1.1`, and Omarchy's next gliff release replaces it. Rust and the libraries
  come from Omarchy's stable mirror of Arch. The crates come from crates.io, checked against
  gliff's `Cargo.lock`, in a step of their own: the compile has no network. The tests of the
  crates the patches change run before gliff is packaged.
- **Omarchy's shell** (`omarchy/`): the patches are applied in place to the installed files
  under `/usr/share/omarchy`, with no fuzz. Omarchy's plugin registry lets no user plugin
  stand in for a first-party one, and rebuilding the whole `omarchy` package for a two-line
  change would replace Omarchy's signed package with one of ours. `pacman -Qkk omarchy` lists
  the patched files as modified. Updating Omarchy with pacman inside a container puts its own
  files back; a desktop moves to a new image instead ([docs/usage.md](../docs/usage.md)).
- The image keeps a copy of this directory in `/usr/share/omanywhere/patches`.
  `bin/omanywhere status` names the patches, and `tests/boot.sh` checks that each is in
  place.

## When Omarchy releases

The patched build fails, on purpose, when Omarchy ships another version of a patched package
than the one its `target` names. Then:

1. Check whether the new release has the fix. If it does, delete the patch, and the directory
   with its last patch, and update the table above.
2. If it doesn't, rebase the patch onto the new release with no change to its code, and
   update `target`: the package version, and for gliff the archive URL and its sum.
3. Build with `make image PATCHES=1` and run `make test PATCHES=1`, and `tests/gliff.sh`
   and `tests/desktop.sh` on a GPU host.
