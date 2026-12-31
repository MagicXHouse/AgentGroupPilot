"""Offline studio controls, saved-board migration, metering and publication scope."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from pilot import runtimes, studio_install, wecom_wire
from pilot.engine import Engine
from pilot.studio import Studio, read, write, adjustments
from test_wecom import pilot_board


class BudgetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        (self.path / '制作').mkdir()
        (self.path / '账本').mkdir()
        (self.path / '制作' / '费用.jsonl').touch()
        write(self.path / '预算.json', {'形象元': 20, '音视频元': 3, 'Token': 100, '预警比例': .8})
        write(self.path / '制片状态.json', {'序号': 0, '状态': '待开工'})
        self.config = dict(root=str(self.path), task='a')

    def send(self, text):
        return Studio(self.config).command(text)

    def test_no_silent_start_and_adjustments(self):
        self.assertIn('先发', self.send('确认开工'))
        self.assertIn('EP001', self.send('做一期视频'))
        self.assertIn('EP001', self.send('做一期视频'))
        self.assertIn('0.6', self.send('调整预算 经费0.6元 Token 1.5万 形象 0'))
        self.assertIsNone(self.send('确认开工 Token 0.01亿'))
        self.assertEqual(Studio(self.config).limits, dict(形象元=0, 音视频元=.6, Token=1000000))
        self.assertIn('尚未结束', self.send('做一期视频'))
        for text in ('经费 -1', 'Token 3.2', '形象 0.001', 'Token 1元', '经费 1 帮我上传', '经费0 经费1'):
            with self.assertRaises(ValueError):
                adjustments(text)

    def test_spend_reservations_and_episode_reset(self):
        self.send('做一期视频')
        self.send('确认开工')
        lines = [dict(编号='A', 期号='EP001', 项目=k, 金额=v) for k, v in
                 [('音视频元', 3), ('音视频元', 1.5), ('形象元', 10)]]
        (self.path / '制作' / '费用.jsonl').write_text('\n'.join(map(json.dumps, lines)), encoding='utf-8')
        Studio(self.config).meter(70)
        self.assertEqual(Studio(self.config).spent, dict(形象元=10, 音视频元=1.5, Token=70))
        self.assertIn('暂停', self.send('调整预算 经费1'))
        self.assertIsNone(self.send('继续精简'))
        self.send('结束本期')
        self.assertEqual(read(self.path / '账本' / 'EP001.json')['已用Token'], 70)
        self.assertIn('EP002', self.send('做一期视频'))
        self.assertEqual(Studio(self.config).spent, dict(形象元=10, 音视频元=0, Token=0))

    def test_warning_and_user_choice(self):
        self.send('做一期视频')
        self.send('确认开工')
        Studio(self.config).meter(82)
        self.assertIn('继续精简', Studio(self.config).pause())
        self.assertIn('暂停', self.send('继续制作'))
        self.assertIsNone(self.send('继续精简'))
        Studio(self.config).meter(21)
        self.assertIn('暂停', Studio(self.config).pause())
        self.assertIn('已用尽', self.send('继续精简'))
        self.send('调整预算 Token 500')
        self.assertIsNone(self.send('继续制作'))
        Studio(self.config).meter(0, missing=True)
        self.assertIn('未返回', Studio(self.config).pause())

    def test_explicit_package_only(self):
        self.send('做一期视频')
        self.send('确认开工')
        cmd = '批准发布 EP001 v1 ' + 'a'*16
        with patch('pilot.studio.submission', return_value=('a'*16, 92, {'账号': '测试'})):
            with self.assertRaises(ValueError):
                Studio(self.config).approval(cmd.replace('v1', 'v../'))
            with self.assertRaises(ValueError):
                Studio(self.config).approval(cmd.replace('EP001', 'EP002'))
            with self.assertRaises(ValueError):
                Studio(self.config).approval(cmd[:-1] + 'b')
            self.assertIn('仅本轮', Studio(self.config).approval(cmd))
            with self.assertRaises(ValueError):
                Studio(self.config).approval(cmd)

    def test_meter_correlated_and_not_duplicated(self):
        peer = Mock()
        peer.call.side_effect = [dict(thread={'id':'s'}, sandbox={'type':'readOnly'}), dict(turn=dict(id='t'))]
        def usage(total, last, turn='t'):
            return dict(method='thread/tokenUsage/updated', params=dict(threadId='s', turnId=turn,
                        tokenUsage=dict(total=dict(totalTokens=total), last=dict(totalTokens=last))))
        peer.events.return_value = [usage(500, 20, 'old'), usage(1050, 50), usage(1050, 50), usage(1120, 70),
            dict(method='turn/completed', params=dict(threadId='s', turn=dict(status='completed', id='t')))]
        ticks = []
        runtimes.codex(peer, str(self.path), 'read-only', '', '', 'hi', Mock(), Mock(), on_usage=ticks.append)
        self.assertEqual(ticks, [50, 70])

    def boot(self, replace_pin=False):
        protection = patch.object(wecom_wire, 'protect', lambda data, **kw: data[::-1])
        protection.start()
        self.addCleanup(protection.stop)
        board = pilot_board()
        flow = deepcopy(board['flows'][0])
        flow.update(key='film', name='制片', studio=self.config)
        for i, m in enumerate(flow['members']):
            m['id'] = 'm' + str(i)
            m['folder'] = str(self.path / '制作')
            m['perm'] = '允许写入'
            m['to'] = ['m0'] if i else []
            for pages in m['runs'].values():
                pages[0]['sid'] += '-film'
        flow['members'][0]['name'] = '总导演'
        cfg = dict(enabled=False, flow='side', task='a', bot='bot', owner='me',
                   members=sorted(m['id'] for m in board['flows'][0]['members']))
        db = sqlite3.connect(self.path / 'pilot.sqlite3')
        db.executescript('CREATE TABLE board(rev INTEGER, value TEXT); CREATE TABLE wecom_config(id INTEGER, protected BLOB);')
        with db:
            db.execute('INSERT INTO board VALUES(2,?)', (json.dumps(board),))
            db.execute('INSERT INTO wecom_config VALUES(1,?)', (json.dumps(cfg).encode()[::-1],))
        self.assertTrue(studio_install.stage(db, flow, 'side'))
        with db:
            board['flows'][0]['name'] = '旧窗口新修改'
            db.execute('UPDATE board SET rev=3, value=?', (json.dumps(board),))
            if replace_pin:
                cfg['owner'] = 'new'
                db.execute('UPDATE wecom_config SET protected=?', (json.dumps(cfg).encode()[::-1],))
        db.close()
        self.calls = []
        self.answers = []
        def fake(config, tool, cwd, writable, session, prompt, stop, track, progress):
            self.calls.append((writable, prompt))
            if config.get('on_usage'):
                config['on_usage'](20)
            return self.answers.pop(0) if self.answers else '完成'
        self.engine = e = Engine(self.path, lambda _: None, fake)
        self.addCleanup(e.close)
        self.assertEqual(e.board['flows'][:-1], board['flows'])
        self.assertEqual(e.board['flows'][-1], flow)
        self.assertEqual(e.board['work'], board['work'])
        self.assertFalse(e.db.execute("SELECT * FROM sqlite_master WHERE name='studio_install'").fetchone())
        return e.wecom

    def route(self, text, group=False):
        with self.engine.lock:
            result = self.engine.wecom.dispatch(('me', group), text)
            threads = list(self.engine.threads)
        for th in threads:
            th.join(4)
            self.assertFalse(th.is_alive())
        return result

    def test_replaced_binding_never_inherits_access(self):
        self.assertNotIn('studio', self.boot(replace_pin=True).config)
        with self.assertRaises(ValueError):
            self.route('制片 进度')

    def test_prefix_and_decision_flow(self):
        self.boot()
        self.assertIn('旧窗口新修改', self.route('进度'))
        self.assertIn('私聊', self.route('制片 确认开工', True))
        self.assertIn('先核对', self.route('制片 做一期视频'))
        self.route('制片 调整预算 Token100')
        self.assertFalse(self.calls)
        self.answers = ['待你确认\n[[AGP_NEEDS_REPLY]]']
        self.route('制片 确认开工')
        self.assertTrue(self.calls[-1][0])
        self.route('制片 为什么？')
        self.assertFalse(self.calls[-1][0])
        self.assertIn('待你确认', self.route('制片 待审批'))
        self.route('制片 拍板 改成短版')
        self.assertTrue(self.calls[-1][0])
        self.assertEqual('当前任务没有待回复事项。', self.route('制片 待审批'))
        self.assertIn('60 / 100', self.route('制片 预算'))
        self.route('制片 继续制作')
        self.assertIn('预算待决定', self.route('制片 预算'))
        self.route('制片 调整预算 Token 200')
        self.route('制片 继续制作')
        self.assertIn('100 / 200', self.route('制片 预算'))
        self.route('制片 结束本期')
        self.route('制片 复盘 最近3期')
        self.assertIn('按要求复盘', self.calls[-1][1])
        self.assertEqual(Studio(self.config).phase, '待开工')
        self.assertFalse(self.engine.active or self.engine.busy)
