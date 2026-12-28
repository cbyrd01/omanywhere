"""Recheck the evidence on disk and write a per-recipe review queue."""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import re
import sys
import tarfile

from inventory import sha
from inputs import declarations
from recipes import verified_inventory

# Heuristics for deciding where to look, never sufficient to approve redistribution.
FETCHES = re.compile(
    r'\b(?:curl|wget|fetch-deps|git (?:clone|submodule|fetch)|cargo (?:fetch|build|install|vendor)|'
    r'go (?:mod|build|install|get)|(?:npm|pnpm|bun) (?:install|ci)|yarn install|pip3? install|'
    r'(?:dart|flutter) pub|nvim --headless|zig build|gradlew|FetchContent)\b')
BINARY = re.compile(r'(?:linux[-_](?:x64|amd64|x86_64)|(?:x64|amd64|x86_64)[-_](?:unknown-)?linux|'
                    r'\.(?:AppImage|deb|rpm|pkg\.tar\.zst)(?:$|[?#]))', re.I)


def review_hints(body, rows):
    commands = '\n'.join(' '.join(line.split()) for line in body.splitlines()
                         if not line.lstrip().startswith('#'))
    prebuilt = any(BINARY.search(row['url']) for row in rows if '://' in row.get('url', ''))
    return sorted(set(FETCHES.findall(commands))), prebuilt


def verify_file(cache, item):
    path = cache / item['file']
    if sha(path) != item['sha256']:
        raise ValueError(f'changed file: {path}')


def classify(row):
    if row['status'] in ('downloaded', 'in-recipe', 'signature', 'git-pinned'):
        return 'collected'
    if row.get('name', '').endswith(('.sig', '.sign', '.asc')):
        return 'signature-review'
    return 'input-review'


def check_rows(expected, rows):
    if len(expected) != len(rows):
        raise ValueError('incomplete or duplicate input records')
    payloads = {r['sha256'] for r in rows if r['status'] == 'downloaded' and r.get('sha256')}
    for source, row in zip(expected, rows):
        if any(row.get(k) != source.get(k) for k in ('name', 'url', 'sums', 'keys')):
            raise ValueError('input differs from recipe')
        status = row['status']
        if status == 'downloaded' and source['status'] in ('pending', 'vcs'):
            continue
        if (status == 'downloaded' and source['status'] == 'unsupported' and
                row.get('recovered') and source.get('sums')):
            continue
        if (status == 'signature' and row.get('payload') in payloads and
                row.get('signer') in source.get('keys', []) and source['name'].endswith(('.asc', '.sig', '.sign'))):
            continue
        if status == 'git-pinned' and source['status'] == 'unverified' and source['url'].startswith('git+https://'):
            if not row.get('recovered') or not re.fullmatch('[0-9a-f]{40}', row.get('commit', '')):
                raise ValueError('missing Git revision')
            if row.get('signer') in source.get('keys', []) and '#tag=' in source['url']:
                continue
            if '#' not in source['url'] and row.get('parent') in payloads and row.get('path'):
                continue
            if row.get('commit') and source['url'].endswith('#commit=' + row['commit']):
                continue
        if status == 'failed' and source['status'] in ('pending', 'vcs'):
            continue
        if source['status'] != status:
            raise ValueError('inconsistent input status')


def report(cache):
    capture = cache / 'capture'
    stock = verified_inventory(capture)
    digest = sha(capture / 'inventory.json')
    recipes = json.loads((cache / 'recipes.json').read_text())
    inputs = json.loads((cache / 'inputs.json').read_text())
    if inputs.get('partial') or digest != recipes['inventory'] or digest != inputs['inventory']:
        raise ValueError('unfinished collection or different inventories')
    packages = defaultdict(list)
    for pkg in stock['packages']:
        if pkg['repo'] != 'local':
            packages[pkg['recipe']].append(pkg)
    by_hash = {r['recipe']: r for r in recipes['recipes']}
    if packages.keys() != by_hash.keys() or len(by_hash) != len(recipes['recipes']):
        raise ValueError('incomplete recipe list')
    balls = {}
    for item in json.loads((cache / 'sourceballs.json').read_text()):
        if 'file' in item:
            verify_file(cache, item)
            balls[item['recipe']] = item['file']
    records = defaultdict(list)
    checked = set()
    for row in inputs['inputs']:
        if row['recipe'] not in by_hash:
            raise ValueError('unknown input recipe')
        if row['status'] in ('downloaded', 'signature', 'git-pinned'):
            if row['file'] != 'objects/' + row['sha256']:
                raise ValueError('invalid object path')
            if row['file'] not in checked:
                verify_file(cache, row)
                checked.add(row['file'])
        records[row['recipe']].append(row)
    totals = Counter()
    with (cache / 'review.tsv').open('w') as stream:
        writer = csv.writer(stream, delimiter='\t')
        writer.writerow(['base', 'version', 'packages', 'license_metadata', 'flags', 'inputs_missing',
                         'signatures_missing', 'possible_extra_downloads', 'arch_source_archive',
                         'recipe_sha256', 'packaging_commit', 'disposition'])
        for key, group in sorted(packages.items(), key=lambda entry: entry[1][0]['base']):
            item = by_hash[key]
            if sorted(p['name'] for p in group) != item['packages']:
                raise ValueError(f'package list differs: {key}')
            flags = sorted({flag for p in group for flag in p['flags']})
            extra = []
            if 'file' in item:
                verify_file(cache, item)
                with tarfile.open(cache / item['file']) as tar:
                    member, = [m for m in tar if m.isfile() and m.name.endswith('/PKGBUILD')]
                    body = tar.extractfile(member).read().decode(errors='replace')
                    extra, prebuilt = review_hints(body, records[key])
                    if prebuilt and 'binary-input' not in flags:
                        flags.append('binary-input')
            else:
                flags.append('missing-recipe')
            check_rows(declarations(item, cache), records[key])
            counts = Counter(map(classify, records[key]))
            missing = counts['input-review']
            signatures = counts['signature-review']
            if 'source-review' in flags:
                totals['flagged'] += 1
                if missing:
                    totals['input gaps'] += 1
                elif signatures:
                    totals['signature gaps only'] += 1
                else:
                    totals['all declared inputs present'] += 1
            writer.writerow([item['base'], item['version'], ','.join(item['packages']),
                             ' / '.join(sorted({p['license'] for p in group})), ','.join(flags),
                             missing, signatures, ','.join(extra), balls.get(key, ''), key,
                             item.get('commit', ''), 'pending'])
    print(stock['image'], len(stock['packages']), 'packages,', len(checked), 'unique objects verified')
    print('Source review:', dict(totals))
    print('Pending manual review. This report does not approve a release.')


if __name__ == '__main__':
    report(Path(sys.argv[1]))
