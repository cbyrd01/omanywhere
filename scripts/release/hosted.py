"""Verify a GitHub-hosted build, then import the image without rebuilding it."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from candidate import check_image, checkout
import draft
from draft import REPO
from inventory import sha

WORKFLOW = '.github/workflows/candidate.yml'


def verify(file, revision):
    subprocess.run(['gh', 'attestation', 'verify', file, '--repo', REPO,
                    '--signer-workflow', REPO + '/' + WORKFLOW, '--deny-self-hosted-runners',
                    '--source-ref', 'refs/heads/main', '--source-digest', revision], check=True)


def check_manifest(file, digest, revision):
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest) or 'sha256:' + sha(file) != digest:
        raise ValueError('desktop manifest digest mismatch')
    verify(file, revision)


def extract_manifest(archive, digest, target):
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
        raise ValueError('invalid image digest')
    with tarfile.open(archive, 'r:') as tar:
        member = tar.getmember('blobs/sha256/' + digest[7:])
        if not member.isfile() or member.size > 1024**2:
            raise ValueError('invalid desktop manifest')
        target.write_bytes(tar.extractfile(member).read())


def build_tag(run_id, revision):
    if not re.fullmatch('[1-9][0-9]*', run_id):
        raise ValueError('expected a numeric Actions run ID')
    info = json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/actions/runs/{run_id}']))
    expected = dict(head_sha=revision, head_branch='main', path=WORKFLOW, conclusion='success')
    if any(info.get(k) != value for k, value in expected.items()) or info['event'] not in ('workflow_dispatch', 'push'):
        raise ValueError('expected a successful main build of this exact checkout')
    return f"candidate-{run_id}-{info['run_attempt']}"


def load(groups, tmp, revision, version, expected=None):
    draft.download(groups['image.digest'], tmp / 'image.digest')
    digest = (tmp / 'image.digest').read_text().strip()
    if not re.fullmatch('sha256:[0-9a-f]{64}', digest) or (expected and digest != expected):
        raise ValueError('wrong desktop digest')
    archive = tmp / 'desktop.tar'
    draft.download(groups['desktop'], archive)
    verify(archive, revision)
    manifest = tmp / 'desktop.manifest'
    extract_manifest(archive, digest, manifest)
    check_manifest(manifest, digest, revision)
    subprocess.run(['docker', 'load', '--input', archive], check=True)
    check_image(digest, version, revision)
    return digest


def receive(run_id, directory, version):
    revision = checkout()
    tag = build_tag(run_id, revision)
    number = draft.lookup(tag)
    actual, groups = draft.inspect(number, revision)
    if actual != tag:
        raise ValueError('draft does not match hosted build')
    directory.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        tmp = Path(tmp)
        digest = load(groups, tmp, revision, version)
        (tmp / 'desktop.manifest').rename(directory / 'desktop.manifest')
    (directory / 'image.id').write_text(digest + '\n')
    (directory / 'build-run.txt').write_text(f'https://github.com/{REPO}/actions/runs/{run_id}\n')
    (directory / 'draft.id').write_text(number + '\n')
    print('Verified GitHub-hosted desktop', digest, 'in draft', number)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_id')
    parser.add_argument('directory', type=Path)
    parser.add_argument('version')
    receive(**vars(parser.parse_args()))
