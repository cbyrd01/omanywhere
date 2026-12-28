"""Prepare the public files locally, with a separate private checksum for dispatch."""
import argparse
import csv
import json
from pathlib import Path
import re
import shutil
import subprocess

from bundle import HASH, TAG, check_version, read, sha
from source_image import PROJECT, REPO, docker, manifest, verify_image

ASSETS = ('image.digest', 'omanywhere.tar.gz', 'run', 'packages.tsv', 'SOURCES.md', 'SHA256SUMS')
FILES = (*ASSETS, 'release.md', 'private-review.json', 'tests.json', 'desktop.manifest', 'build-run.txt')


def checkout():
    def git(*args):
        return subprocess.check_output(['git', *args], text=True).strip()
    if git('status', '--porcelain'):
        raise ValueError('prepare from a clean checkout')
    return git('rev-parse', 'HEAD')


def check_image(image, version, revision, packages=None):
    if not re.fullmatch('sha256:[0-9a-f]{64}', image):
        raise ValueError('invalid image digest')
    info, = json.loads(docker('image', 'inspect', image))
    if (info['Descriptor']['digest'] != image or info['Id'] != image or
            info['Os'] != 'linux' or info['Architecture'] != 'amd64'):
        raise ValueError('expected a linux/amd64 Docker image using the containerd store')
    labels = info['Config']['Labels']
    required = {'org.opencontainers.image.version': version,
                'org.opencontainers.image.source': PROJECT,
                'org.opencontainers.image.revision': revision}
    if packages:
        check_version(version, packages['omarchy'])
        required['io.omanywhere.sources'] = f'{REPO}:{version}-source'
        for name in ('gliff', 'hyprland', 'omarchy'):
            required['io.omanywhere.' + name] = packages[name]
    if any(labels.get(key) != value for key, value in required.items()):
        raise ValueError(f'image labels do not match {version}')


def validate(root, tag, revision, source):
    review = read(root / 'private-review.json')
    if not TAG.fullmatch(tag) or review['tag'] != tag or review['revision'] != revision:
        raise ValueError('wrong version or checkout')
    with (root / 'packages.tsv').open() as f:
        packages = {row['name']: row['version'] for row in csv.DictReader(f, delimiter='\t')}
    check_image(review['image'], tag, revision, packages)
    check_image(source, tag + '-source', revision)
    if (root / 'image.digest').read_text() != review['image'] + '\n':
        raise ValueError('incorrect desktop digest')
    if 'sha256:' + sha(root / 'desktop.manifest') != review['image']:
        raise ValueError('wrong hosted manifest')
    return packages


def test_image(root, image):
    revision = checkout()
    subprocess.run(['make', '-o', 'image', 'test', 'IMAGE=' + image], check=True)
    if checkout() != revision:
        raise ValueError('checkout changed during tests')
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'tests.json').open('x') as f:
        json.dump(dict(image=image, revision=revision), f)


def bootstrap(tag, archive):
    if not TAG.fullmatch(tag):
        raise ValueError('invalid launcher version')
    template = Path(__file__).with_name('run').read_text()
    return template.replace('@VERSION@', tag).replace('@SHA256@', sha(archive))


def package_launcher(root, revision, tag):
    if f'default_release={tag}' not in Path('lib/release.bash').read_text().splitlines():
        raise ValueError('launcher version does not match the release')
    archive = root / 'omanywhere.tar.gz'
    subprocess.run(['git', 'archive', '--format=tar.gz', '--prefix=omanywhere/',
                    '-o', archive, revision, 'bin', 'lib', 'host', 'docs', 'compose.yaml',
                    'LICENSE', 'LICENSES', 'README.md', 'SECURITY.md', 'THIRD_PARTY_NOTICES.md'], check=True)
    (root / 'run').write_text(bootstrap(tag, archive))
    subprocess.run(['bash', '-n', root / 'run'], check=True)


def prepare(root):
    revision = checkout()
    review = read(root / 'private-review.json')
    tag, image = review['tag'], review['image']
    source = (root / 'source.id').read_text().strip()
    entries = manifest((root / 'sources/SHA256SUMS').read_bytes(), review['manifest'])
    shutil.copyfile(root / 'sources/packages.tsv', root / 'packages.tsv')
    if sha(root / 'packages.tsv') != entries['packages.tsv']:
        raise ValueError('package index changed')
    (root / 'image.digest').write_text(image + '\n')
    p = validate(root, tag, revision, source)
    if read(root / 'tests.json') != dict(image=image, revision=revision):
        raise ValueError('test results do not match the image and checkout')
    package_launcher(root, revision, tag)
    url = f'{PROJECT}/releases/download/{tag}'
    run = (root / 'build-run.txt').read_text().strip()
    if not re.fullmatch(re.escape(PROJECT) + r'/actions/runs/[1-9][0-9]*', run):
        raise ValueError('invalid build URL')
    (root / 'SOURCES.md').write_text(f"""# Omanywhere {tag} sources and notices

[Installed packages]({url}/packages.tsv) · [Build instructions]({PROJECT}/tree/{revision}#build-from-source)

The desktop and its sources are separate downloads. To get the sources,
build recipes and license notices without running the source image, use
an empty directory on a Linux host with Docker, Cosign 3 and GNU coreutils.

```sh
set -e
image={REPO}@{source}
cosign verify --certificate-identity {PROJECT}/.github/workflows/release.yml@refs/heads/main --certificate-oidc-issuer https://token.actions.githubusercontent.com -a version={tag}-source "$image"
docker pull "$image"
id=$(docker create --network none "$image" /unused)
trap 'docker rm "$id" >/dev/null' EXIT
docker cp "$id:/sources/." .
echo '{review['manifest']}  SHA256SUMS' | sha256sum -c -
sha256sum -c SHA256SUMS
```

Open README.txt, then look up the package base in sources.tsv and notices.tsv.
The source tag is `{REPO}:{tag}-source`.
""")
    (root / 'release.md').write_text(f"""Omanywhere {tag} runs Omarchy {p['omarchy']} on Linux x86-64.
It includes Gliff {p['gliff']}, Hyprland {p['hyprland']}, Chromium and Pi.

On a Linux desktop with a supported GPU, Docker 29+, curl, Cosign 3
and a key in your SSH agent, install the launcher and start a desktop.

```sh
curl -fsSL {url}/run | bash
```

Or clone the release and run it from the checkout.

```sh
git clone --depth 1 --branch {tag} {PROJECT}.git && cd omanywhere && bin/omanywhere up desk --release {tag}
```

Run `~/.local/bin/omanywhere ssh-config desk` (or `bin/omanywhere ssh-config desk`
in the checkout) and copy the result into `~/.ssh/config`.
Then run `gliff --headless omanywhere-desk` or connect with Glifftop.
SSH listens on localhost. The default account has passwordless sudo.

[Host setup and CPU-only desktops]({PROJECT}/blob/{revision}/docs/usage.md) · [Security]({PROJECT}/blob/{revision}/SECURITY.md) · [Sources and notices]({url}/SOURCES.md)

[GitHub-hosted build and tests]({run}) · [Verify provenance]({PROJECT}/blob/{revision}/SECURITY.md#verify-the-desktop-build)

Desktop `{REPO}:{tag}`
Digest `{image}`
Commit `{revision}`
""")
    (root / 'SHA256SUMS').write_text(''.join(f'{sha(root / f)}  {f}\n' for f in ASSETS[:-1]))
    record = dict(tag=tag, revision=revision, image=image, source=source,
                  files={name: sha(root / name) for name in FILES})
    path = root / 'candidate.json'
    with path.open('x') as f:
        f.write(json.dumps(record, indent=2) + '\n')
    print('Prepared locally. Review the evidence before approving', sha(path))


def verify(root, tag, revision, checksum):
    path = root / 'candidate.json'
    if not HASH.fullmatch(checksum) or sha(path) != checksum:
        raise ValueError('candidate checksum mismatch')
    data = read(path)
    if data['tag'] != tag or data['revision'] != revision or revision != checkout():
        raise ValueError('dispatch does not match candidate')
    if data['files'] != {name: sha(root / name) for name in FILES}:
        raise ValueError('candidate files changed')
    if (root / 'run').read_text() != bootstrap(tag, root / 'omanywhere.tar.gz'):
        raise ValueError('installer does not match launcher archive')
    validate(root, tag, revision, data['source'])
    review = read(root / 'private-review.json')
    if review['image'] != data['image']:
        raise ValueError('desktop image changed')
    verify_image(data['source'], review['manifest'])
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--test', metavar='IMAGE_ID')
    modes.add_argument('--check', metavar='CANDIDATE_SHA256')
    args = parser.parse_args()
    if args.test:
        test_image(args.root, args.test)
    elif args.check:
        verify(args.root, read(args.root / 'private-review.json')['tag'], checkout(), args.check)
    else:
        prepare(args.root)
