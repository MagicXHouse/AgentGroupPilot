"""Isolated host and bridge tests. No online services, models, or real project files."""
import hashlib
import json
import re
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import test_liaison
from pilot import liaison, studio, studio_review as review, wecom_media
from pilot.studio import Studio, read, write


def send(who):
    return chr(96)*3+'agp\n'+json.dumps({'send':[{'to':who,'message':'剧本或生产任务'}]})+'\n'+chr(96)*3


class GatedStudio(unittest.TestCase):
    def setUp(self):
        d = self.d = test_liaison.DeskTest()
        self.addCleanup(d.doCleanups)
        d.setUp()
        d.crew[2]['name'] = '逻辑评委'
        d.crew[3]['name'] = '后期制作'
        d.crew[4]['name'] = '运营'
        self.root = d.fx.path
        write(self.root / '审核规则.json', dict(flow=d.f['key'], task=d.t['id'],
              roles={m['name']:m['id'] for m in d.crew}))
        self.ask = d.ask
        self.ask('传话 做一期视频')
        d.fx.send('确认开工 Token 100000')
        self.studio = Studio(d.fx.config)
        self.state = self.root / '审核记录' / 'EP001.json'
        self.episode = self.root / '制作' / '分期' / 'EP001'
        self.answers = []
        self.calls = []

        def fake(config, tool, cwd, writable, session, prompt, stop, track, progress):
            self.calls.append((writable, prompt))
            config['on_usage'](20)
            action = self.answers.pop(0)
            if callable(action):
                return action(prompt)
            return action
        d.e.runner = fake
        for obj in (review, wecom_media, studio):
            p = patch.object(obj,'submission', side_effect=self.digest)
            p.start()
            self.addCleanup(p.stop)

    def digest(self, path):
        code = hashlib.sha256(b''.join((path / name).read_bytes() for name in
                ('成片.mp4', '封面.png', '投稿.json'))).hexdigest()[:16]
        return code, 97.0, {'标题':'示例', '账号':'测试'}

    def pack(self, prompt):
        folder = self.episode / '送审' / read(self.state)['version']
        folder.mkdir()
        for name in ('成片.mp4', '封面.png', '投稿.json'):
            (folder / name).write_bytes((folder.name + name).encode())
        return '包已齐备'

    @staticmethod
    def vote(ok=True):
        def reply(prompt):
            kind = 'PASS' if ok else 'REVISE'
            key = re.findall(r'\[\[AGP_PASS ([a-f0-9]{16})\]\]', prompt)[-1]
            reason = '第13秒动机清晰。' if ok else '第15秒没说清出售原因。'
            return f'{reason}\n[[AGP_{kind} {key}]]'
        return reply

    def script(self, n, ok=True):
        return [send('m1'), f'第{n}版完整剧本。\n[[AGP_SCRIPT]]', self.vote(ok)]

    def test_named_member_only_no_delegation_and_history_is_quiet(self):
        raw = '帮我问问逻辑评委，他娘的觉得这个视频符合人的逻辑？'
        self.answers = ['没交代卖家的动机。\n[[AGP_NEEDS_REPLY]]']
        self.assertIn('单独问了逻辑评委', self.ask(raw))
        job = list(self.d.e.jobs.values())[-1]
        self.assertTrue(job['memberQuestion'])
        self.assertEqual((job['node'],job['text']),('m2',raw))
        self.assertFalse(job['needsReply'] or job['auto'] or self.calls[0][0])
        self.assertIn('只读提问', self.calls[0][1])
        self.assertIn('逻辑评委本人答复',self.d.w.link.post.call_args.args[1])
        self.assertIn('没交代', self.ask('评委上次怎么说'))
        self.assertIn('暂无同版', self.ask('审核状态'))
        self.assertIn('一次只问一位', self.ask('问问评委和编剧'))
        self.assertFalse(self.state.exists())
        self.assertEqual(len(self.calls),1)

    def test_no_accidental_contact(self):
        for raw in ['别问逻辑评委','先不要问评委本人','评委上次怎么说','刚才问评委了吗',
                    '我之前让你问评委，你怎么找导演了','怎么问评委','只看记录，问问编剧', '如果我问评委会怎样',
                    '帮我找评委的原话','别打扰他们，帮我问问评委']:
            self.assertFalse(liaison.addressed(self.d.crew,raw),raw)
        for raw in ['请问一下逻辑评委','狗腿子，问问评委为什么不卖？','@逻辑评委 怎么看','想听评委本人的看法']:
            self.assertEqual(liaison.addressed(self.d.crew,raw),[self.d.crew[2]],raw)
        self.assertIsNone(self.d.w._liaison(('me', True),'问问评委'))
        self.assertIsNone(self.d.w._liaison(('other', False),'问问评委'))
        self.assertFalse(self.calls)

    def test_busy_no_queue_no_interruption(self):
        lock = SimpleNamespace(flow=self.d.f['key'],task=self.d.t['id'])
        with patch.dict(self.d.e.active, current=lock):
            self.assertIn('没有打断或排队',self.ask('帮我问问评委，主角为什么卖机器'))
            self.assertIn('暂无同版',self.ask('审核状态'))
        self.assertFalse(self.calls)

    def test_budget_pause_blocks_makers_and_unrelated_team_change_stops_early(self):
        self.d.fx.send('调整预算 Token 70')
        self.answers = self.script(1)
        self.ask('传话 继续制作')
        self.assertIn('暂停', self.ask('待审批'))
        self.assertEqual(read(self.state)['stage'],'produce')
        self.assertFalse(any(a for a,_ in self.calls))
        self.assertIn('预算', self.ask('问问评委，有什么意见'))
        self.d.fx.send('调整预算 Token 4000')
        self.d.crew[2]['name'] = '已更换'
        self.assertIn('绑定不一致',self.ask('传话 继续制作'))
        self.assertEqual(len(self.calls),3)

    def test_legacy_preview_never_accepted_even_with_right_code(self):
        folder = self.episode / '送审' / 'v4'
        folder.mkdir()
        for part in ('成片.mp4','封面.png','投稿.json'):
            (folder/part).write_bytes(b'legacy')
        with self.assertRaisesRegex(ValueError,'复核'):
            self.studio.approval('批准发布 EP001 v4 '+self.digest(folder)[0])
        self.assertFalse(self.studio.s.get('已批版本'))
        self.assertFalse(self.state.exists())

    def test_cut_replaced_while_judge_reads_cannot_be_sent(self):
        def mutate(prompt):
            (self.episode/'送审'/'v1'/'封面.png').write_bytes(b'different cover')
            return self.vote()(prompt)
        self.answers = self.script(1)+[send('m4'),self.pack,mutate]
        with patch.object(self.d.w,'_preview') as preview:
            self.ask('传话 继续制作')
            preview.assert_not_called()
        saved = read(self.state)
        self.assertEqual((saved['stage'],saved['version']),('produce','v2'))
        self.assertEqual(len(saved['history']),1)

    def test_cannot_skip_script_review_or_self_approve(self):
        self.answers = [send('m3')]
        self.ask('传话 继续制作')
        self.assertEqual([a for a,_ in self.calls],[False])
        self.assertFalse(self.state.exists())
        self.answers = self.script(1)[:2]+['通过\n[[AGP_PASS 0000000000000000]]']
        self.ask('传话 继续制作')
        self.assertEqual(read(self.state)['stage'],'script')
        self.assertFalse(any(a for a,_ in self.calls))

    def test_rework_then_review_and_detect_changed_files(self):
        (self.episode / '送审' / 'v4').mkdir()
        self.answers = self.script(1,False) + self.script(2) + [send('m3'), self.pack, self.vote()]
        with patch.object(self.d.w,'_preview',return_value=None) as preview:
            self.ask('传话 继续制作')
            s = read(self.state)
            self.assertEqual((s['stage'],s['version']),('ready','v5'))
            self.assertEqual([h['result'] for h in s['history']],['需修改','通过','通过'])
            self.assertEqual([a for a,_ in self.calls],[False]*7+[True,False])
            self.assertIn('出售原因',self.calls[3][1])
            self.assertTrue(preview.call_args.kwargs['automatic'])
        self.assertIn('均通过',self.ask('审核状态'))
        self.assertIn('请审片',self.ask('待审批'))
        self.assertIn('未重复派工',self.ask('传话 继续制作'))
        self.assertIn('请审片',self.ask('待审批'))
        path = self.episode / '送审' / 'v5'
        self.assertTrue(review.approved(self.studio, 'EP001','v5',s['code']))
        (path / '成片.mp4').write_bytes(b'changed')
        self.assertIn('变化',self.ask('审核状态'))
        with self.assertRaisesRegex(ValueError,'逻辑评委'):
            self.studio.approval('批准发布 EP001 v5 '+self.digest(path)[0])
        review._script(self.episode,s).write_text('changed')
        self.assertFalse(review.approved(self.studio,'EP001','v5',s['code']))

    def test_three_script_rejections_persist_and_do_not_consume_pending_on_chat(self):
        self.answers = sum((self.script(n,False) for n in range(3)),[])
        with patch.object(self.d.w,'_preview') as preview:
            self.ask('传话 继续制作')
            self.assertEqual(read(self.state)['stage'],'blocked')
            self.assertIn('仍未通过',self.ask('待审批'))
            self.assertIn('未重复派工',self.ask('传话 继续制作'))
            self.answers = ['我不接受。']
            self.ask('帮我问问评委，为什么不接受')
            self.assertIn('仍未通过',self.ask('待审批'))
            self.assertFalse(any(a for a,_ in self.calls))
            self.answers = self.script(4)+['暂缺材料']
            self.ask('传话 拍板 增加出售理由')
            self.assertEqual(read(self.state)['stage'],'produce')
            preview.assert_not_called()

    def test_cut_failures_do_not_reuse_package_or_trigger_preview(self):
        self.answers = self.script(1)+[send('m4'),self.pack,self.vote(False)]*3
        with patch.object(self.d.w,'_preview') as preview:
            self.ask('传话 继续制作')
            s = read(self.state)
            self.assertEqual(s['stage'],'blocked')
            self.assertEqual([h['version'] for h in s['history'][1:]],['v1','v2','v3'])
            preview.assert_not_called()
        req = wecom_media.Request('送审包','EP001','v3')
        self.assertIsNone(wecom_media.prepare(self.d.fx.config,self.root,req,automatic=True))
        with patch.object(wecom_media,'_sheet',return_value=b'img'), patch.object(wecom_media,'_video',return_value=b'mov'):
            self.assertIn('未通过',wecom_media.prepare(self.d.fx.config,self.root,req).label)

    def test_mutated_during_review_stops_before_production(self):
        def mutate(prompt):
            review._script(self.episode,read(self.state)).write_text('changed')
            return self.vote()(prompt)
        self.answers = self.script(1)[:2]+[mutate]
        self.ask('传话 继续制作')
        self.assertEqual(read(self.state)['stage'],'draft')
        self.assertFalse(any(a for a,_ in self.calls))
