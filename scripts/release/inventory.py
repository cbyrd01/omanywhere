"""Inside a disposable copy of the sealed stock image, before systemd boots."""
import base64
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile

DB = Path('/var/lib/pacman')
OUT = Path('/evidence')
EXCLUDED = {'google-chrome', 'obsidian', 'superwhisper-bin'}


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def fields(text):
    return {key.strip('%'): value for block in text.strip().split('\n\n')
            if '\n' in block for key, value in [block.split('\n', 1)]}


def flags(name, license):
    result = []
    # Include conditional source requirements and alternative licenses.
    if re.search(r'GPL|MPL|CDDL|EPL|CPL|OSL|EUPL|CeCILL|Sleepycat|Artistic|SISSL|GFDL',
                 license, re.I):
        result.append('source-review')
    if not license or re.search(r'custom|LicenseRef|proprietary|nonfree|unknown|\bNC\b|commercial', license, re.I):
        result.append('terms-review')
    if name.endswith('-bin'):
        result.append('binary-input')
    if re.search('font|theme|wallpaper|^ttf-|^otf-', name) or re.search(r'\b(?:OFL|CC-BY)\b', license, re.I):
        result.append('art-review')
    return result


def match(local, repo, entry):
    for key in ('NAME', 'VERSION', 'ARCH', 'BUILDDATE'):
        if local[key] != entry[key]:
            raise ValueError(f"{local['NAME']}: {key} differs in {repo}")
    if not re.fullmatch('[a-f0-9]{64}', entry['SHA256SUM']):
        raise ValueError('missing archive checksum')
    filename = entry['FILENAME']
    if not re.fullmatch(r'[a-zA-Z0-9@._+:-]+\.pkg\.tar\.[a-z0-9]+', filename):
        raise ValueError(f'unsafe filename: {filename}')
    return dict(repo=repo, filename=filename, sha256=entry['SHA256SUM'])


def installed():
    if Path('/usr/share/omanywhere/patches').exists():
        raise ValueError('only stock images are supported')
    rows, owners = {}, set()
    for desc in sorted(DB.glob('local/*/desc')):
        local = fields(desc.read_text())
        name = local['NAME']
        if name in rows or not re.fullmatch('[a-zA-Z0-9@._+-]+', name) or name in ('.', '..'):
            raise ValueError(f'invalid or repeated package: {name}')
        license = ' | '.join(local.get('LICENSE', '').splitlines())
        rows[name] = dict(name=name, version=local['VERSION'], base=local.get('BASE', name),
                          arch=local['ARCH'], license=license, validation=','.join(local['VALIDATION'].splitlines()),
                          flags=flags(name, license), local=local)
        owners.update(fields((desc.parent / 'files').read_text()).get('FILES', '').splitlines())
    if EXCLUDED.intersection(rows) or not {'chromium', 'omarchy', 'omanywhere'} <= rows.keys():
        raise ValueError('unexpected desktop package selection')
    rows['omanywhere']['repo'] = 'local'
    for repo in ('omarchy', 'core', 'extra'):
        path = DB / 'sync' / (repo + '.db')
        shutil.copyfile(path, OUT / path.name)
        with tarfile.open(path, 'r|*') as db:
            for member in db:
                if not member.name.endswith('/desc'):
                    continue
                entry = fields(db.extractfile(member).read().decode())
                row = rows.get(entry['NAME'])
                if row is not None and 'repo' not in row:
                    row.update(match(row['local'], repo, entry))
                    row['signature'] = entry.get('PGPSIG')
    for row in rows.values():
        if 'repo' not in row:
            raise ValueError('no repository record: ' + row['name'])
        del row['local']
    return rows, owners


def filesystem(owners):
    # Run before initializing pacman's disposable keyring. Omit Docker's mounts.
    skip = {'dev', 'proc', 'sys', 'evidence', '.dockerenv', 'etc/resolv.conf',
            'etc/hosts', 'etc/hostname'}
    with (OUT / 'unowned.tsv').open('w') as f:
        writer = csv.writer(f, delimiter='\t')
        writer.writerow(['path', 'sha256_or_symlink_target'])
        for root, dirs, files in os.walk('/'):
            dirs.sort()
            for name in sorted(dirs + files):
                p = Path(root) / name
                path = str(p.relative_to('/'))
                if path in skip or p.is_symlink():
                    if name in dirs:
                        dirs.remove(name)
                    if path in skip:
                        continue
                elif not p.is_file():
                    continue
                if path not in owners:
                    writer.writerow([path, os.readlink(p) if p.is_symlink() else sha(p)])
    with tarfile.open(OUT / 'licenses.tar.gz', 'w:gz') as archive:
        archive.add('/usr/share/licenses', arcname='usr/share/licenses')


def download(rows):
    # The sealed image enables multilib for users. It was not used by the build
    # and has no frozen index. Never synchronize or upgrade during capture.
    config = Path('/etc/pacman.conf').read_text().split('[multilib]')[0]
    if not re.search(r'^SigLevel\s*=\s*Required DatabaseOptional$', config, re.M):
        raise ValueError('expected required package signatures')
    Path('/tmp/inventory.conf').write_text(config)
    subprocess.run(['pacman-key', '--init'], check=True)
    subprocess.run(['pacman-key', '--populate', 'archlinux', 'omarchy'], check=True)
    targets = [f"{p['repo']}/{p['name']}" for p in rows.values() if p['repo'] != 'local']
    subprocess.run(['pacman', '--config', '/tmp/inventory.conf', '-Swdd', '--noconfirm',
                    *targets], check=True)


def metadata(row):
    path = Path('/var/cache/pacman/pkg') / row['filename']
    if sha(path) != row['sha256']:
        raise ValueError(f'wrong archive: {path}')
    dest = OUT / 'packages' / row['name']
    dest.mkdir(parents=True)
    sig = Path(str(path) + '.sig')
    signature = row.pop('signature')
    (dest / 'signature').write_bytes(base64.b64decode(signature, validate=True) if signature else sig.read_bytes())
    # Read members as data. No extraction of package-controlled paths.
    with tarfile.open(path, 'r|*') as pkg:
        for m in pkg:
            if m.name in ('.BUILDINFO', '.PKGINFO', '.MTREE'):
                if not m.isfile():
                    raise ValueError(f'invalid metadata: {path}')
                (dest / m.name).write_bytes(pkg.extractfile(m).read())
            if all((dest / n).exists() for n in ('.BUILDINFO', '.PKGINFO', '.MTREE')):
                break
            if not m.name.startswith('.'):
                break
    if not (dest / '.PKGINFO').is_file():
        raise ValueError(f'missing .PKGINFO: {path}')
    mtree = DB / 'local' / (row['name'] + '-' + row['version']) / 'mtree'
    if sha(mtree) != sha(dest / '.MTREE'):
        raise ValueError(f'installed file manifest differs: {path}')
    build = (dest / '.BUILDINFO').read_text()
    for key, field in [('pkgname', 'name'), ('pkgbase', 'base'), ('pkgver', 'version'), ('pkgarch', 'arch')]:
        if f'{key} = {row[field]}' not in build.splitlines():
            raise ValueError(f'wrong {key}: {path}')
    row['recipe'] = re.search(r'^pkgbuild_sha256sum = ([0-9a-f]{64})$', build, re.M)[1]


def main(image, revision, uid, gid):
    rows, owners = installed()
    filesystem(owners)
    download(rows)
    for row in rows.values():
        if row['repo'] != 'local':
            metadata(row)
        else:
            with tarfile.open(OUT / 'omanywhere.tar.gz') as src:
                data = src.extractfile('omanywhere/package/omanywhere/PKGBUILD').read()
            row.update(sha256=sha(OUT / 'omanywhere.tar.gz'), recipe=hashlib.sha256(data).hexdigest())
    with (OUT / 'packages.tsv').open('w') as f:
        keys = 'repo name version base arch license validation flags sha256 recipe'.split()
        writer = csv.writer(f, delimiter='\t')
        writer.writerow(keys)
        for row in rows.values():
            writer.writerow([','.join(row[k]) if k == 'flags' else row[k] for k in keys])
    hashes = {str(p.relative_to(OUT)): sha(p) for p in sorted(OUT.rglob('*')) if p.is_file()}
    report = dict(image=image, revision=revision, packages=list(rows.values()), files=hashes)
    (OUT / 'inventory.json').write_text(json.dumps(report, indent=2) + '\n')
    for p in [*OUT.rglob('*'), OUT]:
        os.chown(p, int(uid), int(gid))
    print(f"{len(rows)} packages in {image}, Omarchy {rows['omarchy']['version']}")


if __name__ == '__main__':
    main(*sys.argv[1:])
