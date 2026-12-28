# shellcheck shell=bash
# Keep the default with the launcher so archives work without Git metadata.
default_release=v4.6.3-r2
release='' digest=''

valid_release() {
  [[ $1 =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-r[1-9][0-9]*$ ]]
}

valid_digest() {
  [[ $1 =~ ^sha256:[a-f0-9]{64}$ ]]
}

select_image() {
  local requested=$1 project=https://github.com/cbyrd01/omanywhere
  local repo=ghcr.io/cbyrd01/omanywhere fresh='' missing=''
  # Explicit local choices stay local. Otherwise reuse a saved release before
  # looking for a developer build or selecting this checkout's release.
  if [[ -n ${OMANYWHERE_IMAGE:-} ]]; then
    docker image inspect "$image" >/dev/null 2>&1 || die "local image $image not found: check OMANYWHERE_IMAGE"
    release='' digest=''
    return
  fi
  if [[ -z $requested$release ]]; then
    if docker image inspect "$image" >/dev/null 2>&1; then return; fi
    docker info --format '{{.ServerVersion}}' >/dev/null || die "cannot reach Docker: check that it is running and you have access"
    requested=$default_release
    say "no local $image found, using Omanywhere $requested"
  fi
  if [[ -n $requested && $requested != "$release" ]]; then
    release=$requested fresh=1
    digest=$(curl -qfsSL --proto '=https' --proto-redir '=https' --max-time 45 --max-filesize 128 \
      "$project/releases/download/$release/image.digest") ||
      die "cannot download the digest for $release. Check the release and your connection, or build locally with make image"
    valid_digest "$digest" || die "invalid image digest for $release"
  fi

  image=$repo@$digest
  docker image inspect "$image" >/dev/null 2>&1 || missing=1
  if [[ -n $fresh$missing ]]; then
    command -v cosign >/dev/null || die "install Cosign 3 to verify $release"
    cosign verify --certificate-identity "$project/.github/workflows/release.yml@refs/heads/main" \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com \
      -a "version=$release" "$image" >/dev/null || die "could not verify the signature for $release"
  fi
  if [[ -n $missing ]]; then
    docker pull "$image" || die "could not pull $image"
  fi
}
