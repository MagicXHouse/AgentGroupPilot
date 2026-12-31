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
