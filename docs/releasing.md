# Preparing a desktop release

GitHub Actions builds and attests the desktop. Review its sources privately.
Only **Publish reviewed desktop** can push images or publish the release.
On the review host, keep the checkout, Docker image store
and private evidence together. Reserve space for two images, the source cache,
a copy for packaging and Docker's build cache. Use Linux x86-64, Docker 29+
with BuildKit and the containerd image store, Git, GNU Make, GnuPG, Python 3.11+ and a current
GitHub CLI. The importing account needs access to drafts, Actions and attestations.
GitHub limits [draft access](https://docs.github.com/en/rest/releases/releases#list-releases)
to repository writers.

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

Merge the reviewed `default_release` change in `lib/release.bash`. Use a fresh
tag such as `v4.6.3-r2`. The **Build desktop candidate** workflow starts on
that merge. To rebuild an unpublished version, dispatch it manually on main.
It verifies the Arch base, builds stock Omarchy, checks installed versions,
adds labels without changing layers and tests by digest. The logs and GitHub
build attestation are public. The last step puts the desktop archive and
digest in an unpublished draft named `candidate-RUN_ID-ATTEMPT`. Save the
numeric Actions run ID. The draft persists until you delete it.

GitHub requires `contents: write` to create drafts. That permission can
also publish a GitHub release. Keep the workflow on protected main, use
pinned actions and leave checkout credentials disabled. Only the staging
command gets `GH_TOKEN` in its shell environment. The build has no package
write access. Only the approved publication workflow signs and pushes images.

Never publish a candidate draft. Its files are readable by repository
writers, including the review records added later. Keep credentials and
private logs out of the draft. The public release uses a separate version
tag and only the six public assets. No build recipient or transfer password
is required. GnuPG still verifies upstream package signatures.

## Optional private preparation in CI

The optional **Prepare private desktop review** workflow imports the hosted
build, captures the inventory and runs the tests described below. Its job token
needs repository write access to discover drafts. It has no registry write
access. To use it, provision an isolated Linux x64 runner with the `omanywhere-prepare` label. Restrict it to the preparation
workflow on main. Never attach a general-purpose runner with private storage
to a public repository. Keep its Docker store and private workspace across
the two jobs. Use an isolated runner group restricted to this workflow or
run the script locally if your account cannot enforce that isolation.

1. Restrict the `preparation` environment to main and set its `PREPARE_ROOT`
   variable to an existing private directory outside the checkout. Optionally
   put the [reviewed download hosts](source-collection.md) in `$PREPARE_ROOT/hosts`
   and link `$PREPARE_ROOT/previous` to a previous self-contained review directory
   with its capture, selection, additions and source cache.
2. Set the repository variable `OMANYWHERE_PREPARE_DRAFTS=true` only when ready for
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
`PREPARE_ROOT` to a private directory outside the checkout.
Sign in to `gh` with a maintainer account.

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

The importer verifies the archive attestation before extraction and checks the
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

The desktop stays in the original draft. On the review host, package
the source image and allowlisted candidate files. This checks both images
and the hosted desktop attestation again. Reserve twice the size of the
source archive outside the checkout.

```sh
transfer=$base/transfer
python3 -B scripts/release/transfer.py pack "$dest" "$transfer" "$review"
number=$(cat "$work/draft.id")
python3 -B scripts/release/transfer.py stage "$transfer" "$number"
```

The stage command uploads only `review-*` parts and checks their GitHub
digests. Keep the candidate checksum, transfer checksum and numeric draft ID
from the review host for approval. The desktop and review archives share a
limit of twelve 1 GiB parts. If an upload fails, inspect the draft. Remove
only incomplete review uploads before retrying. For a damaged desktop or
a changed main commit, start a new candidate. Each rerun uses its own draft.

Keep the release environment restricted to main with required review
and administrator bypass disabled. Allow self-review for a solo maintainer.

## When authorized to publish

1. Dispatch **Publish reviewed desktop** on main with the exact version, the
   candidate checksum, the draft's numeric ID and the review archive
   checksum. Check the approval box only after reviewing the release.
   Compare both hashes with the review host before approving the environment.
2. The GitHub-hosted job checks the draft, desktop attestation, candidate, image
   labels and source contents before signing or
   pushing. It publishes sources first. If a new GHCR package starts private,
   anonymous verification stops the job. Inspect the package and make it
   public when authorized. Retry only the same reviewed bytes. Check existing
   tags and drafts before retrying a partial failure.
3. [Verify the launcher attestation](../SECURITY.md#verify-the-launcher) and
   both image downloads on a clean, signed-out host. Follow the published
   instructions, start a desktop and check SSH and Gliff. Update the README
   and announcement after verification.
4. Delete the temporary candidate draft after verification or rejection.
   Retain the review evidence and image backups. For a regression, prepare
   a new revision and preserve previous tags and sources.

```sh
repo=cbyrd01/omanywhere
draft=$(gh api "repos/$repo/releases/$number" --jq 'select(.draft) | .tag_name')
if [[ $draft =~ ^candidate-[0-9]+-[0-9]+$ ]]; then
  gh release delete "$draft" --repo "$repo"
fi
```
