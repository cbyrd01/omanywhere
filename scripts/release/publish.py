"""Manual release workflow only. All preparation and testing happens offline first."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from bundle import TAG, read
from candidate import ASSETS, verify
from hosted import check_manifest
from source_image import REPO, docker, verify_image

GITHUB = 'cbyrd01/omanywhere'
WORKFLOW = GITHUB + '/.github/workflows/release.yml@refs/heads/main'


def check_tag(ref, digest):
    """Permit retries of the same content. Fail closed on registry errors."""
    cmd = ['docker', 'buildx', 'imagetools', 'inspect', '--raw', ref]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode:
        message = result.stderr.decode()
        # A proxy, authentication service or unrelated request can also return
        # 404. Only a missing manifest for this exact tag permits a push.
        repository, tag = ref.rsplit(':', 1)
        host, path = repository.split('/', 1)
        manifest = f'https://{host}/v2/{path}/manifests/{tag}'
        error = message.strip().removeprefix('ERROR: ')
        if error == f'{ref}: not found' or error in {
            f'unexpected status from {method} request to {manifest}: 404 Not Found'
            for method in ('HEAD', 'GET')
        }:
            return False
        raise RuntimeError(message)
    if digest not in {'sha256:' + hashlib.sha256(raw).hexdigest()
                      for raw in (result.stdout, result.stdout.removesuffix(b'\n'))}:
        raise ValueError(f'refusing to replace {ref}')
    return True


def upload(tag, digest, anonymous):
    ref = f'{REPO}:{tag}'
    pinned = f'{REPO}@{digest}'
    if not check_tag(ref, digest):
        docker('tag', digest, ref)
        subprocess.run(['docker', 'push', ref], check=True)
        if not check_tag(ref, digest):
            raise ValueError(f'cannot find {ref} after push')
    subprocess.run(['cosign', 'sign', '--yes', '-a', 'version=' + tag, pinned], check=True)
    subprocess.run(['cosign', 'verify', '--certificate-identity', 'https://github.com/' + WORKFLOW,
                    '--certificate-oidc-issuer', 'https://token.actions.githubusercontent.com',
                    '-a', 'version=' + tag, pinned], env=anonymous, check=True)
    subprocess.run(['docker', 'pull', pinned], env=anonymous, check=True)
    return pinned


def publish(root, data, anonymous):
    tag, revision = data['tag'], data['revision']
    refs = json.loads(subprocess.check_output(
        ['gh', 'api', f'repos/{GITHUB}/git/matching-refs/tags/{tag}']))
    if any(ref['ref'] == 'refs/tags/' + tag for ref in refs):
        raise ValueError('Git tag already exists')
    check_tag(f'{REPO}:{tag}', data['image'])
    source = upload(tag + '-source', data['source'], anonymous)
    verify_image(source, read(root / 'private-review.json')['manifest'])
    upload(tag, data['image'], anonymous)
    subprocess.run(['gh', 'release', 'create', tag, '--repo', GITHUB, '--target', revision, '--latest',
                    '--title', 'Omanywhere ' + tag, '--notes-file', root / 'release.md',
                    *(root / name for name in ASSETS)], check=True)


def main():
    required = dict(GITHUB_REPOSITORY=GITHUB, GITHUB_WORKFLOW_REF=WORKFLOW,
                    RUNNER_ENVIRONMENT='github-hosted', GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_ACTOR='cbyrd01',
                    GITHUB_REF='refs/heads/main', GITHUB_ACTIONS='true')
    if any(os.environ.get(k) != v for k, v in required.items()):
        raise SystemExit('Use the protected release workflow')
    tag = os.environ['RELEASE_VERSION']
    parent = Path(os.environ['RELEASE_ROOT'])
    if not TAG.fullmatch(tag) or not parent.is_absolute():
        raise ValueError('invalid release directory or tag')
    root = parent / tag
    data = verify(root, tag, os.environ['GITHUB_SHA'], os.environ['REVIEWED_SHA256'])
    check_manifest(root / 'desktop.manifest', data['image'], data['revision'])
    token = os.environ.pop('GH_TOKEN')
    with tempfile.TemporaryDirectory() as private, tempfile.TemporaryDirectory() as public:
        os.environ['DOCKER_CONFIG'] = private
        subprocess.run(['docker', 'login', 'ghcr.io', '-u', 'cbyrd01', '--password-stdin'],
                       input=token, text=True, check=True)
        anonymous = dict(os.environ, DOCKER_CONFIG=public)
        os.environ['GH_TOKEN'] = token
        publish(root, data, anonymous)


if __name__ == '__main__':
    main()
