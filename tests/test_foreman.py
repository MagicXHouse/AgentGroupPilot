"""Real engine and routing, simulated Codex turns and a mock private WeCom link."""
import json
import threading
from unittest import TestCase
from unittest.mock import Mock, patch

import test_studio_review
from pilot import runtimes, wecom_media, foreman
from pilot.studio import Studio, read


def consult(*names):
    return json.dumps(dict(action='consult',tasks=[
        dict(to=name,brief=f'请{name}核实七户为何同价出售，给片内证据和最小改法。') for name in names]),ensure_ascii=False)


def make(brief='按已讨论的方向补齐出售动机，先送审再制片。'):
    return json.dumps(dict(action='produce',brief=brief,ask='这次我想让总导演这样改，〈要求〉沿用〈上限〉，你看行吗？'),ensure_ascii=False)


class ForemanTest(TestCase):
    def setUp(self):
        self.fx = fx = test_studio_review.GatedStudio()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.d = d = fx.d
        self.e,self.w,self.f = d.e,d.w,d.f
        self.f['foreman'] = d.pin['node']
        self.dog = next(m for m in d.f['members'] if m['id']==d.pin['node'])
        self.dog.update(codexModel='gpt-6.3-astra',codexEffort='high')
        self.link = self.w.link
        self.link.reset_mock()
        self.fx.calls.clear()

    def say(self,text,*answers):
        self.fx.answers.extend(answers)
        before = len(self.e.jobs)
        answer = self.d.ask(text)
        self.d.drain()
        self.assertFalse(self.fx.answers)
        new = list(self.e.jobs.values())[before:]
        self.assertFalse([j['error'] for j in new if j['status']!='done'])
        return answer,new

    def spoken(self,question,response):
        before = self.link.post.call_count
        direct,rows = self.say(question,response)
        self.assertIsNone(direct)
        self.assertEqual(self.link.post.call_count,before+1)
        rows = [j for j in rows if not j.get('local')]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['officeKind'],'reply')
        self.assertEqual(rows[0]['node'],self.dog['id'])
        self.assertEqual(rows[0]['tokenAccount'],'chat')
        self.assertEqual(self.link.post.call_args.args[1],response)
        self.assertIn(question,self.fx.calls[-1][1])
        return self.fx.calls[-1][1]

    def stub_acknowledgment(self):
        # A director turn and the desk's acknowledgment can run concurrently.
        original = self.e.runner
        def answer(config,tool,cwd,writable,session,prompt,stop,track,progress):
            if foreman.REPLY in prompt:
                config['on_usage'](20)
                return '这次的改法我跟总导演交代过了，有结果我再跟你说。'
            return original(config,tool,cwd,writable,session,prompt,stop,track,progress)
        self.e.runner = answer

    def test_critic_direct_translation_then_synthesis(self):
        original = '帮我问问逻辑评委，他娘的觉得这个视频符合人的逻辑？'
        _,rows = self.say(original,consult('逻辑评委'),'第80秒没有解释为什么都找她。\n[[AGP_NEEDS_REPLY]]',
                          '老板，评委也不信。账能算通，另外七家为什么找周姐却没交代。')
        self.assertEqual([j['node'] for j in rows],[self.dog['id'],'m2',self.dog['id']])
        self.assertEqual([j['officeKind'] for j in rows],['plan','consult','report'])
        self.assertEqual(rows[0]['requestedModel'],'gpt-6.3-astra')
        self.assertEqual(rows[-1]['requestedEffort'],'high')
        self.assertNotIn('他娘的',rows[1]['text'])
        self.assertIn('片内证据',rows[1]['text'])
        self.assertIn('第80秒',self.fx.calls[-1][1])
        self.assertIn('账能算通',self.link.post.call_args.args[1])
        self.assertNotIn('第80秒',str(self.link.post.call_args_list))
        self.assertFalse(any(j.get('needsReply') or j.get('auto') for j in rows))
        self.assertFalse(any(a for a,_ in self.fx.calls))
        self.assertFalse(self.fx.state.exists())

    def test_chat_and_summary_do_not_spend_production_tokens(self):
        _,rows=self.say('找评委看看',consult('逻辑评委'),'需要改动机。','他认为动机不足。')
        self.assertEqual([j.get('tokenAccount') for j in rows],['chat',None,'chat'])
        self.assertEqual([j['tokens'] for j in rows],[20,20,20])
        self.assertEqual(Studio(self.f['studio']).spent['Token'],20)
        self.assertIn('另计 40 Token',self.spoken('预算','制作组只花了 20 个，我这边 40 个算在外面。'))
        self.assertNotIn('聊天分账',Studio(self.f['studio']).s)
        foreman.reconcile(self.e,self.f)
        self.assertEqual(Studio(self.f['studio']).spent['Token'],20)

    def test_warning_or_exhaustion_does_not_mute_chat_or_allow_production(self):
        st=Studio(self.f['studio'])
        st.meter(st.limits['Token'])
        st.pause()
        before=st.path.read_bytes()
        for q in ['很多消息都显示不全，用你的话跟我说，现在是什么情况','用你自己的话说','你听懂我的意思了吗']:
            _,rows=self.say(q,'试配还没开始，制作预算用完了。')
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['tokens'],20)
            self.assertEqual(self.link.post.call_args.args[1],'试配还没开始，制作预算用完了。')
            self.assertIn(q,self.fx.calls[-1][1])
        self.say('叫导演继续',make(),'制作额度已用完，还没开工。')
        self.assertFalse(self.w.office.offers)
        _,rows=self.say('请编剧核实一下',consult('编剧'),'没找编剧，制作还在暂停。')
        self.assertEqual([j['node'] for j in rows],[self.dog['id']]*2)
        self.assertEqual(st.path.read_bytes(),before)
        self.assertFalse(self.fx.state.exists())

    def test_missing_chat_usage_never_sets_production_warning(self):
        def no_usage(config,tool,cwd,writable,session,prompt,stop,track,progress):
            track('desk','turn-a')
            return '试配还没开始。'
        self.e.runner = no_usage
        path = Studio(self.f['studio']).path
        before = path.read_bytes()
        _,rows = self.say('现在做到哪了')
        self.assertTrue(rows[-1]['chatUsageMissing'])
        self.assertIn('部分聊天用量未返回',foreman.budget_note(self.e,self.f,Studio(self.f['studio'])))
        self.assertEqual(path.read_bytes(),before)

    def test_quick_records_do_not_relay_partial_text(self):
        with patch.object(foreman.studio_review,'status',return_value='剧本已通过，本版成片尚未送审。\n上次评审：中途截断'):
            self.spoken('审核状态','剧本过了，片子还没送审。')
        self.fx.answers.append('整段文字。'*150)
        self.d.desktop(self.d.crew[1],'')
        for query in ['工作日志','今日战报']:
            prompt = self.spoken(query,'今天编剧已经交稿了。')
            self.assertIn('编剧',prompt)
            self.assertIn('按开始时间倒序',prompt)

    def test_legacy_split_is_exact_idempotent_and_stays_paused(self):
        _,rows=self.say('请评委判断',consult('逻辑评委'),'有漏洞','评委认为有漏洞。')
        st=Studio(self.f['studio'])
        for j in rows:
            if j.pop('tokenAccount',None):
                j.pop('episode',None)
        st.meter(39)
        foreman.reconcile(self.e,self.f)
        self.assertEqual(Studio(self.f['studio']).spent['Token'],59)
        st.meter(1)
        warning = self.d.fx.send('调整预算 Token 70')
        self.assertEqual(Studio(self.f['studio']).phase,'预算待决定')
        director = self.w.office.request(self.f,self.d.pin['director'],'继续制作')
        self.e.jobs['warning'] = dict(rows[1],id='warning',node=director['node'],sid=director['sid'],
                                     memberQuestion=False,needsReply=True,tokens=0,episode='EP001',answer=warning)
        pending = self.spoken('待审批','还剩 10 个，得先处理预警。')
        self.assertIn('60 / 70',pending)
        foreman.reconcile(self.e,self.f)
        first=st.path.read_bytes()
        foreman.reconcile(self.e,self.f)
        self.assertEqual(first,st.path.read_bytes())
        budget=self.spoken('预算','还剩 50 个，预警解除了。')
        self.assertIn('另计 60 Token',budget)
        self.assertIn('预警已解除',budget)
        self.assertIn('20 / 70',self.spoken('待审批','现在只等你决定要不要继续。'))
        self.assertEqual(Studio(self.f['studio']).spent['Token'],20)
        self.assertEqual(Studio(self.f['studio']).phase,'预算待决定')
        self.assertFalse(self.fx.state.exists())
        self.say('我想按上次确认的方案继续',make())
        self.assertTrue(self.w.office.offers)
        self.assertEqual(first,st.path.read_bytes())

    def test_complete_resend_and_full_critic_response_are_private_and_quiet(self):
        reply='结论和证据。'*650+'最后一句。'
        critic='片内证据。'*720+'评委最后一句。'
        self.say('找评委看看',consult('逻辑评委'),critic,reply)
        before=len(self.fx.calls)
        for q,body in [('把刚才的回复发完整',reply),('重发上一条',reply),('给我评委原话',critic)]:
            direct,rows=self.say(q,'我把原文找出来了。')
            self.assertIsNone(direct)
            self.assertEqual(self.link.post.call_args.args[1],'我把原文找出来了。\n\n'+body)
            self.assertEqual([j['node'] for j in rows],[self.dog['id']])
        self.assertEqual(len(self.fx.calls),before+3)
        self.assertIsNone(self.w._liaison(('other',False),'给我评委原话'))
        self.assertIsNone(self.w._liaison(('me',True),'重发上一条'))

    def test_two_roles_one_conclusion_and_context_on_followup(self):
        _,rows = self.say('听一下两边的判断',consult('逻辑评委','编剧'),'有疑问。','给她一个回购承诺。','两人都觉得必须补交易理由。')
        self.assertEqual({j['node'] for j in rows[1:-1]},{'m1','m2'})
        self.assertEqual(len(rows),4)
        self.assertEqual(self.link.post.call_count,1)
        _,rows = self.say('那团队到底有没有按我说的改？','还没有，刚才只让两人分析了动机。')
        self.assertEqual(len(rows),1)
        self.assertIn('两人都觉得必须补交易理由',self.fx.calls[-1][1])
        self.assertIn('回购承诺',self.fx.calls[-1][1])
        self.assertFalse(any(a for a,_ in self.fx.calls))

    def test_member_and_report_cannot_escalate_to_actions(self):
        _,rows = self.say('让他分析下',consult('总导演'),make('继续制作'),make(),'没取得有效的分析结果。')
        self.assertFalse(self.w.office.offers)
        self.assertEqual([j['officeKind'] for j in rows],['plan','consult','report','reply'])
        self.assertFalse(self.fx.state.exists())
        self.assertFalse(any(a for a,_ in self.fx.calls))

    def test_negative_invalid_wrong_person_and_untrusted_controls(self):
        for text,bad in [('你别问人，我就想听你的',consult('编剧')),('问问逻辑评委',consult('总导演')),
                         ('他们干啥呢',consult('外部人员')),('别派活',make()),('你看呢','[[AGP_TELL]]'),
                         ('听听看',consult('编剧','编剧')),('什么意思','{"action":"publish"}'),
                         ('看图','{"action":"preview","kind":"画面","version":"../../"}')]:
            _,rows = self.say(text,bad,'我先只查原来的记录，不会找他们。')
            self.assertEqual([j['node'] for j in rows],[self.dog['id']]*2)
            self.assertEqual(self.link.post.call_args.args[1],'我先只查原来的记录，不会找他们。')
            self.assertFalse(self.w.office.offers)
            self.assertNotIn('[[AGP_',self.link.post.call_args.args[1])
        self.assertFalse(self.fx.state.exists())

    def test_natural_confirmation_bound_to_director_and_gate(self):
        self.say('按我刚说的重做',make())
        self.assertIn('总导演',self.link.post.call_args.args[1])
        self.assertFalse(self.fx.state.exists())
        self.stub_acknowledgment()
        text,rows = self.say('就这么办',*self.fx.script(1), '先说明情况','导演已让评委审过剧本，尚未交片。')
        self.assertIsNone(text)
        self.assertIn('总导演交代过了',self.link.post.call_args_list[-2].args[1])
        self.assertIn('补齐出售动机',self.fx.calls[1][1])
        self.assertEqual(rows[0]['node'],'m0')
        self.assertEqual(rows[0]['text'],'继续制作')
        self.assertEqual(read(self.fx.state)['stage'],'produce')
        self.assertEqual(rows[-1]['officeKind'],'report')
        self.assertFalse(any(a for a,_ in self.fx.calls))
        self.assertFalse(self.w.office.offers)

    def test_proposals_expire_and_never_change_limits_silently(self):
        self.say('我想把上限改成三十万','{"action":"budget","limits":"Token 30万","ask":"只调到〈上限〉，可以吗？"}')
        self.assertEqual(self.link.post.call_args.args[1],'只调到300,000 Token，可以吗？')
        self.assertEqual(Studio(self.f['studio']).limits['Token'],100000)
        self.assertIn('已调整上限',self.spoken('可以','改到三十万了，没开工。'))
        self.assertEqual(Studio(self.f['studio']).limits['Token'],300000)
        self.say('重做吧',make())
        self.d.fx.send('调整预算 Token 50万')
        self.assertIn('原确认已过期',self.spoken('好的','刚才改过上限了，我没让他们动。'))
        self.assertFalse(self.fx.state.exists())
        self.say('重拍这个',make())
        self.assertIn('已取消',self.spoken('算了','那就先搁着。'))
        self.assertFalse(self.w.office.offers)

    def test_conversational_budget_confirmation_reads_ledger_once_without_resuming(self):
        for reply in ['是的呢','可以呀']:
            self.d.fx.send('调整预算 Token 2亿')
            st = Studio(self.f['studio'])
            st.phase = '预算待决定'
            st.save()
            before = dict(st.limits)
            _,rows = self.say('我听说token额度不够了，因为我们中间换了两个员工，这样吧，再增加5000万的额度',
                '{"action":"budget","limits":"Token 2.5亿","ask":"那就把本期制作额度提高到〈上限〉，其他预算保持不变，您看行吗？"}')
            self.assertEqual(rows[0].get('offerKind'),'budget')
            self.assertEqual(Studio(self.f['studio']).limits,before)
            prompt = self.spoken(reply,'本期已调到两亿五千万，试配还没恢复。')
            self.assertIn('已调整上限',prompt)
            self.assertIn('250000000',prompt)
            self.assertIn('剩余制作Token',prompt)
            updated = Studio(self.f['studio'])
            self.assertEqual(updated.limits,dict(before,Token=250000000))
            self.assertEqual(updated.phase,'预算待决定')
            self.assertEqual(updated.spent['Token'],st.spent['Token'])
            self.assertFalse(self.w.office.offers or self.fx.state.exists())
            ledger = st.path.read_bytes()
            _,again = self.say('可以呀','额度已经是两亿五千万。')
            self.assertEqual([j['node'] for j in again],[self.dog['id']])
            self.assertIn('没有可直接确认的有效提案',self.fx.calls[-1][1])
            self.assertEqual(st.path.read_bytes(),ledger)

    def test_conditional_replies_and_questions_cannot_adjust_limits(self):
        for phrase in ['可以呀？','是的呢，不过先别改','可以，先解释一下','可以呀但改成三亿','你说可以吗','继续制作','不要调了','好像可以','好，等等']:
            with self.subTest(phrase=phrase):
                self.say('追加到三十万 Token','{"action":"budget","limits":"Token 30万","ask":"调到〈上限〉行吗？"}')
                self.say(phrase,'这次没改。')
                self.assertFalse(self.w.office.offers)
                self.assertEqual(Studio(self.f['studio']).limits['Token'],100000)
        self.assertFalse(self.fx.state.exists())

    def test_no_false_receipt_if_budget_change_rejected_locally(self):
        self.say('本期调到三十万','{"action":"budget","limits":"Token 30万","ask":"本期改到〈上限〉吗？"}')
        with patch.object(Studio,'command',return_value='本期额度调整未保存。'):
            prompt = self.spoken('可以呀','没有改成，仍然是十万。')
        self.assertIn('调额未生效',prompt)
        self.assertEqual(Studio(self.f['studio']).limits['Token'],100000)

    def test_monitor_while_member_is_working(self):
        started,release=threading.Event(),threading.Event()
        def slow(prompt):
            started.set()
            release.wait(5)
            return '评委回复了。'
        self.fx.answers=[consult('逻辑评委'),slow,'评委在核实交易背景。','汇报结果。']
        with self.e.lock:
            self.w.dispatch(self.d.dest,'找评委聊一下')
        try:
            self.assertTrue(started.wait(3))
            with self.e.lock:
                before = set(self.e.threads)
                self.w.dispatch(self.d.dest,'现在评委在干什么')
                monitor, = self.e.threads-before
            monitor.join(3)
            self.assertFalse(monitor.is_alive())
            self.assertIn('评委在核实交易背景',self.link.post.call_args.args[1])
            self.assertIn('工作中',self.fx.calls[-1][1])
        finally:
            release.set()
            self.d.drain()
        self.assertIn('汇报结果',self.link.post.call_args.args[1])

    def test_detached_link_cannot_receive_or_dispatch(self):
        def replace(prompt):
            self.w.link=Mock()
            return consult('编剧')
        _,rows = self.say('找编剧想想',replace)
        self.assertEqual(len(rows),1)
        self.link.post.assert_not_called()
        self.w.link.post.assert_not_called()
        self.assertIsNone(self.w._liaison(('other',False),'请问评委'))
        self.assertIsNone(self.w._liaison(('me',True),'请问评委'))

    def test_preview_and_help(self):
        self.assertIn('可用能力',self.spoken('帮助','你可以让我看进度，也能叫我把成片发来。'))
        with patch.object(self.w,'_preview',return_value='我找到了。') as send:
            self.say('把刚才我看的那个版本扔过来','{"action":"preview","kind":"成片","version":"v4"}','你要的是第四版，我找到了。')
            self.assertEqual(self.link.post.call_args.args[1],'你要的是第四版，我找到了。')
            self.assertEqual(send.call_args.args[2],wecom_media.Request('成片','','v4'))
        self.assertFalse(self.fx.state.exists())

    def test_copied_receipt_is_rewritten_once_without_permission_to_act(self):
        copied = 'EP001 · 制作中（已用含预留 / 上限，80% 预警）\n本期 Token 0 / 100,000'
        direct,rows = self.say('预算',copied,'【狗腿子】这期还有十万，制作组还没用。')
        self.assertIsNone(direct)
        self.link.post.assert_called_once_with(self.d.dest,'这期还有十万，制作组还没用。')
        self.assertEqual([j['officeKind'] for j in rows],['reply','reply'])
        self.assertIn('改写要求',self.fx.calls[-1][1])
        for bad in [copied,consult('编剧')]:
            _,rows = self.say('预算',copied,bad)
            self.assertEqual([j['node'] for j in rows],[self.dog['id']]*2)
            self.assertNotIn('已用含预留',self.link.post.call_args.args[1])
        self.assertFalse(self.w.office.offers)

    def test_old_controls_and_stop_speak_from_verified_receipts(self):
        self.assertIn('转达回执',self.spoken('传话 预算','本期总共十万，制作组还没花。'))
        self.assertIn('没有匹配',self.spoken('传话 回复 错编号 同意','我没找到这次要答复的事，所以没转。'))
        self.assertIn('已请求停止的协作数',self.spoken('停下制作','这会儿没人开工，可以放心。'))
        self.assertFalse(self.fx.state.exists())

    def test_read_only_answers_cannot_turn_into_commands_even_if_model_misbehaves(self):
        for text,bad in [('待审批',make()),('预算',consult('编剧')),('帮助','[[AGP_NEEDS_REPLY]]')]:
            direct,rows = self.say(text,bad)
            self.assertIsNone(direct)
            self.assertEqual([j['officeKind'] for j in rows],['reply'])
            self.assertFalse(rows[0]['needsReply'])
            self.assertNotIn('AGP_',self.link.post.call_args.args[1])
            self.assertNotIn('action',self.link.post.call_args.args[1])
        self.assertFalse(self.w.office.offers or self.fx.state.exists())

    def test_confirmation_requires_authoritative_values_and_scope(self):
        for proposal in [dict(action='produce',brief='把第四秒换成门口的镜头。',ask='我通知总导演吗？'),
                         dict(action='budget',limits='Token 20万',ask='只改成五万行吗？')]:
            _,rows = self.say('帮我改一下',json.dumps(proposal),'确认内容不完整，我还没有动。')
            self.assertEqual([j['officeKind'] for j in rows],['plan','reply'])
            self.assertFalse(self.w.office.offers)
        self.assertEqual(Studio(self.f['studio']).limits['Token'],100000)

    def test_media_receipt_only_after_delivery_and_no_template_on_errors(self):
        self.w.config['enabled'] = True
        preview = wecom_media.Preview('EP001 v5 · 内部预览',[('video',b'preview')])
        with patch.object(wecom_media,'prepare',return_value=preview):
            for error,msg,fact in [(None,'发给你的是第五版，第六版还没有成片。','预览已发出'),
                                   (RuntimeError('internal detail'),'这次没确认发出去。','预览未能确认送达')]:
                self.link.reset_mock()
                self.link.post_media.side_effect=error
                self.fx.answers.append(msg)
                with self.e.lock:
                    self.assertIsNone(self.w.dispatch(self.d.dest,'看成片'))
                    worker=self.w.preview_worker
                worker.join(4)
                self.assertFalse(worker.is_alive())
                self.d.drain()
                self.link.post_media.assert_called_once()
                self.link.post.assert_called_once_with(self.d.dest,msg)
                self.assertIn(fact,self.fx.calls[-1][1])
                self.assertNotIn('internal detail',self.fx.calls[-1][1])
                self.assertTrue(self.fx.calls[-1][1].endswith('看成片'))
        self.assertFalse(self.fx.state.exists())

    def test_consecutive_messages_keep_original_question_and_order(self):
        started, release = threading.Event(), threading.Event()
        def wait(prompt):
            started.set()
            release.wait(4)
            return '还没有送审。'
        answers = ['还没有送审。','现在还剩十万。','导演没有在等你回话。']
        self.fx.answers=[wait,*answers[1:]]
        try:
            with self.e.lock:
                self.assertIsNone(self.w.dispatch(self.d.dest,'审核状态'))
            self.assertTrue(started.wait(3))
            with self.e.lock:
                for q in ['预算','待审批']:
                    self.assertIsNone(self.w.dispatch(self.d.dest,q))
            self.link.post.assert_not_called()
        finally:
            release.set()
            self.d.drain()
        self.assertEqual([call.args[1] for call in self.link.post.call_args_list],answers)
        self.assertEqual([p.splitlines()[-1] for _,p in self.fx.calls],['审核状态','预算','待审批'])

    def test_desktop_short_queries_are_also_natural_and_private(self):
        self.fx.answers=['可以先查查上次分镜是谁改的。']
        with self.e.lock:
            req=self.w.office.request(self.f,self.dog['id'],'帮助',True)
            self.e.start(req,'main')
        self.d.drain()
        job=list(self.e.jobs.values())[-1]
        self.assertEqual(job['officeKind'],'reply')
        self.assertEqual(job['answer'],'可以先查查上次分镜是谁改的。')
        self.link.post.assert_not_called()

    def test_desktop_same_foreman_no_private_delivery(self):
        self.fx.answers=[consult('编剧'),'答复','编剧建议换个开头。']
        with self.e.lock:
            req=self.w.office.request(self.f,self.dog['id'],'让编剧看看',True)
            self.e.start(req,'main')
        self.d.drain()
        self.assertEqual(list(self.e.jobs.values())[-1]['answer'],'编剧建议换个开头。')
        self.link.post.assert_not_called()

    def test_records_request_does_not_contact_an_actor_on_bad_plan(self):
        _,rows=self.say('评委上次怎么说',consult('逻辑评委'),'上次要求修改。')
        self.assertEqual([j['officeKind'] for j in rows],['plan','report'])
        self.assertIn('要求修改',self.link.post.call_args.args[1])

    def test_control_text_to_director_read_only_and_no_pending_consumed(self):
        self.fx.answers = self.fx.script(1,False)+self.fx.script(2,False)+self.fx.script(3,False)
        self.fx.answers.append('导演和评委还有分歧，等你来定。')
        self.stub_acknowledgment()
        self.d.ask('传话 继续制作')
        self.d.drain()
        self.assertTrue(any(j.get('needsReply') for j in self.e.jobs.values()))
        task = json.dumps(dict(action='consult',tasks=[dict(to='总导演',brief='继续制作')]))
        _,rows=self.say('问一下导演',task,'导演答复','他认为还要修改。')
        self.assertEqual(rows[1]['studioMode'],'讨论')
        self.assertEqual(read(self.fx.state)['stage'],'blocked')
        self.assertTrue(any(j.get('needsReply') for j in self.e.jobs.values()))
        self.assertFalse(any(a for a,_ in self.fx.calls))

    def test_activity_filtered_to_current_turn_and_no_raw_arguments(self):
        peer = Mock()
        peer.call.side_effect = [dict(thread={'id':'s'}, sandbox={'type':'readOnly'}), dict(turn=dict(id='t'))]
        def event(kind, turn='t', state='started',code=0):
            return dict(method='item/'+state,params=dict(threadId='s',turnId=turn,
                        item=dict(type=kind,command='private',output='private',exitCode=code)))
        peer.events.return_value = [event('commandExecution','wrong'),event('reasoning'),
            event('fileChange'),event('commandExecution',state='completed',code=1),
            dict(method='turn/completed',params=dict(threadId='s',turn=dict(status='completed',id='t')))]
        events = []
        runtimes.codex(peer, str(self.fx.root), 'read-only', '', '', 'test', Mock(), Mock(),
                       on_activity=lambda *args:events.append(args))
        self.assertEqual(events,[('修改文件','开始'),('本地命令','失败')])
