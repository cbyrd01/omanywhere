# Preparing a desktop release

GitHub Actions builds and attests the desktop. Review its sources privately.
Only **Publish reviewed desktop** can push images or publish the release.
On the review host, keep the checkout, Docker image store
and private evidence together. Reserve space for two images, the source cache,
a copy for packaging and Docker's build cache. Use Linux x86-64, Docker 29+
with BuildKit and the containerd image store, Git, GNU Make, GnuPG, Python 3.11+ and a current
GitHub CLI signed in with read access to Actions and attestations.

## Tracking Omarchy

**Track Omarchy stable** checks the x86-64 stable package every day at 08:23 UTC.
It verifies the package with the repository's Omarchy key, checks the signed
metadata and tries the local patches in a temporary directory with zero fuzz.
If a patch fails, check [whether upstream shipped the fix](../patches/README.md#when-omarchy-releases).
The job leaves the version and patch alone on failure.

A new Omarchy version starts at `r1`. A new package revision of the same
version advances the suffix. Existing tags are reserved. A normal daily
check never increments the suffix just because the last release was published.
To request a new Omanywhere revision for the same package, run the workflow
manually and select **revision**. Manual runs default to a dry run. On Linux
with Python 3.11+, GNU tar, zstd, curl, GnuPG, patch and an up-to-date clone
including tags, run the same check locally with `python3 -B scripts/release/stable.py`.
Add `--write` on a new branch to apply the proposal.

The job creates a branch once per proposal. It never pushes to main or
overwrites an existing branch. Its summary has a comparison link. To open
PRs automatically, set the repository variable `OMANYWHERE_OPEN_PRS=true`
and allow GitHub Actions to create and approve pull requests in repository
settings. GitHub combines those permissions. The workflow only opens PRs.
[GitHub may ask for approval to run checks](https://docs.github.com/en/actions/concepts/security/github_token)
on a bot-created PR. Check both image jobs before merging. Disable the
workflow under Actions to stop the daily check.

## Build on GitHub

Before the first build, create a dedicated encryption key on the private
review host. Only the ASCII-armored **public** key goes to GitHub. For example,
with a fresh private keyring and a unique user ID, run

```sh
uid='Omanywhere candidate transfer'
gpg --quick-generate-key "$uid" rsa3072 cert 1y
fingerprint=$(gpg --with-colons --fingerprint "$uid" | awk -F: '$1=="fpr" {print $10; exit}')
gpg --quick-add-key "$fingerprint" rsa3072 encr 1y
gpg --armor --export "$fingerprint" | gh variable set OMANYWHERE_BUILD_RECIPIENT -R cbyrd01/omanywhere
```

Back up the key securely and rotate it before expiry. Keep the private key
off GitHub. The separate transfer to the publication runner uses a fresh one-time password. Anyone with repository variable write
access can change the recipient for future builds. Compare the fingerprint
in the build log with your key before accepting the result.

Merge the reviewed `default_release` change in `lib/release.bash`. Use a fresh
tag such as `v4.6.3-r2`. The **Build desktop candidate** workflow starts on
that merge. To rebuild an unpublished version, dispatch it manually on main.
It verifies the Arch base, builds stock Omarchy, checks installed versions,
adds labels without changing layers and tests by digest. The logs and GitHub
build attestation are public. The encrypted Docker archive and image digest
expire from Actions after three days. Save the numeric run ID and import
the image promptly. No registry credentials are available to this job.

## Optional private preparation in CI

The optional **Prepare private desktop review** workflow imports the hosted
build, captures the inventory and runs the tests described below. It has read-only repository access
and no publishing credentials. To use it, provision an isolated Linux x64
runner with the `omanywhere-prepare` label and access to the decryption key. Restrict it to the preparation
workflow on main. Never attach a general-purpose runner with private storage
to a public repository. Keep its Docker store and private workspace across
the two jobs. Use an isolated runner group restricted to this workflow or
run the script locally if your account cannot enforce that isolation.

1. Restrict the `preparation` environment to main and set its `PREPARE_ROOT`
   variable to an existing private directory outside the checkout. Optionally
   put the [reviewed download hosts](source-collection.md) in `$PREPARE_ROOT/hosts`
   and link `$PREPARE_ROOT/previous` to a previous self-contained review directory
   with its capture, selection, additions and source cache.
2. Set the repository variable `OMANYWHERE_PREPARE=true` only when ready for
   imports. A successful hosted build at the tip of main starts preparation.
   You can also supply the run ID manually on main or run
   `scripts/release/prepare --run "$run_id"`
   locally with `PREPARE_ROOT` exported. A published tag is skipped. A repeated
   attempt for the same commit stops to preserve existing evidence.
3. Read `prepare.log` under `$PREPARE_ROOT/TAG/COMMIT/`. The `review/` directory
   is `$work` below. With a previous review, `changes.json` lists added, changed
   and removed packages. A change to one split package invalidates its whole
   base. The collector rechecks cached downloads. Review new and recovered
   inputs, notices and exceptions privately, even when the tests passed.
   Complete the hardware tests. Finalize `selection.draft.json` as
   `selection.json` only after review, or create it as described below.
4. On the same commit, run the workflow with **assemble** selected or run
   `scripts/release/prepare --assemble`. This uses the existing tested desktop,
   assembles the source image and assets, and verifies the candidate. Check
   `assemble.log` and `release/TAG/` before following the publication steps.
   Keep the checksum private until you've compared it with the reviewed files.

## Import and test manually

Without a preparation runner, use a clean checkout of the exact main commit
shown in the hosted build. Set `run_id` to its numeric Actions run ID and
`PREPARE_ROOT` to a private directory outside the checkout. Use the GnuPG
keyring containing the transfer key for the import. If you keep that key
in a separate keyring, set `GNUPGHOME` just for the `hosted.py` command.

```sh
set -eu
umask 077
tag=v4.6.3-r2
base=${PREPARE_ROOT:?}/$tag/$(git rev-parse HEAD)
work=$base/review
dest=$base/release/$tag
unset PATCHES OMANYWHERE_IMAGE
python3 -B scripts/release/hosted.py "${run_id:?}" "$work" "$tag"
IMAGE=$(cat "$work/image.id")
export IMAGE
scripts/release/inventory "$work/capture"
scripts/release/audit-image "$work"
python3 -B scripts/release/candidate.py "$dest" --test "$IMAGE"
cp "$work/desktop.manifest" "$work/build-run.txt" "$dest/"
```

The importer verifies the encrypted file before decryption and checks the
desktop manifest against the hosted workflow and commit before Docker loads it.
Keep the exact image in Docker. Run the [hardware tests](../Makefile) on
your release hosts as well. Test Gliff, a new desktop and an existing home.
Review the package diff and installed files.

## Prepare the separate source download

Follow [source collection](source-collection.md) to collect and review inputs.
Keep the cache private. In `$work/selection.json`, supply these fields.

| Field | Contents |
|---|---|
| `inventory` | SHA-256 of `$work/capture/inventory.json` |
| `include` | Additional package bases beyond the source review flags, Omarchy, Gliff, Chromium and Pi |
| `omit` | Reviewed SHA-256 values of inputs to leave out of the download |
| `additions` | Objects with `base`, `kind` (source or notice), unique flat `name` and `sha256` for files in `$work/additions/`. For a replacement source, set `replaces` to the original input name. |

For Pi use the upstream release source archive with the generated provider
data. Check its contents against the matching Git tag. Include the WebKit
build inputs from Bun's pinned revision, including `Tools/CMakeLists.txt`
and `Tools/TestWebKitAPI`. Keep the overlay engine source, license and the
verified compiler version in the build instructions. Recheck these inputs
when Pi changes.

Review bundled components, build-time downloads, patches, rebuild and relink
materials and required credits. Check each omission and replacement. A generated
index or successful test cannot establish distribution rights.

```sh
python3 -B scripts/release/bundle.py "$work" "$tag" "$dest"
python3 -B scripts/release/source_image.py "$dest"
python3 -B scripts/release/candidate.py "$dest"
review=$(sha256sum "$dest/candidate.json" | cut -d' ' -f1)
python3 -B scripts/release/candidate.py "$dest" --check "$review"
```

To reuse downloads for an identical set of signed packages, pass `--cache DIR`
to bundle.py. An optional `--supplement FILE` accepts a JSON array of previously
verified input records with an adjacent `objects/` cache. These replace matching
recipe and URL pairs. Recheck signatures and Git provenance during collection.
Use a new destination for each attempt.

Review the exact release notes in `release.md`, the six public assets listed
in `candidate.ASSETS`, the extracted source image and the private evidence in
`private-review.json`. Retain the inputs, tests, decisions and a separate backup
of both images. Keep matching sources available for as long as the desktop
is downloadable and for any further required retention period.

The generated `run` asset pins the release tag and the SHA-256 of
`omanywhere.tar.gz`. Check both before dispatch. Every release marked Latest
must include `run` for the README link to keep working. Keep immutable releases
enabled in the repository settings. Use a current GitHub CLI that stages all
assets in a draft before publishing. After publication, the assets and tag
are locked.

## Transfer to the hosted runner

After private review, package the exact two images and candidate files on
the review host. The command rechecks the candidate and desktop attestation.
Use a new directory on a private disk outside the checkout, with at least
four times the combined size of the Docker archives free.

```sh
transfer=$base/transfer
python3 -B scripts/release/transfer.py pack "$dest" "$transfer" "$review"
```

Keep the two printed checksums for dispatch. Only the encrypted `part-*`
files go in a temporary draft. Each is at most 1 GiB to fit [GitHub's asset
limit](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases).
The job accepts up to 12 GiB total and checks for 80 GiB free for staging,
Docker storage and temporary imports. The one-time password is separate. Never upload the transfer directory or
the desktop build's private key. Keep the review host read-only on GitHub.
Use a trusted maintainer machine with a private copy of the transfer and
the same checkout for the following commands.

```sh
repo=cbyrd01/omanywhere
digest=$(cat "$transfer/digest")
draft=transfer-$digest
gh release create "$draft" --repo "$repo" --draft --target "$(git rev-parse HEAD)" \
  --title 'Encrypted transfer (never publish)' --notes 'Delete after verification.' \
  "$transfer"/part-*
gh release view "$draft" --repo "$repo" --json databaseId --jq .databaseId
gh secret set OMANYWHERE_TRANSFER_PASSWORD --repo "$repo" --env release < "$transfer/password"
```

Keep one transfer active at a time. The release environment must require
review, restrict deployments to main and disallow administrator bypass.
For a solo maintainer allow self-review. Confirm that the draft targets the
reviewed main commit. A new commit requires a new candidate.

## When authorized to publish

1. Dispatch **Publish reviewed desktop** on main with the exact version, the
   candidate checksum, the draft's numeric ID and the encrypted transfer
   checksum. Check the approval box only after reviewing the release.
   Compare both hashes with the review host before approving the environment.
2. The GitHub-hosted job checks the draft, ciphertext, candidate, image
   labels, source contents and hosted desktop attestation before signing or
   pushing. It publishes sources first. If a new GHCR package starts private,
   anonymous verification stops the job. Inspect the package and make it
   public when authorized. Retry only the same reviewed bytes. Check existing
   tags and drafts before retrying a partial failure.
3. [Verify the launcher attestation](../SECURITY.md#verify-the-launcher) and
   both image downloads on a clean, signed-out host. Follow the published
   instructions, start a desktop and check SSH and Gliff. Update the README
   and announcement after verification.
4. Delete only the temporary transfer draft and its environment secret.
   Retain the private evidence and image backups. For a regression, prepare
   a new revision and preserve previous tags and sources.

```sh
gh release delete "$draft" --repo "$repo"
gh secret delete OMANYWHERE_TRANSFER_PASSWORD --repo "$repo" --env release
```
