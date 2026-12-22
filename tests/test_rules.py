"""Unit tests for the JD screening rules and BOSS filter mapping.

  python3 -m unittest discover -s tests
"""
import json
import re
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'boss-zhipin-apply' / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import boss_filters  # noqa: E402
import rules  # noqa: E402


class RecruitTypes(unittest.TestCase):
    def test_project_degree_filter_distinguishes_masters_and_doctorate_from_phd_only(self):
        settings = json.loads((Path(__file__).resolve().parents[1] / 'config.json').read_text(encoding='utf-8'))
        pattern = re.compile(settings['jd_hard_reject'])
        for text in ('计算机相关专业硕士博士学历', '硕士或博士学历', '硕士、博士学历'):
            self.assertIsNone(pattern.search(text))
        for text in ('要求博士学历', '博士及以上', '硕士博士学历，需3年以上开发经验'):
            self.assertIsNotNone(pattern.search(text))

    def test_daily_intern(self):
        self.assertEqual(rules.recruit_types('Java后端实习生', ['4天/周']), {'日常实习'})

    def test_summer_intern(self):
        self.assertIn('暑期实习', rules.recruit_types('AI应用开发暑期实习', []))
        self.assertNotIn('日常实习', rules.recruit_types('AI应用开发暑期实习', []))

    def test_autumn_campus(self):
        types = rules.recruit_types('后端开发工程师', ['在校/应届'], '2027届秋招，面向应届毕业生')
        self.assertTrue({'秋招', '校招'} <= types)

    def test_spring(self):
        self.assertIn('春招', rules.recruit_types('Java开发', [], '2026春季校园招聘'))

    def test_radical_lookalikes(self):
        # BOSS JD text often uses CJK radicals: 应届⽣ (U+2F63) must read as 应届生
        self.assertIn('校招', rules.recruit_types('大模型工程师', ['经验不限'], '应届\u2f63及1-3年相关经验均可'))

    def test_social(self):
        self.assertEqual(rules.recruit_types('Java开发工程师', ['3-5年', '本科'], '负责后端'), {'社招'})


class GradYears(unittest.TestCase):
    def test_exact(self):
        self.assertEqual(rules.grad_years('仅限2026届毕业生'), [(2026, 'eq')])
        self.assertFalse(rules.grad_year_ok(rules.grad_years('仅限2026届'), 2027))
        self.assertTrue(rules.grad_year_ok(rules.grad_years('26届、27届均可'), 2027))

    def test_range(self):
        self.assertTrue(rules.grad_year_ok(rules.grad_years('27届及以后'), 2028))
        self.assertFalse(rules.grad_year_ok(rules.grad_years('2026年毕业及以前'), 2027))

    def test_none(self):
        self.assertEqual(rules.grad_years('熟悉 Java，3 年以上更佳'), [])
        self.assertTrue(rules.grad_year_ok([], 2027))


class Attendance(unittest.TestCase):
    def test_days(self):
        self.assertEqual(rules.days_per_week('每周至少实习4天'), 4)
        self.assertEqual(rules.days_per_week('5天/周'), 5)
        self.assertEqual(rules.days_per_week('一周出勤五天'), 5)
        self.assertIsNone(rules.days_per_week('参与天猫后端开发'))

    def test_months(self):
        self.assertEqual(rules.months('实习期至少6个月'), 6)
        self.assertEqual(rules.months('能实习三个月以上'), 3)
        self.assertEqual(rules.months('6个月'), 6)
        self.assertIsNone(rules.months('负责 12 个模块'))


class Salary(unittest.TestCase):
    def test_daily(self):
        self.assertEqual(rules.parse_salary('150-200元/天')['daily'], 150)

    def test_monthly(self):
        s = rules.parse_salary('8-12K·13薪')
        self.assertEqual(s['monthly_k'], 8)
        self.assertEqual(s['daily'], round(8000 / 21.75))

    def test_hourly(self):
        self.assertEqual(rules.parse_salary('25元/时')['daily'], 200)

    def test_unknown(self):
        self.assertIsNone(rules.parse_salary('面议'))


class Size(unittest.TestCase):
    def test_floor(self):
        self.assertEqual(rules.size_floor('20-99人'), 20)
        self.assertEqual(rules.size_floor('10000人以上'), 10000)
        self.assertIsNone(rules.size_floor(''))


class Filters(unittest.TestCase):
    def options(self):
        return {'source': 'boss', 'verified': True, 'fetched_at': 'x', 'options': {
            'jobType': [{'code': '1903', 'name': '实习'}],
            'experience': [{'code': '108', 'name': '在校生'}, {'code': '102', 'name': '应届生'}],
            'salary': [{'code': '403', 'name': '3-5K'}, {'code': '404', 'name': '5-10K'}],
        }}

    def test_resolve_multi(self):
        params, warns = boss_filters.resolve({'experience': ['在校生', '应届生'], 'jobType': ['实习']}, self.options())
        self.assertEqual(params, {'experience': '108,102', 'jobType': '1903'})
        self.assertEqual(warns, [])

    def test_unknown_name_warns(self):
        params, warns = boss_filters.resolve({'experience': ['火星人']}, self.options())
        self.assertEqual(params, {})
        self.assertEqual(len(warns), 1)

    def test_salary_single(self):
        params, warns = boss_filters.resolve({'salary': ['3-5K', '5-10K']}, self.options())
        self.assertEqual(params, {'salary': '403'})
        self.assertTrue(warns)

    def test_url(self):
        url = boss_filters.search_url('AI实习', '101200100', {'experience': '108,102'}, 2)
        self.assertIn('experience=108,102', url)
        self.assertIn('page=2', url)
        self.assertIn('city=101200100', url)

    def test_parse_conditions(self):
        body = json.dumps({'code': 0, 'zpData': {
            'experienceList': [{'code': 0, 'name': '不限'}, {'code': 108, 'name': '在校生'}],
            'industryList': [{'code': 100000, 'name': '互联网/AI',
                              'subLevelModelList': [{'code': 100020, 'name': '互联网'}]}],
        }})
        opts = boss_filters.parse_conditions(body)
        self.assertEqual(opts['experience'], [{'code': '108', 'name': '在校生'}])
        self.assertEqual([o['name'] for o in opts['industry']], ['互联网/AI', '互联网'])


if __name__ == '__main__':
    unittest.main()
