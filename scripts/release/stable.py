"""Check the signed Omarchy stable package. Never install it or build an image."""
import argparse
import base64
from pathlib import Path
import re
import subprocess
import tempfile

from bundle import TAG, sha
from inventory import fields

MIRROR = 'https://pkgs.omarchy.org/stable/x86_64/'
SIGNER = '40DFB630FF42BCFFB047046CF0134EE680CAC571'
PACKAGE = re.compile(r'((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))-(\d+(?:\.\d+)*)', re.ASCII)
LAUNCHER = Path('lib/release.bash')
TARGET = Path('patches/omarchy/target')


def download(name, dest):
    subprocess.run(['curl', '-qfsSL', '--proto', '=https', '--proto-redir', '=https',
                    '--retry', '2', '--max-time', '90', '--max-filesize', '67108864',
                    '-o', dest, MIRROR + name], check=True)


def member(archive, name):
    return subprocess.check_output(['tar', '-xOf', archive, '--wildcards', name])


def verify_package(work):
    db = work / 'omarchy.db'
    download(db.name, db)
    desc = member(db, 'omarchy-[0-9]*/desc').decode()
    item = fields(desc)
    version = item['VERSION']
    filename = f'omarchy-{version}-x86_64.pkg.tar.zst'
    if (desc.count('%FILENAME%') != 1 or item['NAME'] != 'omarchy' or
            not PACKAGE.fullmatch(version) or item['FILENAME'] != filename):
        raise ValueError('unexpected stable package')
    package = work / filename
    download(filename, package)
    if sha(package) != item['SHA256SUM']:
        raise ValueError('stable package checksum mismatch')
    signature = work / 'package.sig'
    signature.write_bytes(base64.b64decode(item['PGPSIG'], validate=True))
    keys = Path('image/keys')
    subprocess.run(['sha256sum', '--strict', '--quiet', '-c', 'SHA256SUMS'], cwd=keys, check=True)
    ring = work / 'trusted.gpg'
    subprocess.run(['gpg', '--batch', '--dearmor', '-o', ring, keys / 'omarchy.gpg'], check=True)
    status = subprocess.check_output(['gpgv', '--homedir', work, '--keyring', ring,
                                      '--status-fd=1', signature, package], text=True)
    if not any(line.startswith(f'[GNUPG:] VALIDSIG {SIGNER} ') for line in status.splitlines()):
        raise ValueError('unexpected package signer')
    metadata = member(package, '.PKGINFO').decode().splitlines()
    for key, value in [('pkgname', 'omarchy'), ('pkgver', version), ('arch', 'x86_64')]:
        if [line for line in metadata if line.startswith(key + ' = ')] != [f'{key} = {value}']:
            raise ValueError(f'wrong signed package {key}')
    return version, package


def check_patches(package, work):
    # Copy only the regular file contents named by the local patch headers.
    patches = sorted(TARGET.parent.glob('*.patch'))
    if bool(patches) != TARGET.exists():
        raise ValueError('check the Omarchy patch target')
    tree = work / 'tree'
    tree.mkdir()
    for patch in patches:
        for name in re.findall(r'^--- a/(\S+)', patch.read_text(), re.M):
            dest = tree / name
            if '..' in Path(name).parts or Path(name).is_absolute():
                raise ValueError('invalid patch path')
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(member(package, 'usr/share/omarchy/' + name))
        subprocess.run(['patch', '-p1', '--batch', '--forward', '--fuzz=0'], cwd=tree,
                       input=patch.read_bytes(), check=True)


def next_tag(current, target, stable, tags, revision=False):
    if not TAG.fullmatch(current) or not PACKAGE.fullmatch(stable):
        raise ValueError('invalid version')
    version, pkgrel = stable.split('-')
    upstream, suffix = current[1:].split('-r')
    def numbers(value):
        return tuple(map(int, value.split('.')))
    if numbers(version) < numbers(upstream):
        raise ValueError('stable mirror is behind the launcher')
    if target:
        if not PACKAGE.fullmatch(target):
            raise ValueError('invalid patch target')
        old, previous = target.split('-')
        if (numbers(version), numbers(pkgrel)) < (numbers(old), numbers(previous)):
            raise ValueError('stable mirror is behind the patch target')
    if upstream == version and (not target or target == stable) and not revision:
        return current
    if revision and (upstream != version or current not in tags):
        raise ValueError('request a new revision only after tagging the current version')
    used = [int(t.split('-r')[1]) for t in tags if TAG.fullmatch(t) and t.startswith('v' + version + '-r')]
    if upstream == version:
        used.append(int(suffix))
    return f'v{version}-r{max(used, default=0) + 1}'


def propose(stable, tags, revision=False, write=False):
    current, = re.findall(r'^default_release=(\S+)$', LAUNCHER.read_text(), re.M)
    target = None
    if TARGET.exists():
        target, = re.findall(r"^package='omarchy (\S+)'$", TARGET.read_text(), re.M)
    tag = next_tag(current, target, stable, tags, revision)
    if write and tag != current:
        LAUNCHER.write_text(LAUNCHER.read_text().replace('default_release=' + current, 'default_release=' + tag))
        if target:
            TARGET.write_text(TARGET.read_text().replace(f"package='omarchy {target}'", f"package='omarchy {stable}'"))
    return current, tag


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='update the launcher and patch target')
    parser.add_argument('--revision', action='store_true', help='propose another revision for the tagged version')
    parser.add_argument('--output', type=Path, help='GitHub Actions output file')
    args = parser.parse_args()
    tags = subprocess.check_output(['git', 'tag', '--list', 'v*-r*'], text=True).splitlines()
    with tempfile.TemporaryDirectory() as tmp:
        stable, package = verify_package(Path(tmp))
        print(f'Verified omarchy {stable}', flush=True)
        check_patches(package, Path(tmp))
    current, tag = propose(stable, tags, args.revision, args.write)
    print(f'Current {current}, proposed {tag}')
    if args.output:
        with args.output.open('a') as out:
            print(f'tag={tag}\npackage={stable}\nchanged={str(tag != current).lower()}', file=out)


if __name__ == '__main__':
    main()
