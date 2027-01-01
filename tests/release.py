"""Offline tests for release evidence. No network, package installation or build."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'release'))
import bundle
import candidate
import publish
import source_image
import inputs
import inventory
import payload
import recipes
import report
import recover
import reuse
import stable
import hosted
import transfer
import draft

CHECK = hashlib.sha256(b'payload').hexdigest()
BASE = dict(base='libexample', version='1:2-3')
SRCINFO = f"""pkgbase = libexample
    epoch = 1
    pkgver = 2
    pkgrel = 3
    source = renamed::https://example.org/archive
    sha256sums = {CHECK}
    source_x86_64 = extra
    sha256sums_x86_64 = SKIP
    source_aarch64 = ignored
pkgname = example
"""


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.info = dict(draft=True, tag_name='candidate-100-1', target_commitish='head', assets=[
            dict(id=3, state='uploaded', size=1, name='desktop-001'),
            dict(id=9, state='uploaded', size=1, name='desktop-000'),
            dict(id=8, state='uploaded', size=72, name='image.digest')])

    def test_require_exact_private_draft(self):
        assets = self.info['assets']
        with patch('draft.subprocess.check_output') as api:
            api.return_value = json.dumps(self.info)
            tag, groups = draft.inspect('42', 'head')
            self.assertEqual(tag, 'candidate-100-1')
            self.assertEqual([a['id'] for a in groups['desktop']], [9, 3])
            with self.assertRaises(ValueError):
                draft.inspect('42', 'head', reviewed=True)
            for bad in [dict(draft=False), dict(tag_name='release'), dict(target_commitish='old'),
                        dict(assets=[]), dict(assets=assets[:2]), dict(assets=assets * 2),
                        dict(assets=[assets[0], assets[2]]),
                        dict(assets=[dict(assets[1], size=draft.CHUNK + 1), assets[2]]),
                        dict(assets=assets + [dict(assets[1], name='review-000')])]:
                api.return_value = json.dumps(self.info | bad)
                with self.assertRaises(ValueError):
                    draft.inspect('42', 'head')

    def test_only_expected_regular_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / 'archive'
            for i, extra in enumerate([None, '../unsafe', 'password', 'run', 'link']):
                out = Path(tmp) / str(i)
                out.mkdir()
                with tarfile.open(archive, 'w') as tar:
                    for name in (*transfer.CONTENTS, extra):
                        if not name or (extra == 'link' and name == 'sources.tar'):
                            continue
                        member = tarfile.TarInfo(name if name != 'link' else 'sources.tar')
                        if name == 'link':
                            member.type = tarfile.SYMTYPE
                            member.linkname = '/tmp'
                        else:
                            member.size = len(b'payload')
                        tar.addfile(member, io.BytesIO(b'payload'))
                if extra:
                    with self.assertRaises(ValueError):
                        transfer.extract(archive, out, CHECK)
                else:
                    transfer.extract(archive, out, CHECK)
                    self.assertEqual({f.name for f in out.iterdir()}, set(transfer.CONTENTS))
            self.assertFalse((Path(tmp) / 'unsafe').exists())

    def test_stage_only_review_and_check_uploaded_digests(self):
        with tempfile.TemporaryDirectory() as tmp, patch('transfer.checkout', return_value='head'), \
                patch('draft.subprocess.check_output') as api, patch('transfer.subprocess.run') as run:
            root = Path(tmp)
            (root / 'review-000').write_bytes(b'payload')
            (root / 'digest').write_text(CHECK)
            (root / 'other').write_text('excluded')
            asset = dict(id=22, state='uploaded', size=7, name='review-000', digest='sha256:' + CHECK)
            for digest in ['sha256:' + CHECK, 'sha256:' + '0' * 64]:
                asset['digest'] = digest
                updated = [dict(a, download_count=1) for a in self.info['assets']]
                after = dict(self.info, assets=updated + [asset])
                api.side_effect = [json.dumps(self.info), json.dumps(after)]
                if digest == 'sha256:' + CHECK:
                    transfer.stage(root, '42')
                    run.assert_called_once_with(['gh', 'release', 'upload', 'candidate-100-1',
                                                 '-R', draft.REPO, root / 'review-000'], check=True)
                else:
                    with self.assertRaisesRegex(ValueError, 'uploaded review'):
                        transfer.stage(root, '42')
            run.reset_mock()
            api.side_effect = [json.dumps(self.info)]
            (root / 'review-000').write_text('changed')
            with self.assertRaisesRegex(ValueError, 'transfer checksum'):
                transfer.stage(root, '42')
            run.assert_not_called()

    def test_receive_orders_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(TRANSFER_DRAFT='42', GITHUB_SHA='head', TRANSFER_SHA256=CHECK,
                       REVIEWED_SHA256=CHECK, RELEASE_ROOT=tmp, RELEASE_VERSION='v4.6.3-r2')
            self.info['assets'].extend([dict(id=4, state='uploaded', size=1, name='review-001'),
                                        dict(id=5, state='uploaded', size=1, name='review-000')])

            def chunk(cmd, stdout, check):
                stdout.write(cmd[2].split('/')[-1].encode())

            def restore(path, root, digest, checksum, revision, tag, groups):
                self.assertEqual(path.read_bytes(), b'54')
                self.assertEqual(tag, 'candidate-100-1')
                self.assertEqual(root, Path(tmp) / 'v4.6.3-r2')
                self.assertEqual(groups['desktop'][0]['id'], 9)

            with (patch.dict(os.environ, env), patch('transfer.subprocess.run', side_effect=chunk),
                  patch('transfer.subprocess.check_output', return_value=json.dumps(self.info)),
                  patch('transfer.restore', side_effect=restore) as receive):
                transfer.receive()
                receive.assert_called_once()

    def test_wrong_archive_never_extracted(self):
        with tempfile.TemporaryDirectory() as tmp, patch('transfer.extract') as extract:
            archive = Path(tmp) / 'review.tar'
            archive.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'transfer checksum'):
                transfer.restore(archive, Path(tmp), CHECK, CHECK, 'head', 'candidate-100-1', {})
            extract.assert_not_called()

    def test_truncated_asset_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, patch('draft.subprocess.run'):
            with self.assertRaisesRegex(ValueError, 'asset size'):
                draft.download(self.info['assets'], Path(tmp) / 'desktop.tar')

    def test_attest_archive_before_extract_or_load(self):
        def download(assets, path):
            path.write_text('sha256:' + CHECK + '\n')

        with tempfile.TemporaryDirectory() as tmp, patch('draft.download', side_effect=download), \
                patch('hosted.verify', side_effect=ValueError('no attestation')) as verify, \
                patch('hosted.extract_manifest') as extract, patch('hosted.subprocess.run') as run:
            with self.assertRaisesRegex(ValueError, 'no attestation'):
                hosted.load({'image.digest': [], 'desktop': []}, Path(tmp), 'head', 'v4.6.3-r2')
            verify.assert_called_once_with(Path(tmp) / 'desktop.tar', 'head')
            extract.assert_not_called()
            run.assert_not_called()

    def test_wrong_desktop_rejected_before_download(self):
        def download(assets, path):
            path.write_text('sha256:' + CHECK + '\n')

        with tempfile.TemporaryDirectory() as tmp, patch('draft.download', side_effect=download) as get:
            with self.assertRaisesRegex(ValueError, 'desktop digest'):
                hosted.load({'image.digest': []}, Path(tmp), 'head', 'v4.6.3-r2', 'sha256:' + '0' * 64)
            self.assertEqual(get.call_count, 1)


class HostedTests(unittest.TestCase):
    def test_manifest_from_docker_save(self):
        digest = 'sha256:' + CHECK
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image, manifest = root / 'desktop.tar', root / 'manifest'
            with tarfile.open(image, 'w') as saved:
                entry = tarfile.TarInfo('blobs/sha256/' + CHECK)
                entry.size = len(b'payload')
                saved.addfile(entry, io.BytesIO(b'payload'))
            hosted.extract_manifest(image, digest, manifest)
            with patch('hosted.subprocess.run') as run:
                hosted.check_manifest(manifest, digest, 'revision')
                args = run.call_args.args[0]
                self.assertIn('--deny-self-hosted-runners', args)
                self.assertIn('cbyrd01/omanywhere/.github/workflows/candidate.yml', args)
                self.assertIn('refs/heads/main', args)
                self.assertIn('revision', args)
                manifest.write_bytes(b'wrong')
                with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                    hosted.check_manifest(manifest, digest, 'revision')
                run.assert_called_once()
                with self.assertRaises(ValueError):
                    hosted.extract_manifest(image, '../etc/passwd', manifest)

    def test_receive_rejects_wrong_run_before_loading_anything(self):
        info = dict(head_sha='revision', head_branch='main', path=hosted.WORKFLOW,
                    conclusion='success', event='workflow_dispatch')
        with tempfile.TemporaryDirectory() as tmp, patch('hosted.checkout', return_value='revision'), \
                patch('hosted.subprocess.check_output') as api, patch('hosted.subprocess.run') as run:
            for key, value in [('head_sha', 'older'), ('conclusion', 'failure'), ('head_branch', 'test'),
                               ('path', 'other.yml'), ('event', 'pull_request')]:
                api.return_value = json.dumps({**info, key: value})
                with self.assertRaises(ValueError):
                    hosted.receive('100', Path(tmp) / 'new', 'v4.6.3-r2')
            run.assert_not_called()


class MaintenanceTests(unittest.TestCase):
    def test_versions(self):
        tags = ['v4.6.3-r1', 'v4.6.3-r2']
        def next_version(package, revision=False):
            return stable.next_tag(tags[-1], '4.6.3-1', package, tags, revision)
        self.assertEqual(next_version('4.6.3-1'), 'v4.6.3-r2')
        self.assertEqual(next_version('4.6.3-1', True), 'v4.6.3-r3')
        self.assertEqual(next_version('4.6.3-2'), 'v4.6.3-r3')
        self.assertEqual(next_version('4.10.0-1'), 'v4.10.0-r1')
        for version in ['4.5.99-3', '4.6.3-0', '4.6.3', '4.6.3-1\n', 'v4.6.4-1']:
            with self.assertRaises(ValueError):
                next_version(version)
        with self.assertRaises(ValueError):
            stable.next_tag('v4.6.3-r3', None, '4.6.3-1', tags, True)

    def test_stable_update_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher, target = Path(tmp) / 'launcher', Path(tmp) / 'target'
            launcher.write_text('default_release=v4.6.3-r2\n')
            target.write_text("package='omarchy 4.6.3-1'\n")
            with patch.object(stable, 'LAUNCHER', launcher), patch.object(stable, 'TARGET', target):
                stable.propose('4.7.0-1', [])
                self.assertEqual(launcher.read_text(), 'default_release=v4.6.3-r2\n')
                stable.propose('4.7.0-1', [], write=True)
                self.assertEqual(launcher.read_text(), 'default_release=v4.7.0-r1\n')
                self.assertEqual(target.read_text(), "package='omarchy 4.7.0-1'\n")
                self.assertEqual(stable.propose('4.7.0-1', []), ('v4.7.0-r1', 'v4.7.0-r1'))

    def test_reject_unverified_or_mislabeled_package(self):
        meta = (f'%FILENAME%\nomarchy-4.7.0-1-x86_64.pkg.tar.zst\n\n%VERSION%\n4.7.0-1\n\n'
                f'%NAME%\nomarchy\n\n%SHA256SUM%\n{CHECK}\n\n%PGPSIG%\nc2ln\n').encode()
        with tempfile.TemporaryDirectory() as tmp, patch.object(stable, 'download'), \
             patch.object(stable, 'member', return_value=meta) as member, \
             patch.object(stable, 'sha', return_value=CHECK), patch('stable.subprocess.run'), \
             patch('stable.subprocess.check_output', return_value='bad signer') as gpg:
            with self.assertRaisesRegex(ValueError, 'signer'):
                stable.verify_package(Path(tmp))
            self.assertEqual(member.call_count, 1)
            gpg.return_value = '[GNUPG:] VALIDSIG ' + stable.SIGNER + ' 123'
            member.side_effect = [meta, b'pkgname = omarchy\npkgver = 4.6.3-1\narch = x86_64\n']
            with self.assertRaisesRegex(ValueError, 'pkgver'):
                stable.verify_package(Path(tmp))

    def test_seed_is_private_and_invalidates_changed_packages(self):
        row = dict(base='old', name='a', version='1', arch='x86_64', sha256=CHECK,
                   recipe=CHECK, repo='extra', license='MIT', flags=[])
        same = dict(row, name='b', base='same')
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp) / 'before', Path(tmp) / 'after'
            for work, first in [(before, row), (after, dict(row, sha256='0' * 64))]:
                (work / 'capture').mkdir(parents=True)
                (work / 'capture/inventory.json').write_text(json.dumps(dict(packages=[first, same], files={})))
            (before / 'additions').mkdir()
            (before / 'additions/license').write_bytes(b'payload')
            item = dict(base='same', kind='notice', name='license', sha256=CHECK)
            selection = dict(inventory=inventory.sha(before / 'capture/inventory.json'),
                             include=['same', 'old'], additions=[item, dict(item, base='old', name='stale')], omit=[])
            (before / 'selection.json').write_text(json.dumps(selection))
            with patch('reuse.selected_inputs', return_value=[]):
                reuse.seed(before, after)
            self.assertFalse((after / 'selection.json').exists())
            self.assertEqual(bundle.read(after / 'selection.draft.json')['additions'], [item])
            self.assertEqual(bundle.read(after / 'changes.json')['review'], ['old'])
            self.assertTrue(bundle.read(after / 'inputs.json')['partial'])
            with self.assertRaises(ValueError):
                reuse.seed(before, after)
            with self.assertRaises(ValueError):
                reuse.copy_checked(before / 'additions/license', after / 'other', '0' * 64)

    def test_manual_signature_and_unsupported_url(self):
        payload = dict(base='demo', name='a.tar.xz', recipe=CHECK, url='ftp://example.org/a.tar.xz',
                       sums={'sha256': CHECK}, status='downloaded', sha256=CHECK, recovered=True, file='payload')
        expected = dict(payload, status='unsupported')
        report.check_rows([expected], [payload])
        with self.assertRaises(ValueError):
            report.check_rows([expected], [dict(payload, recovered=False)])
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'objects').mkdir()
            (work / 'signature').write_bytes(b'signature')
            sig = dict(base='demo', name='a.tar.sign', recipe=CHECK, url='https://example.org/a.tar.sign',
                       keys=['signer'], sums={}, status='unverified')
            item = dict(recipe=CHECK, url=sig['url'], signature='signature', origin='local')
            with patch('inputs.verify_signature', return_value='signer') as verify:
                recover.recover([payload, sig], work, {CHECK: dict(file='recipe')},
                                dict(items=[item]), inputs.check, verify)
            self.assertEqual(verify.call_args.args[4], 'xz')
            self.assertEqual(sig['payload'], CHECK)
            self.assertEqual(sig['decompress'], 'xz')


class ReleaseTests(unittest.TestCase):
    tag = 'v4.6.3-r2'

    @unittest.skipUnless(sys.platform == 'linux' and os.uname().machine == 'x86_64', 'Linux launcher')
    def test_quick_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / 'launcher.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                script = b'#!/bin/bash\nprintf "%s\\n" "$@" >"$HOME/args"\n'
                info = tarfile.TarInfo('omanywhere/bin/omanywhere')
                info.mode = 0o755
                info.size = len(script)
                tar.addfile(info, io.BytesIO(script))
            curl = root / 'curl'
            curl.write_text(f'''#!/bin/bash
[[ ${{!#}} == "{source_image.PROJECT}/releases/download/{self.tag}/omanywhere.tar.gz" ]] || exit 1
cp "$HOME/launcher.tar.gz" launcher.tar.gz
''')
            curl.chmod(0o755)
            self.assertTrue(os.access(curl, os.X_OK), 'the test needs an executable temporary directory')
            installer = candidate.bootstrap(self.tag, archive)
            link = root / '.local/bin/omanywhere'
            args = root / 'args'

            def run(script, *argv):
                return subprocess.run(['bash', '-s', '--', *argv], input=script, text=True,
                                      env={'HOME': tmp, 'PATH': tmp + ':' + os.environ['PATH']},
                                      capture_output=True, start_new_session=True)

            self.assertNotEqual(run(installer.rstrip()[:-1]).returncode, 0)
            self.assertFalse(link.exists())
            first = run(installer)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertTrue(link.is_symlink())
            self.assertEqual(args.read_text(), 'up\ndesk\n')
            repeat = run(installer, 'up', 'test', '--key', 'a b')
            self.assertEqual(repeat.returncode, 0, repeat.stderr)
            self.assertEqual(args.read_text(), 'up\ntest\n--key\na b\n')
            args.unlink()
            archive.write_bytes(archive.read_bytes() + b'corrupt')
            self.assertIn('checksum mismatch', run(installer).stderr)
            self.assertFalse(args.exists())
            self.assertFalse(list(link.resolve().parents[2].glob('.install.*')))
            link.unlink()
            link.write_text('user-owned')
            self.assertIn('refusing to replace', run(installer).stderr)
            self.assertEqual(link.read_text(), 'user-owned')

    def test_package_version(self):
        bundle.check_version(self.tag, '4.6.3-1')
        for bad in ['latest', 'v4.6.4-r2', 'v4.6.3-r0', 'v4.6.3-r2-source', 'v4.6.3-r2\n']:
            with self.assertRaises(ValueError):
                bundle.check_version(bad, '4.6.3-1')
        with self.assertRaises(ValueError):
            bundle.check_version(self.tag, '1:4.6.3-1')

    def test_source_export(self):
        names = source_image.INDEX + ['part-000/source/demo']
        data = ''.join(f'{CHECK}  {n}\n' for n in names).encode()
        digest = hashlib.sha256(data).hexdigest()

        def exported(files):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode='w') as archive:
                for path, body in [('SHA256SUMS', data), *files]:
                    info = tarfile.TarInfo('./' + path)
                    info.size = len(body)
                    archive.addfile(info, io.BytesIO(body))
            stream.seek(0)
            return stream

        files = [(n, b'payload') for n in names]
        source_image.verify_export(exported(files), digest)
        for bad in [files[:-1], files + [files[0]], files + [('private-review.json', data)],
                    files[1:] + [(names[0], b'wrong')]]:
            with self.assertRaises(ValueError):
                source_image.verify_export(exported(bad), digest)
        with self.assertRaises(ValueError):
            source_image.verify_export(exported(files), 'a' * 64)

    def test_changed_candidate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(candidate, 'checkout', return_value='head'):
            root = Path(tmp)
            for name in candidate.FILES:
                (root / name).write_bytes(b'payload')
            record = root / 'candidate.json'
            record.write_text(json.dumps(dict(tag=self.tag, revision='head',
                                              files=dict.fromkeys(candidate.FILES, CHECK))))
            (root / 'image.digest').write_text('changed')
            with self.assertRaisesRegex(ValueError, 'files changed'):
                candidate.verify(root, self.tag, 'head', inventory.sha(record))
            with self.assertRaisesRegex(ValueError, 'checksum'):
                candidate.verify(root, self.tag, 'head', CHECK)

    def test_refuse_registry_drift(self):
        with patch('publish.subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, b'payload')
            self.assertTrue(publish.check_tag('repo:tag', 'sha256:' + CHECK))
            with self.assertRaises(ValueError):
                publish.check_tag('repo:tag', 'sha256:' + '0' * 64)

    def test_only_missing_target_manifest_allows_a_push(self):
        ref = 'ghcr.io/owner/image:v1'
        missing = b'ERROR: unexpected status from HEAD request to https://ghcr.io/v2/owner/image/manifests/v1: 404 Not Found'
        with patch('publish.subprocess.run') as run:
            for error in (missing, f'ERROR: {ref}: not found\n'.encode()):
                run.return_value = subprocess.CompletedProcess([], 1, b'', error)
                self.assertFalse(publish.check_tag(ref, CHECK))
            for error in (b'access denied', b'404 Not Found', b'MANIFEST_UNKNOWN',
                          missing.replace(b'/v1:', b'/v2:'), b'ERROR: other: not found'):
                run.return_value = subprocess.CompletedProcess([], 1, b'', error)
                with self.assertRaises(RuntimeError):
                    publish.check_tag(ref, CHECK)

    def test_source_first(self):
        data = dict(tag=self.tag, revision='head', image='desktop', source='sources')
        events = []
        with (patch('publish.subprocess.check_output', return_value=b'[]'),
              patch('publish.check_tag'), patch('publish.read', return_value={'manifest': CHECK}),
              patch('publish.upload', side_effect=lambda tag, digest, env: events.append(digest)),
              patch('publish.verify_image', side_effect=ValueError) as verify,
              patch('publish.subprocess.run') as run):
            with self.assertRaises(ValueError):
                publish.publish(Path('.'), data, {})
            self.assertEqual(events, ['sources'])
            run.assert_not_called()
            events.clear()
            verify.side_effect = lambda *args: events.append('verified')
            publish.publish(Path('.'), data, {})
            self.assertEqual(events, ['sources', 'verified', 'desktop'])
            args = run.call_args.args[0]
            self.assertEqual(args[:3], ['gh', 'release', 'create'])
            self.assertNotIn(Path('private-review.json'), args)
            self.assertIn(Path('SOURCES.md'), args)
            self.assertIn(Path('run'), args)
            self.assertIn('--latest', args)


class CaptureTests(unittest.TestCase):
    def test_wrong_snapshot(self):
        pkg = dict(NAME='demo', VERSION='1:2-3', ARCH='any', BUILDDATE='123')
        entry = dict(pkg, SHA256SUM=CHECK, FILENAME='demo-1:2-3-any.pkg.tar.zst')
        self.assertEqual(inventory.match(pkg, 'core', entry)['sha256'], CHECK)
        for field in ('ARCH', 'VERSION', 'BUILDDATE', 'SHA256SUM', 'FILENAME'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                inventory.match(pkg, 'core', dict(entry, **{field: '../other'}))

    def test_multiple_license_flags(self):
        flags = inventory.flags('tool-bin', 'LGPL-2.1-only | LicenseRef-Other')
        self.assertEqual(flags, ['source-review', 'terms-review', 'binary-input'])

    def test_current_rules_for_older_capture(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pkg = dict(name='db5.3', license='Sleepycat', flags=['other'])
            capture = root / 'inventory.json'
            original = json.dumps(dict(files={}, packages=[pkg]))
            capture.write_text(original)
            loaded = recipes.verified_inventory(root)
            self.assertEqual(loaded['packages'][0]['flags'], ['other', 'source-review'])
            self.assertEqual(capture.read_text(), original)
        self.assertIn('art-review', inventory.flags('editor', 'MIT | OFL-1.1'))
        for terms in ('SISSL | BSD-3-Clause', 'PerlArtistic', 'GFDL-1.2-only'):
            self.assertIn('source-review', inventory.flags('example', terms))

    def test_build_hints(self):
        body = '# curl ignored\n  nvim   --headless\n  cargo build --offline\n'
        rows = [{'url': 'https://example.org/pi-linux-x64.tar.gz'}]
        self.assertEqual(report.review_hints(body, rows), (['cargo build', 'nvim --headless'], True))
        self.assertEqual(report.review_hints('', [{'url': 'x86_64-linux.patch'}]), ([], False))

    def test_mtree_and_installed_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'license text').write_bytes(b'payload')
            (root / 'copy').symlink_to('license text')
            (root / 'config').write_bytes(b'changed')
            records = io.BytesIO((
                f'/set type=file sha256digest={CHECK}\n'
                './.PKGINFO\n./usr type=dir\n./license\\040text\n./config\n'
                './etc/hosts\n./absent\n/unset type\n./copy type=link link=license\\040text\n'
            ).encode())
            result = payload.scan(root, payload.files(records))
            self.assertEqual(result['counts'], dict(match=2, different=1, runtime=1, missing=1))
            self.assertEqual(result['notices'], [['license text', CHECK]])
            self.assertEqual([row[0] for row in result['changes']], ['config', 'absent'])
            with self.assertRaises(ValueError):
                list(payload.files([b'./../outside type=dir']))

    def test_unowned_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'program').write_bytes(b'payload')
            (root / 'program').chmod(0o755)
            (root / 'link').symlink_to('program')
            rows = f'path\tsha256_or_symlink_target\nprogram\t{CHECK}\nlink\tprogram\n'
            result = payload.unowned(root, io.StringIO(rows))
            self.assertEqual(result['counts'], dict(files=1, links=1))
            self.assertEqual(result['executables'], [['program', 'executable']])
            with self.assertRaises(ValueError):
                payload.unowned(root, io.StringIO(rows.replace(CHECK, 'wrong')))

    def test_elf_dependency_needs_dynamic_section(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'elf'
            path.write_bytes(b'\x7fELF' + b'libdb-5.3.so')
            with patch('payload.subprocess.check_output', return_value=b' (NEEDED) [libdb-5.3.so]') as read:
                self.assertEqual(payload.inspect(path)[2], ['libdb-5.3.so'])
                read.assert_called_once_with(['readelf', '-d', path])
                read.return_value = b' (NEEDED) [other.so]'
                self.assertEqual(payload.inspect(path)[2], [])

    def test_capture_tampering(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'inventory.json').write_text(json.dumps({'files': {'extra.db': CHECK}}))
            (root / 'extra.db').write_bytes(b'payload')
            recipes.verified_inventory(root)
            (root / 'extra.db').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                recipes.verified_inventory(root)

    def test_recipe_created_during_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            def git(*args):
                return subprocess.check_output(['git', '-C', tree, '-c', 'user.name=Test',
                                                '-c', 'user.email=test@example.org',
                                                '-c', 'commit.gpgsign=false', *args]).decode().strip()
            git('init', '-q', '-b', 'main')
            recipe = tree / 'pkgbuilds/demo/PKGBUILD'
            recipe.parent.mkdir(parents=True)
            recipe.write_text('base')
            git('add', '.')
            git('commit', '-qm', 'base')
            git('checkout', '-qb', 'other')
            recipe.write_text('other')
            git('commit', '-qam', 'other')
            git('checkout', '-q', 'main')
            recipe.write_text('main')
            git('commit', '-qam', 'main')
            with self.assertRaises(subprocess.CalledProcessError):
                git('merge', '--no-commit', 'other')
            recipe.write_bytes(b'payload')
            git('commit', '-qam', 'resolve')
            resolved = git('rev-parse', 'HEAD')
            git('checkout', '-qb', 'later')
            recipe.write_text('later')
            git('commit', '-qam', 'later')
            git('checkout', '-q', 'main')
            recipe.write_text('update')
            git('commit', '-qam', 'update')
            with self.assertRaises(subprocess.CalledProcessError):
                git('merge', '--no-commit', 'later')
            git('rm', '-q', str(recipe))
            git('commit', '-qm', 'resolve by deleting recipe')
            found = recipes.omarchy_recipe(tree / '.git', 'demo', '1-1', CHECK, tree / 'out.tar.gz')
            self.assertEqual(found, resolved)

    def test_recipe_commit_and_hash(self):
        self.assertIn('/archive/1-2-3/', recipes.arch_url('libexample', BASE['version']))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'recipe.tar.gz'
            with tarfile.open(path, 'w:gz', pax_headers={'comment': 'a' * 40}) as tf:
                m = tarfile.TarInfo('tree/PKGBUILD')
                m.size = 7
                tf.addfile(m, io.BytesIO(b'payload'))
            self.assertEqual(recipes.verify_recipe(path, CHECK), 'a' * 40)
            with self.assertRaises(ValueError):
                recipes.verify_recipe(path, '0' * 64)

    def test_split_outputs_share_a_recipe(self):
        with tempfile.TemporaryDirectory() as temp, patch('recipes.fetch', return_value={'base': 'libexample'}):
            pkg = dict(BASE, repo='core', recipe=CHECK, name='libexample', flags=[])
            report = {'packages': [pkg, dict(pkg, name='example', flags=['source-review'])]}
            result, = recipes.collect(report, Path(temp), 1, offline=True)
            self.assertEqual(result['packages'], ['example', 'libexample'])
            self.assertEqual(result['flags'], ['source-review'])


class RecoveryTests(unittest.TestCase):
    def test_local_paths_and_checksum_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'objects').mkdir()
            with self.assertRaises(ValueError):
                recover.local(root, '../escape')
            row = dict(name='src', base='demo', recipe=CHECK, status='pending',
                       url='https://example.org/src', sums={'sha256': CHECK})
            item = dict(recipe=CHECK, url=row['url'], file='archive', origin='local')
            for body, expected in ((b'changed', 'pending'), (b'payload', 'downloaded')):
                (root / 'archive').write_bytes(body)
                recover.recover([row], root, {CHECK: dict(file='recipe')}, dict(items=[item]),
                                inputs.check, inputs.verify_signature)
                self.assertEqual(row['status'], expected)
            self.assertEqual((root / row['file']).read_bytes(), b'payload')

    def test_gitlink_must_be_exact_and_literal(self):
        commit = '1' * 40
        for mode, path in (('100644 blob', 'src'), ('160000 commit', 'other')):
            with self.assertRaises(ValueError):
                recover.gitlink(lambda *args: f'{mode} {commit}\t{path}\0'.encode(), 'HEAD', 'src')
        line = f'160000 commit {commit}\tsrc\0'.encode()
        self.assertEqual(recover.gitlink(lambda *args: line, 'HEAD', 'src'), commit)
        with self.assertRaises(ValueError):
            recover.gitlink(lambda *args: b'GNULIB_REVISION=main', 'HEAD', 'bootstrap.conf:GNULIB_REVISION')

    def test_reject_unsigned_and_renamed_tags(self):
        for tag in (b'tag v1\n\nunsigned', b'tag v2\n\n-----BEGIN PGP SIGNATURE-----'):
            with self.assertRaises(ValueError):
                recover.verify_tag(lambda *args: tag, 'a' * 40, 'v1', None, {}, None, None, [])

    def test_report_does_not_accept_an_unbound_git_snapshot(self):
        source = dict(name='lib', status='unverified', sums={}, url='git+https://example.org/lib')
        row = dict(source, status='git-pinned', recovered=True, commit='a' * 40, parent=CHECK, path='lib')
        with self.assertRaises(ValueError):
            report.check_rows([source], [row])
        parent = dict(name='app', status='vcs', sums={'sha256': CHECK}, url=source['url']+'#tag=v1')
        report.check_rows([source, parent], [row, dict(parent, status='downloaded', sha256=CHECK)])

    def test_exact_commit_must_match_the_recipe(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / 'src'
            subprocess.run(['git', 'init', '-q', repo], check=True)
            (repo / 'file').write_bytes(b'payload')
            subprocess.run(['git', '-C', repo, 'add', '.'], check=True)
            subprocess.run(['git', '-C', repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                            'commit', '-qm', 'fixture'], check=True)
            oid = subprocess.check_output(['git', '-C', repo, 'rev-parse', 'HEAD']).decode().strip()
            item = dict(oid=oid, repo='src/.git')
            for rev in (oid, '0' * 40):
                row = dict(url='git+https://example.org/src#commit=' + rev, sums={})
                with tempfile.TemporaryDirectory() as work:
                    if rev != oid:
                        with self.assertRaises(ValueError):
                            recover.source_git(row, item, None, root, Path(work), {}, None)
                    else:
                        evidence = recover.source_git(row, item, None, root, Path(work), {}, None)
                        self.assertEqual(evidence['commit'], oid)
                        with tarfile.open(Path(work) / 'data') as archive:
                            self.assertEqual(archive.extractfile('file').read(), b'payload')


class SourceTests(unittest.TestCase):
    def test_signature_selects_tar_stream_within_the_same_recipe(self):
        row = dict(recipe='one', name='demo.tar.sign')
        files = {('other', 'demo.tar'): 'wrong', ('one', 'demo.tar.xz'): 'compressed'}
        self.assertEqual(inputs.signed_payload(files, row), ('compressed', 'xz'))
        self.assertEqual(inputs.signed_payload(files, dict(row, name='demo.tar.xz.sig')), ('compressed', None))
        self.assertEqual(inputs.signed_payload(files, dict(row, recipe='absent')), (None, None))
        files['one', 'fix.patch.zst'] = 'patch'
        self.assertEqual(inputs.signed_payload(files, dict(row, name='fix.patch.sig')), ('patch', 'zstd'))

    def test_arch_archive_member_still_needs_the_recipe_checksum(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'objects').mkdir()
            archive = root / 'demo.tar.gz'
            with tarfile.open(archive, 'w:gz') as tf:
                member = tarfile.TarInfo('demo/archive')
                member.size = 7
                tf.addfile(member, io.BytesIO(b'payload'))
            ball = dict(file=archive.name, sha256=inputs.sha(archive), url='archive')
            row = dict(base='demo', name='archive', url='https://example.org/archive',
                       sums={'sha256': '0' * 64}, status='pending')
            with patch('inputs.fetch_file') as download:
                inputs.retrieve(row, {'example.org'}, root, ball)
                self.assertEqual(row['status'], 'failed')
                row.update(status='pending', sums={'sha256': CHECK})
                inputs.retrieve(row, {'example.org'}, root, ball)
                self.assertEqual(row['sha256'], CHECK)
                download.assert_not_called()

    def test_report_needs_every_input_and_the_original_checksums(self):
        source = dict(name='src', url='https://example.org/src', sums={'sha256': CHECK}, status='pending')
        result = dict(source, status='downloaded')
        report.check_rows([source], [result])
        for rows in ([], [result, result], [dict(result, sums={})], [dict(result, status='in-recipe')]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                report.check_rows([source], rows)

    def test_arch_specific_inputs_and_alias(self):
        remote, local = inputs.parse(SRCINFO, BASE)
        self.assertEqual(remote['name'], 'renamed')
        self.assertEqual(remote['url'], 'https://example.org/archive')
        self.assertEqual(remote['sums'], {'sha256': CHECK})
        self.assertFalse(local['sums'])
        with self.assertRaises(ValueError):
            list(inputs.parse(SRCINFO + 'source = more\n', BASE))
        with self.assertRaises(ValueError):
            list(inputs.parse(SRCINFO, dict(BASE, version='2-3')))

    def test_hash_failure_does_not_leave_an_object(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'objects').mkdir()
            row = dict(url='https://example.org/input', sums={'sha256': CHECK}, status='pending')

            def download(url, hosts, path):
                path.write_bytes(b'payload' if row.get('error') else b'wrong')
                return 'https://example.org/path?token=private'

            with patch('inputs.fetch_file', side_effect=download):
                inputs.retrieve(row, {'example.org'}, root)
                self.assertEqual(row['status'], 'failed')
                self.assertFalse(list((root / 'objects').iterdir()))
                row['status'] = 'pending'
                inputs.retrieve(row, {'example.org'}, root)
            self.assertEqual(row['sha256'], CHECK)
            self.assertNotIn('error', row)
            self.assertEqual(row['mirror'], 'https://example.org/path')
            self.assertEqual((root / row['file']).read_bytes(), b'payload')

    def test_unreviewed_redirect(self):
        with patch('inputs.subprocess.check_output', return_value=b'https://other.invalid/input') as curl:
            with self.assertRaisesRegex(ValueError, 'unreviewed redirect'):
                inputs.fetch_file(inputs.urlsplit('https://example.org/input'), {'example.org'}, 'unused')
            curl.assert_called_once()

    def test_skip_and_unapproved_hosts_are_never_fetched(self):
        with patch('inputs.fetch_file') as download:
            inputs.retrieve(dict(url='https://example.org/x', status='pending', sums={'sha256': CHECK}), set(), None)
            inputs.retrieve(dict(url='https://example.org/x', status='pending', sums={}), {'example.org'}, None)
            inputs.retrieve(dict(url='https://example.org/y', status='unverified'), {'example.org'}, None)
            download.assert_not_called()

    def test_floating_git_ref_is_not_a_snapshot(self):
        with self.assertRaises(ValueError):
            inputs.fetch_git(inputs.urlsplit('git+https://example.org/repo#branch=main'), None)

    def test_git_snapshot_keeps_files_and_placeholders_like_makepkg(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / '.gitattributes').write_text('patch export-ignore\nversion export-subst\n')
            (root / 'version').write_text('$Format:%H$')
            (root / 'patch').write_bytes(b'payload')
            run = subprocess.run
            for command in (['init', '-q'], ['add', '.'], ['-c', 'user.name=Test',
                            '-c', 'user.email=test@example.org', 'commit', '-qm', 'sample']):
                run(['git', *command], cwd=root, check=True)

            def offline(argv, **kwargs):
                if 'fetch' in argv:
                    argv = ['git', 'fetch', '-q', root, 'HEAD']
                return run(argv, **kwargs)

            path = root / 'archive.tar'
            with patch('inputs.subprocess.run', side_effect=offline):
                inputs.fetch_git(inputs.urlsplit('git+https://example.org/repo#tag=v1'), path)
            with tarfile.open(path) as archive:
                self.assertEqual(archive.extractfile('patch').read(), b'payload')
                self.assertEqual(archive.extractfile('version').read(), b'$Format:%H$')


if __name__ == '__main__':
    unittest.main()
