"""Add reviewed sources to the hosted desktop draft and restore both on a fresh runner."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from bundle import HASH, TAG, read, sha
from candidate import FILES, checkout, verify
import draft
import hosted

CONTENTS = (*FILES, 'candidate.json', 'sources.tar')


def pack(root, output, checksum):
    data = verify(root, root.name, checkout(), checksum)
    hosted.check_manifest(root / 'desktop.manifest', data['image'], data['revision'])
    output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        tmp = Path(tmp)
        archive = tmp / 'review.tar'
        source = tmp / 'sources.tar'
        subprocess.run(['docker', 'save', '-o', source, data['source']], check=True)
        with tarfile.open(archive, 'w') as tar:
            for name in CONTENTS:
                path = source if name == 'sources.tar' else root / name
                if path.is_symlink() or not path.is_file():
                    raise ValueError('invalid transfer file')
                tar.add(path, arcname=name, recursive=False)
        source.unlink()
        if archive.stat().st_size > draft.CHUNK * (draft.MAX_PARTS - 1):
            raise ValueError('transfer too large for the hosted job')
        digest = sha(archive)
        subprocess.run(['split', '-d', '-a', '3', '-b', str(draft.CHUNK), archive,
                        output / 'review-'], check=True)
    (output / 'digest').write_text(digest + '\n')
    print('Candidate SHA-256', checksum)
    print('Transfer SHA-256', digest)


def stage(directory, number):
    tag, groups = draft.inspect(number, checkout())
    parts = sorted(directory.glob('review-*'))
    if not parts or len(parts) + len(groups['desktop']) > draft.MAX_PARTS:
        raise ValueError('invalid transfer size')
    digest = hashlib.sha256()
    for i, part in enumerate(parts):
        if part.name != f'review-{i:03d}' or part.is_symlink() or not part.is_file():
            raise ValueError('invalid review part')
        if not 0 < part.stat().st_size <= draft.CHUNK:
            raise ValueError('invalid review part')
        with part.open('rb') as f:
            while block := f.read(1024**2):
                digest.update(block)
    if digest.hexdigest() != (directory / 'digest').read_text().strip():
        raise ValueError('transfer checksum mismatch')
    # No --clobber. A retry must never replace an existing review.
    subprocess.run(['gh', 'release', 'upload', tag, '-R', draft.REPO, *parts], check=True)
    actual, uploaded = draft.inspect(number, checkout(), reviewed=True)
    if actual != tag or uploaded['desktop'] != groups['desktop'] or uploaded['image.digest'] != groups['image.digest']:
        raise ValueError('desktop changed during staging')
    if [a['digest'] for a in uploaded['review']] != ['sha256:' + sha(p) for p in parts]:
        raise ValueError('uploaded review does not match the local parts')
    print('Staged for review in draft', number, tag)
    print('Transfer SHA-256', digest.hexdigest())


def extract(archive, root, checksum):
    remaining = set(CONTENTS)
    with tarfile.open(archive, 'r:') as tar:
        for member in tar:
            if member.name not in remaining or not member.isfile():
                raise ValueError('unexpected transfer entry')
            remaining.remove(member.name)
            with tar.extractfile(member) as src, (root / member.name).open('xb') as dst:
                shutil.copyfileobj(src, dst, 1024**2)
    if remaining or sha(root / 'candidate.json') != checksum:
        raise ValueError('incomplete transfer or wrong candidate')


def restore(archive, root, digest, checksum, revision, tag, groups):
    if sha(archive) != digest:
        raise ValueError('transfer checksum mismatch')
    extract(archive, root, checksum)
    archive.unlink()
    data = read(root / 'candidate.json')
    if data['revision'] != revision or data['tag'] != root.name:
        raise ValueError('wrong transfer version')
    if data['files'] != {name: sha(root / name) for name in FILES}:
        raise ValueError('review files changed')
    run_id = tag.split('-')[1]
    if (root / 'build-run.txt').read_text().strip() != f'https://github.com/{draft.REPO}/actions/runs/{run_id}':
        raise ValueError('wrong hosted build')
    hosted.load(groups, archive.parent, revision, root.name, data['image'])
    source = root / 'sources.tar'
    subprocess.run(['docker', 'load', '-i', source], check=True, stdout=subprocess.DEVNULL)
    source.unlink()


def receive():
    number, digest = os.environ['TRANSFER_DRAFT'], os.environ['TRANSFER_SHA256']
    version, revision = os.environ['RELEASE_VERSION'], os.environ['GITHUB_SHA']
    checksum = os.environ['REVIEWED_SHA256']
    if not (TAG.fullmatch(version) and HASH.fullmatch(checksum) and HASH.fullmatch(digest)):
        raise ValueError('invalid dispatch')
    tag, groups = draft.inspect(number, revision, reviewed=True)
    root = Path(os.environ['RELEASE_ROOT']) / version
    root.mkdir(mode=0o700, parents=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        archive = Path(tmp) / 'review.tar'
        draft.download(groups['review'], archive)
        restore(archive, root, digest, checksum, revision, tag, groups)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    create = commands.add_parser('pack')
    create.add_argument('root', type=Path)
    create.add_argument('output', type=Path)
    create.add_argument('checksum')
    upload = commands.add_parser('stage')
    upload.add_argument('directory', type=Path)
    upload.add_argument('number')
    commands.add_parser('receive')
    args = parser.parse_args()
    if args.command == 'pack':
        pack(args.root.resolve(), args.output.resolve(), args.checksum)
    elif args.command == 'stage':
        stage(args.directory.resolve(), args.number)
    else:
        receive()
