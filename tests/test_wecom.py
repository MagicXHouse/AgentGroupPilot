"""Offline WeCom tests. No bot account, external requests or model calls."""
from copy import deepcopy
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from pilot import wecom_wire as wire
from pilot.coordination import REPLY_MARKER, context
from pilot.engine import Engine


def pilot_board():
    members = []
    for i, name in enumerate(['工头', '市场猎手', '反方评委', '销售员', '执行员']):
        key = str(i)
        runs = {t: [dict(sid=key + t, tool='Codex')] for t in (['*'] if not i else ['a', 'b'])}
        members.append(dict(name=name, lead=i == 0, share=i == 0, id=key, runs=runs, job='角色',
                            folder='', docs='', perm='只读', to=['0'] if i else []))
    flow = dict(key='side', name='创业', goal='试验', members=members, task='a',
                tasks=[dict(id=k, name=k, no=k, goal='讨论') for k in 'ab'])
    other = dict(deepcopy(flow), key='work', name='其他工作流')
    for n in other['members']:
        for runs in n['runs'].values():
            runs[0]['sid'] += '-work'
    return dict(work='work', flows=[flow, other], settings={}, windows={}, presets=[])


def callback(text, owner='me', group=None, **extra):
    body = dict(msgid=uuid.uuid4().hex, aibotid='bot', msgtype='text', chattype='group' if group else 'single',
                text=dict(content=text), chatid=group)
    body['from'] = dict(userid=owner)
    return {**body, **extra}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.out, self.events, self.prompts = [], [], []
        self.answer = lambda: '结果'
        for mock in [
                patch.object(wire, 'connector', return_value=None),
                patch.object(wire.Connection, 'run', lambda link: None),
                patch.object(wire.Connection, 'post', lambda _, dest, text: self.out.append((dest, text)))]:
            mock.start()
            self.addCleanup(mock.stop)
        if os.name != 'nt':
            mock = patch.object(wire, 'protect', lambda x, **kw: x[::-1])
            mock.start()
            self.addCleanup(mock.stop)
        self.engine = Engine(self.path, self.events.append, self.run_model)
        self.addCleanup(lambda: self.engine.close())
        self.engine.handle(dict(window='main', cmd='save', rev=0, board=pilot_board()))
        self.action('connect', bot='bot', secret='secret-test-only', flow='side', task='a', notify=True)

    def run_model(self, cfg, tool, cwd, write, session, prompt, stop, track, progress):
        self.prompts.append(prompt)
        return self.answer()

    def action(self, action, **fields):
        self.engine.handle(dict(window='main', cmd='wecom', action=action, **fields))

    def receive(self, *args, **kwargs):
        bridge = self.engine.wecom
        bridge.receive(bridge.link, callback(*args, **kwargs))

    def pair(self):
        self.receive('配对 ' + self.engine.wecom.code)
        self.assertTrue(self.engine.wecom.snapshot()['paired'])
        self.out.clear()

    def finish(self):
        with self.engine.lock:
            threads = list(self.engine.threads)
        for th in threads:
            th.join(3)
            self.assertFalse(th.is_alive())
        return list(self.engine.jobs.values())

    def test_alarm_drill_is_local_private_and_opt_in(self):
        self.pair()
        self.receive('测试报警')
        self.assertIn('开启异常报警', self.out[-1][1])
        self.action('alerts', alerts=True)
        self.assertTrue(self.engine.wecom.snapshot()['alerts'])
        self.out.clear()
        self.receive('测试报警', owner='stranger')
        self.receive('测试报警', group='g')
        self.assertFalse(self.out)
        self.receive('测试报警')
        self.action('testAlert')
        self.assertEqual(len(self.out), 2)
        for dest, text in self.out:
            self.assertEqual(dest, ('me',False))
            self.assertIn('报警演练', text)
        self.assertFalse(self.prompts or self.engine.jobs)

    def bind_desk(self):
        self.action('clear')
        board = deepcopy(self.engine.board)
        f = board['flows'][0]
        f['members'][0].update(name='总架构师', job='PRIVATE_ROLE')
        f['members'][4].update(name='狗腿子', observeTeam=True, deepseekModel='deepseek-flash')
        f['members'][4]['runs']['a'][0]['tool'] = 'DeepSeek'
        self.engine._store(board, self.engine.rev)
        self.action('connect', bot='bot', secret='secret-test-only', flow='side', task='a', desk='4', alerts=True)
        self.pair()
        self.assertEqual(self.engine.wecom.snapshot()['desk'], '4')

    def flagged_desk(self, direct=False, review='盘点完成'):
        self.bind_desk()
        self.calls = []
        ready = threading.Event()
        def post(dest,text):
            self.out.append((dest,text))
            if '同意接手 ' in text:
                ready.set()
        self.engine.wecom.link.post = post
        def run(cfg, tool, cwd, writable, session, prompt, stop, track, progress):
            self.calls.append((tool, writable, session, prompt, cfg.get('global_access')))
            if len(self.calls) == 1:
                progress('PRIVATE_PARTIAL')
                cfg['on_checkpoint']('files','PRIVATE_FILE')
                raise RuntimeError('This content was flagged for possible cybersecurity risk 503 PRIVATE_ERROR')
            if isinstance(review,Exception):
                raise review
            return review
        self.engine.runner = run
        if direct:
            self.engine.handle(dict(window='main',cmd='send',rev=self.engine.rev,flow='side',task='a',
                                    sid='0*',node='0',auto=True,text='PRIVATE_REQUEST',draft='t'))
        else:
            self.receive('转告总架构师，PRIVATE_REQUEST')
        self.assertTrue(ready.wait(3), self.out)
        with self.engine.lock:
            old = next(j for j in self.engine.jobs.values() if j['status']=='blocked')
            self.assertEqual(old['node'],'0')
            self.assertTrue(old['deskFault']['request'])
            self.assertEqual(old['deskFault']['files'],1)
            self.assertEqual(len(self.calls),1)
            self.assertEqual(len(self.out),1)
            self.assertEqual(self.out[0][0],('me',False))
            self.assertNotIn('PRIVATE',str(self.out))
            return old,next(iter(self.engine.wecom.approvals))

    def test_desk_private_approval_is_single_use_and_inventory_is_read_only(self):
        old, code = self.flagged_desk()
        approve = '同意接手 ' + code
        for text in ('绑定本群',approve):
            self.receive(text,group='g')
        self.receive(approve,owner='stranger')
        self.assertEqual(len(self.out),1)
        self.receive('同意')
        self.receive('故障诊断')
        self.assertIn('安全检查',self.out[-1][1])
        self.receive('进度 总架构师')
        self.assertNotIn('PRIVATE',str(self.out))
        self.assertEqual(len(self.calls),1)
        self.receive(approve)
        jobs = self.finish()
        self.assertEqual(old['status'],'stopped')
        replacement = self.engine.jobs[old['replacedBy']]
        self.assertNotEqual(replacement['sid'],old['sid'])
        self.assertTrue(replacement['deskReview'])
        self.assertEqual(replacement['status'],'done')
        self.assertIn('原任务未完成',jobs[-1]['answer'])
        self.assertEqual(len(self.calls),2)
        tool, write, session, prompt, full = self.calls[-1]
        self.assertEqual((tool,write,session,full), ('Codex',False,'',False))
        self.assertNotIn('PRIVATE',prompt)
        self.assertIn('只读',prompt)
        self.assertIn('盘点已返回',str(self.out))
        self.receive(approve)
        self.assertIn('失效',self.out[-1][1])
        self.assertEqual(len(self.calls),2)

    def test_desk_direct_question_requires_current_approval_and_never_executes_free_text(self):
        old, code = self.flagged_desk(direct=True)
        req = dict(window='main',cmd='deskTakeover',jobId=old['id'],rev=self.engine.rev,desk='4',
                   sid=old['sid'],attempt=old['attempt'],status='blocked',confirmed=True)
        for override in [dict(confirmed=False),dict(desk='3'),dict(attempt=3),dict(sid='old'),
                         dict(cmd='takeover',note='other'),dict(cmd='retryNow')]:
            with self.assertRaises(ValueError):
                self.engine.handle(dict(req,**override))
        self.engine.handle(dict(req,note='PRIVATE_NEW'))
        self.finish()
        self.assertNotIn('PRIVATE',self.calls[-1][3])
        self.receive('同意接手 '+code)
        self.assertIn('失效',self.out[-1][1])
        self.assertEqual(len(self.calls),2)

    def test_desk_code_expires_and_rebinding_cannot_inherit_an_incident(self):
        old, code = self.flagged_desk()
        w = self.engine.wecom
        w.approvals[code] = (0,w.approvals[code][1])
        self.receive('同意接手 '+code)
        self.assertIn('失效',self.out[-1][1])
        self.receive('待交接')
        new = next(iter(w.approvals))
        self.assertNotEqual(new,code)
        self.action('pause')
        self.action('resume')
        self.receive('同意接手 '+new)
        self.assertIn('失效',self.out[-1][1])
        self.receive('待交接')
        self.assertIn('没有',self.out[-1][1])
        self.assertEqual(old['status'],'blocked')
        self.assertEqual(len(self.calls),1)

    def test_desk_inventory_denied_does_not_retry_or_spawn_another_approval(self):
        _,code = self.flagged_desk(review=RuntimeError('flagged PRIVATE_ERROR'))
        self.receive('同意接手 '+code)
        jobs = self.finish()
        self.assertFalse(self.engine.wecom.approvals)
        self.assertEqual(len(self.calls),2)
        self.assertTrue(any(j.get('deskReview') and j['status']=='failed' for j in jobs))
        self.assertNotIn('PRIVATE',str(self.out))

    def test_desk_is_the_only_chat_target_and_can_only_relay_to_lead(self):
        self.bind_desk()
        self.receive('市场猎手，进度怎样')
        self.assertEqual([j['node'] for j in self.finish()],['4'])
        self.receive('请转告总架构师，只核对')
        self.assertEqual([j['node'] for j in self.finish()],['4','4','0','4'])
        self.assertTrue(all(dest==('me',False) for dest,text in self.out))

    def test_desk_nested_writable_member_inventory_does_not_wake_ancestors_or_replay_siblings(self):
        self.bind_desk()
        team = self.engine.board['flows'][0]
        team['members'][1]['perm'] = '允许写入'
        attempts = []
        noticed = threading.Event()
        def post(dest,text):
            self.out.append((dest,text))
            if '同意接手 ' in text:
                noticed.set()
        self.engine.wecom.link.post = post
        def run(cfg,tool,cwd,write,session,prompt,*args):
            attempts.append((write,prompt))
            if '只读核对现有成果' in prompt:
                return '只读结果'
            if '你是": "总架构师' in prompt:
                return '```agp\n{"send":[{"to":"1","message":"PRIVATE_A"},{"to":"2","message":"PRIVATE_B"}]}\n```'
            if 'PRIVATE_A' in prompt:
                raise RuntimeError('This content was flagged for possible cybersecurity risk')
            return 'PRIVATE_SIBLING'
        self.engine.runner = run
        self.receive('转告总架构师，安排核对')
        self.assertTrue(noticed.wait(3),self.out)
        self.receive('待交接')
        code, = self.engine.wecom.approvals
        self.receive('同意接手 '+code)
        jobs = self.finish()
        self.assertEqual(len(attempts),4)
        self.assertTrue(any(write and 'PRIVATE_A' in p for write,p in attempts))
        inventory, = [(w,p) for w,p in attempts if '只读核对现有成果' in p]
        self.assertFalse(inventory[0])
        self.assertNotIn('PRIVATE',inventory[1])
        self.assertNotIn('PRIVATE',str(self.out))
        self.assertEqual(sum(j['node']=='2' for j in jobs),1)
        self.assertTrue(jobs[-1]['local'])
        self.assertFalse(jobs[-1]['needsReply'])
        self.assertFalse(self.engine.busy)

    def test_private_alarm_survives_model_denial_without_resending(self):
        self.pair()
        self.action('alerts', alerts=True)
        self.action('notify', notify=False)
        self.answer = Mock(side_effect=RuntimeError('flagged for cybersecurity risk 503 PRIVATE_ERROR'))
        self.receive('PRIVATE_PROMPT')
        jobs = self.finish()
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(jobs[0]['status'], 'failed')
        self.assertEqual(len(self.out), 2)  # acknowledgement and one alert
        self.assertEqual(self.out[-1][0], ('me',False))
        self.assertIn('安全检查', self.out[-1][1])
        self.assertNotIn('PRIVATE', str(self.out))

    def test_alert_while_child_is_blocked_and_recovery_after_confirmed_retry(self):
        self.pair()
        self.action('alerts', alerts=True)
        arrived = threading.Event()
        def send(dest, text):
            self.out.append((dest, text))
            if '任务异常' in text:
                arrived.set()
        self.engine.wecom.link.post = send
        self.answer = Mock(side_effect=['```agp\n{"send":[{"to":"1","message":"核查"}]}\n```',
                                        ValueError('PRIVATE_ERROR'), '完成', '汇总'])
        self.receive('请核查')
        self.assertTrue(arrived.wait(3))
        with self.engine.lock:
            child = next(j for j in self.engine.jobs.values() if j['status']=='blocked')
            self.assertTrue(self.engine.active)
            self.assertIn('市场猎手', self.out[-1][1])
            self.assertNotIn('PRIVATE', str(self.out))
            self.engine.handle(dict(window='main',cmd='retryNow',jobId=child['id'],
                                    status='blocked',attempt=child['attempt'],confirmed=True))
        self.finish()
        self.assertEqual(sum('已恢复' in text for _,text in self.out),1)
        self.assertEqual(self.answer.call_count,4)

    def test_alarm_dedup_scope_and_revocation(self):
        self.pair()
        self.action('alerts', alerts=True)
        w = self.engine.wecom
        chain = SimpleNamespace(remote=None, stop=threading.Event())
        job = dict(node='0', sid='0*', flow='side', task='a', status='retrying',
                   retryReason='网络或运行服务暂时不可用', checkpoints=[{'text':'PRIVATE'}])
        for changes in (dict(flow='work'),dict(task='b'),dict(sid='elsewhere')):
            w.job_status(chain, dict(job,**changes))
        self.assertFalse(self.out)
        w.job_status(chain, job)
        w.job_status(chain, job)
        self.assertEqual(len(self.out),1)
        self.assertNotIn('PRIVATE', str(self.out))
        self.action('pause')
        self.action('resume')
        w.job_status(chain, dict(job,status='blocked'))
        self.assertEqual(len(self.out),1)

    def test_deepseek_member_override_does_not_change_other_members(self):
        self.pair()
        b = self.engine.board
        b['settings']['model'] = 'default'
        lead, peer = b['flows'][0]['members'][:2]
        lead['deepseekModel'] = 'deepseek-flash'
        lead['runs']['*'][0]['tool'] = peer['runs']['a'][0]['tool'] = 'DeepSeek'
        seen = []
        self.engine.runner = lambda cfg,tool,*args: seen.append((tool,cfg['model'])) or '好的'
        for message in ['你好', '市场猎手，你好']:
            self.receive(message)
            self.finish()
        self.assertEqual(seen,[('DeepSeek','deepseek-flash'),('DeepSeek','default')])
        self.assertEqual(b['settings']['model'],'default')

    def test_opt_in_status_context_never_wakes_peers_or_reads_another_task(self):
        self.pair()
        team = self.engine.board['flows'][0]
        team['members'][0]['observeTeam'] = True
        self.engine.jobs['old'] = dict(flow='side',task='b',node='1',sid='1b',status='done',
                                       answer='PRIVATE_OTHER',at=1)
        self.answer = lambda: '已核对样稿'
        self.receive('市场猎手，PRIVATE_WORK')
        self.finish()
        self.receive('他们怎么样了')
        self.finish()
        self.assertEqual(len(self.prompts),2)
        self.assertIn('已核对样稿', self.prompts[-1])
        self.assertNotIn('PRIVATE', self.prompts[-1])

    def test_pairing_never_accepts_group_or_other_bot_or_non_user(self):
        w = self.engine.wecom
        code = '配对 ' + w.code
        self.receive('进度')
        self.receive(code, group='g')
        self.receive(code, aibotid='other')
        self.receive(code, compat_info={'source': 'ai_assistant'})
        self.receive(code, msgtype='image')
        self.receive(code, msgid='')
        w.expires = 0
        self.receive(code)
        self.assertFalse(w.config.get('owner'))
        self.action('code')
        self.pair()
        self.receive('工头，测试', 'other')
        self.receive('绑定本群', 'other', 'g')
        self.receive('工头，测试', group='g')
        self.assertFalse(self.out or self.prompts)
        self.assertFalse(w.config.get('group'))
        self.assertNotIn('secret-test-only', json.dumps(self.events))
        self.assertNotIn(b'secret-test-only', self.engine.db.execute('SELECT protected FROM wecom_config').fetchone()[0])
        with self.assertRaises(ValueError):
            self.engine.handle(dict(window='member', cmd='wecom', action='clear'))

    def test_routes_all_five_and_stays_pinned_across_task_changes(self):
        self.pair()
        self.engine.board['flows'][0]['task'] = 'b'
        for i, name in enumerate(['工头', '市场猎手', '反方评委', '销售员', '执行员']):
            self.receive(name + '，现在如何？')
            last = self.finish()[-1]
            self.assertEqual((last['flow'], last['task'], last['node'], last['auto']),
                             ('side', 'a', str(i), i == 0))
            self.assertEqual(last['text'], '现在如何？')
            self.assertEqual(last['via'], '企业微信')
            self.assertEqual(self.out[-1], (('me', False), f'【{name}】\n结果'))
        self.assertNotIn('secret-test-only', str(self.prompts))
        self.engine.board['flows'][0]['members'].pop()
        self.receive('默认提问')
        self.assertEqual(len(self.finish()), 5)
        self.assertIn('重新绑定', self.out[-1][1])

    def test_group_decision_is_private_and_stale_reply_is_ignored(self):
        self.pair()
        self.receive('@创业助手 绑定本群', group='g')
        self.receive('@创业助手 绑定本群', group='other')
        self.receive('@创业助手 测试', 'someone', 'g')
        self.receive('@创业助手 测试', group='other')
        self.assertFalse(self.prompts)
        self.answer = lambda: '需要确认' + '\n' + REPLY_MARKER
        self.receive('@创业助手 请评估', group='g')
        j = self.finish()[-1]
        self.assertEqual(j['node'], '0')
        self.assertTrue(j['needsReply'])
        self.assertFalse(any('需要确认' in text for (_, group), text in self.out if group))
        self.assertEqual(self.out[-1][0], ('me', False))
        confirm = '回复 ' + j['id'][:10] + ' 限制为零支出'
        self.receive('@创业助手 ' + confirm, group='g')
        self.receive('回复 invalid 测试')
        self.receive('继续')
        self.receive('待审批')
        self.assertIn(j['id'][:10], self.out[-1][1])
        self.assertTrue(j['needsReply'])
        self.answer = lambda: '好的'
        self.receive(confirm)
        self.assertEqual(self.finish()[-1]['text'], '限制为零支出')
        self.receive(confirm)
        self.assertEqual(len(self.finish()), 2)
        self.assertFalse(j['needsReply'])
        self.action('ungroup')
        self.receive('@创业助手 进度', group='g')
        self.assertFalse(self.engine.wecom.config.get('group'))

    def test_private_follow_ups_keep_the_same_lead_session_and_pending_decision(self):
        self.pair()
        self.engine.board['flows'][0]['members'][0]['perm'] = '允许写入'
        calls = []

        def runner(cfg, tool, cwd, write, session, prompt, stop, track, progress):
            calls.append((write, session, prompt))
            track('lead-session', 'turn-' + str(len(calls)))
            return self.answer()

        self.engine.runner = runner
        self.answer = lambda: '只补查简历精修的需求，可以吗？\n' + REPLY_MARKER
        self.receive('请汇报')
        first = self.finish()[0]
        self.assertTrue(first['needsReply'])
        self.assertIn('可以直接问我', self.out[-1][1])
        self.assertIn('拍板', self.out[-1][1])

        # An over-eager model may repeat the marker; it cannot create a second decision.
        self.answer = lambda: '对，先看有没有人愿意付钱。\n' + REPLY_MARKER
        for q in ['说白了你们选的方向是帮别人改简历吗？', '工头，谁会买？', '进度怎么样了？', '同意以后有啥风险？']:
            self.out.clear()
            self.receive(q)
            latest = self.finish()[-1]
            self.assertEqual(latest['node'], '0')
            self.assertEqual(latest['sid'], first['sid'])
            self.assertEqual(latest['discussionOf'], first['id'])
            self.assertFalse(latest['needsReply'] or latest['auto'])
            self.assertEqual(calls[-1][:2], (False, 'lead-session'))
            self.assertIn(first['answer'], calls[-1][2])
            self.assertTrue(calls[-1][2].endswith(q.removeprefix('工头，')))
            self.assertNotIn('可主动联系', calls[-1][2])
            self.assertTrue(first['needsReply'])
            self.assertEqual(self.out, [(('me', False), '【工头】\n对，先看有没有人愿意付钱。')])
        self.receive('待审批')
        self.assertIn(first['id'][:10], self.out[-1][1])
        self.receive('同意')
        self.assertTrue(first['needsReply'])
        self.assertEqual(len(calls), 5)
        self.answer = lambda: '收到，只做免费补查。'
        self.receive('拍板：只做免费补查')
        last = self.finish()[-1]
        self.assertEqual(last['text'], '只做免费补查')
        self.assertTrue(last['auto'])
        self.assertEqual(calls[-1][:2], (True, 'lead-session'))
        self.assertIn(first['answer'], calls[-1][2])
        self.assertTrue(calls[-1][2].endswith('只做免费补查'))
        self.assertFalse(first['needsReply'])
        self.receive('拍板：只做免费补查')
        self.assertEqual(len(self.finish()), 6)

    def test_groups_and_ambiguous_decisions_do_not_consume_questions(self):
        self.pair()
        self.receive('@助手 绑定本群', group='g')
        self.answer = lambda: '要不要补查？\n' + REPLY_MARKER
        self.receive('请评估')
        lead = self.finish()[-1]
        self.receive('销售员，报价呢？')
        sales = self.finish()[-1]
        self.out.clear()
        self.receive('@助手 现在什么情况？', group='g')
        self.receive('@助手 工头，拍板 继续', group='g')
        self.receive('@助手 拍板 继续', group='g')
        self.assertTrue(all('私聊' in answer and '补查' not in answer for _, answer in self.out))
        self.receive('拍板 继续')
        self.assertIn('多项', self.out[-1][1])
        self.assertEqual(len(self.finish()), 2)
        self.answer = lambda: '这是解释'
        self.receive('为什么？')
        self.assertEqual(self.finish()[-1]['discussionOf'], lead['id'])
        self.receive('销售员，报价怎么算？')
        self.assertEqual(self.finish()[-1]['discussionOf'], sales['id'])
        self.receive('回复 ' + sales['id'][:10] + ' 暂缓')
        self.finish()
        self.assertTrue(lead['needsReply'])
        self.assertFalse(sales['needsReply'])

    def test_failed_discussion_retry_is_still_read_only(self):
        self.pair()
        self.answer = lambda: '请确认\n' + REPLY_MARKER
        self.receive('请汇报')
        original = self.finish()[0]
        self.answer = Mock(side_effect=RuntimeError('测试失败'))
        self.receive('怎么判断的？')
        failed = self.finish()[-1]
        self.assertEqual(failed['status'], 'failed')
        self.assertTrue(original['needsReply'])
        self.answer = lambda: '补充说明'
        self.engine.handle(dict(window='main', cmd='retry', retryOf=failed['id'], flow='side',
                                task='a', node='0', sid=failed['sid'], rev=self.engine.rev, auto=True))
        retry = self.finish()[-1]
        self.assertEqual(retry['discussionOf'], original['id'])
        self.assertFalse(retry['auto'])
        self.assertTrue(original['needsReply'])

    def test_dedup_persists_across_restart_no_replay_on_pause_or_delete(self):
        self.pair()
        self.receive('问一下', msgid='same')
        self.finish()
        self.engine.close()
        self.engine = Engine(self.path, self.events.append, self.run_model)
        self.receive('问一下', msgid='same')
        self.assertEqual(len(self.finish()), 1)
        link = self.engine.wecom.link
        self.action('pause')
        self.engine.wecom.receive(link, callback('重发'))
        self.assertTrue(link.stop.is_set())
        self.action('resume')
        self.engine.board['work'] = 'side'
        self.engine.handle(dict(window='main', cmd='deleteFlow', flow='side', rev=self.engine.rev))
        self.assertFalse(self.engine.wecom.config)
        self.assertEqual(len(self.prompts), 1)
        self.assertIsNone(self.engine.db.execute('SELECT protected FROM wecom_config').fetchone())

    def test_no_intermediate_messages_or_desktop_cross_talk(self):
        self.pair()
        responses = iter(['```agp\n{"send":[{"to":"1","message":"调研"}]}\n```', '内部意见', '汇总成功'])
        self.answer = lambda: next(responses)
        self.receive('一起讨论')
        self.assertEqual(len(self.finish()), 3)
        self.assertEqual(len(self.out), 2)
        self.assertEqual(self.out[-1][1], '【工头】\n汇总成功')
        self.out.clear()
        self.answer = lambda: '问题\n' + REPLY_MARKER
        for f, t in [('work', 'a'), ('side', 'b'), ('side', 'a')]:
            sid = context(self.engine.board, f, t, '0')[3]['sid']
            self.engine.handle(dict(window='w', cmd='send', rev=self.engine.rev, flow=f, task=t,
                                    node='0', sid=sid, auto=False, draft='', text='本地'))
            self.finish()
        self.assertEqual(len(self.out), 1)
        self.assertIn('待你回复', self.out[0][1])

    def test_busy_status_stop_and_disconnect(self):
        self.pair()
        release = threading.Event()
        self.answer = lambda: '结束' if release.wait(3) else '超时'
        try:
            self.receive('首次提问')
            self.receive('重复提问')
            self.assertIn('正在工作', self.out[-1][1])
            self.receive('进度')
            self.assertIn('工头', self.out[-1][1])
            self.receive('停止协作')
            self.assertIn('停止本任务 1', self.out[-1][1])
        finally:
            release.set()
        self.assertEqual(self.finish()[-1]['status'], 'stopped')
        self.action('clear')
        self.assertFalse(self.engine.wecom.config)

    def test_balance_is_private_and_does_not_use_a_model(self):
        self.pair()
        self.receive('查看余额')
        self.assertIn('未找到', self.out[-1][1])
        summary = self.path / '经营摘要.md'
        summary.write_text('| 当前可用资金 / 距目标差额 | 200.00 / 1.00 元 |\n| 其他 | 不能返回 |', encoding='utf8')
        self.engine.board['flows'][0]['members'][0]['docs'] = str(summary)
        self.receive('查看余额')
        self.assertIn('200.00 / 1.00 元', self.out[-1][1])
        self.assertNotIn('不能返回', self.out[-1][1])
        self.receive('@助手 绑定本群', group='g')
        self.receive('@助手 查看余额', group='g')
        self.assertNotIn('200.00', self.out[-1][1])
        self.assertFalse(self.prompts)

    def test_reports_are_private_read_only_and_invalid_names_never_dispatch(self):
        self.pair()
        commands = ['团队看板', '进度 市场猎手', '工作日志', '今日战报']
        self.receive('帮助')
        for command in commands:
            self.assertIn(command.split()[0], self.out[-1][1])
        for command, expected in zip(commands, ['执行员', '尚无工作记录', '暂无工作记录', '收支待核对']):
            self.receive(command)
            self.assertIn(expected, self.out[-1][1])
        for name in ['工头', '市场猎手', '反方评委', '销售员', '执行员']:
            self.receive('进度　' + name)
            self.assertIn(name + ' · 尚无工作记录', self.out[-1][1])
        self.receive('进度：不存在')
        self.assertIn('完整姓名', self.out[-1][1])
        self.receive('工作日志 改任务')
        self.assertIn('单独发送', self.out[-1][1])
        self.receive('进度')
        self.assertIn('没有进行中的协作', self.out[-1][1])
        self.receive('@助手 绑定本群', group='g')
        self.out.clear()
        for command in commands:
            self.receive(command, owner='other')
            self.receive('@助手 ' + command, group='g')
        self.assertEqual([d for d, _ in self.out], [('g', True)] * 4)
        self.assertTrue(all('请私聊' in msg and '创业' not in msg for _, msg in self.out))
        self.assertFalse(self.prompts or self.engine.jobs)

    def test_reports_during_real_delegation_and_after_return(self):
        self.pair()
        started, release = threading.Event(), threading.Event()

        def investigate():
            started.set()
            release.wait(5)
            return '找到了两条求购记录'

        answers = iter([lambda: '```agp\n{"send":[{"to":"1","message":"核查求购"}]}\n```',
                        investigate, lambda: '建议继续验证\n' + REPLY_MARKER])
        self.answer = lambda: next(answers)()
        try:
            self.receive('一起讨论')
            self.assertTrue(started.wait(3))
            self.receive('团队看板')
            board = self.out[-1][1]
            for phrase in ['工头 · 等回传', '派给市场猎手', '市场猎手 · 工作中', '核查求购', '反方评委 · 尚无']:
                self.assertIn(phrase, board)
            self.assertNotIn('```agp', board)
            self.receive('进度 市场猎手')
            self.assertIn('来自工头', self.out[-1][1])
            self.assertIn('本轮任务：核查求购', self.out[-1][1])
            self.receive('工作日志')
            self.assertIn('派工 · 工头 → 市场猎手', self.out[-1][1])
            self.assertEqual(len(self.prompts), 2)
        finally:
            release.set()
        jobs = self.finish()
        self.assertEqual(len(jobs), 3)
        self.assertTrue(all(j['finishedAt'] >= j['at'] for j in jobs))
        saved = deepcopy(self.engine.jobs)
        self.receive('工作日志')
        log = self.out[-1][1]
        self.assertIn('回传 · 市场猎手 → 工头', log)
        self.assertIn('找到了两条求购记录', log)
        self.assertNotIn('"reply"', log)
        self.assertNotIn('```agp', log)
        self.receive('进度：市场猎手')
        self.assertIn('找到了两条求购记录', self.out[-1][1])
        self.receive('团队看板')
        self.assertIn('工头 · 待你回复', self.out[-1][1])
        self.receive('今日战报')
        self.assertIn('完成 2 次回复', self.out[-1][1])
        self.assertIn('建议继续验证', self.out[-1][1])
        self.assertEqual(saved, self.engine.jobs)
        self.assertEqual(len(self.prompts), 3)

    def test_reports_pin_flow_task_and_follow_current_member_session(self):
        self.pair()
        self.receive('仅本任务可见')
        first = self.finish()[0]
        for flow, task in [('work', 'a'), ('side', 'b')]:
            job = dict(first, id=uuid.uuid4().hex, flow=flow, task=task, answer='不应泄露')
            self.engine.jobs[job['id']] = job  # the same member id and shared conversation
        for command in ['进度 工头', '团队看板', '今日战报', '工作日志']:
            self.receive(command)
            self.assertIn('结果', self.out[-1][1])
            self.assertNotIn('不应泄露', self.out[-1][1])
        self.engine.board['flows'][0]['members'][0]['runs']['*'].append(dict(sid='new'))
        self.receive('进度 工头')
        self.assertIn('尚无工作记录', self.out[-1][1])
        self.receive('工作日志')
        self.assertIn('仅本任务可见', self.out[-1][1])
        self.assertEqual(len(self.prompts), 1)

    def test_report_preserves_a_pending_question_after_later_peer_work(self):
        self.pair()
        self.answer = lambda: '请确认范围\n' + REPLY_MARKER
        self.receive('市场猎手，核对范围')
        original = self.finish()[0]
        answers = iter(['```agp\n{"send":[{"to":"1","message":"查找来源"}]}\n```',
                        '已补充来源', '核对完毕'])
        self.answer = lambda: next(answers)
        self.receive('工头，请查证')
        self.finish()
        for cmd in ['团队看板', '进度 市场猎手']:
            self.receive(cmd)
            msg = self.out[-1][1]
            self.assertIn('已补充来源', msg)
            self.assertIn('另有待你回复', msg)
        self.receive('待审批')
        self.assertIn('请确认范围', self.out[-1][1])
        self.assertTrue(original['needsReply'])
        self.assertEqual(len(self.prompts), 4)

    def test_daily_report_local_completion_day_and_task_cash_book(self):
        self.pair()
        lead = self.engine.board['flows'][0]['members'][0]
        lead.update(folder=str(self.path), docs=str(self.path / '经营摘要.md'))
        (self.path / '经营摘要.md').write_text('摘要', encoding='utf8')
        today = date.today()
        yesterday = today - timedelta(days=1)
        ledger = self.path / '资金账本.md'
        ledger.write_text(f"""# 资金账本

| 流水号 | 日期 | 任务 | 类别 | 变动（元） | 账面余额（元） | 授权号 / 凭证 | 备注 |
|---|---|---|---|---:|---:|---|---|
| B000 | 开始前 | a | 期初 | +200.00 | 200.00 | 用户设定 | 初始 |
| B001 | {today} | a | 收款 | +5.10 | 205.10 | 不应回传 | 测试 |
| B002 | {today} | a | 手续费 | -0.20 | 204.90 | 不应回传 | 测试 |
| B003 | {today} | b | 收款 | +120.00 | 324.90 | 不应回传 | 测试 |
| B004 | {yesterday} | a | 收款 | +30.00 | 354.90 | 不应回传 | 测试 |
| B005 | {today} | a | 退款 | -1.11 | 353.79 | 不应回传 | 测试 |

## 预留
| 编号 | 任务 | 预留 | 状态 |
| Q1 | a | 3.00 | 未结清 |
""", encoding='utf-8-sig')
        self.receive('请汇报')
        job = self.finish()[0]
        job['at'] = datetime.combine(yesterday, datetime.min.time()).timestamp()
        self.engine.jobs['old'] = dict(job, answer='昨天完成', finishedAt=job['at'])
        self.receive('今日战报')
        msg = self.out[-1][1]
        for phrase in ['完成 1 次回复', '结果', '入账 5.10 元', '支出 1.31 元', '净收支 3.79 元']:
            self.assertIn(phrase, msg)
        self.assertNotIn('昨天完成', msg)
        self.assertNotIn('不应回传', msg)
        job['at'] = job.pop('finishedAt')
        ledger.write_text(ledger.read_text(encoding='utf-8-sig').replace('+5.10', '待确认'), encoding='utf8')
        self.receive('今日战报')
        self.assertIn('按开始日期', self.out[-1][1])
        self.assertIn('收支待核对', self.out[-1][1])
        self.assertNotIn('净收支', self.out[-1][1])
        self.assertEqual(len(self.prompts), 1)


class WireTests(unittest.TestCase):
    def test_windows_legacy_socks_uses_configured_https_proxy_only(self):
        class InvalidProxy(Exception):
            proxy = 'socks://localhost:9999'

        uri = 'wss://openws.work.weixin.qq.com'
        proxies = {'socks': InvalidProxy.proxy, 'https': 'http://localhost:8888'}
        socket = object()
        connect = Mock(side_effect=[InvalidProxy(), socket])
        modules = {'websockets.exceptions': SimpleNamespace(InvalidProxy=InvalidProxy),
                   'websockets.sync.client': SimpleNamespace(connect=connect)}
        with patch.dict('sys.modules', modules), patch.object(wire.sys, 'path', wire.sys.path.copy()), \
                patch.object(wire.urllib.request, 'getproxies', return_value=proxies):
            open_socket = wire.connector(Path('test-only'))
            self.assertIs(open_socket(uri, open_timeout=10), socket)
            self.assertEqual(connect.call_count, 2)
            connect.assert_called_with(uri, open_timeout=10, proxy=proxies['https'])
            # Explicit WSS settings and missing HTTPS proxies must never fall
            # back to a direct connection or to a different proxy.
            connect.side_effect = InvalidProxy()
            for settings in [dict(proxies, wss=InvalidProxy.proxy), {'socks': InvalidProxy.proxy},
                             dict(proxies, socks='socks5h://localhost:9999')]:
                connect.reset_mock()
                with patch.object(wire.urllib.request, 'getproxies', return_value=settings):
                    with self.assertRaises(InvalidProxy):
                        open_socket(uri)
                connect.assert_called_once_with(uri)
            connect.side_effect = TimeoutError()
            connect.reset_mock()
            with self.assertRaises(TimeoutError):
                open_socket(uri)
            connect.assert_called_once_with(uri)

    def test_auth_callback_heartbeat_post_and_kick(self):
        frames, incoming, events = [], [], []
        now = [0]
        link = wire.Connection(None, 'bot', 'not-real', lambda _, b: events.append(b['msgid']),
                               lambda _, s, msg: events.append(s))

        class FakeSocket:
            def send(self, raw):
                data = json.loads(raw)
                frames.append(data)
                if len(frames) == 1:
                    incoming.append(dict(cmd='aibot_msg_callback', body=callback('early')))
                incoming.append(dict(headers=data['headers'], errcode=0))

            def recv(self, timeout):
                if incoming:
                    return json.dumps(incoming.pop(0))
                if not now[0]:
                    now[0] += 31
                    return json.dumps(dict(cmd='aibot_msg_callback', body=callback('ok', msgid='message')))
                return json.dumps(dict(cmd='aibot_event_callback', body=dict(event=dict(eventtype='disconnected_event'))))

        link.post(('g', True), '长' * 8000)
        with patch.object(wire.time, 'monotonic', lambda: now[0]), self.assertRaises(wire.Disconnected):
            link.session(FakeSocket())
        self.assertEqual(events, ['online', 'message'])
        self.assertEqual([p['cmd'] for p in frames],
                         ['aibot_subscribe']+['aibot_send_msg']*len(wire.message_parts('长'*8000))+['ping'])
        self.assertEqual(frames[1]['body']['chat_type'], 2)
        self.assertLessEqual(len(frames[1]['body']['markdown']['content'].encode()), 20480)
        parts = [p['body']['markdown']['content'] for p in frames[1:-1]]
        self.assertEqual(''.join(p.split('\n',1)[1] for p in parts),'长'*8000)

    def test_private_long_text_round_trip_and_order(self):
        msg = ('中文🙂，包含数字 1,000，段落内的 **重点** 必须保留。\n\n'*500)+'尾句不能丢。'
        link = wire.Connection(None,'fake','test',Mock(),Mock())
        self.assertEqual(wire.message_parts('中文🙂'),['中文🙂'])
        link.post(('me',False),msg)
        link.post(('me',False),'下一条')
        self.assertEqual(link.outbox.qsize(),2)
        _,batch=link.outbox.get_nowait()
        self.assertGreater(len(batch),1)
        chunks=[]
        for i,part in enumerate(batch,1):
            self.assertEqual((part['chatid'],part['chat_type']),('me',1))
            content=part['markdown']['content']
            self.assertLessEqual(len(content.encode()),1800)
            label,body=content.split('\n',1)
            self.assertEqual(label,f'（{i}/{len(batch)}）')
            chunks.append(body)
        self.assertEqual(''.join(chunks),msg)
        self.assertEqual(link.outbox.get_nowait()[1][0]['markdown']['content'],'下一条')

    def test_auth_rejection_fails_closed(self):
        class Reject:
            def send(self, text):
                self.header = json.loads(text)['headers']

            def recv(self, timeout):
                return json.dumps(dict(headers=self.header, errcode=1, errmsg='private upstream details'))

        link = wire.Connection(None, 'bot', 'fake', None, None)
        with self.assertRaises(wire.Disconnected) as exc:
            link.session(Reject())
        self.assertNotIn('private', str(exc.exception))
