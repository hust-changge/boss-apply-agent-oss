#!/usr/bin/env python3
"""Replay the BOSS 直聘 project workflow with fictional jobs and a simulated Safari."""

import json
import runpy
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / '.claude' / 'skills' / 'boss-zhipin-apply' / 'scripts'
RUN = 'run-replay'

JOBS = [
    ('ai', 'AI应用开发实习生', '示例云研', '武汉', ['实习'], '开发企业知识库的 RAG 检索与效果评估。', '100-499人'),
    ('java', 'Java后端开发', '示例星桥', '武汉', ['经验不限'], '应届生可投。参与订单服务、数据库查询和消息投递。', '500-999人'),
    ('small', 'Python后端开发实习生', '示例微云', '武汉', ['实习'], '参与 Python 服务开发。', '20-99人'),
    ('social', '后端开发工程师', '示例远辰', '武汉', ['经验不限'], '参与内部系统后端开发。', '100-499人'),
    ('sales', 'AI课程销售', '示例远望', '武汉', ['实习'], '负责课程销售。', '100-499人'),
    ('other_city', 'AI应用开发实习生', '示例明川', '杭州', ['实习'], '开发 AI 应用。', '100-499人'),
]

# These are fictional preview texts for the replay.
GREETINGS = {
    '示例云研': '您好，我对贵司 AI 应用开发实习岗位感兴趣。我的示例项目涉及知识库混合检索和问答效果评估，与岗位中的企业知识库检索职责相符，希望有机会进一步交流。期待您的回复。',
    '示例星桥': '您好，我对贵司 Java 后端开发岗位感兴趣。我的示例项目涉及订单服务、数据库查询和事件投递，希望进一步了解贵司的订单服务建设与相关开发工作。期待进一步沟通，盼复。',
}


def job_path(key):
    return f'/job_detail/replay_{key}.html'


class SimulatedSafari:
    def __init__(self):
        self.tabs = {}
        self.cards = []
        self.details = {}
        for key, title, company, city, tags, jd, size in JOBS:
            path = job_path(key)
            self.cards.append({'title': title, 'href': path, 'company': company, 'loc': city, 'tags': tags})
            self.details[path] = {'title': title, 'path': path, 'jd': jd, 'size': size, 'closed': False}

    def run(self, args, **kwargs):
        executable, script, *values = args
        if executable != 'osascript':
            raise RuntimeError(f'外部进程调用已被隔离：{executable}')
        out = self.evaluate(Path(script).name, values)
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr='')

    def evaluate(self, script, values):
        if script == '-e' and '1+1' in values[0]:
            return '2'
        if script == '-e' and 'set current tab of front window' in values[0]:
            return ''
        if script == '-e' and 'close tab i of front window' in values[0]:
            self.tabs.pop(values[1], None)
            return ''
        if script == 'safari_nav.applescript' and '/web/geek/job?' in values[0]:
            return ''
        if script == 'safari_js.applescript':
            if values[0] == 'document.title':
                return '模拟岗位搜索'
            if 'li.job-card-box' in values[0]:
                return json.dumps(self.cards, ensure_ascii=False)
        if script == 'safari_new_tab.applescript':
            tab = str(len(self.tabs) + 2)
            self.tabs[tab] = ''
            return tab
        if script == 'safari_tab_nav.applescript':
            tab, url = values
            self.tabs[tab] = url.removeprefix('https://www.zhipin.com')
            return ''
        if script == 'safari_js_tab.applescript' and '.job-sec-text' in values[1]:
            return json.dumps(self.details[self.tabs[values[0]]], ensure_ascii=False)
        raise RuntimeError(f'意外的 Safari 调用：{script}')


def run_stage(script, *args):
    print(f'\n--- {script} {" ".join(args)} ---', flush=True)
    path = SCRIPTS / script
    with patch.object(sys, 'argv', [str(path), *args]):
        runpy.run_path(str(path), run_name='__main__')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def replay(data, ledger):
    flags = ('--run', RUN)
    run_stage('collect.py', *flags, '--cities', '武汉', '--queries', 'AI应用开发实习', '--max-groups', '1')
    run_stage('filter.py', 'titles', *flags)
    run_stage('fetch_jd.py', *flags, '--tabs', '2')
    run_stage('filter.py', 'jds', *flags)

    run = data / RUN
    reviewed = read_json(run / 'reviewed.json')
    companies = [row['company'] for row in reviewed]
    if companies != list(GREETINGS):
        raise RuntimeError(f'筛选结果与样例预期不符：{companies}')

    print('\n已复核样例 JD，分别按知识库检索和订单服务职责准备招呼语。')
    greetings = [
        {**{key: row[key] for key in ('title', 'company', 'loc', 'href')},
         'guard': row['company'], 'greeting': GREETINGS[row['company']]}
        for row in reviewed
    ]
    write_json(run / 'greet.json', greetings)
    run_stage('check_greetings.py', *flags)
    run_stage('send_batch.py', *flags)

    print('\n用虚构的历史发送记录演练台账和跨轮去重。')
    write_json(run / 'sent.json', [greetings[0]])
    run_stage('ledger.py', 'append', *flags)
    run_stage('ledger.py', 'append', *flags)
    run_stage('ledger.py', 'stats')
    if ledger.read_text(encoding='utf-8').count(greetings[0]['href']) != 1:
        raise RuntimeError('台账未正确去重')
    run_stage('send_batch.py', *flags)


def main():
    sys.path.insert(0, str(SCRIPTS))
    import common

    print('离线复现。使用虚构岗位和临时数据，实际发送 0 条。', flush=True)
    with tempfile.TemporaryDirectory(prefix='boss-workflow-') as directory:
        scratch = Path(directory)
        data = scratch / 'data'
        ledger = scratch / '投递台账.md'
        config = read_json(ROOT / 'config.json')
        config['local_filters'] = {
            'min_company_size': 100,
            'recruit_types': ['日常实习', '校招'],
        }
        config['ledger_path'] = str(ledger)
        config_path = scratch / 'config.json'
        write_json(config_path, config)
        with (
            patch.object(common, 'DATA', str(data)),
            patch.object(common, 'CONFIG_PATH', str(config_path)),
            patch.object(common, 'BACKEND', 'safari'),  # the simulated browser speaks osascript
            patch.object(subprocess, 'run', SimulatedSafari().run),
            patch.object(time, 'sleep', return_value=None),
        ):
            replay(data, ledger)
    print('\n离线流程复现通过。')


if __name__ == '__main__':
    main()
