"""Offline tests for release evidence. No network, package installation or build."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'release'))
import inputs
import inventory
import recipes
import report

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

    def test_capture_tampering(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'inventory.json').write_text(json.dumps({'files': {'extra.db': CHECK}}))
            (root / 'extra.db').write_bytes(b'payload')
            recipes.verified_inventory(root)
            (root / 'extra.db').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                recipes.verified_inventory(root)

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


class SourceTests(unittest.TestCase):
    def test_signature_selects_tar_stream_within_the_same_recipe(self):
        row = dict(recipe='one', name='demo.tar.sign')
        files = {('other', 'demo.tar'): 'wrong', ('one', 'demo.tar.xz'): 'compressed'}
        self.assertEqual(inputs.signed_payload(files, row), ('compressed', 'xz'))
        self.assertEqual(inputs.signed_payload(files, dict(row, name='demo.tar.xz.sig')), ('compressed', None))
        self.assertEqual(inputs.signed_payload(files, dict(row, recipe='absent')), (None, None))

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
            with patch('inputs.fetch_file', side_effect=lambda u, h, p: p.write_bytes(b'wrong')):
                inputs.retrieve(row, {'example.org'}, root)
            self.assertEqual(row['status'], 'failed')
            self.assertFalse(list((root / 'objects').iterdir()))
            with patch('inputs.fetch_file', side_effect=lambda u, h, p: p.write_bytes(b'payload')):
                row['status'] = 'pending'
                inputs.retrieve(row, {'example.org'}, root)
            self.assertEqual(row['sha256'], CHECK)
            self.assertNotIn('error', row)
            self.assertEqual((root / row['file']).read_bytes(), b'payload')

    def test_unreviewed_redirect(self):
        with patch('inputs.subprocess.check_output', return_value=b'https://other.invalid/input') as curl:
            with self.assertRaisesRegex(ValueError, 'unreviewed redirect'):
                inputs.fetch_file(inputs.urlsplit('https://example.org/input'), {'example.org'}, 'unused')
            curl.assert_called_once()

    def test_skip_and_unapproved_hosts_are_never_fetched(self):
        with patch('inputs.fetch_file') as download:
            inputs.retrieve(dict(url='https://example.org/x', status='pending'), set(), None)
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
