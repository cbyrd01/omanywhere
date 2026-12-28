"""Verify additional source material from a maintainer's local cache. No network."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from inventory import sha


def local(root, path):
    path = (root / path).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('supplement outside work directory')
    return path


def git_reader(repo, work):
    # Only use the object database. Never run a supplied repository's config,
    # hooks or filters, or check out its working tree.
    objects = (repo / 'objects').resolve()
    if (not objects.is_dir() or objects.parent != repo or os.pathsep in str(objects)
            or (objects / 'info/alternates').exists()):
        raise ValueError('expected a self-contained bare Git repository')
    subprocess.run(['git', 'init', '--bare', '-q', work], check=True)
    (work / 'info/attributes').write_text('* -export-subst -export-ignore\n')
    env = dict(os.environ, GIT_ALTERNATE_OBJECT_DIRECTORIES=str(objects),
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

    def git(*args, output=subprocess.PIPE):
        return subprocess.run(['git', '-c', 'core.abbrev=no', '-c', 'protocol.allow=never', *args],
                              env=env, cwd=work, check=True, timeout=600,
                              stdout=output, stderr=subprocess.PIPE).stdout
    return git


def snapshot(git, rev, dest):
    with dest.open('wb') as f:
        git('archive', '--format=tar', rev, output=f)


def gitlink(git, rev, path):
    if path == 'bootstrap.conf:GNULIB_REVISION':
        body = git('show', rev + ':bootstrap.conf')
        pin, = re.findall(rb'^GNULIB_REVISION=([0-9a-f]{40})$', body, re.M)
        return pin.decode()
    data = git('ls-tree', '-rz', rev, '--', ':(literal)' + path)
    meta, _, name = data.partition(b'\t')
    if name != path.encode() + b'\0' or not re.fullmatch(rb'160000 commit [0-9a-f]{40}', meta):
        raise ValueError('not a submodule in the verified parent')
    return meta.decode().split()[-1]


def verify_tag(git, oid, ref, recipe, row, tmp, verify, certificates):
    tag = git('cat-file', 'tag', oid)
    header, sep, sig = tag.partition(b'-----BEGIN PGP SIGNATURE-----')
    if not sep or (ref != oid and b'tag ' + ref.encode() not in header.split(b'\n\n', 1)[0].splitlines()):
        raise ValueError('wrong or unsigned tag')
    message, signature = tmp / 'tag', tmp / 'signature'
    message.write_bytes(header)
    signature.write_bytes(sep + sig)
    return verify(signature, message, recipe, row['keys'], certificates=certificates)


def source_git(row, item, recipe, cache, tmp, parents, verify):
    repo = local(cache, item['repo'])
    git = git_reader(repo, tmp / 'git')
    oid = item['oid']
    if not re.fullmatch('[0-9a-f]{40}', oid):
        raise ValueError('expected full Git object ID')
    commit = git('rev-parse', '--verify', oid + '^{commit}').decode().strip()
    target = urlsplit(row['url'])
    kind, _, ref = target.fragment.split('?', 1)[0].partition('=')
    evidence = dict(commit=commit, oid=oid)
    if kind == 'commit':
        if commit != ref:
            raise ValueError('wrong Git commit')
        if 'signed' in target.query or '?signed' in target.fragment:
            raise ValueError('signed commit needs separate verification')
    elif kind == 'tag':
        if 'signed' in target.query.split('&') or '?signed' in target.fragment:
            keys = [local(cache, p) for p in item.get('certificates', [])]
            evidence['signer'] = verify_tag(git, oid, ref, recipe, row, tmp, verify, keys)
            evidence['certificates'] = [sha(k) for k in keys]
        elif not row['sums']:
            raise ValueError('no signature or checksum for tag')
    elif not target.fragment and not row['sums']:
        parent = parents[row['recipe'], item['parent']]
        if not parent.get('sums') or parent['status'] != 'downloaded':
            raise ValueError('parent needs a recipe checksum')
        path = item['path']
        if path == 'bootstrap.conf:GNULIB_REVISION' and not target.path.endswith('/gnulib.git'):
            raise ValueError('unexpected gnulib source')
        if not re.fullmatch('[0-9a-f]{40}', parent['commit']):
            raise ValueError('invalid parent commit')
        parent_git = git_reader(local(cache, item['parent_repo']), tmp / 'parent')
        snapshot(parent_git, parent['commit'], tmp / 'parent.tar')
        if sha(tmp / 'parent.tar') != parent['sha256']:
            raise ValueError('parent archive differs from verified download')
        if gitlink(parent_git, parent['commit'], path) != commit:
            raise ValueError('submodule commit differs from parent')
        evidence.update(parent=parent['sha256'], path=path)
    else:
        raise ValueError('unsupported Git revision')
    # Verify object contents and connectivity up to the shallow boundary.
    (tmp / 'git/shallow').write_text(commit + '\n')
    git('fsck', '--no-dangling', '--no-reflogs', oid, output=subprocess.DEVNULL)
    snapshot(git, commit, tmp / 'data')
    return evidence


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


def recover(rows, cache, grouped, manifest, check, verify):
    items = manifest['items']
    by_name = {(r['recipe'], r.get('name')): r for r in rows}
    # Checksum-pinned parents first, submodules next, signatures last.
    for item in sorted(items, key=lambda i: ('signature' in i, 'parent' in i)):
        key = item['recipe']
        row, = [r for r in rows if r['recipe'] == key and r.get('url') == item['url']]
        if row['status'] in ('downloaded', 'signature', 'in-recipe', 'git-pinned'):
            continue
        recipe = cache / grouped[key]['file']
        with tempfile.TemporaryDirectory(dir=cache) as work:
            tmp = Path(work)
            data = tmp / 'data'
            evidence = {}
            try:
                if 'repo' in item and row['url'].startswith('git+https://'):
                    evidence = source_git(row, item, recipe, cache, tmp, by_name, verify)
                    status = 'downloaded' if row['sums'] else 'git-pinned'
                elif 'signature' in item and row.get('keys') and row['name'].endswith(('.asc', '.sig', '.sign')):
                    downloaded = {k: v for k, v in by_name.items() if v['status'] == 'downloaded'}
                    payload, decompress = signed_payload(downloaded, row)
                    if payload is None:
                        raise ValueError('no verified payload')
                    shutil.copyfile(local(cache, item['signature']), data)
                    keys = [local(cache, p) for p in item.get('certificates', [])]
                    signer = verify(data, cache / payload['file'], recipe, row['keys'], decompress, certificates=keys)
                    evidence.update(signer=signer, payload=payload['sha256'], decompress=decompress,
                                    certificates=[sha(k) for k in keys])
                    status = 'signature'
                elif row['sums'] and 'file' in item:
                    shutil.copyfile(local(cache, item['file']), data)
                    status = 'downloaded'
                else:
                    raise ValueError('no verification method')
                with data.open('rb') as stream:
                    check(stream, row['sums'])
                digest = sha(data)
                size = data.stat().st_size
                data.replace(cache / 'objects' / digest)
                row.update(status=status, recovered=True, mirror=item['origin'], file='objects/' + digest,
                           sha256=digest, bytes=size, **evidence)
                row.pop('error', None)
                print('verified', row['base'], row['name'], status, flush=True)
            except (KeyError, ValueError, FileNotFoundError, subprocess.SubprocessError) as e:
                row['error'] = str(e)
                print('unresolved', row['base'], row['name'], str(e)[:180], flush=True)
