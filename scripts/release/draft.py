"""One unpublished GitHub release per hosted run attempt, shared by both stages."""
import json
import re
import subprocess

REPO = 'cbyrd01/omanywhere'
API = f'repos/{REPO}/releases/'
CHUNK = 1024**3
MAX_PARTS = 12


def lookup(tag):
    raw = subprocess.check_output(['gh', 'release', 'view', tag, '-R', REPO,
                                   '--json', 'databaseId'])
    return str(json.loads(raw)['databaseId'])


def inspect(draft, revision, reviewed=False):
    if not re.fullmatch('[1-9][0-9]*', draft):
        raise ValueError('expected a numeric draft ID')
    info = json.loads(subprocess.check_output(['gh', 'api', API + draft]))
    if (info['draft'] is not True or info['target_commitish'] != revision or
            not re.fullmatch(r'candidate-[1-9][0-9]*-[1-9][0-9]*', info['tag_name'])):
        raise ValueError('wrong candidate draft or revision')
    assets = info['assets']
    if not 2 <= len(assets) <= MAX_PARTS + 1:
        raise ValueError('invalid candidate size')
    groups = {'desktop': [], 'image.digest': []}
    if reviewed:
        groups['review'] = []
    for asset in sorted(assets, key=lambda item: item['name']):
        name = asset['name']
        group = name.split('-')[0]
        if (group not in groups or asset['state'] != 'uploaded' or
                not 0 < asset['size'] <= CHUNK or type(asset['id']) is not int or asset['id'] <= 0):
            raise ValueError('unexpected draft asset')
        if group == 'image.digest':
            if name != group or groups[group] or asset['size'] != 72:
                raise ValueError('invalid digest asset')
        elif name != f'{group}-{len(groups[group]):03d}':
            raise ValueError('missing or duplicate draft part')
        # GitHub also returns mutable fields such as download_count.
        groups[group].append(dict(id=asset['id'], name=name, size=asset['size'], digest=asset.get('digest')))
    if not all(groups.values()):
        raise ValueError('incomplete draft')
    return info['tag_name'], groups


def download(assets, path):
    with path.open('xb') as out:
        for asset in assets:
            start = out.tell()
            subprocess.run(['gh', 'api', API + 'assets/' + str(asset['id']),
                            '-H', 'Accept: application/octet-stream'], stdout=out, check=True)
            if out.tell() - start != asset['size']:
                raise ValueError('incorrect draft asset size')
