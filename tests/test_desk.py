"""Offline desktop-only observer and explicit relay checks."""
from copy import deepcopy
from tempfile import TemporaryDirectory
import unittest

from pilot.engine import Engine
from pilot.coordination import context
from pilot.workflow import desk_relay
from test_wecom import pilot_board


class DeskTests(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.calls = []
        self.answers = []

        def fake(config, tool, cwd, write, session, prompt, *args):
            self.calls.append((tool, config.get('model'), write, prompt))
            return self.answers.pop(0) if self.answers else '收到'

        self.engine = Engine(home.name, lambda _: None, fake)
        self.addCleanup(self.engine.close)
        board = pilot_board()
        f = board['flows'][0]
        self.lead = f['members'][0]
        self.lead['name'] = '总架构师'
        self.desk = dict(deepcopy(f['members'][1]), name='狗腿子', id='desk', observeTeam=True,
                         deepseekModel='deepseek-flash', to=['0'], runs={
                             t: [dict(sid='desk'+t,tool='DeepSeek')] for t in 'ab'})
        f['members'].append(self.desk)
        self.engine._store(board, 0)

    def send(self, text, **options):
        req = dict(window='main', cmd='send', flow='side', task='a', node='desk', sid='deska',
                   draft='demo', auto=True, text=text, rev=self.engine.rev)
        self.engine.handle(dict(req, **options))
        with self.engine.lock:
            pending = list(self.engine.threads)
        for th in pending:
            th.join(3)
            self.assertFalse(th.is_alive())
        self.assertFalse(self.engine.active)
        self.assertFalse(self.engine.wecom.config)

    def test_snapshot_has_all_five_but_only_one_contact(self):
        self.desk['to'].append('1')  # Misconfigured extra links cannot widen this role.
        self.assertEqual([m['id'] for m in context(self.engine.board, 'side','a','desk')[4]], ['0'])
        for i, (flow,task,sid) in enumerate([('side','a','1a'),('side','b','1b'),
                                            ('work','a','1a-work'),('side','a','archived')]):
            self.engine.jobs[str(i)] = dict(flow=flow,task=task,node='1',sid=sid,status='done',
                answer='完成复核' if not i else 'PRIVATE', text='PRIVATE', at=10)
        self.send('看看大家进度，不要转告总架构师')
        self.assertEqual(len(self.calls),1)
        tool, model, write, prompt = self.calls[0]
        self.assertEqual((tool,model,write), ('DeepSeek','deepseek-flash',False))
        for m in self.engine.board['flows'][0]['members'][:5]:
            self.assertIn(m['name'],prompt)
        self.assertIn('完成复核',prompt)
        self.assertNotIn('PRIVATE',prompt)
        self.assertNotIn('可主动联系',prompt)
        with self.assertRaises(ValueError):
            self.send('越权派工',targets=['1'])

    def test_explicit_relay_returns_through_architect_and_can_delegate(self):
        self.answers = ['```agp\n{"send":[{"to":"1","message":"请复核"}]}\n```',
                        '检查通过', '复核完成' + '好' * 180 + 'PRIVATE', '已收到总架构师的回复']
        self.send('请帮我转告总架构师，只做复核，不改文件')
        jobs = list(self.engine.jobs.values())
        self.assertEqual([j['node'] for j in jobs], ['desk','0','1','0','desk'])
        self.assertEqual(jobs[1]['text'],'只做复核，不改文件')
        self.assertEqual(jobs[-1]['status'],'done')
        self.assertIn('复核完成',self.calls[-1][3])
        self.assertNotIn('PRIVATE',self.calls[-1][3])
        self.assertNotIn('PRIVATE',jobs[-1]['text'])
        self.assertFalse(self.engine.wecom.link)

    def test_no_accidental_dispatch(self):
        for text in ('谁在工作？','先不让总架构师干活','“传话 继续”是什么意思？','传话 怎么用？',
                     '让总架构师继续合适吗？','让总架构师去做怎么样','请总架构师继续？'):
            self.assertIsNone(desk_relay(self.desk,[self.lead],text))
        self.assertEqual(desk_relay(self.desk,[self.lead],'传话 核对结果')['message'],'核对结果')
        self.answers = ['```agp\n{"send":[{"to":"0","message":"擅自执行"}]}\n```']
        self.send('进度如何')
        self.send('让总架构师检查',auto=False)
        self.assertEqual([j['node'] for j in self.engine.jobs.values()], ['desk','desk'])
