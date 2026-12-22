"""Offline tests for list metadata, detail identity and per-run cache policies."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'boss-zhipin-apply' / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import filter as rules_filter  # noqa: E402
import jd_sources  # noqa: E402
from common import append_jsonl, read_jsonl  # noqa: E402

CARD = {'title': '后端实习', 'company': '示例一', 'href': '/job_detail/fixture.html', 'tags': ['实习']}
JD = '参与后台服务的开发、测试和文档维护，负责项目交付。' * 4
FILTERS = {'min_salary_daily': 100, 'recruit_types': ['日常实习'], 'max_days_per_week': 4, 'available_months': 3}
CONFIG = {'local_filters': FILTERS, 'campus_signals': '实习', 'jd_shell_words': '培训贷款',
          'jd_hard_reject': '必须博士', 'one_job_per_company_per_round': True}


def write(directory, filename, content):
    (directory / filename).write_text(json.dumps(content, ensure_ascii=False), encoding='utf-8')


class CardFilter(unittest.TestCase):
    def test_explicit_activity_levels_and_unknown_labels(self):
        examples = {5: ('在线', '当前在线'),
                    4: ('刚刚活跃', '3 分钟前活跃'),
                    3: ('今天活跃', '今日在线', '2小时前活跃'),
                    2: ('昨天活跃', '近7日活跃', '三天前活跃'),
                    1: ('近1月活跃', '近一年活跃', '29天前活跃', '', None, '在线教育', '1年以上', '今年校招'),
                    0: ('30 天前活跃', '半年未活跃', '一个月前活跃', '半年前活跃', '1年前活跃', '长期不活跃')}
        for expected, labels in examples.items():
            for label in labels:
                with self.subTest(label=label):
                    card = {**CARD, 'hr_active': label}
                    self.assertEqual(rules_filter.rules.hr_priority(label), expected)
                    self.assertIsNone(rules_filter.card_rejection(card, FILTERS))
                    rejection = rules_filter.card_rejection(card, {**FILTERS, 'exclude_inactive_hr': True})
                    self.assertEqual(rejection, 'hr_inactive' if not expected else None)

    def test_unparseable_does_not_abort_batch(self):
        with patch.object(rules_filter.rules, 'parse_salary', return_value=None):
            self.assertIsNone(rules_filter.card_rejection({**CARD, 'salary': '12-18K'}, FILTERS))

    def test_reject_only_unambiguous_conditions(self):
        for changes in ({'salary': '60-80元/天'}, {'salary': '1-2K·12薪'}, {'tags': ['5天/周']},
                        {'tags': ['6个月']}, {'title': '后端开发（社招） 仅限暑期实习', 'tags': []}):
            with self.subTest(**changes):
                self.assertIsNotNone(rules_filter.card_rejection({**CARD, **changes}, FILTERS))

    def test_defer_incomplete_or_ambiguous_metadata(self):
        for changes in ({'salary': '60-150元/天'}, {'salary': '面议'}, {'salary': '12-18K·13薪'},
                        {'title': '暑期实习/日常实习'}, {'tags': ['3-5天/周']}, {'tags': ['可实习6个月优先']}):
            with self.subTest(**changes):
                self.assertIsNone(rules_filter.card_rejection({**CARD, **changes}, FILTERS))


class Reuse(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.base / 'run-new'
        self.previous = self.base / 'run-old'
        for folder in (self.run, self.previous):
            folder.mkdir()
            write(folder, 'cands.json', [CARD])
        self.row = {'href': CARD['href'], 'jd': JD, 'size': '100-499人', 'salary': '120元/天',
                    'badges': ['实习'], 'closed': False, 'fetched_at': time.time() - 1000}
        self.details = self.run / 'details.jsonl'

    def test_new_activity_label_overrides_cached_status(self):
        append_jsonl(self.previous / 'details.jsonl', [{**self.row, 'hr_active': '1年前活跃'}])
        write(self.run, 'cands.json', [{**CARD, 'hr_active': '在线'}])
        write(self.run, 'local_filters.json', {'exclude_inactive_hr': True})
        jd_sources.reuse(self.run, CONFIG)
        [saved] = rules_filter.shortlist(self.run, CONFIG)[0]
        self.assertEqual((saved['hr_active'], saved['hr_priority']), ('在线', 5))

    def test_filter_detail_activity_without_relying_on_jd_wording(self):
        append_jsonl(self.run / 'details.jsonl', [{**self.row, 'jd': JD + '在线', 'hr_active': '半年前活跃'}])
        self.assertEqual(len(rules_filter.shortlist(self.run, CONFIG)[0]), 1)
        write(self.run, 'local_filters.json', {'exclude_inactive_hr': True})
        kept, dropped, *_ = rules_filter.shortlist(self.run, CONFIG)
        self.assertFalse(kept)
        self.assertEqual(dropped[0]['why'], 'hr_inactive')

    def test_cache_does_not_refresh_original_date_or_old_decisions(self):
        append_jsonl(self.previous / 'details.jsonl', [{**self.row, 'source': 'detail', 'reason': 'skip'}])
        self.assertEqual(jd_sources.reuse(self.run, CONFIG), {'cache': 1, 'list': 0})
        self.assertEqual(jd_sources.reuse(self.run, CONFIG), {'cache': 0, 'list': 0})
        [saved] = read_jsonl(self.details)
        self.assertEqual(saved['fetched_at'], self.row['fetched_at'])
        self.assertEqual(saved['source'], 'cache')
        self.assertNotIn('reason', saved)
        self.assertEqual(len(rules_filter.shortlist(self.run, CONFIG)[0]), 1)
        write(self.run, 'local_filters.json', {'min_salary_daily': 200})
        self.assertFalse(rules_filter.shortlist(self.run, CONFIG)[0])

    def test_list_detail_preferred_and_no_replacement_of_existing_facts(self):
        append_jsonl(self.previous / 'details.jsonl', [{**self.row, 'jd': '以前的岗位详情'}])
        append_jsonl(self.run / 'list_details.jsonl', [{**CARD, **self.row, 'fetched_at': time.time()}])
        self.assertEqual(jd_sources.reuse(self.run, CONFIG), {'cache': 0, 'list': 1})
        append_jsonl(self.run / 'list_details.jsonl', [{**CARD, **self.row, 'jd': JD + '修改过', 'fetched_at': time.time()}])
        self.assertEqual(jd_sources.reuse(self.run, CONFIG), {'cache': 0, 'list': 0})
        self.assertEqual(read_jsonl(self.details)[0]['jd'], JD)

    def test_reject_missing_or_ambiguous_list_details(self):
        for changes in ({'title': ''}, {'company': '错配'}, {'href': '/job_detail/other.html'},
                        {'jd': '简短摘要'}, {'jd': JD + '...'}, {'closed': True}):
            with self.subTest(**changes):
                write(self.run, 'list_details.jsonl', {**CARD, **self.row, **changes})
                self.assertEqual(jd_sources.reuse(self.run, CONFIG), {'cache': 0, 'list': 0})
        self.assertFalse(self.details.exists())

    def test_expired_invalid_closed_mismatches_are_not_cached(self):
        for changes in ({'jd': ''}, {'jd': JD + '…'}, {'closed': True}, {'badges': None},
                        {'fetched_at': time.time() - 24 * 3600 - 1}, {'source': 'cache', 'fetched_at': None},
                        {'href': '/job_detail/different.html'}, {'company': '新公司'}, {'title': '销售'}):
            with self.subTest(**changes):
                write(self.previous, 'details.jsonl', {**self.row, **changes})
                self.assertEqual(jd_sources.reuse(self.run, CONFIG)['cache'], 0)
        self.assertFalse(self.details.exists())

    def test_cross_run_identity_and_salary(self):
        append_jsonl(self.previous / 'details.jsonl', [self.row])
        for changes in ({'title': '前端开发'}, {'company': '示例二'}, {'salary': '150元/天'}):
            with self.subTest(**changes):
                write(self.run, 'cands.json', [{**CARD, **changes}])
                self.assertEqual(jd_sources.reuse(self.run, CONFIG)['cache'], 0)

    def test_legacy_timestamp_and_partial_history(self):
        del self.row['fetched_at']
        with (self.previous / 'details.jsonl').open('w', encoding='utf-8') as stream:
            stream.write('truncated\n')
        append_jsonl(self.previous / 'details.jsonl', [self.row])
        old = time.time() - 25 * 3600
        os.utime(self.previous / 'cands.json', (old, old))
        self.assertEqual(jd_sources.reuse(self.run, CONFIG)['cache'], 0)
        os.utime(self.previous / 'cands.json', None)
        self.assertEqual(jd_sources.reuse(self.run, CONFIG)['cache'], 1)

    def test_reused_jds_obey_current_eligibility_rules(self):
        append_jsonl(self.previous / 'details.jsonl', [{**self.row, 'jd': JD + '必须博士'}])
        self.assertEqual(jd_sources.reuse(self.run, CONFIG)['cache'], 1)
        kept, dropped, *_ = rules_filter.shortlist(self.run, CONFIG)
        self.assertFalse(kept)
        self.assertEqual(dropped[0]['why'], 'hard_req:必须博士')
