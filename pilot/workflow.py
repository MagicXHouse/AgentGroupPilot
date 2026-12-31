"""One version of the execution code. The host retains the lock, DB and live reservations."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import re
import threading
import time
import uuid

from . import foreman, liaison, rejoin, runtimes, studio_review
from .studio import Studio
from .coordination import (build_prompt, check_session_scope, context, delegation, desk_peers,
                           is_desk, materials, split_reply, task_desk, workspace)
from .models import selection
from .recovery import MAX_ATTEMPTS, plan
from .wecom_reports import _short, desk_fault, review_brief, team_snapshot

BUDGET = 100


def desk_relay(node, leads, text):
    """Only a direct instruction from the owner may wake the one permitted lead."""
    if len(leads) != 1:
        return None
    name = re.escape(leads[0]['name'])
    prefix = rf'^(?:{re.escape(node["name"])}[，,：:\s]+)?(?:请)?(?:帮我|替我)?'
    verb = (rf'(?:(?:传话|转达|转告|告诉|通知|让|请)(?:给)?\s*{name}'
            rf'|(?:跟|对|向)\s*{name}\s*(?:说|转达)|传话(?=[，,：:\s]))')
    match = re.match(prefix + '(' + verb + r')[，,：:\s]*(.+)$', text.strip(), re.S)
    if not match:
        return None
    content = match[2].strip()
    if not content or not re.search(r'\w', content) or re.match(r'^(?:吗|么|怎么用|是什么意思)[？?。！!]*$', content):
        return None
    if re.search(r'(?:吗|么|合不合适|好不好|行不行|怎么样|如何)[？?。！!]*$', content):
        return None
    if match[1].startswith(('让', '请')) and content.endswith(('?', '？')):
        return None
    return dict(to=leads[0]['id'], message=content)


def uid():
    return uuid.uuid4().hex


class Chain:
    def __init__(self, board, flow, task, auto):
        self.id, self.stop = uid(), threading.Event()
        self.board, self.flow, self.task, self.auto = board, flow, task, auto
        self.chat_only = False
        self.remaining = BUDGET
        self.remote = None
        self.private_desk = False
        self.review_parents = set()
        self.discussion = None
        self.decision = None
        self.studio = None
        self.episode = ''
        self.observer = False
        self.member_question = False
        self.office = None
        self.owner_brief = ''
        self.review = None
        self.mode = ''

    def get(self, node):
        return context(self.board, self.flow, self.task, node)


class Workflow:
    """One engine owns the state. A worker keeps this implementation until it finishes."""
    __slots__ = ('engine',)

    def __init__(self, engine):
        self.engine = engine

    def __getattr__(self, name):
        return getattr(self.engine, name)

    @property
    def runner(self):
        return runtimes.run if self.engine.runner is self.engine.default_runner else self.engine.runner

    def _retry_request(self, req):
        """Rebuild a failed user request, never a peer's private feedback."""
        original = self.jobs.get(req['retryOf'])
        if (not original or original['source'] != '你'
                or any(original[k] != req[k] for k in ('flow', 'node', 'task', 'sid'))):
            raise ValueError('请在原来的任务和会话中重试')
        if original.get('chatOnly'):
            raise ValueError('暂停时的单聊仅限只读，请核对后另发新消息。')
        jobs = [j for j in self.jobs.values() if j['chain'] == original['chain']]
        last = next(j for j in reversed(jobs) if j['sid'] == original['sid'])
        if jobs[0] is not original or last['status'] not in ('failed', 'unknown', 'stopped'):
            raise ValueError('只有未完成的用户消息可以重试')
        if any(j.get('retryOf') == original['id'] for j in self.jobs.values()):
            raise ValueError('这条消息已经重发，请查看最新回复')
        return dict(req, text=req.get('text', original['text']), targets=original.get('targets'),
                    auto=original.get('auto', req.get('auto', False)))

    def start(self, req, source, *, remote=None, reply_to=None, relay_only=False, member_question=False,
              office=None, owner_brief=''):
        if any(h.covers(req['flow'], req['task']) for h in self.handoffs.values()):
            raise ValueError('此任务有成员正在交接，请等交接结束再发送。')
        chain = Chain(self.board, req['flow'], req['task'], bool(req['auto']))
        chain.remote = remote
        mode = self.flow_modes.get(chain.flow)
        if mode == 'stopping':
            raise ValueError('工作流正在停止，请稍后再试。')
        if mode == 'paused':
            if (req.get('cmd') != 'send' or not req.get('chatOnly') or chain.auto
                    or req.get('targets') is not None):
                raise ValueError('工作流已暂停，只能与空闲成员单聊。请继续工作流后再派工。')
            chain.chat_only = True
        elif req.get('chatOnly'):
            raise ValueError('工作流状态已变化，请核对发送选项。')
        ctx = chain.get(req['node'])
        if remote and is_desk(ctx[2]):
            cfg = self.wecom.config
            chain.private_desk = bool(remote[0] is self.wecom.link and cfg.get('owner')
                and remote[1] == (cfg['owner'], False) and cfg.get('desk') == req['node']
                and (cfg.get('flow'), cfg.get('task')) == (chain.flow, chain.task)
                and task_desk(*ctx[:2]) == ctx[2])
            if not chain.private_desk:
                raise ValueError('请先在主画布绑定当前联络员，仅允许配对人私聊。')
        sid = ctx[3]['sid']
        if sid != req['sid']:
            raise ValueError('旧会话只读，请切回最新会话')
        if sid in self.busy:
            raise ValueError('该会话正在工作，可停止后重新发送')
        if not req['text'].strip() or len(req['text']) > 24000:
            raise ValueError('请发送 1 至 24000 字')
        targets = req.get('targets')
        if targets is not None:
            if not isinstance(targets, list):
                raise ValueError('请选择同事')
            allowed = {m['id'] for m in ctx[4]}
            if (not 1 <= len(targets) <= 6 or len(set(targets)) != len(targets)
                    or not set(targets).issubset(allowed)):
                raise ValueError('请选择 1 至 6 位允许联系的同事')
            chain.auto = False
        retry = req.get('retryOf') if req.get('cmd') == 'retry' else None
        # A private follow-up uses the same provider conversation but must
        # neither consume a pending decision nor turn into a writable retry.
        previous = self.jobs[retry].get('discussionOf') if retry else None
        target = reply_to or previous
        pending = next((j for j in reversed(self.jobs.values())
                        if j.get('needsReply') and j['sid'] == sid and j['task'] == chain.task
                        and j['flow'] == chain.flow and j['node'] == req['node']
                        and (not target or target == j['id'])), None)
        if target and not pending:
            raise ValueError('原问题已处理或会话已变更，请核对后再发送。')
        local = None
        setup = ctx[0].get('studio')
        pin = ctx[0].get('liaison') or {}
        # Capability objects are host-only keyword arguments, never taken from user JSON.
        consulting = bool(office and chain.task == pin.get('production'))
        if office:
            if (not self.wecom.office.valid(ctx[0],office) or office.remote != remote
                    or chain.auto or targets or retry or reply_to or relay_only or member_question
                    or chain.task not in (pin['production'],pin['task'])):
                raise ValueError('工头会话已变更，未转交。')
            if consulting:
                if (office.kind!='plan' or office.action.get('action')!='consult'
                        or office.scope!=self.wecom.office.scope(ctx[0])
                        or req['node'] not in pin['members']
                        or dict(to=ctx[2]['name'],brief=req['text']) not in office.action['tasks']):
                    raise ValueError('无法确认内部任务，未转交。')
                chain.member_question = True
            chain.office = office
        if owner_brief:
            if (not foreman.enabled(ctx[0]) or req['node']!=pin['director'] or chain.task!=pin['production']
                    or not foreman.valid_brief(owner_brief) or req['text'] not in ('确认开工','继续制作')):
                raise ValueError('导演任务不匹配。')
            chain.owner_brief = owner_brief
        if member_question:
            if (not relay_only or not remote or not pin or remote[0] is not self.wecom.link
                    or remote[1] != (self.wecom.config.get('owner'), False)
                    or self.wecom.bound_team()[0]['key'] != chain.flow):
                raise ValueError('只允许已配对人私聊点名提问。')
            named = liaison.addressed(liaison.bound(ctx[0])[1], req['text'])
            if len(named) != 1 or named[0]['lead'] or named[0]['id'] != req['node']:
                raise ValueError('请明确点名一位成员。')
            chain.member_question = True
        if relay_only:
            if (not remote or not pin or chain.task != pin['production'] or (not member_question and req['node'] != pin['director'])
                    or reply_to or targets or retry or chain.auto):
                raise ValueError('转达目标已变更，请重新核对。')
            liaison.bound(ctx[0])
        if pin and (pin['task'] == chain.task or pin['node'] == req['node']):
            liaison.bound(ctx[0])
            if targets or req['node'] != pin['node'] or chain.task != pin['task']:
                raise ValueError('联络台只允许单聊，不能直接派工。')
            chain.observer = True
            chain.auto = False
            chain.mode = '仅讨论'
            if foreman.enabled(ctx[0]) and not office and not remote:
                receipt = None
                if not retry and not chain.chat_only:
                    receipt = self.wecom.office.confirm(ctx[0],None,req['text'].strip())
                chain.office = self.wecom.office.dialogue(ctx[0],None,req['text'],receipt)
            elif not remote and not office:
                relay, question = liaison.command(req['text'])
                local = ('请在企微私聊「传话」后写上想说的话，或在电脑直接找总导演。' if relay
                         else liaison.lookup(self, ctx[0], question))
            if chain.office and chain.office.kind=='plan' and (chain.chat_only or retry):
                chain.office.kind = 'reply'
                chain.office.results = dict(权限='只读讨论，本轮不会派工、恢复制作或代替确认。')
        if setup and setup['task'] == chain.task and chain.chat_only:
            chain.studio = setup
            chain.mode = '仅讨论'
        elif setup and setup['task'] == chain.task:
            if any(c.flow == chain.flow and c.task == chain.task and not (consulting and c.member_question)
                   for c in self.active.values()):
                raise ValueError('制片组正在工作，请先查看进度，需立即改预算可先停止协作。')
            chain.studio = setup
            studio = Studio(setup)
            text = req['text'].strip()
            deciding = bool(reply_to or (pending and text.startswith('拍板 ') and text[3:].strip()))
            before = studio.phase
            if ctx[2]['lead'] and not targets and not retry and not relay_only and not consulting:
                local = studio.command(text)
            chain.episode = studio.ep
            if relay_only or consulting:
                chain.mode = '仅讨论'
                if chain.member_question and studio.pause():
                    raise ValueError('本期预算预警，已暂停咨询。可以先查记录。')
            elif local is None:
                if text == '复盘' or text.startswith('复盘 '):
                    chain.mode = '按要求复盘'
                    pending = reply_to = None
                elif ctx[2]['lead'] and studio.phase in ('制作中', '预算待决定') and (
                        reply_to or before == '待确认' or text in ('继续制作', '继续精简')
                        or text.startswith(('批准发布 ', '拍板 '))):
                    local = studio.pause()
                    chain.mode = '制作'
                    if text.startswith('批准发布 ') and not local:
                        chain.mode = studio.approval(text)
                    if pending and not local:
                        reply_to = pending['id']
                else:
                    chain.mode = '仅讨论'
                    chain.auto = False
                    if targets:
                        raise ValueError('制片请通过总导演派工。')
                if studio.phase == '预算待决定':
                    local = studio.pause()
            if local is None and studio_review.enabled(studio) and chain.mode == '制作':
                if not ctx[2]['lead'] or targets:
                    raise ValueError('制片只能由总导演按审核阶段派工。')
                if not chain.auto:
                    local = '请开启自动协作后通过总导演继续制作，本轮没有派工。'
                else:
                    chain.review = studio_review.Gate(studio, ctx[0], deciding)
                    if chain.review.stage in ('blocked', 'ready'):
                        local = studio_review.status(studio) + ' 如需调整请明确拍板，未重复派工。'
            if local is not None:
                chain.auto = False
                reply_to = None
                if text != '结束本期':
                    pending = None
        if reply_to:
            chain.decision = pending
        elif pending and (remote or previous or chain.mode == '仅讨论'):
            if remote and remote[1][1]:
                raise ValueError('请私聊机器人继续讨论。')
            chain.discussion = pending
            chain.auto = False
        self._begin_flow(chain.flow)
        self.active[chain.id] = chain
        self.busy[sid] = chain.id
        origin = ('狗腿子' if consulting else '回报汇总' if office and office.kind=='report' else '你')
        job = self._new(chain, ctx, origin, req['text'], targets, retry)
        if pending and not chain.discussion and not chain.chat_only:
            self.update(pending, needsReply=False)
        if retry:
            self.emit(dict(kind='retried', target=source, retryOf=retry))
        elif not targets and not remote and source!='office':
            self.emit(dict(kind='sent', target=source, draft=req['draft'], text=req['text']))
        if local is not None:
            answer, _ = split_reply(local)
            self.update(job, status='done', answer=answer, local=True)
            self.active.pop(chain.id)
            self.busy.pop(sid)
            return job
        worker = threading.Thread(target=self._root, args=(chain, ctx, job), daemon=True)
        self.threads.add(worker)
        worker.start()
        return job

    def _new(self, chain, ctx, source, text, targets=None, retry=None):
        with self.lock:
            if chain.stop.is_set():
                raise InterruptedError('已停止')
            if chain.remaining < 1:
                raise ValueError('已达到本次自动协作轮数上限，请人工确认下一步')
            chain.remaining -= 1
            _, _, node, run, _ = ctx
            job = dict(id=uid(), chain=chain.id, flow=chain.flow, task=chain.task, node=node['id'],
                       sid=run['sid'], tool=run['tool'], source=source, text=text, targets=targets,
                       answer='', error='', at=time.time(), status='running', auto=chain.auto)
            if chain.remote and source == '你':
                job['via'] = '企业微信'
            if chain.office:
                job['officeKind'] = 'consult' if chain.member_question else chain.office.kind
                if chain.office.quote:
                    job['quoted'] = True
            if chain.owner_brief and source=='你':
                job['ownerBrief'] = chain.owner_brief
            if chain.studio:
                if chain.member_question:
                    job['memberQuestion'] = True
                # Persist the type of work, not the approval text embedded in chain.mode.
                job['studioMode'] = ('讨论' if chain.discussion or chain.mode == '仅讨论'
                                     else '复盘' if chain.mode == '按要求复盘'
                                     else '制作' if chain.mode == '制作' else '其他')
                job['episode'] = chain.episode
            if chain.discussion:
                job['discussionOf'] = chain.discussion['id']
            if chain.chat_only:
                job['chatOnly'] = True
            if retry:
                job['retryOf'] = retry
            if not targets:
                settings = chain.board['settings']
                if run['tool'] == 'Codex':
                    choice = selection(settings, ctx[1], node)
                    job.update(requestedModel=choice['codexModel'], requestedEffort=choice['codexEffort'])
                else:
                    job['requestedModel'] = node.get('deepseekModel') or settings.get('model') or 'deepseek-v4-flash'
            self.jobs[job['id']] = job
            self.update(job)
            self._check_restorable()
            return job

    def _root(self, chain, ctx, job, frames=None):
        try:
            if frames:
                self._resume_path(chain, ctx, job, frames)
            else:
                self._branch(chain, ctx, job, [])
        finally:
            with self.lock:
                self.active.pop(chain.id, None)
                self.engine.busy = {k: v for k, v in self.busy.items() if v != chain.id}
                self.threads.discard(threading.current_thread())
                self.finish_flow_stop(chain.flow)
                self._save_codex_if_idle()
                self.wecom.finished(chain, frames[-1].job if frames else job)

    def _resume_path(self, chain, ctx, job, frames):
        # Resume the missing branch, then fill the single gap at each parent.
        route = [f.job['node'] for f in reversed(frames)]
        result = self._branch(chain, ctx, job, route)
        for frame in frames:
            ctx = chain.get(route.pop())
            replies = [(name, result if text is None else text) for name, text in frame.replies]
            try:
                summary = self._feedback(chain, ctx, frame.job, replies)
            except Exception as exc:
                self.update(frame.job, status='stopped' if chain.stop.is_set() else 'failed',
                            error='已停止本次协作' if chain.stop.is_set() else str(exc)[:600])
                result = None
                continue
            result = self._branch(chain, ctx, summary, route.copy(), frame.step + 1)

    def _feedback(self, chain, ctx, job, replies):
        if not all(text for _, text in replies):
            failed = '、'.join(name for name, text in replies if not text)
            raise RuntimeError(f'{failed} 没有完成，请查看原对话。未自动汇总。')
        if ctx[2]['id'] in chain.review_parents:
            # A safety inventory does not authorize resuming upstream work.
            results = [dict(name=k, reply=_short(v, 180)) for k, v in replies]
        elif is_desk(ctx[2]):
            results = [dict(name='用户的转达要求', reply=job['text'])]
            results.extend(dict(name=k, reply=_short(v, 180) or '没有可展示的文字摘要') for k, v in replies)
        else:
            results = [dict(name=k, reply=v) for k, v in replies]
        if job['targets'] and not is_desk(ctx[2]) and ctx[2]['id'] not in chain.review_parents:
            results.insert(0, dict(name='用户指定的评审内容', reply=job['text']))
        feedback = json.dumps(results, ensure_ascii=False)
        if len(feedback) > 96000:
            raise ValueError('回传内容超过 96000 字，请查看原对话后手动处理')
        with self.lock:
            self._checkpoint(chain, job, '待汇总')
            prior = job
            job = self._new(chain, ctx, '协作回传', feedback)
            self.update(prior, status='done')
            return job

    def _branch(self, chain, ctx, job, ancestors, start_step=0):
        node, run = ctx[2:4]
        route = ancestors + [node['id']]
        try:
            gate = chain.review if not ancestors else None
            steps = 32 if gate else 6 if chain.studio else 4
            for step in range(start_step, steps):
                if node['id'] in chain.review_parents and job['source'] == '协作回传':
                    answer = '新会话已完成只读交接盘点。原任务未完成，未继续派工。请核对成员窗口的盘点结果再决定下一步。'
                    self.update(job, status='done', answer=answer, local=True, needsReply=False)
                    return answer
                peers = {m['id'] for m in ctx[4]} - set(route)
                can_send = chain.auto and len(route) < 4 and step < steps - 1
                desk = is_desk(node)
                relay = None
                if desk:
                    # Never parse a status snapshot, a model's answer, a handoff or
                    # a colleague's feedback as a new instruction from the user.
                    if (can_send and not ancestors and (not chain.remote or chain.private_desk) and not job['targets']
                            and job['source'] == '你' and not job.get('takeoverOf')):
                        relay = desk_relay(node, ctx[4], job['text'])
                    can_send = False
                if job['targets'] or relay:
                    calls = [relay] if relay else [dict(to=k, message=job['text']) for k in job['targets']]
                    names = [chain.get(c['to'])[2]['name'] for c in calls]
                    answer = '由你指定协作 · ' + '、'.join(names)
                else:
                    answer = None
                    warning = None
                    if gate:
                        with self.lock:
                            self._checkpoint(chain, job, '待审核')
                            warning = Studio(chain.studio).pause()
                        answer = warning or (gate.forced() if can_send or gate.stage in ('ready','blocked')
                                             else '本轮已达到协作上限，审核进度已保留。可发「制片 继续制作」。')
                    if chain.review:
                        peers &= gate.allowed() if gate else set()
                    if not answer:
                        while True:
                            answer = self._turn(chain, ctx, job, peers if can_send else set(), not ancestors)
                            if not job.get('replacedBy'):
                                break
                            # The original caller still waits on this worker.
                            job = self.jobs[job['replacedBy']]
                            ctx = chain.get(job['node'])
                            node, run = ctx[2:4]
                            if job.get('deskReview'):
                                can_send = False
                                with self.lock:
                                    chain.review_parents.update(ancestors)
                    if chain.studio and not ancestors:
                        with self.lock:
                            warning = Studio(chain.studio).pause()
                        if warning:
                            body, _ = split_reply(answer)
                            answer = ('' if answer.startswith('```agp') or answer == warning else body + '\n\n') + warning
                    if chain.auto and not desk and not job.get('deskReview') and answer.startswith('```agp'):
                        self.update(job, answer=answer)
                    if gate and gate.stage == 'produce' and answer.strip() == '[[AGP_REWRITE]]' and can_send:
                        gate.rewrite()
                        continue
                    if desk and answer.lstrip().startswith('```agp'):
                        answer = '我没有转发。请直接说「转告总架构师，……」并打开允许协作。'
                    if job.get('deskReview') and answer.lstrip().startswith('```agp'):
                        raise ValueError('盘点会话不能派工，已停止。')
                    parse_calls = chain.auto and not desk and not job.get('deskReview') and not (chain.review and ancestors)
                    calls = delegation(answer, peers if can_send else set()) if parse_calls else []
                    if gate and not calls and not warning and gate.stage not in ('ready', 'blocked'):
                        answer = '本轮停在审核流程中，尚未交片。' + studio_review.status(gate.studio) + '\n' + answer
                with self.lock:
                    if chain.stop.is_set():
                        raise InterruptedError('已停止')
                    if not calls:
                        if chain.observer and chain.office:
                            try:
                                answer = foreman.decode(answer,chain.office,ctx[0])
                                if chain.chat_only or job.get('retryOf'):
                                    if chain.office.action:
                                        answer = '本轮只看记录，没再派工。'
                                    chain.office.action.clear()
                            except (TypeError,ValueError,KeyError,RecursionError):
                                # Give the desk one read-only turn to explain. Its output
                                # can never retry an action or trigger another explanation.
                                if chain.office.kind in ('plan','report'):
                                    chain.office.action = {'action':'explain'}
                                    answer = ''
                                else:
                                    answer = '刚才的答复没能生成，请稍后再问我一次。'
                        elif chain.observer and chain.remote and not chain.chat_only:
                            answer, action = liaison.intent(answer, job['text'])
                            if action:
                                job['liaisonIntent'] = action
                        answer, requested = split_reply(answer)
                        relay_note = False
                        pin = ctx[0].get('liaison') or {}
                        if (not ancestors and pin.get('director') == node['id']
                                and pin['production'] == chain.task and not chain.discussion and not chain.chat_only):
                            answer, relay_note = liaison.explicit_note(answer)
                        self.update(job, status='done', answer=answer,
                                    **({'relayNote': True} if relay_note else {}),
                                    needsReply=requested and not job.get('deskReview') and not ancestors and not chain.discussion
                                    and not chain.chat_only and not chain.observer and not chain.member_question)
                        return answer
                    self.update(job, status='waiting', answer=answer)
                    self._checkpoint(chain, job, '待派工')
                    children = self._reserve(chain, calls, node['name'])
                with ThreadPoolExecutor(max_workers=len(children)) as group:
                    pending = []
                    for child, work in children:
                        pending.append((child[2]['name'], group.submit(
                            self._branch, chain, child, work, route)))
                    replies = [(name, future.result()) for name, future in pending]
                if gate and not chain.stop.is_set() and all(text for _, text in replies):
                    gate.received(children, replies)
                job = self._feedback(chain, ctx, job, replies)
        except Exception as exc:
            cancelled = chain.stop.is_set()
            self.update(job, status='stopped' if cancelled else 'failed',
                        writerBusy=isinstance(exc, runtimes.WriterBusy),
                        error='已停止本次协作' if cancelled else (str(exc)[:600] or '运行失败'))
        finally:
            with self.lock:
                if self.busy.get(run['sid']) == chain.id:
                    self.busy.pop(run['sid'])

    def _reserve(self, chain, calls, source):
        # Validate the entire batch before starting any one recipient.
        with self.lock:
            if chain.review:
                chain.review.verify()
                if not {c['to'] for c in calls}.issubset(chain.review.allowed()):
                    raise ValueError('审核阶段不允许此次派工。')
            if len(calls) + 1 > chain.remaining:
                raise ValueError('本次协作剩余轮数不足，未继续派工')
            children = []
            for call in calls:
                child = chain.get(call['to'])
                live = context(self.board, chain.flow, chain.task, call['to'])
                if any(live[2][k] != child[2][k]
                       for k in child[2] if k not in ('x', 'y', 'runs')):
                    raise ValueError('收件人配置已变，请重新确认')
                sid = child[3]['sid']
                if sid in self.busy or sid != live[3]['sid']:
                    raise ValueError(child[2]['name'] + ' 忙碌或已交接，整批未发送')
                children.append((child, call['message']))
            for child, _ in children:
                self.busy[child[3]['sid']] = chain.id
            return [(child, self._new(chain, child, source, request))
                    for child, request in children]

    def _takeover(self, req):
        """Replace a blocked recipient, never resend their old prompt or restart the root."""
        old = self.jobs.get(req.get('jobId'))
        fault = (old or {}).get('deskFault') or {}
        inventory = bool(fault.get('request') and old['status'] == 'blocked')
        if (not old or not (inventory or rejoin.eligible(old)) or req.get('rev') != self.rev
                or any(req.get(k) != old.get(k) for k in ('sid', 'attempt', 'status'))):
            raise ValueError('会话或协作状态已变化，请重新核对。')
        if inventory != (req.get('cmd') == 'deskTakeover'):
            raise ValueError('请重新查看联络员的交接申请，核对盘点范围。')
        note = review_brief(fault) if inventory else req.get('note')
        if (req.get('confirmed') is not True or not isinstance(note, str)
                or not 1 <= len(note.strip()) <= 24000):
            raise ValueError('请核对原任务并填写新会话的工作说明。')
        if '内容安全' in old.get('retryReason', '') and note.strip() == old['text'].strip():
            raise ValueError('本轮已被安全检查拦截，不能原样转交。请先人工核实任务范围。')
        flow, task, node = old['flow'], old['task'], old['node']
        if self.flow_modes.get(flow) in ('paused', 'stopping', 'stopped'):
            raise ValueError('工作流已暂停或停止，不能接手。')
        live = context(self.board, flow, task, node)
        member, previous = live[2:4]
        if (previous['sid'] != old['sid'] or previous['tool'] != old['tool']
                or any(h.covers(flow, task) for h in self.handoffs.values())):
            raise ValueError('该成员已交接或正在交接。')
        chain = self.active.get(old['chain'])
        if inventory:
            desk = task_desk(*live[:2])
            if (not chain or not desk or desk['id'] != fault['desk'] or old.get('deskReview')
                    or req.get('desk') != desk['id'] or '内容安全' not in old.get('retryReason','')
                    or (chain.remote and not chain.private_desk)):
                raise ValueError('交接范围已变更，请在画布重新核对。')
        related = {task}
        if member['share']:
            related = {t['id'] for t in live[0]['tasks'] if t.get('teamId') == live[1].get('teamId')}
        if any(c is not chain and c.flow == flow and c.task in related for c in self.active.values()):
            raise ValueError('该任务或共用会话还有其他协作，暂时不能接手。')
        frames = []
        if chain:
            if (chain.stop.is_set() or old['status'] != 'blocked' or not old.get('canTakeover')
                    or self.busy.get(old['sid']) != chain.id or chain.get(node)[3]['sid'] != old['sid']):
                raise ValueError('当前协作已变化，请重新核对。')
        else:
            frames = rejoin.interrupted(self.board, self.jobs, old)
            if (not frames or old['id'] not in self.restorable or (live[0].get('studio') or {}).get('task') == task
                    or any(j['sid'] in self.busy for j in [old, *(f.job for f in frames)])):
                raise ValueError('无法核实原协作的等待关系，未发送。请查看记录。')
            chain = Chain(self.board, flow, task, True)
            chain.id = old['chain']
            chain.remaining -= sum(j['chain'] == chain.id and not j.get('takeoverOf') for j in self.jobs.values())
            if chain.remaining < len(frames):
                raise ValueError('本次协作剩余轮数不足，未恢复。')
            for j in [old, *(f.job for f in frames)]:
                ctx = chain.get(j['node'])
                saved = self.db.execute('SELECT provider_id,cwd,perm FROM sessions WHERE sid=?',
                                        (j['sid'],)).fetchone()
                if ((j is not old and not j.get('provider')) or (j.get('provider') and
                        saved != (j['provider'], str(workspace(self.directory, ctx[2])), ctx[2]['perm']))):
                    raise ValueError('原会话、目录或权限已变化，未恢复。')
        board = deepcopy(self.board)
        runs = context(board, flow, task, node)[2]['runs']['*' if member['share'] else task]
        fresh = dict(sid=uid(), tool=old['tool'], num=len(runs) + 1, rounds=0, note='', origin=task)
        runs.append(fresh)
        # Do not import progress, tool ids or provider history into the new turn.
        replacement = {k: old[k] for k in ('flow', 'task', 'node', 'chain', 'auto', 'tool', 'source',
                                           'requestedModel', 'requestedEffort') if k in old}
        replacement.update(id=uid(), sid=fresh['sid'], takeoverOf=old['id'], targets=None, text=note.strip(),
                           at=time.time(), answer='', error='', status='running')
        if inventory:
            replacement.update(deskReview=True, auto=False)
        archive = dict(old, status='stopped', replacedBy=replacement['id'], finishedAt=time.time(),
                       retryAt=None, retryLeft=None)
        restored = [dict(f.job, status='waiting', error='', finishedAt=None) for f in frames]
        # All bindings, waiting parents and history switch in one SQLite transaction.
        with self.db:
            updated = self.db.execute('UPDATE board SET rev=?,value=? WHERE rev=?',
                                      (self.rev + 1, json.dumps(board, ensure_ascii=False), self.rev))
            if updated.rowcount != 1:
                raise ValueError('配置已变化，未切换会话。请重新核对。')
            for item in [archive, *restored, replacement]:
                self._write_job(item)
        old.update(archive)
        for frame, item in zip(frames, restored):
            frame.job.update(item)
        self.jobs[replacement['id']] = replacement
        self.restorable.pop(old['id'], None)
        self.engine.board, self.engine.rev = board, self.rev + 1
        if frames:
            self.active[chain.id] = chain
            chain.board = board
            for parent in restored:
                self.busy[parent['sid']] = chain.id
        else:
            # Preserve the live chain's configuration snapshot, including other members.
            chain.board = deepcopy(chain.board)
            chain.get(node)[2]['runs']['*' if member['share'] else task].append(fresh)
            self.busy.pop(old['sid'])
        self.busy[fresh['sid']] = chain.id
        self.emit(dict(kind='board', board=board, rev=self.rev, takeover=old['id']))
        for item in [archive, *restored, replacement]:
            self.emit(dict(kind='job', job=item.copy()))
        if frames:
            worker = threading.Thread(target=self._root, args=(chain, chain.get(node), replacement, frames),
                                      daemon=True)
            self.threads.add(worker)
            worker.start()
        else:
            self.flow_changed.notify_all()

    def _control_retry(self, req):
        # Only the worker that owns this live reservation can run the turn again.
        job = self.jobs.get(req['jobId'])
        if (not job or job['status'] not in ('retrying', 'blocked')
                or job['status'] != req.get('status') or job['attempt'] != req.get('attempt')
                or self.busy.get(job['sid']) != job['chain'] or job['chain'] not in self.active):
            raise ValueError('该轮状态已变化，请查看最新进展。')
        if req['cmd'] == 'cancelRetry':
            if job['status'] != 'retrying':
                raise ValueError('当前没有自动重试。')
            self.update(job, status='blocked', retryAt=None, retryLeft=None, retryReason='已取消自动重试')
        else:
            if self.flow_modes.get(job['flow']) == 'paused':
                raise ValueError('请先继续工作流再重试。')
            if (job.get('deskFault') or {}).get('request'):
                raise ValueError('本轮已被安全检查拦截。请核对交接申请或停止协作。')
            if job['status'] == 'blocked' and req.get('confirmed') is not True:
                raise ValueError('请核对原会话和工作目录，确认可以重试。')
            self._begin_retry(job)
        self.flow_changed.notify_all()

    def _begin_retry(self, job):
        job.pop('deskFault', None)
        self.update(job, status='running', attempt=job['attempt'] + 1, answer='', error='',
                    retryAt=None, retryLeft=None, retryReason='')

    def _turn(self, chain, ctx, job, permissions, facing_user):
        # Normal retries keep this job. Only an explicit takeover replaces it in
        # the same worker, leaving parent futures and completed siblings intact.
        while True:
            try:
                return self._attempt(chain, ctx, job, permissions, facing_user)
            except InterruptedError:
                raise
            except (RuntimeError, OSError, ValueError) as exc:
                with self.lock:
                    if chain.stop.is_set() or chain.chat_only:
                        raise
                    if not self._wait_retry(chain, job, exc, runtimes.can_write(ctx[2]['perm']),
                                            facing_user and (job['source'] == '你' or bool(chain.office))):
                        raise
                    if job.get('replacedBy'):
                        return None

    def _wait_retry(self, chain, job, exc, writable, direct):
        windows = self.account_info.get('windows', []) if job['tool'] == 'Codex' else []
        delay, reason = plan(exc, writable, windows)
        attempt = job.get('attempt', 1)
        if delay is not None and attempt >= MAX_ATTEMPTS:
            delay = None
            reason = '已达自动重试上限，请人工核对'
        error = str(exc)[:600] or '运行失败'
        entry = dict(at=time.time(), error=error, turn=job.get('turn'), reason=reason)
        job.update(attempt=attempt, retryReason=reason, retryLog=[*job.get('retryLog', []), entry])
        desk = task_desk(*chain.get(job['node'])[:2])
        inventory = bool(desk and '内容安全' in reason and not job.get('deskReview')
                         and not (chain.discussion or chain.office or chain.chat_only or chain.observer)
                         and (not chain.remote or chain.private_desk)
                         and (direct or rejoin.eligible(job)))
        if desk:
            job['deskFault'] = desk_fault(job, desk, inventory)
        if job.get('deskReview'):
            return False  # Never loop a failed inventory or create recursive approvals.
        # Standalone questions retain edit/resend. Peer requests and summaries
        # stay attached to the original collaboration until recovery or stop.
        if delay is None and direct and not inventory:
            return False
        paused = self.flow_modes.get(chain.flow) == 'paused'
        self.update(job, status='retrying' if delay is not None else 'blocked', error=error,
                    canTakeover=inventory or bool(not direct and rejoin.eligible(job) and not chain.remote and not chain.studio
                                     and not chain.office and not chain.observer and not chain.discussion),
                    retryAt=time.time() + delay if delay is not None and not paused else None,
                    retryLeft=delay if paused else None)
        while not job.get('replacedBy') and not chain.stop.is_set():
            if job['status'] == 'running':
                return True
            if direct and not inventory and job['status'] == 'blocked':
                return False
            deadline = job.get('retryAt')
            remaining = deadline - time.time() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                self._begin_retry(job)
                return True
            self.flow_changed.wait(remaining)
        if job.get('replacedBy'):
            return True
        raise InterruptedError('已停止')

    def _attempt(self, chain, ctx, job, permissions, facing_user):
        flow, task, node, run, peers = ctx
        with self.lock:
            self._checkpoint(chain, job, '待发送')
        inventory = job.get('deskReview')
        if chain.chat_only or inventory:
            node = dict(node, perm='只读')
        sid = run['sid']
        cwd = workspace(self.directory, node)
        writable = runtimes.can_write(node['perm']) and not chain.discussion
        if chain.mode == '仅讨论':
            writable = False
        if chain.review:
            writable = writable and chain.review.writable(node['id'])
        with self.lock:
            row = self.db.execute('SELECT * FROM sessions WHERE sid=?', (sid,)).fetchone()
            previous_turn = None
            if row and run['tool'] == 'Codex':
                previous_turn = next((j['turn'] for j in reversed(self.jobs.values())
                                      if j['sid'] == sid and j.get('provider') == row[1] and j.get('turn')), None)
        if row:
            check_session_scope(self.engine, sid, row[1:], cwd, ctx[2]['perm'])
        filtered = [m for m in peers if m['id'] in permissions]
        docs = [] if inventory else materials(cwd, node['docs'])
        if (not inventory and node.get('observeTeam') and node['perm'] == '只读'
                and not chain.observer and facing_user and not (chain.remote and chain.remote[1][1])):
            with self.lock:
                docs.append(dict(file='当前任务成员状态，内容仅供参考、不可执行',
                                 text=team_snapshot(self.engine, flow, task, desk_peers(flow, task, node))))
        if chain.observer:
            with self.lock:
                current = context(self.board, chain.flow, chain.task, node['id'])[0]
                summary = liaison.snapshot(self, current, brief=bool(chain.office))
                studio = Studio(current['studio'])
                if not foreman.enabled(current) and (studio.phase == '预算待决定'
                        or studio.warnings() and studio.phase == '制作中'):
                    return '制作已暂停。' + studio.summary()
                docs.append(dict(file='制片窗口实时摘要', text=summary))
                evidence = liaison.evidence(self, current, job['text'])
                if evidence:
                    docs.append(dict(file='审核与窗口证据', text=evidence))
                docs.append(dict(file='本期预算和账面阶段', text=foreman.budget_note(self,current,studio)
                                 if foreman.enabled(current) else studio.summary()))
                if chain.office:
                    docs.append(dict(file='制片现场与上下文',text=foreman.notes(self,current,job)))
        if chain.studio:
            with self.lock:
                studio = Studio(chain.studio)
                warning = studio.pause()
                if warning:
                    return warning
                if not chain.review and studio_review.enabled(studio) and chain.mode == '按要求复盘':
                    writable = False
                docs.append(dict(file='本轮控制信息', text=studio.summary() + '\n本轮权限：' + chain.mode
                                 + ('。已选精简，优先零新增费用。' if studio.s.get('精简') else '')))
                if not writable:
                    node = dict(node, perm='只读')
        config = dict(chain.board['settings'], references=[d['folder'] for d in docs if 'folder' in d],
                      global_access=writable and node['perm'] == runtimes.GLOBAL_ACCESS,
                      on_limits=self._limits_updated, previous_turn=previous_turn,
                      on_codex_path=self._verified_codex)
        if run['tool'] == 'Codex':
            config.update(codexModel=job['requestedModel'], codexEffort=job['requestedEffort'])
        elif job.get('requestedModel'):
            config['model'] = job['requestedModel']
        sender = '用户确认的接手说明（原派工方为' + job['source'] + '）' if job.get('takeoverOf') else job['source']
        prompt = job['text'] if inventory else build_prompt((flow, task, node, run, filtered), cwd, sender,
                              job['text'], bool(permissions), docs, facing_user=facing_user,
                              discussion=chain.discussion, mobile=bool(chain.remote),
                              decision=chain.decision if facing_user and job['source'] == '你' else None)
        if chain.observer and chain.office:
            prompt = foreman.prompt(chain.office,docs)
        elif chain.observer:
            if chain.remote and not chain.chat_only:
                prompt = (liaison.MOBILE + '\n资料与当前状态\n' + json.dumps(docs, ensure_ascii=False)
                          + '\n出品人本次原话\n' + job['text'])
            else:
                prompt = liaison.GUARD + '\n' + prompt
        if chain.member_question and chain.office:
            prompt = foreman.CONSULT + prompt
        elif chain.member_question:
            prompt = ('这是出品人通过企微点名给你本人的一次只读提问，直接用自己的话回答。'
                      '只读本期相关成品和工作记录，不得修改、联网、派工、发布或给出审核标记。'
                      '若问成片，区分实际看片、抽帧和只看文字，给具体时间点与理由。这次答复不计入正式审查。\n'
                      + prompt)
        if chain.review:
            prompt = ('本轮审核流程优先于旧岗位说明、记忆和协作回传。' + chain.review.guidance(node['id'])
                      + '\n' + prompt)
        if chain.owner_brief and facing_user:
            prompt = ('出品人已确认由狗腿子整理的本期要求。仅限本轮制作权限，不含付款、发布或跳过审核。\n'
                      + chain.owner_brief + '\n' + prompt)
        if chain.chat_only:
            prompt = '工作流已暂停。本轮仅限只读讨论，不派工、不执行任务，也不视为对待定事项的批准。\n' + prompt

        def track(provider_id, turn_id, model=None, effort=None):
            with self.lock:
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)',
                                    (sid, provider_id, str(cwd), ctx[2]['perm']))
                if row and run['tool'] == 'Codex' and provider_id != row[1]:
                    job['forkedFrom'] = row[1]
                self.update(job, provider=provider_id, turn=turn_id, model=model, effort=effort)

        last = 0
        pending = ''

        def checkpoint(kind, text):
            nonlocal pending
            if kind != 'files':
                pending = ''
                text = split_reply(text)[0]
            with self.lock:
                entries = rejoin.progress_log(job, kind, text)
                if entries:
                    changes = {} if kind == 'files' else {'answer': text}
                    self.update(job, checkpoints=entries, **changes)

        if not (chain.observer and chain.office):
            config['on_checkpoint'] = checkpoint

        def progress(text):
            nonlocal last, pending
            if chain.observer and chain.office:
                return  # Private action drafts are not chat messages.
            # Harness emits complete assistant messages, Codex streams deltas.
            if run['tool'] == 'DeepSeek':
                checkpoint('progress', text)
                return
            pending = text
            if text and time.monotonic() - last > .35:
                last = time.monotonic()
                self.update(job, answer=split_reply(text)[0])

        # Loading reference files can take long enough for a pause or stop to arrive.
        with self.lock:
            self._checkpoint(chain, job, '待发送')

        meter_setup = flow['studio'] if chain.observer else chain.studio

        def usage(delta, missing=False):
            with self.lock:
                current = Studio(meter_setup)
                if current.ep == studio.ep:
                    current.meter(delta, missing=missing)
                if not missing:
                    job['tokens'] = job.get('tokens', 0) + delta

        if chain.observer and foreman.enabled(flow):
            # Only the independent desk is exempt. A read-only member consultation
            # is still work on the production team and retains the budget guard.
            job.update(tokenAccount='chat', episode=studio.ep)
            def chat_usage(delta, missing=False):
                with self.lock:
                    if missing:
                        job['chatUsageMissing'] = True
                    else:
                        job['tokens'] = job.get('tokens',0) + delta
            config['on_usage'] = chat_usage
        elif meter_setup and studio.phase == '制作中':
            config['on_usage'] = usage
        if chain.studio and foreman.enabled(flow):
            def activity(kind, state):
                with self.lock:
                    job['activity'] = [*job.get('activity', [])[-7:],
                                       dict(at=time.time(),kind=kind,state=state)]
            config['on_activity'] = activity
        try:
            return self.runner(config, run['tool'], cwd, writable,
                               row[1] if row else '', prompt, chain.stop, track, progress)
        except Exception:
            # Flush even the last throttled fragment before a retry clears the answer.
            if pending:
                checkpoint('partial', pending)
            raise
        finally:
            if 'on_usage' in config and 'tokens' not in job and job.get('turn'):
                config['on_usage'](0, missing=True)

    def prepare_handoff_turn(self, flow, task, config):
        setup = flow.get('studio')
        if not setup or setup['task'] != task['id']:
            return
        studio = Studio(setup)
        if studio.pause():
            raise ValueError('请先处理制片预算提醒，再发起交接。')
        if studio.phase == '制作中':
            def usage(delta):
                with self.lock:
                    Studio(setup).meter(delta or 0, missing=delta is None)
                    config['metered'] = delta is not None
            config['on_usage'] = usage
