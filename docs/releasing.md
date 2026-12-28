# Preparing a desktop release

Preparation is local. Only the manual **Publish reviewed desktop** workflow can
push images or create a GitHub release. Keep the checkout, Docker image store
and private evidence together. Reserve space for two images, the source cache,
a copy for packaging and Docker's build cache. Use Linux x86-64, Docker 29+
with BuildKit and the containerd image store, Git, GNU Make and Python 3.11+.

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

## Private preparation in CI

The optional **Prepare private desktop review** workflow handles the stock
build, capture and tests described below. It has read-only repository access
and no publishing credentials. To use it, provision an isolated Linux x64
runner with the `omanywhere-prepare` label. Restrict it to the preparation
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
   builds. Merging a change to `lib/release.bash` then starts preparation.
   You can also run the workflow manually on main or run `scripts/release/prepare`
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

Neither workflow signs, publishes or approves a release. The manual procedure
below also works without a preparation runner.

## Build and test

Pick a tag matching the Omarchy version you intend to ship. Start each upstream
version at r1 and increment the suffix for every new build. Never reuse a
published version.

Set `default_release` in `lib/release.bash` to that tag and commit the change
before building. The launcher uses it for a fresh clone or ZIP download when
there's no local build. Merge the reviewed changes and start from a clean
checkout of the resulting commit on main. Follow
[the stock build](source-collection.md#capture-one-build) through
`make image FRESH=1`, leaving PATCHES unset. Before running the inventory,
label the image. This checks the tag against the launcher and `pacman -Q omarchy`.

```sh
set -eu
tag=v4.6.3-r2
work=out/review-$tag
dest=out/releases/$tag
mkdir -p "$work"
IMAGE=$(scripts/release/label "$tag")
export IMAGE
printf '%s\n' "$IMAGE" > "$work/image.id"
scripts/release/inventory "$work/capture"
scripts/release/audit-image "$work"
python3 -B scripts/release/candidate.py "$dest" --test "$IMAGE"
```

The label step reads the installed versions from your local build and checks
that every filesystem layer is unchanged. Keep the untagged images until you
finish. The test step runs `make -o image test` on the exact ID, without rebuilding.
Run the [hardware tests](../Makefile) on your release hosts as well. Test Gliff,
a new desktop and an existing home. Review the package diff and installed files.

## Prepare the separate source download

Follow [source collection](source-collection.md) to collect and review inputs.
Keep the cache private. In `$work/selection.json`, supply these fields.

| Field | Contents |
|---|---|
| `inventory` | SHA-256 of `$work/capture/inventory.json` |
| `include` | Additional package bases beyond the source review flags, Omarchy, Gliff, Chromium and Pi |
| `omit` | Reviewed SHA-256 values of inputs to leave out of the download |
| `additions` | Objects with `base`, `kind` (source or notice), unique flat `name` and `sha256` for files in `$work/additions/`. For a replacement source, set `replaces` to the original input name. |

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

## When authorized to publish

1. Confirm main still points to the reviewed commit. A merge that changes its
   ID needs a new candidate. Protect the release environment, limit deployments
   to main and require approval. For a solo maintainer, allow self-review
   and disable administrator bypass. Check the dispatch commit, version and
   checksum before approving the environment job. Configure its
   `RELEASE_ROOT` variable as the **absolute**
   parent of the version directory, outside the Actions checkout.
2. Provide an isolated, disposable Linux x64 runner with the `omanywhere-release`
   label, the reviewed files and both exact image IDs in its Docker store.
   Restrict it to this workflow on main. Keep it isolated from PR jobs, personal
   machines and the private collection cache. Install Buildx, Cosign 3, Python
   and the GitHub CLI. Use an empty credential store with no registry helpers.
3. The owner dispatches the workflow on main with the version, independently
   reviewed candidate checksum and explicit approval. The job verifies the
   checkout, image labels, assets and extracted source files before logging in.
   It signs and checks the source first. A new GHCR package may initially be
   private. If anonymous verification stops there, check the source package,
   make it public when authorized and retry the same candidate. A different
   digest or existing Git tag stops publication. Inspect partial failures
   before retrying, including drafts in GitHub Releases.
4. [Verify the launcher attestation](../SECURITY.md#verify-the-launcher) and
   verify both image downloads from an empty, signed-out Docker host. Follow the
   generated source instructions, launch the desktop using the release notes,
   and check SSH and Gliff. Update the README quick start and announcement
   only after that succeeds. For a regression, recommend the previous version
   and prepare a new revision. Preserve the earlier tags and source downloads.
