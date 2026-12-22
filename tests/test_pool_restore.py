"""Offline tests for search-only recovery into a freshly authorized task."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from workbench import pool_restore


class PoolRestoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / 'run-workbench-20261213-201501-bada55'
        self.source.mkdir()
        self.target = self.root / 'run-workbench-20261213-204000-000123'
        self.clock = self.enterContext(patch.object(pool_restore.time, 'time',
                                        return_value=datetime(2026, 12, 13, 20, 40).timestamp()))
        self.groups = [dict(key='开发|01|1|degree=203', city='武汉', query='开发', mode='实习'),
                       dict(key='开发|02|1|degree=203', city='北京', query='开发', mode='实习')]
        self.card = dict(title='AI 开发', href='/job_detail/foo-1~.html', company='示例公司', city='武汉',
                         query='开发', mode='实习', loc='武汉·洪山', tags=['实习'], salary='120元/天')
        self.write(self.source)

    def write(self, folder, cards=None, done=None):
        rows = cards if cards is not None else [self.card]
        keys = done if done is not None else [self.groups[0]['key']]
        (folder / 'pool.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        (folder / 'groups_done.json').write_text(json.dumps(keys), encoding='utf-8')

    def find(self, exclude=None):
        return pool_restore.find(self.root, self.groups, exclude=exclude)

    def seed(self):
        return pool_restore.seed(self.root, self.source.name, self.target, self.groups)

    def test_legacy_rows_are_deduplicated_and_never_carry_approvals(self):
        unsafe = dict(self.card, is_ai=True, authorized=True, greeting='old', delivery_status='sent',
                      api_key='fixture', list_panel=True, resume='old', jd='old')
        self.write(self.source, cards=[unsafe, self.card])
        for name in ('.pause', 'greet.json', 'sent.json', 'details.jsonl', 'local_filters.json', 'decisions.json'):
            (self.source / name).write_text('not for reuse', encoding='utf-8')
        before = {p.name: p.read_bytes() for p in self.source.iterdir()}
        offer = self.find()
        self.assertEqual(offer, dict(id=self.source.name, pool=1, done=1, total=2, createdAt='2026-12-13 20:15'))
        self.assertEqual(self.seed(), offer)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.source.iterdir()})
        self.assertEqual(set(p.name for p in self.target.iterdir()),
                         {'pool.jsonl', 'groups_done.json', 'pool-origin.json'})
        pool = json.loads((self.target / 'pool.jsonl').read_text(encoding='utf-8'))
        self.assertEqual(pool, dict(self.card, hr_active=''))
        self.assertEqual(json.loads((self.target / 'groups_done.json').read_text(encoding='utf-8')),
                         [self.groups[0]['key']])

    def test_only_exact_search_signatures_and_valid_membership(self):
        for key in ('开发|01|1|degree=202', '开发|03|1|degree=203', '开发|01|1', '开发|01|2|degree=203'):
            with self.subTest(key=key):
                self.write(self.source, done=[key])
                self.assertIsNone(self.find())
        for changes in (dict(city='北京', loc='北京'), dict(mode='校招'), dict(loc='上海'), dict(query='测试'),
                        dict(href='https://elsewhere.example/job_detail/x.html'), dict(href='../../run'),
                        dict(company=''), dict(tags=[1])):
            with self.subTest(changes=changes):
                self.write(self.source, cards=[dict(self.card, **changes)])
                self.assertIsNone(self.find())
        self.write(self.source, cards=[self.card, dict(self.card, company='其他')])
        self.assertIsNone(self.find())

    def test_exclude_active_and_skip_malformed_checkpoints(self):
        self.target.mkdir()
        self.write(self.target)
        self.assertEqual(self.find()['id'], self.target.name)
        self.assertEqual(self.find(self.target.name)['id'], self.source.name)
        for file, content in (('pool.jsonl', ''), ('pool.jsonl', '{}'), ('pool.jsonl', '{'),
                              ('groups_done.json', 'null'), ('groups_done.json', '[]'),
                              ('groups_done.json', '[{}]'), ('groups_done.json', 'not-json')):
            with self.subTest(file=file, content=content):
                self.write(self.target)
                (self.target / file).write_text(content, encoding='utf-8')
                self.assertEqual(self.find()['id'], self.source.name)
                self.assertIsNone(self.find(self.source.name))

    def test_recheck_before_seed_and_no_refresh_of_original_age(self):
        self.assertIsNotNone(self.find())
        self.write(self.source, done=[])
        with self.assertRaises(ValueError):
            self.seed()
        self.assertFalse(self.target.exists())
        self.write(self.source)
        self.seed()
        self.clock.return_value = datetime(2026, 12, 14, 20, 16).timestamp()
        self.assertIsNone(self.find())

    def test_no_traversal_or_overwrite(self):
        for name in ('../' + self.source.name, 'other', str(self.source), None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                pool_restore.seed(self.root, name, self.target, self.groups)
        for target in (self.source, self.root.parent / self.target.name, self.root / 'other'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                pool_restore.seed(self.root, self.source.name, target, self.groups)
        self.assertFalse(self.target.exists())

    def test_transient_windows_file_lock_does_not_lose_the_pool(self):
        rename = Path.rename
        lock = PermissionError('directory in use')
        lock.winerror = 5
        attempts = []

        def locked_once(path, destination):
            attempts.append(destination)
            if len(attempts) == 1:
                raise lock
            return rename(path, destination)

        with patch.object(Path, 'rename', locked_once):
            self.assertEqual(self.seed()['pool'], 1)
        self.assertEqual(attempts, [self.target, self.target])
        self.assertTrue((self.target / 'pool.jsonl').is_file())

    def test_no_partial_pool_when_writing_fails(self):
        with patch.object(Path, 'write_text', side_effect=OSError('disk full')), self.assertRaises(ValueError):
            self.seed()
        self.assertEqual(list(self.root.iterdir()), [self.source])
