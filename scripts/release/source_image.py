"""Build an inert companion image and check its entire contents without starting it."""
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

from bundle import HASH, read

REPO = 'ghcr.io/cbyrd01/omanywhere'
PROJECT = 'https://github.com/cbyrd01/omanywhere'
INDEX = ['README.txt', 'notices.tsv', 'packages.tsv', 'sources.tsv']


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def manifest(data, digest):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('wrong source manifest')
    files = {}
    for line in data.decode().splitlines():
        checksum, path = line.split('  ', 1)
        if not HASH.fullmatch(checksum) or path in files or not (
                path in INDEX or re.fullmatch(r'part-[0-9]{3}/(?:[a-z]+/)?[A-Za-z0-9][A-Za-z0-9._+-]*', path)):
            raise ValueError(f'invalid manifest entry: {path}')
        files[path] = checksum
    if not set(INDEX) <= files.keys():
        raise ValueError('missing index')
    return files


def verify_export(stream, digest):
    actual = {}
    expected = None
    with tarfile.open(fileobj=stream, mode='r|', bufsize=1024 * 1024) as archive:
        for member in archive:
            if member.isdir():
                continue
            name = member.name.removeprefix('./')
            if not member.isfile() or name in actual:
                raise ValueError(f'unexpected file: {name}')
            with archive.extractfile(member) as f:
                if name == 'SHA256SUMS':
                    if expected is not None or member.size > 16 * 1024**2:
                        raise ValueError('invalid manifest')
                    expected = manifest(f.read(), digest)
                else:
                    actual[name] = hashlib.file_digest(f, 'sha256').hexdigest()
        # Drain Docker's trailing tar padding before closing the pipe.
        while stream.read(1024 * 1024):
            pass
    if expected != actual:
        raise ValueError('source image contents differ from manifest')
    print('Verified', len(actual), 'source files and indexes', flush=True)


def verify_image(image, digest):
    container = docker('create', '--pull=never', '--network=none', image, '/unused')
    try:
        with subprocess.Popen(['docker', 'cp', container + ':/sources/.', '-'], stdout=subprocess.PIPE) as cp:
            verify_export(cp.stdout, digest)
        if cp.returncode:
            raise ValueError('failed to export source image')
    finally:
        docker('rm', container)


def build(root):
    review = read(root / 'private-review.json')
    tag = review['tag']
    context = root / 'sources'
    files = manifest((context / 'SHA256SUMS').read_bytes(), review['manifest'])
    paths = {str(p.relative_to(context)) for p in context.rglob('*') if p.is_symlink() or not p.is_dir()}
    if paths != files.keys() | {'SHA256SUMS'} or any((context / p).is_symlink() for p in paths):
        raise ValueError('unexpected build context')
    parts = sorted({name.split('/')[0] for name in files if '/' in name})
    lines = ['FROM scratch', *(f'COPY {part} /sources/{part}/' for part in parts),
             'COPY SHA256SUMS ' + ' '.join(INDEX) + ' /sources/']
    with tempfile.TemporaryDirectory() as tmp:
        iid = Path(tmp) / 'id'
        subprocess.run(['docker', 'build', '--network=none', '--load', '--provenance=false',
                        '--label', 'org.opencontainers.image.source=' + PROJECT,
                        '--label', 'org.opencontainers.image.revision=' + review['revision'],
                        '--label', 'org.opencontainers.image.version=' + tag + '-source',
                        '--iidfile', iid, '-f', '-', context],
                       input='\n'.join(lines) + '\n', text=True, check=True)
        image = docker('image', 'inspect', '--format', '{{.Id}}', iid.read_text().strip())
    print('Source image', image, flush=True)
    (root / 'source.id').write_text(image + '\n')
    verify_image(image, review['manifest'])


if __name__ == '__main__':
    build(Path(sys.argv[1]))
