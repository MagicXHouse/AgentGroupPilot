"""Route a paired owner to a pinned task and an optional private studio."""
import hashlib
import json
from pathlib import Path
import re
import secrets
import threading
import time

from . import foreman, liaison, wecom_media, wecom_text, wecom_wire
from .coordination import context, materials, task_desk, workspace
from .wecom_reports import alarm_text, report, team_snapshot
from .studio import HELP, Studio


def team(board, flow_id, task_id):
    f = next((f for f in (board or {}).get('flows', []) if f['key'] == flow_id), None)
    task = f and next((t for t in f['tasks'] if t['id'] == task_id), None)
    if not task:
        raise ValueError('原工作流或任务已不可用')
    members = [m for m in f['members'] if m.get('teamId') == task.get('teamId')]
    if sum(bool(m['lead']) for m in members) != 1:
        raise ValueError('请选择有且仅有一位工头的团队')
    return f, task, members


def route(members, text):
    for m in sorted(members, key=lambda n: -len(n['name'])):
        match = re.match(r'^@?' + re.escape(m['name']) + r'(?:[\s,，:：、]+|$)', text)
        if match:
            return m, text[match.end():].strip()
    if text.startswith('@'):
        raise ValueError('找不到这个成员。发送「帮助」查看姓名')
    return next(m for m in members if m['lead']), text


class WeCom:
    """All bridge state except the socket queue is protected by Engine.lock."""
    def __init__(self, engine):
        self.engine = engine
        self.office = foreman.Office(self)
        self.config = {}
        self.approvals = {}
        self.link = None
        self.code = ''
        self.expires = 0
        self.state, self.detail = 'off', '未连接'
        self.previews = []
        self.preview_worker = None
        self.sent_review = None
        self.private_note = self.interpreting = None
        db = engine.db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS wecom_config(id INTEGER PRIMARY KEY, protected BLOB);
            CREATE TABLE IF NOT EXISTS wecom_seen(digest BLOB PRIMARY KEY, received INTEGER);
            CREATE TABLE IF NOT EXISTS wecom_previews(digest BLOB PRIMARY KEY);
        """)
        row = db.execute('SELECT protected FROM wecom_config WHERE id=1').fetchone()
        if row:
            try:
                self.config = json.loads(wecom_wire.protect(row[0], decrypt=True))
                if self.config['enabled']:
                    self.open()
                else:
                    self.state, self.detail = 'paused', '已暂停'
            except Exception:
                self.state, self.detail = 'error', '无法恢复企业微信，请核对 Windows 账户或重新配置'

    def save(self, cfg):
        db = self.engine.db
        with db:
            if cfg:
                blob = wecom_wire.protect(json.dumps(cfg).encode())
                db.execute('INSERT OR REPLACE INTO wecom_config VALUES(1,?)', (blob,))
            else:
                db.execute('DELETE FROM wecom_config')
        self.config = cfg

    def snapshot(self):
        cfg = self.config
        return dict(state=self.state, detail=self.detail, flow=cfg.get('flow'), task=cfg.get('task'),
                    liaison=bool(cfg.get('liaison')), desk=cfg.get('desk'),
                    studio=(cfg.get('studio') or {}).get('flow'),
                    paired=bool(cfg.get('owner')), grouped=bool(cfg.get('group')),
                    notify=cfg.get('notify', False), alerts=cfg.get('alerts', False),
                    enabled=cfg.get('enabled', False),
                    code=self.code if time.monotonic() < self.expires else '',
                    remaining=max(0, int(self.expires - time.monotonic())) if self.code else 0)

    def publish(self):
        self.engine.emit(dict(kind='wecom', target='main', wecom=self.snapshot()))

    def status(self, link, state, message):
        with self.engine.lock:
            if self.link is link:
                self.state, self.detail = state, message
                self.publish()

    def close(self):
        self.office.reset()
        self.approvals = {}
        self.code = ''
        self.sent_review = None
        self.private_note = self.interpreting = None
        if self.link:
            self.link.stop.set()
            self.link = None

    def detached(self):
        self.close()
        self.config = {}
        self.state, self.detail = 'off', '已解除绑定'
        self.publish()

    def pair_code(self):
        self.code = str(secrets.randbelow(90000000) + 10000000)
        self.expires = time.monotonic() + 600

    def open(self):
        self.close()
        try:
            connect = wecom_wire.connector(self.engine.directory)
        except ImportError:
            self.state, self.detail = 'error', '缺少长连接组件，请按 README 安装 websockets 后重连'
            return
        cfg = self.config
        if not cfg.get('owner'):
            self.pair_code()
        self.state, self.detail = 'connecting', '正在连接企业微信'
        self.link = wecom_wire.Connection(connect, cfg['bot'], cfg['secret'],
                                          self.engine._receive_wecom, self.engine._wecom_status)
        self.link.split_text = wecom_text.message_parts
        self.link.worker.start()

    def configure(self, request):
        if request['window'] != 'main':
            raise ValueError('请在主画布管理企业微信')
        action, cfg = request['action'], self.config
        try:
            if action == 'connect':
                f, t, members = team(self.engine.board, request['flow'], request['task'])
                pin = f.get('liaison')
                if pin:
                    liaison.bound(f)
                    f, t, members = team(self.engine.board, f['key'], pin['task'])
                bot, secret = request['bot'].strip(), request['secret'].strip()
                if cfg or not (0 < len(bot) <= 256 and 0 < len(secret) <= 1024):
                    raise ValueError('请核对机器人信息，已有连接需先解除')
                desk = task_desk(f, t)
                if request.get('desk') != (desk and desk['id']):
                    raise ValueError('联络员配置已变更，请重新打开企业微信设置核对。')
                self.save(dict(flow=f['key'], task=t['id'], members=sorted(m['id'] for m in members),
                               **({'desk':desk['id'], 'deskLead':desk['to'][0]} if desk else {}),
                               **({'liaison':pin} if pin else {}),
                               bot=bot, secret=secret, enabled=True, notify=request.get('notify') is True,
                               alerts=request.get('alerts') is True))
                self.open()
            elif action == 'clear':
                self.save({})
                self.detached()
                return
            elif not cfg:
                raise ValueError('请先配置企业微信')
            elif action == 'pause':
                self.save(dict(cfg, enabled=False))
                self.close()
                self.state, self.detail = 'paused', '已暂停'
            elif action == 'resume':
                self.bound_team()
                self.save(dict(cfg, enabled=True))
                self.open()
            elif action == 'code' and self.link and not cfg.get('owner'):
                self.pair_code()
            elif action == 'notify':
                self.save(dict(cfg, notify=request.get('notify') is True))
            elif action == 'alerts':
                self.save(dict(cfg, alerts=request.get('alerts') is True))
                self.approvals = {}
            elif action == 'testAlert':
                self.test_alert()
            elif action == 'ungroup':
                self.save(dict(cfg, group=None))
                if cfg['enabled']:
                    self.open()  # discard queued deliveries to the old group
            else:
                raise ValueError('企业微信状态已变化，请重新打开设置')
        except (OSError, AttributeError) as exc:
            raise ValueError('无法用当前 Windows 账户保存企微配置') from exc
        self.publish()

    def bound_team(self, studio=False):
        cfg = self.config.get('studio') if studio else self.config
        if not cfg:
            raise ValueError('制片组尚未绑定，未派工。')
        f, task, members = team(self.engine.board, cfg['flow'], cfg['task'])
        if cfg.get('liaison'):
            if f.get('liaison') != cfg['liaison'] or task['id'] != cfg['liaison']['task']:
                raise ValueError('联络台绑定已变更，未转发。')
            liaison.bound(f)
        if studio and (f.get('studio') or {}).get('task') != task['id']:
            raise ValueError('制片任务已变更，未派工。')
        if sorted(m['id'] for m in members) != cfg['members']:
            raise ValueError('团队成员已改变，请在主画布重新绑定')
        if cfg.get('desk'):
            desk = task_desk(f, task)
            if not desk or (desk['id'], desk['to'][0]) != (cfg['desk'], cfg['deskLead']):
                raise ValueError('联络员或工头已变化，请在主画布重新核对绑定。')
        return f, task, members

    def test_alert(self):
        cfg = self.config
        if not (cfg.get('enabled') and cfg.get('owner') and cfg.get('alerts') and self.link):
            raise ValueError('请先配对机器人、连接企微并开启异常报警。')
        f, t, members = self.bound_team()
        lead = next(m for m in members if m['lead'])
        self.link.post((cfg['owner'], False), alarm_text(f, t, lead, {}, demo=True))

    def job_status(self, chain, job):
        """Local status callback under Engine.lock. Never invoke an agent here."""
        cfg, link = self.config, self.link
        # Pin even an unpaired start so a later binding cannot inherit old work.
        if not hasattr(chain, 'alarm_target'):
            chain.alarm_target = (link, cfg.get('owner'))
            chain.alarms = {}
        if (not link or not cfg.get('enabled') or not cfg.get('alerts') or not cfg.get('owner')
                or chain.alarm_target != (link, cfg['owner']) or chain.stop.is_set()
                or (chain.remote and chain.remote[0] is not link)):
            return
        status = job['status']
        previous = chain.alarms.get(job['node'])
        if status in ('retrying', 'blocked', 'failed'):
            if status == previous or job.get('retryReason') == '已取消自动重试':
                return
        elif status != 'done' or previous not in ('retrying','blocked'):
            return
        try:
            studio = (cfg.get('studio') or {}).get('flow') == job['flow']
            f, task, members = self.bound_team(studio)
            if f['key'] != job['flow']:
                return
            pin = cfg.get('liaison')
            if pin and job['task'] == pin['production']:
                task, members = liaison.bound(f)
            if task['id'] != job['task']:
                return
            member = next(m for m in members if m['id'] == job['node'])
            if context(self.engine.board, f['key'], task['id'], member['id'])[3]['sid'] != job['sid']:
                return
        except (ValueError, KeyError, StopIteration, TypeError):
            return
        text = alarm_text(f, task, member, job)
        if cfg.get('desk') and (job.get('deskFault') or {}).get('request') and status == 'blocked':
            text = self._proposal(job, f, task, member)
        elif job.get('deskReview') and status == 'done':
            text = f"【交接盘点已返回】{task['no']} · {member['name']}。请在电脑核对结果，原任务未继续。"
        if link.post((cfg['owner'], False), text) is not False:
            chain.alarms[job['node']] = status

    def accept_once(self, msgid):
        # Persist before dispatch. A replay must never trigger another paid turn.
        digest = hashlib.sha256((self.config['bot'] + '\0' + msgid).encode()).digest()
        now = int(time.time())
        db = self.engine.db
        with db:
            db.execute('DELETE FROM wecom_seen WHERE received < ?', (now - 7 * 86400,))
            return db.execute('INSERT OR IGNORE INTO wecom_seen VALUES(?,?)', (digest, now)).rowcount == 1

    def receive(self, link, body):
        with self.engine.lock:
            if not link or link is not self.link or body.get('aibotid') != self.config.get('bot'):
                return
            if body.get('msgtype') != 'text' or 'compat_info' in body:
                return
            if not isinstance(body.get('from'), dict) or not isinstance(body.get('text'), dict):
                return
            user, msgid, kind = body['from'].get('userid'), body.get('msgid'), body.get('chattype')
            group = kind == 'group'
            chat = body.get('chatid') if group else user
            text = body['text'].get('content')
            if kind not in ('single', 'group') or not all(
                    isinstance(x, str) and x.strip() for x in (user, msgid, chat, text)):
                return
            text = text.strip()
            if group:
                text = re.sub(r'^@\S+\s+', '', text, count=1).strip()
            if not text:
                return
            cfg = self.config
            owner = cfg.get('owner')
            dest = (chat, group)
            try:
                if not owner:
                    if group or not self.code or time.monotonic() >= self.expires:
                        return
                    if text != '配对 ' + self.code or not self.accept_once(msgid):
                        return
                    self.save(dict(cfg, owner=user))
                    self.code = ''
                    self.publish()
                    link.post(dest, '配对成功。发送「帮助」查看成员和指令。')
                    return
                if user != owner:
                    return
                if group and (cfg.get('liaison') or cfg.get('desk')):
                    return
                if group and chat != cfg.get('group'):
                    if text == '绑定本群' and not cfg.get('group') and self.accept_once(msgid):
                        self.save(dict(cfg, group=chat))
                        self.publish()
                        link.post(dest, '本群已绑定。只有配对人可以派工，群内提问的答复对群成员可见。')
                    return
                if re.match(r'^配对(?:\s|$)', text) or not self.accept_once(msgid):
                    return
                answer = self.dispatch(dest, text)
            except ValueError as exc:
                answer = str(exc)
            except Exception:
                self.status(link, 'warning', '企微消息处理异常，请在电脑核对后再试')
                return
            if answer:
                link.post(dest, answer)

    def pending(self, f, t, members):
        current = {context(self.engine.board, f['key'], t['id'], n['id'])[3]['sid'] for n in members}
        return [j for j in self.engine.jobs.values() if j.get('needsReply') and j['sid'] in current
                and j['flow'] == f['key'] and j['task'] == t['id']]

    def balance(self, members):
        # Only read the explicitly attached summary. Never resolve a path from chat.
        lead = next(m for m in members if m['lead'])
        summary = next((p.strip() for p in lead['docs'].splitlines()
                        if Path(p.strip()).name == '经营摘要.md'), None)
        if summary:
            try:
                cwd = workspace(self.engine.directory, lead)
                text = materials(cwd, summary)[0]['text']
                lines = []
                for line in text.splitlines():
                    cells = [s.strip() for s in line.strip().strip('|').split('|')]
                    if len(cells) == 2 and cells[0].startswith(('当前可用资金', '当前净利润', '首轮验证上限')):
                        lines.append(' · '.join(cells)[:160])
                if lines:
                    return '【经营摘要 · 账面记录】\n' + '\n'.join(lines)
            except (OSError, ValueError, KeyError):
                pass
        return '未找到可读的经营摘要，请让工头核对必读资料。'

    def _scope(self, flow):
        pin = flow['liaison']
        run = context(self.engine.board, flow['key'], pin['production'], pin['director'])[3]
        studio = Studio(flow['studio'])
        return (flow['key'], run['sid'], studio.ep, studio.phase, studio.limits.copy())

    def _discuss(self, flow, dest, original, member=None):
        """The interpreter may only hand off a paired owner's own words, with no write permission."""
        pin = flow['liaison']
        if not original or liaison.private_only(original):
            return '【狗腿子】没有转达。请直接告诉我想让总导演听到哪句话。'
        target = member['id'] if member else pin['director']
        sid = context(self.engine.board, flow['key'], pin['production'], target)[3]['sid']
        req = dict(flow=flow['key'], task=pin['production'], node=target, sid=sid,
                   text=original, cmd='send', auto=False)
        try:
            self.engine.start(req, 'wecom', remote=(self.link, dest), relay_only=True,
                              member_question=bool(member))
        except ValueError as exc:
            if member and ('正在工作' in str(exc) or '占用' in str(exc) or '会话正在' in str(exc)):
                return f"【狗腿子】制片台正忙，没有打断或排队。可发「{member['name']}进度」查记录。"
            return '【狗腿子】没有转达。' + liaison.phone(str(exc))
        if member:
            return f"【狗腿子】已单独问了{member['name']}，等本人回话。只读咨询，不算正式审核。"
        return '【狗腿子】已把你的原话转给总导演。这轮只讨论，不会派工。'

    def _interpret(self, flow, dest, job):
        """Handle one result only, before releasing the engine lock. A stale intent cannot be replayed."""
        action = job.get('liaisonIntent')
        pending = self.interpreting
        if not pending or pending[0] != job['id']:
            return '【狗腿子】有更新的消息，这句没有转达。' if action else None
        self.interpreting = None
        _, scope, previous = pending
        original = job['text']
        if self._scope(flow) != scope or self.engine.flow_modes.get(flow['key']):
            return '【狗腿子】制片状态已经变化，这句没有转达。' if action else None
        if action == 'tell':
            if re.search(r'评委|编剧|后期|视觉|运营', original) and not re.search(r'总导演|(?<!视觉)导演', original):
                return '【狗腿子】没有转给导演。想直接问本人，可以说「帮我问问逻辑评委，故事动机成立吗？」'
            return self._discuss(flow, dest, original)
        if action == 'quote':
            if previous and re.search(r'刚才|刚刚|上一|上面|前面|那句|那段|原话|这句|这段', original):
                return self._discuss(flow, dest, previous)
            return '【狗腿子】没找到能确定的上一句。请再说一遍要告诉总导演的话。'
        if action == 'resume':
            if scope[3] != '制作中':
                return '【狗腿子】' + liaison.snapshot(self.engine, flow, brief=True)
            self.private_note = (time.monotonic(), scope, 'resume', None)
            return f'【狗腿子】让总导演按已确认的预算继续制作 {scope[2]} 吗？回复「继续」或「不用」。'
        if not liaison.private_only(original):
            self.private_note = (time.monotonic(), scope, action, original)
        if action == 'clarify':
            return '【狗腿子】这句话要我转给总导演吗？回复「转吧」或「不用」。'
        return None

    def _liaison(self, dest, text):
        if dest[1] or dest[0] != self.config.get('owner'):
            return None
        flow, desk, agents = self.bound_team()
        task, crew = liaison.bound(flow)
        if not foreman.enabled(flow):
            return self._legacy_liaison(flow,desk,agents,task,crew,dest,text)
        handled, response = self.office.incoming(flow,dest,text)
        if handled:
            return response
        # Preserve explicit 传话 semantics but keep the old UI strings off the wire.
        result = self._legacy_liaison(flow,desk,agents,task,crew,dest,text)
        if result:
            return self.office.reply(flow,(self.link,dest),text,
                                     dict(转达回执=re.sub(r'^【[^】]*】','',result).strip()))

    def _legacy_liaison(self,flow,desk,agents,task,crew,dest,text):
        director = next(m for m in crew if m['lead'])
        relay, question = liaison.command(text)
        waiting = [j for j in self.pending(flow, task, crew) if j['node'] == director['id']]
        note = self.private_note
        self.private_note = self.interpreting = None
        if note and (time.monotonic() - note[0] > 300 or note[1] != self._scope(flow)):
            note = None
        simple = question.rstrip('。！!').strip()
        members = [] if relay else liaison.addressed(crew, text)
        if len(members) > 1:
            return '【狗腿子】你点了几个人，一次只问一位。想先听谁的？'
        if members:
            return self._discuss(flow, dest, text, members[0])
        if not relay:
            if note and note[2] and simple in ('不用', '不要', '算了', '取消', '不了', '不转'):
                return '【狗腿子】好，没有联系总导演。'
            if re.fullmatch(r'(?:转吧|转给他吧?|发给他吧?|把(?:刚才|刚刚|上面)(?:的)?那句(?:话)?(?:转|发)给(?:他|总导演)吧?)', simple):
                return self._discuss(flow, dest, note[3] if note else None)
            if (note and note[2] == 'resume' and simple in ('继续','继续吧','好','可以','是','对')) or liaison.resume_order(question):
                if waiting:
                    return '【狗腿子】总导演有待决定事项，先发「待审批」核对。没有代你拍板。'
                if any(c.flow == flow['key'] and c.task == task['id'] for c in self.engine.active.values()):
                    return '【狗腿子】' + liaison.snapshot(self.engine, flow, brief=True) + '\n没有重复启动。'
                if Studio(flow['studio']).phase != '制作中':
                    return '【狗腿子】' + liaison.snapshot(self.engine, flow, brief=True)
                relay, question = True, '继续制作'
        if not relay:
            preview = wecom_media.parse(question)
            if preview:
                return self._preview(flow, dest, preview)
            if re.search(r'(?:[a-zA-Z]:[\\/]|\\\\|\.\.[\\/]|file://)', question):
                return '【狗腿子】不按路径发文件。请直接发「看封面」「看成片」或「看送审包」。'
            if question.rstrip('。？！!?') in ('待审批', '待回复', '查看待审批事项', '有什么需要我拍板的', '有待审批吗'):
                return '【狗腿子】' + ('\n\n'.join(foreman.pending_text(self.engine,flow,j)
                    + f"\n传话 回复 {j['id'][:10]} 你的意见" for j in waiting) or '总导演没有待你决定的事。')
            answer = None if (not liaison.private_only(question) and liaison.needs_judgment(question)) else (
                liaison.lookup(self.engine, flow, question))
            if answer is not None:
                return answer if answer.startswith('【狗腿子】') else '【狗腿子】' + answer
            node, target, reply = agents[0], desk, None
        else:
            if question.strip('。！!，,：:…<>「」【】[] ') in ('', '具体内容', '你的原话', '你的意见', '具体意见'):
                return ('【狗腿子】这条没有转达。请把想说的话写在「传话」后面，例如「传话 你打算怎么拍第一期？」\n'
                        + liaison.snapshot(self.engine, flow, brief=True))
            node, target, reply = director, task, None
            if question in ('停止协作', '停止当前协作', '/stop'):
                active = [c for c in self.engine.active.values() if c.flow == flow['key'] and c.task == task['id']]
                for chain in active:
                    self.engine.handle(dict(window='wecom', cmd='stop', chain=chain.id))
                return f'【狗腿子】已请求停止制片台的 {len(active)} 组协作。'
            if re.match(r'^回复(?:\s|$)', question):
                parts = question.split(maxsplit=2)
                matches = [j for j in waiting if len(parts) == 3 and j['id'][:10] == parts[1]]
                if len(matches) != 1:
                    return '【狗腿子】没有匹配的待回复编号。发「待审批」核对，未转达。'
                reply, question = matches[0]['id'], parts[2]
            elif (len(waiting) == 1 and self.sent_review == waiting[0]['id']
                  and re.fullmatch(r'(?:请)?(?:把)?第[0-9]{1,3}秒的(?:画面|镜头|字幕)(?:重新做|重做|重剪)(?:一下)?[。！!]?', question)):
                # A direct edit of the delivered cut only. Never infer approval, publication or a budget change.
                reply = waiting[0]['id']
            elif re.match(r'^拍板(?:[\s，,:：]|$)', question):
                opinion = question[2:].lstrip(' ，,：:\t\n')
                if len(waiting) != 1 or not opinion:
                    return '【狗腿子】请先发「待审批」核对，再发「传话 回复 编号 具体意见」。'
                reply, question = waiting[0]['id'], opinion
        sid = context(self.engine.board, flow['key'], target['id'], node['id'])[3]['sid']
        req = dict(flow=flow['key'], task=target['id'], node=node['id'], sid=sid, text=question,
                   cmd='send', auto=relay)
        if not relay and self.engine.flow_modes.get(flow['key']) == 'paused':
            req['chatOnly'] = True
        scope = self._scope(flow) if not relay else None
        try:
            job = self.engine.start(req, 'wecom', remote=(self.link, dest), reply_to=reply)
        except ValueError as exc:
            return '【狗腿子】' + ('没有转达。' if relay else '') + liaison.phone(str(exc))
        if job.get('local'):
            return '【狗腿子 · 制片台】\n' + liaison.phone(job['answer'])
        if not relay:
            self.interpreting = (job['id'], scope, note[3] if note else None)
        if relay and job.get('studioMode') == '讨论':
            return '【狗腿子】已转给总导演。本轮只讨论，不会派工。'
        return '【狗腿子】已转给总导演，有回话我会转给你。' if relay else None

    def _preview(self, flow, dest, request, automatic=False, review_job=None, question=''):
        """Queue lightweight requests under Engine.lock. One worker does all disk, codec and upload work."""
        cfg, link = self.config, self.link
        if not link or not cfg.get('owner') or dest != (cfg['owner'], False):
            return None
        try:
            studio = Studio(flow['studio'])
            if automatic and (not cfg.get('notify') or not studio.ep):
                return None
            request = wecom_media.resolve_episode(studio, request)
        except (ValueError, OSError, wecom_wire.MediaError) as exc:
            return '【狗腿子】' + (str(exc) if isinstance(exc, wecom_wire.MediaError) else '制片状态暂不可读。')
        item = (link, dest, flow['key'], dict(flow['studio']), request, automatic, review_job,
                question,foreman.enabled(flow))
        if any(other[:7]==item[:7] for other in self.previews):
            return '【狗腿子】这份预览正在准备，请稍等。'
        if len(self.previews) >= 5:
            return '【狗腿子】预览队列已满，请稍后发「看送审包」或重新查询。'
        self.previews.append(item)
        if not self.preview_worker:
            self.preview_worker = threading.Thread(target=self._deliver, name='wecom-preview', daemon=True)
            self.preview_worker.start()
        if not automatic and not foreman.enabled(flow) and request.kind in ('成片', '送审包'):
            return '【狗腿子】正在查找' + request.kind + '，如需压缩请稍等。'

    def _deliver(self):
        while True:
            with self.engine.lock:
                if not self.previews:
                    self.preview_worker = None
                    return
                link, dest, flow_id, config, request, automatic, review_job, question, natural = self.previews[0]

            def allowed():
                with self.engine.lock:
                    if (link is not self.link or dest != (self.config.get('owner'), False)
                            or not self.config.get('liaison') or not self.config.get('enabled')
                            or (automatic and not self.config.get('notify'))):
                        return False
                    try:
                        flow = self.bound_team()[0]
                        return (flow['key'] == flow_id and flow['studio'] == config
                                and foreman.enabled(flow)==natural)
                    except (ValueError, KeyError, TypeError):
                        return False

            def describe(facts):
                with self.engine.lock:
                    if not allowed():
                        return
                    try:
                        f = self.bound_team()[0]
                        notice = self.office.reply(f,(link,dest),question or '自动送审进展',facts)
                        if notice:
                            link.post(dest,notice)
                    except (ValueError,KeyError,OSError):
                        self.status(link,'warning','预览说明未能生成，请在电脑查看。')

            def receipt(key, save=False):
                with self.engine.lock:
                    if not allowed():
                        return True
                    raw = json.dumps([self.config['bot'], dest[0], flow_id, key]).encode()
                    digest = hashlib.sha256(raw).digest()
                    db = self.engine.db
                    if save:
                        with db:
                            db.execute('INSERT OR IGNORE INTO wecom_previews VALUES(?)', (digest,))
                        if automatic and review_job:
                            self.sent_review = review_job
                    else:
                        return bool(db.execute('SELECT 1 FROM wecom_previews WHERE digest=?', (digest,)).fetchone())

            try:
                if not allowed():
                    continue
                preview = wecom_media.prepare(config, self.engine.directory, request,
                                              automatic=automatic, seen=receipt)
                if not preview or not allowed():
                    continue
                if not natural:
                    link.post(dest, '【狗腿子】' + preview.label)
                for kind, data in preview.items:
                    if not allowed():
                        break
                    filename = 'preview.jpg' if kind == 'image' else 'preview.mp4'
                    link.post_media(dest, kind, filename, data, allowed)
                else:
                    if preview.code:
                        receipt(preview.code, save=True)
                    if natural:
                        describe(dict(预览已发出=preview.label,类型=request.kind,自动送审=automatic,
                                      提示='说明这份素材是哪一版。送审包要交代标题、时长、账面成本和审核情况，预览不等于发布。'))
            except Exception as exc:
                if allowed():
                    reason = str(exc) if isinstance(exc, wecom_wire.MediaError) else (
                        request.kind + '暂时无法读取或处理，请稍后重试。')
                    if natural:
                        describe(dict(预览未能确认送达=reason,类型=request.kind))
                    else:
                        link.post(dest, '【狗腿子】' + reason)
            finally:
                with self.engine.lock:
                    self.previews.pop(0)

    def _proposal(self, job, f, task, member):
        """Keep one short-lived, one-use approval per live incident, outside the board."""
        now = time.monotonic()
        self.approvals = {k: v for k, v in self.approvals.items()
                          if v[0] > now and v[1]['jobId'] != job['id']}
        key = secrets.token_hex(5)
        fault = job['deskFault']
        request = dict(window='wecom', cmd='deskTakeover', jobId=job['id'], rev=self.engine.rev,
                       sid=job['sid'], attempt=job['attempt'], status='blocked', desk=fault['desk'])
        self.approvals[key] = (now + 600, request)
        scope = '此成员跨任务共用会话。' if member['share'] else ''
        return (alarm_text(f, task, member, job) +
                f"\n我查到 {fault['count']} 条进度记录，其中 {fault['files']} 条文件变更记录。"
                f"未重发。{scope}申请由该成员的新会话只读盘点，原任务不继续。"
                f"\n10 分钟内私聊回复「同意接手 {key}」。不回复就保持等待。")

    def _desk_message(self, dest, text):
        cfg, engine = self.config, self.engine
        if not cfg.get('owner') or dest != (cfg['owner'],False) or not self.link or not cfg.get('enabled'):
            return
        f, task, members = self.bound_team()
        desk = task_desk(f, task)
        lead = next(m for m in members if m['lead'])
        if text in ('帮助','/help','菜单','绑定本群'):
            return (f"我是{desk['name']}，只接收你的私聊。直接问进度，或发「团队看板」查记录。"
                    f"\n要派工可以说「转告{lead['name']}，具体要求」。"
                    "\n发「待交接」查看申请并换新编号。只有「同意接手 编号」能批准只读盘点。"
                    "\n发「测试报警」检查私聊通知。「停止协作」停止本任务所有协作。")
        def pending(job):
            chain = engine.active.get(job['chain'])
            fault = job.get('deskFault') or {}
            return (job['status']=='blocked' and job.get('canTakeover') and fault.get('request')
                    and fault['desk']==desk['id'] and job['flow']==f['key'] and job['task']==task['id']
                    and chain and not chain.stop.is_set()
                    and getattr(chain,'alarm_target',None)==(self.link,cfg['owner'])
                    and context(engine.board,f['key'],task['id'],job['node'])[3]['sid']==job['sid'])
        if text in ('待交接','交接申请','待审批'):
            if not cfg.get('alerts'):
                return '请在电脑开启异常报警或从画布核对交接申请。'
            names = {m['id']:m for m in members}
            return '\n\n'.join(self._proposal(j,f,task,names[j['node']]) for j in engine.jobs.values()
                               if j.get('deskFault') and pending(j)) or '当前没有需要你确认的交接。'
        match = re.fullmatch(r'同意接手\s+([a-f0-9]{10})', text)
        if match:
            item = self.approvals.pop(match[1],None)
            if (not cfg.get('alerts') or not item or item[0]<=time.monotonic()
                    or not pending(engine.jobs[item[1]['jobId']])):
                return '交接申请已失效或已处理，请发「待交接」核对。'
            try:
                engine.handle(dict(item[1],confirmed=True))
            except ValueError:
                return '现场状态已变化或仍有其他协作。未接手，请核对画布后发「待交接」。'
            return '已批准本次只读盘点。新会话不会重发原任务。'
        if re.match(r'^(同意|批准|拍板|回复|拒绝|不同意|确认接手|接手)', text):
            return '没有执行交接。请发「待交接」查看要确认的申请。'
        if text in ('停止协作','停止当前协作','/stop'):
            active = [c for c in engine.active.values() if c.flow==f['key'] and c.task==task['id']]
            for chain in active:
                engine.handle(dict(window='wecom',cmd='stop',chain=chain.id))
            return f'已请求停止本任务 {len(active)} 组协作。'
        query = re.fullmatch(r'(?:团队看板|状态|查看进度|/status|故障诊断|进度(?:\s+(.+))?)', text)
        if query:
            peers = [m for m in members if not query[1] or m['name'] == query[1]]
            if not peers:
                return '请发「团队看板」核对成员姓名。'
            lines = []
            for item in json.loads(team_snapshot(engine, f, task, peers)):
                if text == '故障诊断' and not item.get('故障诊断'):
                    continue
                info = item.get('故障诊断') or item.get('最近答复摘要')
                row = item['成员'] + ' · ' + item['状态'] + ('。' + info if info else '')
                if item.get('交接申请'):
                    row += '。发「待交接」查看只读盘点申请。'
                lines.append(row)
            return '\n'.join(lines) or '当前会话没有待处理的异常。'
        run = context(engine.board,f['key'],task['id'],desk['id'])[3]
        engine.start(dict(flow=f['key'], task=task['id'], node=desk['id'], sid=run['sid'],
                          text=text,cmd='send',auto=True),'wecom',remote=(self.link,dest))
        return None

    def dispatch(self, dest, text):
        if text in ('测试报警', '报警测试', '测试告警'):
            if dest != (self.config.get('owner'), False):
                return '请私聊机器人测试报警。'
            self.test_alert()
            return None
        if self.config.get('desk'):
            return self._desk_message(dest, text)
        if self.config.get('liaison'):
            return self._liaison(dest, text)
        prefix = re.match(r'^制片(?:[\s，,:：]+|$)', text)
        if prefix and dest[1]:
            return '请私聊机器人使用制片指令。'
        if prefix:
            text = text[prefix.end():].strip() or '帮助'
        f, t, members = self.bound_team(bool(prefix))
        engine = self.engine
        active = [c for c in engine.active.values() if c.flow == f['key'] and c.task == t['id']]
        names = {m['id']: m['name'] for m in members}
        title = f"{f['name']} · {t['no']} {t['name']}"
        if prefix and text in ('帮助', '/help', '菜单', '绑定本群'):
            return title + '\n' + HELP
        if prefix and text in ('预算', '查看预算', '余额', '查看余额'):
            return Studio(f['studio']).summary()
        if text in ('帮助', '/help', '菜单', '绑定本群'):
            return (title + '\n成员：' + '、'.join(names.values()) +
                    '\n私聊查询（不调用模型）：团队看板、进度 成员名、工作日志、今日战报、查看余额、待审批。'
                    '\n发送「进度」看当前协作，发送「停止协作」停止本任务。'
                    '\n私聊发「测试报警」可检查独立异常通知，不调用模型。'
                    '\n私聊直接问工头，等你决定时也可以接着问。点名请发「成员名，问题」。'
                    '\n工头只有一项等你决定时，发「拍板 你的意见」。多项请发「待审批」后按编号回复。'
                    + ('\n私聊发「制片 帮助」联系总导演。' if self.config.get('studio') and not dest[1] else ''))
        if text in ('余额', '查看余额'):
            return '请私聊机器人查看余额。' if dest[1] else self.balance(members)
        details = report(text, dest[1], engine, f, t, members)
        if details is not None:
            return title + '\n' + details if not dest[1] else details
        pending = self.pending(f, t, members)
        if text in ('状态', '进度', '查看进度', '/status'):
            active_ids = {c.id for c in active}
            busy = [names.get(j['node'], '') for j in engine.jobs.values()
                    if j['chain'] in active_ids and j['status'] in ('running', 'waiting', 'stopping')]
            return title + '\n' + ('进行中：' + '、'.join(busy) if busy else '当前没有进行中的协作') + f' · 待回复 {len(pending)} 项'
        if text in ('停止协作', '停止当前协作', '/stop'):
            for chain in active:
                engine.handle(dict(window='wecom', cmd='stop', chain=chain.id))
            return f'已请求停止本任务 {len(active)} 组协作。已执行的操作不会撤销。'
        if dest[1] and (text in ('待审批', '待回复', '查看待审批事项') or re.match(r'^(回复|拍板|批准|同意|拒绝)', text)):
            return '请私聊机器人讨论或拍板。'
        if text in ('待审批', '待回复', '查看待审批事项'):
            return '\n\n'.join(f"【{names[j['node']]}】{j['answer']}"
                               + ('\n制片 ' if prefix else '\n') + f"回复 {j['id'][:10]} 你的意见"
                               for j in pending) or '当前任务没有待回复事项。'
        reply_to = None
        if re.match(r'^回复(?:\s|$)', text):
            parts = text.split(maxsplit=2)
            matches = [j for j in pending if len(parts) == 3 and j['id'][:10] == parts[1]]
            if len(matches) != 1:
                raise ValueError('编号无效或已处理。请发送「待审批」核对，不会自动执行。')
            node = next(n for n in members if n['id'] == matches[0]['node'])
            reply_to = matches[0]['id']
            question = parts[2]
        else:
            node, question = route(members, text)
            waiting = [j for j in pending if j['node'] == node['id']]
            if dest[1] and (waiting or re.match(r'^(回复|拍板|批准|同意|拒绝)', question)):
                return '这件事请私聊我，直接追问就行。'
            decision = re.fullmatch(r'拍板(?:[\s，,：:]+(.*))?', question, re.S)
            if decision:
                if not waiting:
                    return f"{node['name']}当前没有等你决定的问题。"
                if len(pending) != 1:
                    return '有多项等你决定，请发「待审批」，再用「回复 编号 你的意见」指定一项。'
                question = (decision[1] or '').strip()
                if not question:
                    return '请在「拍板」后写明你的决定和范围。'
                reply_to = waiting[0]['id']
            elif re.match(r'^回复\s+[a-f0-9]{10}\b', question):
                return '按编号回复时请直接发「回复 编号 你的意见」，不用加成员名。'
            elif waiting and question.rstrip('。！!') in ('继续', '同意', '不同意', '批准', '拒绝'):
                if len(pending) != 1:
                    return '有多项等你决定，请发「待审批」选一项。'
                return '还没执行。要做决定请发「拍板 具体意见」，有疑问可以直接问我。'
            elif not waiting and re.match(r'^(批准|拒绝|同意)(?:$|[\s，,。！!])', question):
                return f"{node['name']}当前没有等你决定的问题。"
        if not question:
            return '请在成员名后写上问题。'
        sid = context(engine.board, f['key'], t['id'], node['id'])[3]['sid']
        job = engine.start(dict(flow=f['key'], task=t['id'], node=node['id'], sid=sid, text=question,
                                cmd='send', auto=node['lead']), 'wecom', remote=(self.link, dest), reply_to=reply_to)
        if job.get('local'):
            return '【总导演】\n' + job['answer']
        if job.get('discussionOf'):
            return None  # A short follow-up gets a single conversational reply.
        return f"【{node['name']}】已接收，完成后在这里回复。"

    def _liaison_finished(self, chain, first):
        cfg, link = self.config, self.link
        if chain.flow != cfg['flow']:
            return
        try:
            f, desk, agents = self.bound_team()
        except ValueError:
            return
        pin = cfg['liaison']
        owner = (cfg['owner'], False)
        if chain.remote and (chain.remote[0] is not link or chain.remote[1] != owner):
            return
        observer = (chain.task,first['node']) == (desk['id'], agents[0]['id'])
        if (chain.remote and first.get('memberQuestion') and chain.task == pin['production']
                and first['node'] in pin['members'] and first['node'] != pin['director']):
            member = next(m for m in f['members'] if m['id'] == first['node'])
            result = first['answer'] if first['status'] == 'done' else liaison.failure(first)
            result = re.sub(r'\[\[AGP_[^\]\n]*\]\]', '', result).strip() or '没收到可用的文字答复。'
            link.post(owner, f"【狗腿子 · {member['name']}本人答复 · 只读咨询】\n" + result)
            return
        if not observer and (chain.task, first['node']) != (pin['production'],pin['director']):
            return
        last = next(j for j in reversed(self.engine.jobs.values())
                    if j['chain'] == chain.id and j['node'] == first['node'])
        if not chain.remote and (observer or not cfg.get('notify') or
                                 not (last.get('relayNote') or last.get('needsReply'))):
            return
        if last['status'] != 'done' or last['answer'].startswith('```agp'):
            reason = liaison.failure(last)
            if not observer and chain.mode == '制作' and '没有送到模型' in reason:
                reason += '请先在「运行设置」重新检查，通过后发「传话 继续制作」恢复本期。'
            if foreman.enabled(f) and not observer:
                notice = self.office.reply(f,(link,owner),first.get('ownerBrief') or first['text'],dict(总导演未完成=reason))
                if notice:
                    link.post(owner,notice)
            else:
                link.post(owner, '【狗腿子】' + ('联络台' if observer else '总导演') + '本轮' + reason)
            return
        if observer and chain.remote:
            try:
                notice = self._interpret(f, owner, last)
            except (ValueError, OSError, KeyError):
                notice = '【狗腿子】制片状态暂时无法核对，没有转达。'
            if notice:
                link.post(owner, notice)
                return
        body = liaison.phone(last['answer'])
        tag = '【狗腿子】' if observer else '【狗腿子 · 总导演回话】'
        if chain.remote and not observer and last.get('studioMode') == '讨论':
            tag = '【狗腿子 · 总导演回话 · 仅讨论，未派工】'
        if last.get('needsReply'):
            tag = '【狗腿子 · 总导演请你决定】'
            body += '\n\n可直接问我。要让总导演知道你的决定，请发「传话 拍板 具体意见」。'
        if not observer and foreman.enabled(f):
            facts = dict(总导演=foreman.clean(last['answer'],2600),
                         等出品人决定=bool(last.get('needsReply')),本轮权限=last.get('studioMode','讨论'))
            try:
                result = self.office.report(f,(link,owner),first.get('ownerBrief') or first['text'],facts)
                if result:
                    link.post(owner,result)
            except (ValueError,KeyError,OSError):
                link.post(owner,'刚才没能整理导演的回复，原文还在电脑的导演窗口里。')
        else:
            link.post(owner, tag + '\n' + body)
        if (not observer and cfg.get('notify') and chain.mode == '制作'
                and (not getattr(chain, 'review', None) or chain.review.stage == 'ready')
                and not chain.discussion and not chain.chat_only
                and (chain.remote or last.get('needsReply') or last.get('relayNote'))):
            notice = self._preview(f, owner, wecom_media.Request('送审包'), automatic=True,
                                   review_job=last['id'] if last.get('needsReply') else None)
            if notice and foreman.enabled(f):
                notice = self.office.reply(f,(link,owner),'自动送审进展',dict(预览=notice))
            if notice:
                link.post(owner, notice)

    def finished(self, chain, first):
        """Only a root's final result may leave Pilot, never a delegation or partial."""
        if getattr(chain,'office',None):
            try:
                self.office.finished(chain,first)
            except (ValueError,KeyError,TypeError,OSError,StopIteration):
                self.office.post(chain.office,'老板，我暂时核对不了这轮的结果，没再往下派。')
            return
        cfg, link = self.config, self.link
        if not link or not cfg.get('owner'):
            return
        if cfg.get('liaison'):
            return self._liaison_finished(chain, first)
        studio = chain.flow == (cfg.get('studio') or {}).get('flow')
        target = cfg['studio'] if studio else cfg
        if (chain.flow, chain.task) != (target['flow'], target['task']):
            return
        try:
            f, t, members = self.bound_team(studio)
        except ValueError:
            return
        if chain.remote and chain.remote[0] is not link:
            return
        if cfg.get('desk') and (not chain.remote or first['node'] != cfg['desk']
                                or chain.remote[1] != (cfg['owner'], False)):
            return
        if not chain.remote and not cfg['notify']:
            return
        last = next(j for j in reversed(self.engine.jobs.values())
                    if j['chain'] == chain.id and j['node'] == first['node'])
        if chain.remote:
            _, dest = chain.remote
        elif not last.get('needsReply'):
            return
        else:
            dest = (cfg['owner'], False)
        name = chain.get(first['node'])[2]['name']
        if cfg.get('desk') and last['status'] == 'done':
            if not last.get('local') and not last.get('deskReview'):
                link.post(dest, last['answer'])
            return
        if last['status'] != 'done' or last['answer'].startswith('```agp'):
            if not dest[1] and getattr(chain, 'alarms', {}).get(last['node']) == 'failed':
                return
            reason = '已停止' if last['status'] == 'stopped' else '未完成，请在电脑查看详情'
            link.post(dest, f'【{name}】{reason}。')
            return
        if last.get('needsReply'):
            if dest[1]:
                link.post(dest, f'【{name}】需要你决定，已转到私聊。')
            dest = (cfg['owner'], False)
            label = f"【{name} · 待你回复】"
            lead = chain.get(first['node'])[2]['lead']
            ask = '可以直接问我。' if lead else f'可以发「{name}，问题」继续问。'
            decide = ('拍板 你的意见' if lead and len(self.pending(f, t, members)) == 1
                      else f"回复 {last['id'][:10]} 你的意见")
            hint = ('请发「制片 问题」追问，决定后发「制片 ' + decide + '」。'
                    if studio else ask + f'决定后发「{decide}」。')
            if studio and ('批准发布 ' in last['answer'] or '制片 继续精简' in last['answer']):
                hint = '请按上面的制片指令操作。'
            link.post(dest, label + '\n' + last['answer'] + '\n\n' + hint)
            return
        link.post(dest, f'【{name}】\n' + last['answer'])
