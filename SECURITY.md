# Security

## Reporting a vulnerability

Report it privately through GitHub's private vulnerability reporting: the repository's
**Security** tab, then **Report a vulnerability**. Please don't open a public issue for it.

## Verify the launcher

The quick install runs the `run` script from GitHub on your host. It checks the
SHA-256 of the launcher archive against a value embedded in the script before
extracting it. That protects against a mismatched download. You still trust the
script itself. Run it as your normal user. Access to a rootful
[Docker daemon](https://docs.docker.com/engine/install/linux-postinstall/)
gives a program root-level control of the host.

To check the launcher **before running any Omanywhere code**, use a GitHub CLI
with [`gh release verify-asset`](https://cli.github.com/manual/gh_release_verify-asset).
Choose a published [immutable release](https://github.com/cbyrd01/omanywhere/releases)
that lists `omanywhere.tar.gz`. Earlier source-only releases don't have this asset.
Run the following in an empty directory, using the tag you chose.

```sh
repo=cbyrd01/omanywhere
tag=v4.6.3-r2
gh release download "$tag" -R "$repo" -p omanywhere.tar.gz &&
  gh release verify-asset "$tag" omanywhere.tar.gz -R "$repo" &&
  tar -xzf omanywhere.tar.gz
```

Stop if any step fails. GitHub checks the archive against its signed release
attestation. This ties the file to the published release. It doesn't review the
code for you. Inspect `omanywhere/bin/omanywhere` and `omanywhere/lib/`, then run
`omanywhere/bin/omanywhere up desk --release "$tag"` when you're ready.

The desktop image has a separate signature. The launcher uses Cosign to
check the GitHub Actions issuer, this repository's release workflow on
`main` and the version annotation before pulling by digest. Explicit local
builds and images selected through `OMANYWHERE_IMAGE` are your responsibility.

## Verify the desktop build

For a published desktop, copy the full `sha256:…` digest and commit from its
release notes into `digest` and `revision`. Follow the build link there to
inspect the workflow, base image verification and test logs. To check that
GitHub Actions built that exact desktop on a GitHub-hosted runner, run

```sh
gh attestation verify "oci://ghcr.io/cbyrd01/omanywhere@${digest:?}" \
  --repo cbyrd01/omanywhere \
  --signer-workflow cbyrd01/omanywhere/.github/workflows/candidate.yml \
  --deny-self-hosted-runners --source-ref refs/heads/main --source-digest "${revision:?}"
```

This checks where the desktop was built. The launcher's separate Cosign check
confirms that the release workflow approved that digest for your version.

## Scope

- the image (`image/Containerfile` and the `omanywhere` package in `package/omanywhere/`);
- `bin/omanywhere` and release verification in `lib/release.bash`;
- the release workflow and source packaging in `scripts/release/`;
- `lib/seccomp.json` and the run flags (`lib/run-flags.bash`);
- the owner and session scripts (`package/omanywhere/owner`, `package/omanywhere/session`).

## Supported versions

Omanywhere is experimental. There are no supported releases. Fixes land on
`main`. Check the
[release notes](https://github.com/cbyrd01/omanywhere/releases) for the commit
used to build each desktop. If you need a fix before the next release,
[build from source](README.md#build-from-source). For an existing desktop,
[back up your work and switch to the local image](docs/usage.md#using-a-published-image).
Restarting the container keeps its original image.

## Upstream

Report issues in these projects to them:

- Omarchy: [omacom/omarchy](https://github.com/omacom/omarchy)
- gliff: [omacom/gliff](https://github.com/omacom/gliff)
- Hyprland: [hyprwm/Hyprland](https://github.com/hyprwm/Hyprland)
- Arch Linux packages: each package's repository under
  [archlinux/packaging/packages](https://gitlab.archlinux.org/archlinux/packaging/packages)
