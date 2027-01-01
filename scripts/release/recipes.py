"""Collect recipe trees matching the PKGBUILD hashes in a stock inventory."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
from urllib.parse import quote

from inventory import flags, sha

ARCH = 'https://gitlab.archlinux.org/archlinux/packaging/packages'
OMARCHY = 'https://github.com/omacom/omarchy-pkgs.git'


def verified_inventory(directory):
    report = json.loads((directory / 'inventory.json').read_text())
    for path, expected in report['files'].items():
        if sha(directory / path) != expected:
            raise ValueError(f'inventory file changed: {path}')
    # Apply current review rules to older captures without modifying evidence.
    for pkg in report.get('packages', []):
        pkg['flags'] = sorted(set(pkg['flags']) | set(flags(pkg['name'], pkg['license'])))
    return report


def arch_url(base, version):
    # Arch tags encode the epoch with a dash instead of a colon.
    tag = quote(version.replace(':', '-'), safe='+')
    return f'{ARCH}/{base}/-/archive/{tag}/{base}-{tag}.tar.gz'


def verify_recipe(path, expected):
    with tarfile.open(path) as archive:
        commits = archive.pax_headers.get('comment', '')
        if not re.fullmatch('[0-9a-f]{40}', commits):
            raise ValueError('no git commit in archive')
        recipes = [m for m in archive if m.name.count('/') == 1 and m.name.endswith('/PKGBUILD')]
        if len(recipes) != 1 or not recipes[0].isfile():
            raise ValueError('missing or ambiguous PKGBUILD')
        content = archive.extractfile(recipes[0]).read()
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError('PKGBUILD differs from .BUILDINFO')
    return commits


# The upstream workflow changed pkgrel in the build workspace, without
# committing the resulting PKGBUILDs. Keep the workflow with these recipes.
HOTFIX = '425b4eeabc59bfc3e56fe2a12927a928012297db'
WORKFLOW = '.github/workflows/hotfix-hyprland-cua-rc-stable.yml'
HOTFIXES = {('hyprland', '0.57.2-12.1'), ('omarchy-hyprland-titlebars', '0.7.4-1.1')}


def omarchy_recipe(repo, base, version, expected, dest):
    def git(*args):
        return subprocess.check_output(['git', '--git-dir', repo, *args], stderr=subprocess.PIPE)

    folder = f'pkgbuilds/{base}'
    recipe = folder + '/PKGBUILD'
    if (base, version) in HOTFIXES:
        data = git('archive', '--prefix=tree/', HOTFIX, '--', folder, WORKFLOW)
        with tarfile.open(fileobj=io.BytesIO(data)) as src, tarfile.open(dest, 'w:gz') as out:
            if not src.getmember('tree/' + recipe).isfile() or not src.getmember('tree/' + WORKFLOW).isfile():
                raise ValueError('missing hotfix inputs')
            for item in src:
                content = src.extractfile(item) if item.isfile() else None
                if item.name == 'tree/' + recipe:
                    rel = version.rsplit('-', 1)[1].encode()
                    body = re.sub(rb'^pkgrel=.*$', b'pkgrel=' + rel, content.read(), flags=re.M)
                    if hashlib.sha256(body).hexdigest() != expected:
                        raise ValueError('hotfix differs from .BUILDINFO')
                    content, item.size = io.BytesIO(body), len(body)
                out.addfile(item, content)
        return HOTFIX
    # A conflict resolution can introduce a recipe found in neither parent.
    history = git('log', '--format=%H', '--diff-merges=combined', '--no-patch',
                  '--diff-filter=AM', 'HEAD', '--', recipe)
    for rev in history.decode().splitlines():
        # Combined diffs can include merges that deleted the recipe.
        if not git('ls-tree', rev, '--', recipe):
            continue
        if hashlib.sha256(git('show', f'{rev}:{recipe}')).hexdigest() == expected:
            dest.write_bytes(git('archive', '--format=tar.gz', '--prefix=tree/', rev, '--', folder))
            # git archive includes the full path. Verify the packaged file as well.
            with tarfile.open(dest) as archive:
                data = archive.extractfile('tree/' + recipe).read()
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError('git archive changed the recipe')
            return rev
    raise ValueError('PKGBUILD hash not found in omarchy-pkgs history')


def fetch(row, cache, offline=False):
    base, version, expected = row['base'], row['version'], row['recipe']
    if not re.fullmatch('[A-Za-z0-9@_+.-]+', base) or base in ('.', '..'):
        raise ValueError('unsafe package base')
    path = cache / 'recipes' / (expected + '.tar.gz')
    tmp = path.with_suffix('.partial')
    url = OMARCHY if row['repo'] == 'omarchy' else arch_url(base, version)
    result = dict(base=base, version=version, recipe=expected, url=url)
    if offline and row['repo'] != 'omarchy' and not path.exists():
        return dict(result, error='missing cached recipe')
    try:
        if row['repo'] == 'omarchy':
            rev = omarchy_recipe(cache / 'omarchy-pkgs.git', base, version, expected, tmp)
            tmp.replace(path)
        else:
            if not path.exists():
                subprocess.run(['curl', '-qgfsSL', '--proto', '=https', '--retry', '2',
                                '--max-time', '90', '--retry-max-time', '360', '--max-filesize', '67108864',
                                '-o', tmp, url], check=True, stderr=subprocess.PIPE)
                verify_recipe(tmp, expected)
                tmp.replace(path)
            rev = verify_recipe(path, expected)
        result.update(commit=rev, file=str(path.relative_to(cache)), sha256=sha(path))
    except (ValueError, subprocess.CalledProcessError, tarfile.TarError, EOFError, KeyError) as e:
        result['error'] = e.stderr.decode(errors='replace').strip() if getattr(e, 'stderr', None) else str(e)
    finally:
        tmp.unlink(missing_ok=True)
    return result


def collect(report, cache, jobs, offline=False):
    (cache / 'recipes').mkdir(parents=True, exist_ok=True)
    repo = cache / 'omarchy-pkgs.git'
    if not repo.exists() and not offline:
        subprocess.run(['git', 'clone', '--bare', OMARCHY, repo], check=True)
    groups = {}
    for row in report['packages']:
        if row['repo'] != 'local':
            groups.setdefault(row['recipe'], []).append(row)
    ordered = sorted(groups.values(), key=lambda group: not any('source-review' in p['flags'] for p in group))
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for i, (packages, result) in enumerate(zip(ordered, pool.map(lambda g: fetch(g[0], cache, offline), ordered)), 1):
            result['packages'] = sorted(p['name'] for p in packages)
            result['flags'] = sorted({flag for p in packages for flag in p['flags']})
            if i % 25 == 0 or 'error' in result:
                print(i, '/', len(groups), result['base'], result.get('error', ''), flush=True)
            yield result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inventory', type=Path)
    parser.add_argument('cache', type=Path)
    parser.add_argument('--jobs', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    report = verified_inventory(args.inventory)
    out = args.cache
    out.mkdir(exist_ok=True)
    items = list(collect(report, out, args.jobs, args.offline))
    data = dict(inventory=sha(args.inventory / 'inventory.json'), recipes=items)
    (out / 'recipes.json').write_text(json.dumps(data, indent=2) + '\n')
    with (out / 'needs-srcinfo.tsv').open('w') as queue:
        for item in items:
            if 'file' not in item:
                continue
            with tarfile.open(out / item['file']) as tar:
                if any(m.name.endswith('/.SRCINFO') for m in tar):
                    continue
                member, = [m for m in tar if m.isfile() and m.name.endswith('/PKGBUILD')]
                print(member.name[:-9], item['recipe'], item['sha256'], item['file'], sep='\t', file=queue)
    with (out / 'recipes.tsv').open('w') as stream:
        cols = 'base version recipe commit sha256 file url error'.split()
        writer = csv.DictWriter(stream, cols, delimiter='\t', extrasaction='ignore')
        writer.writeheader()
        writer.writerows(items)
    failed = sum('error' in i for i in items)
    print(f'{len(items) - failed}/{len(items)} recipes matched, {failed} missing')
    if failed:
        raise SystemExit(3)


if __name__ == '__main__':
    main()
