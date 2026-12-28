"""Compare a sealed image to its installed pacman manifests without booting it."""
from collections import Counter
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

NOTICES = re.compile(r'^(?:licen[cs]es?|copying|copyright|notice|third[-_ ]?party(?:notices|licenses)?|'
                     r'patents|authors|credits|ofl)(?:[-._ ].*)?$', re.I)
RUNTIME = {'etc/hostname', 'etc/hosts', 'etc/resolv.conf'}
DB = re.compile(rb'libdb(?:_cxx|_stl)?-5\.3\.so\b')


def unescape(name):
    return re.sub(rb'\\([0-7]{3})', lambda m: bytes([int(m[1], 8)]), name).decode()


def files(stream):
    defaults = {}
    for line in stream:
        if not line.strip() or line.startswith(b'#'):
            continue
        name, *attrs = line.split()
        if name == b'/unset':
            for attr in attrs:
                defaults.pop(attr, None)
            continue
        entry = defaults | dict(a.split(b'=', 1) for a in attrs)
        if name == b'/set':
            defaults = entry
            continue
        path = unescape(name.removeprefix(b'./'))
        if not name.startswith(b'./') or path.startswith('/') or '..' in path.split('/'):
            raise ValueError('invalid package path')
        if path in ('.BUILDINFO', '.PKGINFO', '.INSTALL', '.CHANGELOG') or entry[b'type'] == b'dir':
            continue
        if entry[b'type'] == b'file':
            yield path, 'file', entry[b'sha256digest'].decode()
        elif entry[b'type'] == b'link':
            yield path, 'link', unescape(entry[b'link'])
        else:
            raise ValueError('unsupported manifest entry ' + path)


def inspect(file):
    digest = hashlib.sha256()
    candidate = False
    with file.open('rb') as stream:
        first = stream.read(4)
        digest.update(first)
        elf = first == b'\x7fELF'
        tail = b''
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            if elf and not candidate:
                candidate = bool(DB.search(tail + chunk))
                tail = chunk[-32:]
    needed = []
    if candidate:
        # Read the dynamic section as data. Never run a package binary to inspect it.
        headers = subprocess.check_output(['readelf', '-d', file])
        needed = [name.decode() for name in re.findall(rb'\(NEEDED\).*?\[([^\]]+)\]', headers)
                  if DB.fullmatch(name)]
    return digest.hexdigest(), elf, needed


def scan(root, records):
    counts, changes, notices, users = Counter(), [], [], []
    for name, kind, expected in records:
        file = root / name
        if name in RUNTIME:
            counts['runtime'] += 1
            continue
        if file.is_symlink():
            actual = os.readlink(file)
            state = 'match' if kind == 'link' and actual == expected else 'different'
        elif file.is_file():
            actual, elf, needed = inspect(file)
            state = 'match' if kind == 'file' and actual == expected else 'different'
            if elf:
                counts['elf'] += 1
            if needed:
                users.append([name, needed])
        else:
            actual, state = None, 'missing'
        counts[state] += 1
        if state != 'match':
            changes.append([name, state, expected, actual])
        if actual and (name.startswith('usr/share/licenses/') or NOTICES.match(file.name)):
            notices.append([name, actual])
    return dict(counts=counts, changes=changes, notices=notices, db_users=users)


def unowned(root, stream):
    counts, executables, users, notices = Counter(), [], [], []
    for row in csv.DictReader(stream, delimiter='\t'):
        name = row['path']
        if not name or name.startswith('/') or '..' in name.split('/'):
            raise ValueError('invalid unowned path')
        file = root / name
        if file.is_symlink():
            actual = os.readlink(file)
            counts['links'] += 1
        elif file.is_file():
            actual, elf, needed = inspect(file)
            counts['files'] += 1
            if elf or file.stat().st_mode & 0o111:
                executables.append([name, 'ELF' if elf else 'executable'])
            if needed:
                users.append([name, needed])
        else:
            raise ValueError('missing unowned file ' + name)
        if actual != row['sha256_or_symlink_target']:
            raise ValueError('changed unowned file ' + name)
        if name.startswith('usr/share/licenses/') or NOTICES.match(file.name):
            notices.append([name, actual])
    return dict(counts=counts, executables=executables, db_users=users, notices=notices)


def main(image):
    packages = {}
    for path in sorted(Path('/var/lib/pacman/local').glob('*/mtree')):
        desc = (path.parent / 'desc').read_text()
        name = desc.split('%NAME%\n')[1].splitlines()[0]
        with gzip.open(path, 'rb') as stream:
            result = scan(Path('/'), files(stream))
        result['manifest'] = hashlib.sha256(path.read_bytes()).hexdigest()
        packages[name] = result
    table = Path('/unowned.tsv')
    with table.open() as stream:
        other = unowned(Path('/'), stream)
    other['manifest'] = hashlib.sha256(table.read_bytes()).hexdigest()
    json.dump(dict(image=image, packages=packages, unowned=other), sys.stdout, indent=2)
    print()


if __name__ == '__main__':
    main(sys.argv[1])
