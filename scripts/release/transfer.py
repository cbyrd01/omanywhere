"""Move a reviewed candidate to a fresh runner without sharing the review host's keys."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile

from bundle import HASH, TAG, read, sha
from candidate import FILES, checkout, verify
from hosted import REPO, check_manifest

IMAGES = {'desktop.tar': 'image', 'sources.tar': 'source'}
CONTENTS = (*FILES, 'candidate.json', *IMAGES)
CHUNK = 1024**3
# The current pair totals 8 GiB compressed and about 30 GiB unpacked.
# Revisit the hosted runner's disk budget before increasing this cap.
MAX_PARTS = 12


def crypt(source, target, password, decrypt=False):
    if not HASH.fullmatch(password):
        raise ValueError('expected a fresh 256-bit transfer password')
    with tempfile.TemporaryDirectory() as keyring:
        subprocess.run(['gpg', '--no-options', '--homedir', keyring, '--batch',
                        '--pinentry-mode', 'loopback', '--passphrase-fd', '0',
                        '--output', target, '--decrypt' if decrypt else '--symmetric',
                        *([] if decrypt else ['--compress-algo', 'none', '--cipher-algo', 'AES256']),
                        source], input=password + '\n', text=True, check=True)


def pack(root, output, checksum):
    data = verify(root, root.name, checkout(), checksum)
    check_manifest(root / 'desktop.manifest', data['image'], data['revision'])
    output.mkdir(mode=0o700)
    password = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        tmp = Path(tmp)
        archive, encrypted = tmp / 'transfer.tar', tmp / 'encrypted'
        with tarfile.open(archive, 'w') as tar:
            for name in CONTENTS:
                if name in IMAGES:
                    path = tmp / name
                    subprocess.run(['docker', 'save', '-o', path, data[IMAGES[name]]], check=True)
                else:
                    path = root / name
                if path.is_symlink() or not path.is_file():
                    raise ValueError('invalid transfer file')
                tar.add(path, arcname=name, recursive=False)
        crypt(archive, encrypted, password)
        if encrypted.stat().st_size > CHUNK * MAX_PARTS:
            raise ValueError('transfer too large for the hosted job')
        digest = sha(encrypted)
        subprocess.run(['split', '-d', '-a', '3', '-b', str(CHUNK), encrypted, output / 'part-'], check=True)
    (output / 'password').write_text(password + '\n')
    (output / 'digest').write_text(digest + '\n')
    print('Candidate SHA-256', checksum)
    print('Transfer SHA-256', digest)


def parts(info, digest, revision):
    if (not HASH.fullmatch(digest) or info['tag_name'] != 'transfer-' + digest or
            info['draft'] is not True or info['target_commitish'] != revision):
        raise ValueError('wrong transfer draft or revision')
    assets = sorted(info['assets'], key=lambda a: a['name'])
    if not 1 <= len(assets) <= MAX_PARTS:
        raise ValueError('invalid transfer size')
    for i, asset in enumerate(assets):
        if (asset['name'] != f'part-{i:03d}' or asset['state'] != 'uploaded' or
                not 0 < asset['size'] <= CHUNK or not isinstance(asset['id'], int)):
            raise ValueError('unexpected transfer asset')
    return assets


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


def restore(encrypted, root, password, digest, checksum, revision):
    if sha(encrypted) != digest:
        raise ValueError('transfer checksum mismatch')
    archive = encrypted.with_suffix('.tar')
    crypt(encrypted, archive, password, decrypt=True)
    encrypted.unlink()
    extract(archive, root, checksum)
    archive.unlink()
    data = read(root / 'candidate.json')
    if data['revision'] != revision or data['tag'] != root.name:
        raise ValueError('wrong transfer version')
    for name in IMAGES:
        path = root / name
        subprocess.run(['docker', 'load', '-i', path], check=True, stdout=subprocess.DEVNULL)
        path.unlink()


def receive():
    draft, digest = os.environ['TRANSFER_DRAFT'], os.environ['TRANSFER_SHA256']
    tag, revision = os.environ['RELEASE_VERSION'], os.environ['GITHUB_SHA']
    password = os.environ.pop('TRANSFER_PASSWORD')
    checksum = os.environ['REVIEWED_SHA256']
    if not (TAG.fullmatch(tag) and HASH.fullmatch(checksum) and re.fullmatch('[1-9][0-9]*', draft)):
        raise ValueError('invalid dispatch')
    if not HASH.fullmatch(password):
        raise ValueError('missing or invalid release environment secret')
    root = Path(os.environ['RELEASE_ROOT']) / tag
    root.mkdir(mode=0o700, parents=True)
    api = f'repos/{REPO}/releases/'
    info = json.loads(subprocess.check_output(['gh', 'api', api + draft]))
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        encrypted = Path(tmp) / 'encrypted'
        with encrypted.open('xb') as out:
            for asset in parts(info, digest, revision):
                subprocess.run(['gh', 'api', api + 'assets/' + str(asset['id']),
                                '-H', 'Accept: application/octet-stream'], stdout=out, check=True)
        restore(encrypted, root, password, digest, checksum, revision)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    create = commands.add_parser('pack')
    create.add_argument('root', type=Path)
    create.add_argument('output', type=Path)
    create.add_argument('checksum')
    commands.add_parser('receive')
    args = parser.parse_args()
    if args.command == 'pack':
        pack(args.root.resolve(), args.output.resolve(), args.checksum)
    else:
        receive()
