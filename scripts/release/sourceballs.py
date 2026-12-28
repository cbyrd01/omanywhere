"""Save Arch's matching source archives as review inputs, never as release approvals."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from urllib.parse import quote, unquote

from inventory import sha
from recipes import verified_inventory

URL = 'https://sources.archlinux.org/sources/packages/'


def download(url, path):
    subprocess.run(['curl', '-qgfsS', '--proto', '=https', '--retry', '2',
                    '--max-time', '600', '--max-filesize', '2147483648',
                    '--output', path, url], check=True, stderr=subprocess.PIPE)


def archive(row, cache):
    name, version = row['base'], row['version']
    filename = f'{name}-{version}.src.tar.gz'
    url = URL + quote(filename)
    result = dict(base=name, version=version, recipe=row['recipe'], url=url)
    path = cache / 'sourceballs' / (row['recipe'] + '.src.tar.gz')
    tmp = path.with_suffix('.partial')
    try:
        cached = path.exists()
        if not cached:
            download(url, tmp)
        with tarfile.open(path if cached else tmp, 'r|gz') as archive:
            found = False
            for item in archive:
                if item.name == name + '/PKGBUILD':
                    if found or not item.isfile() or item.size > 2**20:
                        raise ValueError('bad PKGBUILD in source archive')
                    digest = hashlib.sha256(archive.extractfile(item).read()).hexdigest()
                    if digest != row['recipe']:
                        raise ValueError('wrong PKGBUILD')
                    found = True
            if not found:
                raise ValueError('missing PKGBUILD')
        if not cached:
            tmp.replace(path)
        result.update(file=str(path.relative_to(cache)), sha256=sha(path), bytes=path.stat().st_size)
    except (ValueError, tarfile.TarError, EOFError, subprocess.CalledProcessError) as e:
        result['error'] = str(e)
    finally:
        tmp.unlink(missing_ok=True)
    return result


def main(directory, cache):
    rows = verified_inventory(directory)['packages']
    (cache / 'sourceballs').mkdir(parents=True, exist_ok=True)
    index = cache / 'arch-index.html'
    download(URL, index)
    available = {unquote(s) for s in re.findall('href="([^"]+)"', index.read_text())}
    selected = {p['recipe']: p for p in rows if p['repo'] in ('core', 'extra')
                and f"{p['base']}-{p['version']}.src.tar.gz" in available}
    with ThreadPoolExecutor(max_workers=3) as pool:
        records = list(pool.map(lambda row: archive(row, cache), selected.values()))
    (cache / 'sourceballs.json').write_text(json.dumps(records, indent=2) + '\n')
    print(len(records), 'exact names found in Arch source index,',
          sum('file' in r for r in records), 'matched PKGBUILDs')
    if any('error' in r for r in records):
        raise SystemExit(3)


if __name__ == '__main__':
    main(*map(Path, sys.argv[1:]))
