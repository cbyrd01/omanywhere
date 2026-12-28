"""Build the public source tree from selected, rechecked inputs. No network."""
import argparse
from collections import defaultdict
import csv
import json
import os
from pathlib import Path
import re
import shutil

import inputs
from inventory import sha
from recipes import verified_inventory
from report import check_rows

TAG = re.compile(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-r[1-9][0-9]*')
HASH = re.compile('[0-9a-f]{64}')
LIMIT = 4 * 1024**3


def read(path):
    return json.loads(path.read_text())


def check_version(tag, package):
    if not TAG.fullmatch(tag) or not re.fullmatch(re.escape(tag[1:].split('-')[0]) + r'-[0-9]+(?:\.[0-9]+)*', package):
        raise ValueError(f'{tag} does not match omarchy {package}')


def identities(stock):
    return {p['name']: (p['version'], p['arch'], p['sha256'], p['recipe'], p['repo'])
            for p in stock['packages'] if p['repo'] != 'local'}


def selected_inputs(cache, stock, supplement):
    # An older download cache is reusable only for the exact signed package set.
    if identities(verified_inventory(cache / 'capture')) != identities(stock):
        raise ValueError('source cache belongs to different packages')
    digest = sha(cache / 'capture/inventory.json')
    recipes, records = read(cache / 'recipes.json'), read(cache / 'inputs.json')
    if records.get('partial') or recipes['inventory'] != digest or records['inventory'] != digest:
        raise ValueError('incomplete or mismatched source cache')
    updates = {}
    if supplement:
        for row in read(supplement):
            key = row['recipe'], row['url']
            if key in updates:
                raise ValueError('duplicate supplemental input')
            updates[key] = row
    grouped = defaultdict(list)
    for row in records['inputs']:
        key = row['recipe'], row['url']
        if key in updates:
            row = updates.pop(key)
            origin = supplement.parent
        else:
            origin = cache
        grouped[key[0]].append((row, origin))
    groups = defaultdict(list)
    for p in stock['packages']:
        if p['repo'] != 'local':
            groups[p['recipe']].append(p['name'])
    if updates or grouped.keys() - groups.keys() or len(groups) != len(recipes['recipes']):
        raise ValueError('unknown input or incomplete recipes')
    for item in recipes['recipes']:
        key = item['recipe']
        if not HASH.fullmatch(key) or sorted(groups.pop(key)) != item['packages']:
            raise ValueError('recipe package mismatch')
        if item['file'] != f'recipes/{key}.tar.gz':
            raise ValueError('invalid recipe path')
        rows = grouped[key]
        check_rows(inputs.inspect(item, cache), [r for r, _ in rows])
        yield item, rows


class Tree:
    """Each layer holds whole files. Only copied files enter the build context."""
    def __init__(self, root):
        self.root = root
        self.files = {}
        self.objects = {}
        self.layer = self.size = 0

    def add(self, source, name, expected):
        if source.is_symlink() or not source.is_file() or not HASH.fullmatch(expected):
            raise ValueError(f'invalid source: {source}')
        size = source.stat().st_size
        if size > LIMIT:
            raise ValueError(f'file exceeds layer budget: {source}')
        if self.size + size > LIMIT:
            self.layer += 1
            self.size = 0
        self.size += size
        name = f'part-{self.layer:03d}/{name}'
        path = self.root / name
        if name in self.files:
            raise ValueError(f'duplicate file: {name}')
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, path)
        if sha(path) != expected:
            raise ValueError(f'checksum mismatch: {source}')
        self.files[name] = expected
        return name

    def object(self, origin, row):
        digest = row['sha256']
        if not HASH.fullmatch(digest) or row['file'] != 'objects/' + digest:
            raise ValueError('unsafe input path')
        if digest not in self.objects:
            self.objects[digest] = self.add(origin / row['file'], row['file'], digest)
        if row['status'] == 'downloaded':
            if not row.get('sums'):
                raise ValueError('missing recipe checksum')
            with (self.root / self.objects[digest]).open('rb') as stream:
                inputs.check(stream, row['sums'])
        return self.objects[digest]

    def table(self, name, fields, rows):
        path = self.root / name
        with path.open('x') as stream:
            writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
            writer.writerow(fields.split())
            writer.writerows(rows)
        self.files[name] = sha(path)

    def finish(self, tag, stock):
        info = self.root / 'README.txt'
        info.write_text(f"""Omanywhere {tag} sources and notices
Git revision {stock['revision']}
Tested Docker image {stock['image']}

Run sha256sum -c SHA256SUMS here before extracting archives.
Find the installed package in packages.tsv. Look up its base in sources.tsv.
The recipe archive holds the PKGBUILD and local files. The input column
identifies the filename or repository. The path locates the file in this
tree. Identical inputs share storage. Git inputs are source snapshots.
Use the listed commit and upstream build instructions for VCS checkouts.
Read the build scripts before running them in an isolated environment.
The omanywhere archive includes the image recipe, launcher and build guide.
See notices.tsv and the installed /usr/share/licenses directory for licenses.
""")
        self.files[info.name] = sha(info)
        manifest = self.root / 'SHA256SUMS'
        manifest.write_text(''.join(f'{digest}  {name}\n' for name, digest in sorted(self.files.items())))
        for path in self.root.rglob('*'):
            path.chmod(0o755 if path.is_dir() else 0o644)
            os.utime(path, (0, 0))
        return sha(manifest)


def assemble(work, cache, tag, output, supplement=None):
    capture = work / 'capture'
    stock = verified_inventory(capture)
    packages = {p['name']: p for p in stock['packages']}
    check_version(tag, packages['omarchy']['version'])
    if set(packages) & {'obsidian', 'google-chrome', 'superwhisper-bin'} or not {'chromium', 'pi-coding-agent'} <= packages.keys():
        raise ValueError('unexpected desktop package selection')
    payload = read(work / 'payload.json')
    if (payload['image'] != stock['image'] or payload['packages'].keys() != packages.keys()
            or payload['unowned']['manifest'] != stock['files']['unowned.tsv']
            or any(payload['packages'][name]['manifest'] != stock['files'][f'packages/{name}/.MTREE']
                   for name, p in packages.items() if p['repo'] != 'local')):
        raise ValueError('audit is for a different image')
    review = read(work / 'selection.json')
    if review['inventory'] != sha(capture / 'inventory.json'):
        raise ValueError('source selection is for a different capture')
    selected = {p['base'] for p in packages.values() if 'source-review' in p['flags']}
    omitted = set()
    selected.update(['chromium', 'gliff', 'omarchy', 'pi-coding-agent', *review['include']])
    omit = set(review['omit'])
    if any(not HASH.fullmatch(d) for d in omit):
        raise ValueError('invalid omitted digest')
    root = output / 'sources'
    root.mkdir(parents=True, exist_ok=False)
    tree = Tree(root)
    index, notices, gaps = [], [], []
    extras = set()
    included = set()
    replacements = set()
    if not review['additions']:
        raise ValueError('expected reviewed notices and additional sources')
    bases = {p['base'] for p in packages.values()}
    for item in review['additions']:
        kind, name, base = item['kind'], item['name'], item['base']
        if kind not in ('source', 'notice') or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]*', name):
            raise ValueError('unsafe addition')
        if base not in bases or name in extras:
            raise ValueError('unknown or duplicate addition')
        f = tree.add(work / 'additions' / name, f'{kind}/{name}', item['sha256'])
        extras.add(name)
        included.add((base, kind))
        if 'replaces' in item:
            if kind != 'source':
                raise ValueError('only a source can replace an input')
            replacements.add((base, item['replaces']))
        if kind == 'notice':
            notices.append([base, name, f])
        else:
            index.append([base, 'source', name, '', f])
    if not {('pi-coding-agent', 'source'), ('pi-coding-agent', 'notice'), ('chromium', 'notice')} <= included:
        raise ValueError('missing application sources or notices')
    for name, base, kind in [('licenses.tar.gz', 'omanywhere', 'notice'), ('omanywhere.tar.gz', 'omanywhere', 'source')]:
        f = tree.add(capture / name, name, stock['files'][name])
        if kind == 'notice':
            notices.append([base, name, f])
        else:
            index.append([base, kind, name, stock['revision'], f])
    for item, rows in selected_inputs(cache, stock, supplement):
        base = item['base']
        if base not in selected:
            continue
        selected.remove(base)
        recipe = tree.add(cache / item['file'], item['file'], item['sha256'])
        index.append([base, 'recipe', 'PKGBUILD', item['commit'], recipe])
        for row, origin in rows:
            status = row['status']
            if status == 'in-recipe':
                continue
            if row.get('sha256') in omit:
                omitted.add(row['sha256'])
                gaps.append([base, row['name'], 'omitted'])
                continue
            if status not in ('downloaded', 'git-pinned', 'signature'):
                gaps.append([base, row['name'], status])
                continue
            path = tree.object(origin, row)
            index.append([base, status, row['name'], row.get('commit') or row.get('signer', ''), path])
    if {(b, name) for b, name, status in gaps if status != 'omitted'} != replacements:
        raise ValueError('unmatched source replacements or unresolved input')
    if omit != omitted:
        raise ValueError('unused omission')
    if selected:
        raise ValueError(f'missing recipes: {sorted(selected)}')
    fields = 'name version arch base repo license sha256 recipe'
    tree.table('packages.tsv', fields, ([p[k] for k in fields.split()] for p in packages.values()))
    tree.table('sources.tsv', 'base kind input revision_or_signer path', sorted(index))
    tree.table('notices.tsv', 'base name path', sorted(notices))
    digest = tree.finish(tag, stock)
    (output / 'private-review.json').write_text(json.dumps(dict(
        tag=tag, image=stock['image'], revision=stock['revision'], inventory=review['inventory'],
        manifest=digest, selection=sha(work / 'selection.json'), audit=sha(work / 'payload.json'), gaps=gaps), indent=2) + '\n')
    print(tag, len(packages), 'packages,', len(tree.objects), 'unique objects,', len(gaps), 'review items', flush=True)
    print('Source manifest SHA-256', digest, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('work', type=Path)
    parser.add_argument('tag')
    parser.add_argument('output', type=Path)
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--supplement', type=Path)
    args = parser.parse_args()
    assemble(args.work, args.cache or args.work, args.tag, args.output, args.supplement)
