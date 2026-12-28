"""Verify a GitHub-hosted build, then import the image without rebuilding it."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from candidate import check_image, checkout
from inventory import sha

REPO = 'cbyrd01/omanywhere'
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


def receive(run_id, directory, version):
    revision = checkout()
    if not re.fullmatch('[1-9][0-9]*', run_id):
        raise ValueError('expected a numeric Actions run ID')
    info = json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/actions/runs/{run_id}']))
    expected = dict(head_sha=revision, head_branch='main', path=WORKFLOW, conclusion='success')
    if any(info.get(k) != value for k, value in expected.items()) or info['event'] not in ('workflow_dispatch', 'push'):
        raise ValueError('expected a successful main build of this exact checkout')
    directory.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        tmp = Path(tmp)
        subprocess.run(['gh', 'run', 'download', run_id, '-R', REPO, '-n', 'desktop-' + version,
                        '-D', tmp], check=True)
        encrypted = tmp / 'desktop.tar.gpg'
        verify(encrypted, revision)
        digest = (tmp / 'image.digest').read_text().strip()
        archive = tmp / 'desktop.tar'
        subprocess.run(['gpg', '--batch', '--output', archive, '--decrypt', encrypted], check=True)
        manifest = directory / 'desktop.manifest'
        extract_manifest(archive, digest, manifest)
        check_manifest(manifest, digest, revision)
        subprocess.run(['docker', 'load', '--input', archive], check=True)
        check_image(digest, version, revision)
    (directory / 'image.id').write_text(digest + '\n')
    (directory / 'build-run.txt').write_text(f'https://github.com/{REPO}/actions/runs/{run_id}\n')
    print('Verified GitHub-hosted desktop', digest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_id')
    parser.add_argument('directory', type=Path)
    parser.add_argument('version')
    receive(**vars(parser.parse_args()))
