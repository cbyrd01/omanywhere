"""Index declared source inputs. Fetch checksum-pinned files only from reviewed hosts."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
from urllib.parse import urlsplit

from inventory import sha
from recover import recover
from recipes import verified_inventory


def parse(info, recipe):
    fields = defaultdict(list)
    for line in info.splitlines():
        key, sep, value = line.strip().partition(' = ')
        if sep:
            fields[key].append(value)
    if fields['pkgbase'] != [recipe['base']]:
        raise ValueError('wrong package base')
    version = fields['pkgver'][0] + '-' + fields['pkgrel'][0]
    if fields['epoch'] and fields['epoch'][0] != '0':
        version = fields['epoch'][0] + ':' + version
    if version != recipe['version']:
        raise ValueError('wrong package version')
    # Omanywhere ships the x86_64 build. Preserve the full recipe for all other inputs.
    for suffix in ('', '_x86_64'):
        sources = fields['source' + suffix]
        for i, source in enumerate(sources):
            sums = {}
            for algo in ('sha256', 'sha512', 'sha384', 'b2'):
                checks = fields[algo + 'sums' + suffix]
                if checks:
                    if len(checks) != len(sources):
                        raise ValueError('checksum count differs from source count')
                    if checks[i] != 'SKIP':
                        sums['blake2b' if algo == 'b2' else algo] = checks[i].lower()
            name, sep, url = source.partition('::')
            if not sep:
                url = source
                name = urlsplit(source).path.split('/')[-1]
            row = dict(name=name, url=url, sums=sums)
            if (not sums and name.endswith(('.asc', '.sig', '.sign'))) or (
                    url.startswith('git+') and '?signed' in url):
                row['keys'] = fields['validpgpkeys']
            yield row


def check(data, sums):
    for algo, expected in sums.items():
        data.seek(0)
        if hashlib.file_digest(data, algo).hexdigest() != expected:
            raise ValueError(f'{algo} mismatch')


def inspect(recipe, cache):
    path = cache / recipe['file']
    if sha(path) != recipe['sha256']:
        raise ValueError('recipe archive changed')
    with tarfile.open(path) as archive:
        root = next(m.name[:-8] for m in archive if m.isfile() and m.name.endswith('/PKGBUILD')
                    and hashlib.sha256(archive.extractfile(m).read()).hexdigest() == recipe['recipe'])
        if root + '.SRCINFO' in archive.getnames():
            info = archive.extractfile(root + '.SRCINFO').read().decode()
        else:
            info = (cache / 'srcinfo' / recipe['recipe']).read_text()
        rows = list(parse(info, recipe))
        for row in rows:
            url = row['url']
            if url.startswith('http://'):
                row['url'] = url = 'https://' + url[7:]
            row['status'] = 'pending'
            if '://' not in url:
                member = archive.getmember(root + url)
                if not member.isfile():
                    raise ValueError('local source is not a regular file')
                check(archive.extractfile(member), row['sums'])
                row['status'] = 'in-recipe' if row['sums'] else 'local-review'
            elif not row['sums']:
                row['status'] = 'unverified'
            elif not url.startswith('https://'):
                row['status'] = 'vcs' if '+' in urlsplit(url).scheme else 'unsupported'
        return rows


def declarations(recipe, cache):
    if 'error' in recipe:
        return [dict(status='missing-metadata', error=recipe['error'])]
    try:
        return inspect(recipe, cache)
    except (ValueError, FileNotFoundError, KeyError, IndexError, StopIteration) as e:
        return [dict(status='missing-metadata', error=str(e))]


def fetch_git(target, temp):
    kind, sep, ref = target.fragment.split('?', 1)[0].partition('=')
    if not sep or kind not in ('tag', 'commit') or not re.fullmatch(r'[a-zA-Z0-9_+./@-]+', ref):
        raise ValueError('requires a specific tag or commit')
    ref = 'refs/tags/' + ref if kind == 'tag' else ref
    if kind == 'commit' and not re.fullmatch('[0-9a-fA-F]{40}', ref):
        raise ValueError('requires a full commit ID')
    remote = target._replace(scheme='https', query='', fragment='').geturl()
    with tempfile.TemporaryDirectory() as repo:
        def git(*args, output=subprocess.DEVNULL):
            return subprocess.run(['git', '-c', 'http.followRedirects=false',
                                   '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always',
                                   *args], cwd=repo, check=True, stdout=output,
                                  stderr=subprocess.PIPE, timeout=90)
        git('init', '--bare', '-q')
        # As in makepkg's download_git, keep every tracked file byte-for-byte.
        (Path(repo) / 'info').mkdir(exist_ok=True)
        (Path(repo) / 'info/attributes').write_text('* -export-subst -export-ignore\n')
        git('-c', 'http.lowSpeedLimit=1024', '-c', 'http.lowSpeedTime=16',
            'fetch', '--quiet', '--no-tags', '--depth=1', '--', remote, ref)
        # Match makepkg's calc_checksum_git. No checkout, submodules or build.
        with temp.open('wb') as stream:
            git('-c', 'core.abbrev=no', 'archive', '--format=tar', 'FETCH_HEAD', output=stream)
        return git('rev-parse', 'FETCH_HEAD^{commit}', output=subprocess.PIPE).stdout.decode().strip()


def fetch_file(target, hosts, temp):
    if target.netloc == 'ftp.gnu.org' and 'mirrors.kernel.org' in hosts:
        target = target._replace(netloc='mirrors.kernel.org', path=target.path.removeprefix('/pub'))
    for _ in range(6):
        if target.scheme != 'https' or target.netloc not in hosts:
            raise ValueError(f'unreviewed redirect to {target.netloc}')
        redirect = subprocess.check_output(
            ['curl', '-qgfsS', '--proto', '=https', '--connect-timeout', '12',
             '--speed-time', '20', '--speed-limit', '1024',
             '--max-time', '300', '--max-filesize', '1073741824',
             '--output', temp, '--write-out', '%{redirect_url}', '--', target.geturl()],
            stderr=subprocess.PIPE).decode()
        if not redirect:
            return target.geturl()
        target = urlsplit(redirect)
    raise ValueError('too many redirects')


def from_sourceball(row, cache, ball, temp):
    if not ball or '/' in row['name']:
        return False
    path = cache / ball['file']
    if sha(path) != ball['sha256']:
        raise ValueError('source archive changed')
    with tarfile.open(path) as archive:
        try:
            member = archive.getmember(row['base'] + '/' + row['name'])
        except KeyError:
            return False
        if not member.isfile():
            return False
        with temp.open('wb') as stream:
            shutil.copyfileobj(archive.extractfile(member), stream)
    return True


def retrieve(row, hosts, cache, ball=None):
    if row['status'] not in ('pending', 'vcs') or not row.get('sums'):
        return
    url = urlsplit(row['url'])
    if url.netloc not in hosts or url.scheme not in ('https', 'git+https'):
        return
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
        temp = Path(f.name)
    try:
        if url.scheme == 'git+https':
            if url.netloc in ('git.savannah.gnu.org', 'git.savannah.nongnu.org') and 'https.git.savannah.gnu.org' in hosts:
                url = url._replace(netloc='https.git.savannah.gnu.org')
                row['mirror'] = url.geturl()
            row['commit'] = fetch_git(url, temp)
        elif from_sourceball(row, cache, ball, temp):
            row['mirror'] = ball['url']
        else:
            final = fetch_file(url, hosts, temp)
            if final != row['url']:
                row['mirror'] = final.split('?', 1)[0]
        with temp.open('rb') as data:
            check(data, row['sums'])
        digest = sha(temp)
        dest = cache / 'objects' / digest
        size = temp.stat().st_size
        temp.replace(dest)
        row.pop('error', None)
        row.update(status='downloaded', file='objects/' + digest, sha256=digest, bytes=size)
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as e:
        row.update(status='failed', error='timeout' if isinstance(e, subprocess.TimeoutExpired)
                   else f'download exit {e.returncode}')
    except ValueError as e:
        row.update(status='failed', error=str(e))
    finally:
        temp.unlink(missing_ok=True)


def verify_signature(signature, payload, recipe, keys, decompress=None, certificates=()):
    # Only accept a signing key whose full fingerprint appears in validpgpkeys.
    with tempfile.TemporaryDirectory() as home, tarfile.open(recipe) as archive:
        cmd = ['gpg', '--no-options', '--homedir', home, '--batch', '--no-auto-key-retrieve']
        for member in archive:
            if member.isfile() and '/keys/pgp/' in member.name and member.name.endswith('.asc'):
                subprocess.run([*cmd, '--import'], input=archive.extractfile(member).read(),
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
        for cert in certificates:
            subprocess.run([*cmd, '--import'], input=cert.read_bytes(), check=True,
                           stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)

        def verify(path, stdin=None):
            return subprocess.run([*cmd, '--status-fd=1', '--verify', signature, path],
                                  stdin=stdin, check=True, timeout=180,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if decompress:
            # Some releases sign the decompressed archive or patch.
            with subprocess.Popen([decompress, '-dc', '--', payload], stdout=subprocess.PIPE) as pipe:
                result = verify('-', pipe.stdout)
                pipe.stdout.close()
                if pipe.wait(timeout=30):
                    raise ValueError('could not decompress the signed payload')
        else:
            result = verify(payload)
        for line in result.stdout.decode(errors='replace').splitlines():
            if line.startswith('[GNUPG:] VALIDSIG '):
                fingerprints = {line.split()[2], line.split()[-1]}
                for key in keys:
                    if len(key) >= 40 and key in fingerprints:
                        return key
        raise ValueError('signature not from a declared key')


def signed_payload(payloads, row):
    name = row['name'].rsplit('.', 1)[0]
    key = row['recipe']
    if (key, name) in payloads:
        return payloads[key, name], None
    if name.endswith(('.tar', '.patch')):
        for ext, command in (('.xz', 'xz'), ('.gz', 'gzip'), ('.zst', 'zstd')):
            if (key, name + ext) in payloads:
                return payloads[key, name + ext], command
    return None, None


def signatures(inputs, grouped, hosts, cache, saved):
    payloads = {(r['recipe'], r['name']): cache / r['file']
                for r in inputs if r['status'] == 'downloaded'}
    jobs = []
    for row in inputs:
        if row['status'] != 'unverified' or not row.get('keys'):
            continue
        target = urlsplit(row['url'])
        payload, decompress = signed_payload(payloads, row)
        if not payload or target.scheme != 'https':
            continue
        old = saved.get((row['recipe'], row['url']))
        if old and old['status'] != 'signature':
            old = None
        if not old and target.netloc not in hosts:
            continue
        jobs.append((row, target, payload, decompress, old))

    def collect(job):
        row, target, payload, decompress, old = job
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            try:
                sig = Path(tmp) / 'signature'
                if old:
                    sig = cache / 'objects' / old['sha256']
                    if sha(sig) != old['sha256']:
                        raise ValueError('signature object changed')
                else:
                    fetch_file(target, hosts, sig)
                recipe = cache / grouped[row['recipe']]['file']
                key = verify_signature(sig, payload, recipe, row['keys'], decompress)
                digest = sha(sig)
                dest = cache / 'objects' / digest
                sig.replace(dest)
                row.update(status='signature', signer=key, file='objects/' + digest,
                           sha256=digest, bytes=dest.stat().st_size, payload=payload.name,
                           decompress=decompress)
            except (ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                row.update(error=str(e) if isinstance(e, ValueError) else 'signature retrieval or verification failed')

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(collect, jobs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inventory', type=Path)
    parser.add_argument('cache', type=Path)
    parser.add_argument('--supplements', type=Path, help='local, reviewed sources for unresolved inputs')
    parser.add_argument('--hosts', type=Path, help='one reviewed HTTPS host per line, including redirect hosts')
    parser.add_argument('--review-only', action='store_true',
                        help='include source-review recipes along with any explicit --base')
    parser.add_argument('--base', action='append', help='restrict downloads to a package base (repeatable)')
    args = parser.parse_args()
    cache = args.cache
    report = verified_inventory(args.inventory)
    recipes = json.loads((cache / 'recipes.json').read_text())
    if recipes['inventory'] != sha(args.inventory / 'inventory.json'):
        raise ValueError('recipes are for a different capture')
    grouped = {r['recipe']: r for r in recipes['recipes']}
    expected = {r['recipe'] for r in report['packages'] if r['repo'] != 'local'}
    review = {r['recipe'] for r in report['packages'] if 'source-review' in r['flags']}
    if set(grouped) != expected:
        raise ValueError('incomplete recipe index')
    manifest = json.loads(args.supplements.read_text()) if args.supplements else None
    if manifest is not None and manifest['inventory'] != recipes['inventory']:
        raise ValueError('supplements are for a different capture')
    hosts = set(args.hosts.read_text().split()) if args.hosts else set()
    (cache / 'objects').mkdir(exist_ok=True)
    previous = cache / 'inputs.json'
    saved = {}
    if previous.exists():
        for old in json.loads(previous.read_text())['inputs']:
            if not old.get('recovered') and old['status'] in ('downloaded', 'signature', 'failed'):
                saved[old['recipe'], old['url']] = old
    inputs = []
    for recipe in grouped.values():
        for row in declarations(recipe, cache):
            row.update(base=recipe['base'], recipe=recipe['recipe'])
            old = saved.get((row['recipe'], row.get('url')))
            if row['status'] in ('pending', 'vcs') and old:
                if old['status'] == 'failed':
                    row.update(status='failed', error=old.get('error', 'failed'))
                    inputs.append(row)
                    continue
                digest = old['sha256']
                path = cache / 'objects' / digest
                if path.exists() and sha(path) == digest:
                    if 'mirror' in old:
                        row['mirror'] = old['mirror'].split('?', 1)[0]
                    if 'commit' in old:
                        row['commit'] = old['commit']
                    with path.open('rb') as data:
                        check(data, row['sums'])
                    row.update(status='downloaded', file='objects/' + digest, sha256=digest,
                               bytes=path.stat().st_size)
            inputs.append(row)
    pending = [r for r in inputs if r['status'] in ('pending', 'vcs', 'failed')
               and urlsplit(r['url']).netloc in hosts
               and (not (args.review_only or args.base)
                    or (args.base and r['base'] in args.base)
                    or (args.review_only and r['recipe'] in review))]
    pending.sort(key=lambda r: (r['base'] not in (args.base or []), r['url'].startswith('https://ftp.gnu.org')))
    for row in pending:
        if row['status'] == 'failed':
            row['status'] = 'vcs' if row['url'].startswith('git+') else 'pending'
    balls = {r['recipe']: r for r in json.loads((cache / 'sourceballs.json').read_text()) if 'file' in r}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for n, _ in enumerate(pool.map(lambda r: retrieve(r, hosts, cache, balls.get(r['recipe'])), pending), 1):
            if n % 25 == 0:
                snapshot = dict(inventory=recipes['inventory'], inputs=inputs, partial=True)
                temp = cache / 'inputs.tmp'
                temp.write_text(json.dumps(snapshot, indent=2) + '\n')
                temp.replace(previous)
                print(n, '/', len(pending), 'processed', flush=True)
    if manifest:
        recover(inputs, cache, grouped, manifest, check, verify_signature)
    signatures(inputs, grouped, hosts, cache, saved)
    data = dict(inventory=recipes['inventory'], inputs=inputs)
    if manifest:
        data['supplements'] = sha(args.supplements)
    with (cache / 'inputs.tsv').open('w') as f:
        columns = 'base status name url file error'.split()
        writer = csv.DictWriter(f, columns, delimiter='\t', extrasaction='ignore')
        writer.writeheader()
        writer.writerows(inputs)
    temp = cache / 'inputs.tmp'
    temp.write_text(json.dumps(data, indent=2) + '\n')
    temp.replace(previous)
    gaps = sum(r['status'] not in ('downloaded', 'in-recipe', 'signature', 'git-pinned') for r in inputs)
    print(f'{len(inputs)} input records, {gaps} unresolved. Manual release review still required.')
    if gaps:
        raise SystemExit(3)


if __name__ == '__main__':
    main()
