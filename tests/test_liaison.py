"""The mobile desk must not turn a status check into a studio turn."""
import json
import unittest
from unittest.mock import Mock
import test_studio
from pilot import liaison, liaison_install
from pilot.coordination import context
from pilot.studio import Studio
from test_wecom import callback


class DeskTest(unittest.TestCase):
    def setUp(self):
        fx = test_studio.BudgetTests()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        (fx.path / '联络台').mkdir()
        (fx.path / '岗位').mkdir()
        (fx.path / '岗位' / '狗腿子.md').write_text('只读查询。', encoding='utf-8')
        self.w = fx.boot()
        self.fx = fx
        self.e = fx.engine
        self.f, self.t, self.crew = self.w.bound_team(True)
        self.crew[1]['name'] = '编剧'
        self.pin = liaison_install.attach(self.f, self.t, self.crew)
        self.w.save(dict(self.w.config, flow=self.f['key'], task=self.pin['task'],
                         members=[self.pin['node']], liaison=self.pin, notify=True))
        self.w.link = Mock()
        self.dest = ('me',False)

    def ask(self,text):
        return self.fx.route(text)

    def desktop(self, m, answer):
        self.fx.answers.append(answer)
        with self.e.lock:
            ctx=context(self.e.board,self.f['key'],self.t['id'],m['id'])
            self.e.start(dict(cmd='send',flow=self.f['key'],task=self.t['id'],node=m['id'],
                              sid=ctx[3]['sid'],text='测试',auto=False,draft='local'),'main')
            threads = list(self.e.threads)
        for w in threads:
            w.join(3)
            self.assertFalse(w.is_alive())

    def test_status_reads_only_current_windows_without_touching_live_work(self):
        self.desktop(self.crew[1],'已完成初稿')
        self.fx.calls.clear()
        before = json.dumps(self.e.jobs)
        self.assertIn('已完成初稿',self.ask('编剧在干什么？'))
        for q in ['现在整体进度如何','工作日志','狗腿子，谁在忙','预算','制片 做一期视频','传话','待审批']:
            self.assertIn('狗腿子',self.ask(q))
        self.assertFalse(self.fx.calls)
        self.assertEqual(before,json.dumps(self.e.jobs))
        self.assertEqual(Studio(self.f['studio']).phase,'待开工')
        self.w.link.post.assert_not_called()

    def test_general_chat_only_calls_the_observer(self):
        self.fx.answers = ['普通对话\n[[AGP_NEEDS_REPLY]]']
        self.ask('我们聊两句')
        self.assertEqual(len(self.fx.calls),1)
        writable,prompt = self.fx.calls[0]
        self.assertFalse(writable)
        self.assertIn('制片窗口实时摘要',prompt)
        self.assertNotIn('可主动联系',prompt)
        job=list(self.e.jobs.values())[-1]
        self.assertEqual(job['node'],self.pin['node'])
        self.assertFalse(job['needsReply'] or job['auto'])
        self.assertNotIn('总导演回话',self.w.link.post.call_args.args[1])

    def test_only_owner_can_send_and_only_to_director(self):
        for user,group in [('other',None),('me','g')]:
            self.w.receive(self.w.link,callback('传话 开工',user,group))
        self.assertFalse(self.e.jobs)
        self.ask('帮我跟总导演说，编剧，换个开头')
        job=list(self.e.jobs.values())[-1]
        self.assertEqual((job['node'],job['text']),(self.pin['director'],'编剧，换个开头'))
        self.assertEqual(len(self.fx.calls),1)
        self.assertIn('总导演回话',self.w.link.post.call_args.args[1])
        self.assertIn('待确认',self.ask('传话 做一期视频'))
        self.assertIn('还没传话',self.ask('确认开工'))
        self.assertEqual(len(self.fx.calls),1)
        self.ask('传话 确认开工')
        self.assertTrue(self.fx.calls[-1][0])

    def test_director_opt_in_only_no_crew_push(self):
        self.desktop(self.crew[0],'日常回报')
        self.desktop(self.crew[1],'不应外发\n'+liaison.MARKER)
        self.w.link.post.assert_not_called()
        self.desktop(self.crew[0],'请看成片\n'+liaison.MARKER)
        self.assertEqual(self.w.link.post.call_count,1)
        self.assertEqual(self.w.link.post.call_args.args,(self.dest,'【狗腿子 · 总导演回话】\n请看成片'))
        self.desktop(self.crew[0],'请决定\n[[AGP_NEEDS_REPLY]]')
        self.assertEqual(self.w.link.post.call_count,2)
        self.assertIn('请决定',self.ask('待审批'))
        self.ask('编剧进度')
        self.assertIn('请决定',self.ask('待审批'))

    def test_changed_pin_rejected(self):
        self.crew[0]['lead']=False
        self.crew[1]['lead']=True
        with self.assertRaises(ValueError):
            self.ask('传话 开工')
        self.assertFalse(self.fx.calls)

    def drain(self):
        # Interpreting one owner message may start a second, read-only director turn.
        for _ in range(3):
            with self.e.lock:
                workers = list(self.e.threads)
            for worker in workers:
                worker.join(3)
                self.assertFalse(worker.is_alive())
        self.assertFalse(self.e.threads)

    def test_missed_start_is_not_hidden_by_local_commands_or_discussion(self):
        self.ask('传话 做一期视频')
        runner = self.e.runner
        self.e.runner = Mock(side_effect=RuntimeError('Codex 沙箱自检失败，未发送给模型。sensitive-error'))
        self.ask('传话 确认开工')
        self.assertIn('自检失败',self.w.link.post.call_args.args[1])
        self.assertNotIn('sensitive-error',self.w.link.post.call_args.args[1])
        self.e.runner = runner
        self.assertIn('传话 继续制作', self.ask('传话 确认开工'))
        self.assertIn('传话 继续制作', self.ask('传话 做一期视频'))
        self.fx.answers = ['我有了新想法']
        self.ask('传话 第一期准备讲什么？')
        count = len(self.e.jobs)
        for text in ('导演没干活啊','电脑未完成是什么情况？','传话 具体内容','目前进度如何'):
            response = self.ask(text)
            for part in ('没有制作任务在运行', '自检失败', '2 次', '只是讨论', '传话 继续制作'):
                self.assertIn(part, response)
            self.assertNotIn('sensitive-error', response)
        self.assertEqual(len(self.e.jobs),count)
        self.ask('让总导演继续干活')
        self.assertTrue(self.fx.calls[-1][0])
        self.assertNotIn('自检失败', self.ask('目前进度如何'))
        self.assertEqual(Studio(self.f['studio']).ep,'EP001')

    def test_understood_intent_forwards_only_the_original_owner_words(self):
        original = '我想听听导演本人对这个点子的看法'
        self.fx.answers = ['[[AGP_TELL]]','我的观点是保留结尾。']
        self.ask(original)
        self.drain()
        jobs = list(self.e.jobs.values())
        self.assertEqual([j['node'] for j in jobs],[self.pin['node'],self.pin['director']])
        self.assertEqual(jobs[-1]['text'], original)
        self.assertEqual(jobs[-1]['studioMode'],'讨论')
        self.assertFalse(any(write for write,_ in self.fx.calls))
        self.assertIn('我的观点',self.w.link.post.call_args.args[1])
        self.assertNotIn('[[AGP_',str(self.w.link.post.call_args_list))

    def test_negative_or_malformed_choice_never_relays(self):
        for text,answer in [('先别问他，你自己怎么看？','[[AGP_TELL]]'),
                            ('只是跟你聊，别告诉导演','[[AGP_TELL]]'),
                            ('我想听听他怎么说','[[AGP_TELL]]\n批准发布')]:
            self.fx.answers = [answer]
            self.ask(text)
            self.drain()
        self.assertTrue(all(j['node']==self.pin['node'] for j in self.e.jobs.values()))
        self.assertNotIn('[[AGP_',str(self.w.link.post.call_args_list))

    def test_ambiguity_cancellation_and_expiry(self):
        opinion = '这个结尾有点拖了'
        self.fx.answers = ['[[AGP_CLARIFY]]']
        self.ask(opinion)
        self.assertIn('转吧',self.w.link.post.call_args.args[1])
        self.assertIn('没有联系',self.ask('不用'))
        self.assertIn('没有转达',self.ask('转吧'))
        self.fx.answers = ['[[AGP_CLARIFY]]']
        self.ask(opinion)
        self.w.private_note = (0, *self.w.private_note[1:])
        self.assertIn('没有转达',self.ask('转吧'))
        self.assertTrue(all(j['node']==self.pin['node'] for j in self.e.jobs.values()))
        self.fx.answers = ['[[AGP_CLARIFY]]', '收到']
        self.ask(opinion)
        self.ask('转吧')
        self.drain()
        self.assertEqual(list(self.e.jobs.values())[-1]['text'],opinion)

    def test_quote_cannot_execute_commands_or_clear_decisions(self):
        self.ask('传话 做一期视频')
        self.ask('传话 调整预算 Token 1000')
        self.fx.answers = ['请你决定\n[[AGP_NEEDS_REPLY]]']
        self.ask('传话 确认开工')
        self.fx.answers = ['明白','[[AGP_QUOTE]]','我已了解']
        self.ask('你觉得改成黑白怎么样？')
        self.ask('把刚才这个想法捎给他')
        self.drain()
        self.assertEqual(list(self.e.jobs.values())[-1]['text'],'你觉得改成黑白怎么样？')
        self.assertIn('请你决定',self.ask('待审批'))
        dest = self.dest
        with self.e.lock:
            self.w._discuss(self.f, dest, '结束本期')
        self.drain()
        self.assertEqual(Studio(self.fx.config).phase, '制作中')
        self.assertFalse(self.fx.calls[-1][0])
        self.assertIn('请你决定',self.ask('待审批'))
        self.assertIn('没有代你拍板',self.ask('叫他们继续做吧'))

    def test_suggested_resume_requires_owner_reply(self):
        self.ask('传话 做一期视频')
        self.ask('传话 确认开工')
        self.fx.answers = ['[[AGP_RESUME]]']
        self.ask('把停下来的这集给我做完')
        self.assertFalse(self.fx.calls[-1][0])
        self.assertIn('继续',self.w.link.post.call_args.args[1])
        self.ask('可以')
        self.drain()
        self.assertTrue(self.fx.calls[-1][0])
        self.assertEqual(list(self.e.jobs.values())[-1]['text'],'继续制作')
