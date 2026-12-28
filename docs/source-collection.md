# Collecting sources for a stock image

Run this on a Linux x86-64 Docker host from a clean checkout of the commit you
intend to distribute. Keep the image and the evidence directory together until
the review is complete. This is a maintainer workflow. It doesn't publish anything.

## Capture one build

Use a new tag and directory for each candidate. Allow room for the image build
and the source downloads. The latter can take tens of GB.

```sh
export IMAGE=omanywhere:review-$(git rev-parse --short HEAD)
work=out/$(git rev-parse --short HEAD)
make image FRESH=1
scripts/release/inventory "$work/capture"
```

The script resolves the local image ID once and starts Python in place of systemd.
It compares the installed package records with the image's own repository indexes,
in priority order. It reads the indexes before installing or updating anything.
The image build doesn't sync multilib. The capture leaves it out too.

The normal build uses a disposable package cache. To recover the original inputs
even after that cache is gone, the capture downloads the exact packages again with
pacman, without syncing the indexes. Package signatures stay required. The script
checks each archive against its recorded SHA-256 and compares its file manifest
with the one pacman installed. If an archive disappears, the capture fails.
Preserve the failed run for diagnosis and use a new directory for the next attempt.

The result in `capture/` includes the following files.

- `inventory.json` records the image ID, checkout revision, packages and evidence
  hashes. `packages.tsv` is the readable inventory.
- `core.db`, `extra.db` and `omarchy.db` preserve the exact repository indexes.
- `packages/NAME/` contains each repository package's signature, `.PKGINFO`,
  [`.BUILDINFO`](https://man.archlinux.org/man/BUILDINFO.5.en) and `.MTREE`.
- `omanywhere.tar.gz` contains the source checkout, including the local package.
  Its row uses the source archive's checksum. The recorded checkout is an operator
  assertion. An arbitrary pre-existing image can't prove which checkout built it.
- `licenses.tar.gz` preserves `/usr/share/licenses`. `unowned.tsv` lists files and
  links outside pacman's file lists, including generated caches. It omits Docker's
  runtime mounts. Review additional notices elsewhere in the filesystem too.

## Find the inputs

```sh
scripts/release/collect "$work"
```

The first pass retrieves versioned Arch packaging archives, an Omarchy packaging
repository and matching [Arch source archives](https://sources.archlinux.org/sources/packages/).
It records a packaging commit only after the PKGBUILD matches the SHA-256 in
the signed package. Split packages with identical recipes share a record.
Omarchy's [Hyprland hotfix](https://github.com/omacom/omarchy-pkgs/blob/425b4eeabc59bfc3e56fe2a12927a928012297db/.github/workflows/hotfix-hyprland-cua-rc-stable.yml)
set the release numbers while building. The collector repeats those two substitutions
and requires the same hash match. It retains the workflow with those recipes.

The collector reads `.SRCINFO` for common and x86-64 inputs. When that file is
missing, it runs `makepkg --printsrcinfo` in a separate offline, unprivileged
container per verified recipe. This evaluates shell code. No host directory is
mounted in those containers.

Review `inputs.tsv` and create `$work/hosts` with one trusted HTTPS hostname per
line, including any mirrors and redirect destinations. Use exact hostnames.
The file lives in the work directory, so the argument to the script is `hosts`.
For example, to start with Gliff, inspect its release URL and allow its archive host.

```sh
printf '%s\n' github.com codeload.github.com >>"$work/hosts"
scripts/release/collect "$work" --hosts hosts --base gliff
```

After reviewing the other hosts, collect the recipes flagged for source review
plus the main desktop components.

```sh
scripts/release/collect "$work" --hosts hosts --review-only \
  --base chromium --base gliff --base hyprland --base omarchy
```

The commands return nonzero while inputs are unresolved, including ones outside
the selected subset. Read the final log to distinguish gaps from a failed run.
Run one collector at a time per directory. Repeat with the same directory to
reuse previously checked files. Keep the entire directory private. It includes
the packaging mirror and may include material that cannot be redistributed.

## Review the results

Start with `review.tsv`. It groups packages, licenses and missing inputs by
recipe. Every disposition starts as pending. Review flags are search hints.
They can miss bundled software, media and fonts. Record decisions separately
because rerunning the collector replaces the tables.

- `recipes.json` maps packages to commits and recipe archives, including local
  source files, patches, keys and install scripts. Check `.SRCINFO` and any
  auxiliary files against the actual PKGBUILD. Its hash covers that file alone.
- `inputs.json` maps declared inputs to checksums and stored objects. The
  abbreviated `inputs.tsv` lists errors. `in-recipe` means the recipe archive
  contains a checksum-matched local file. `downloaded` means every declared
  SHA-256, SHA-384, SHA-512 or BLAKE2b checksum present matched. A separate
  `signature` record means GnuPG verified the detached signature using a
  fingerprint listed by the recipe. For signatures over an uncompressed tar
  stream, the record names the compressed object and the decompressor used.
  Check signed Git tags separately.
- Git objects here are snapshots produced by `git archive`. They're useful for
  checking the recipe hash of the source, but a build that invokes Git may also
  need history, tags or submodules. Floating references and unchecked inputs
  remain open. Never substitute the current branch for an unknown revision.
- `sourceballs.json` lists Arch archives with matching recipe hashes. The
  collector can reuse regular files from them after verifying the declared
  checksums. Review the remaining contents separately, especially Git trees.
- `possible_extra_downloads` flags a few common commands. Inspect the build
  steps and bundled dependencies individually. For example, Chromium's recipe
  fetches dependencies and a profile outside the primary archive.

Before distribution, reconcile all missing inputs, check redistribution rights
and notices, and test extraction and representative offline builds. A successful
collection is only evidence for this review. The output isn't a public source
bundle or a release approval.
