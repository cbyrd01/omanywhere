# shellcheck shell=bash
# Sourced by bin/omanywhere. Only an explicit --release selects a new digest.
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
  if [[ -n $requested && $requested != "$release" ]]; then
    release=$requested fresh=1
    digest=$(curl -qfsSL --proto '=https' --proto-redir '=https' --max-time 45 --max-filesize 128 \
      "$project/releases/download/$release/image.digest") || die "cannot download the digest for $release"
    valid_digest "$digest" || die "invalid image digest for $release"
  elif [[ -n ${OMANYWHERE_IMAGE:-} ]]; then
    release='' digest=''
  fi
  if [[ -z $release ]]; then
    docker image inspect "$image" >/dev/null 2>&1 || die "image $image not found: build it with make image"
    return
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
