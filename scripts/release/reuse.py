"""Seed a new private collection and propose a review, never approve it."""
import argparse
from pathlib import Path
import json
import re
import shutil

from bundle import HASH, identities, read, selected_inputs, sha, verified_inventory


def changes(before, after):
    old, new = identities(before), identities(after)
    changed = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
    affected = {p['base'] for inv in (before, after) for p in inv['packages']
                if p['name'] in changed or p['repo'] == 'local'}
    return {name: {'before': old.get(name), 'after': new.get(name)} for name in changed}, affected


def copy_checked(source, dest, digest):
    if not HASH.fullmatch(digest) or source.is_symlink() or not source.is_file():
        raise ValueError('invalid previous input')
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copyfile(source, dest)
    if dest.is_symlink() or sha(dest) != digest:
        raise ValueError(f'changed input: {dest.name}')


def seed(previous, work, cache=None, supplement=None):
    if any((work / name).exists() for name in ('inputs.json', 'selection.json', 'selection.draft.json',
                                               'recipes', 'objects', 'additions')):
        raise ValueError('start with a fresh capture directory')
    before = verified_inventory(previous / 'capture')
    after = verified_inventory(work / 'capture')
    selection = read(previous / 'selection.json')
    if selection['inventory'] != sha(previous / 'capture/inventory.json'):
        raise ValueError('previous selection does not match its capture')
    diff, changed = changes(before, after)
    bases = {p['base'] for p in after['packages']}
    stable = bases - changed
    cache = cache or previous
    saved, retained, omitted = [], [], set()
    for item, rows in selected_inputs(cache, before, supplement):
        if item['base'] not in stable:
            continue
        # Arch recipes and downloaded files get checked again by the collector.
        # Fetch Omarchy from a fresh checkout so new recipe commits are visible.
        if item['url'].startswith('https://gitlab.archlinux.org/'):
            copy_checked(cache / item['file'], work / item['file'], item['sha256'])
        for row, origin in rows:
            if row['status'] not in ('downloaded', 'signature') or row.get('recovered'):
                continue
            digest = row['sha256']
            if row['file'] != 'objects/' + digest:
                raise ValueError('invalid previous object path')
            copy_checked(origin / row['file'], work / row['file'], digest)
            saved.append(row)
            if digest in selection['omit']:
                omitted.add(digest)
    for item in selection['additions']:
        if item['base'] not in stable:
            continue
        name = item['name']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]*', name):
            raise ValueError('unsafe addition name')
        copy_checked(previous / 'additions' / name, work / 'additions' / name, item['sha256'])
        retained.append(item)
    inventory = sha(work / 'capture/inventory.json')
    draft = dict(inventory=inventory, include=sorted(bases.intersection(selection['include'])),
                 additions=retained, omit=sorted(omitted))
    for name, data in [('changes', dict(packages=diff, review=sorted(changed))),
                       ('selection.draft', draft), ('inputs', dict(inventory=inventory, partial=True, inputs=saved))]:
        with (work / (name + '.json')).open('x') as f:
            f.write(json.dumps(data, indent=2) + '\n')
    print(f'{len(diff)} changed packages, {len(saved)} cached input records, {len(retained)} proposed additions')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous', type=Path)
    parser.add_argument('work', type=Path)
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--supplement', type=Path)
    seed(**vars(parser.parse_args()))
