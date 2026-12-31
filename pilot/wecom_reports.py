"""On-demand private WeCom reports. No model calls or conversation updates."""
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import json
import re

from .coordination import context, delegation, materials


STATES = {'running': '工作中', 'waiting': '等回传', 'stopping': '停止中', 'paused': '已暂停', 'done': '已回复',
          'failed': '未完成', 'stopped': '已停止', 'unknown': '待核对'}
COMMANDS = ('团队看板', '进度', '工作日志', '今日战报')


def alarm_text(flow, task, member, job, *, demo=False):
    """Allowlist the outgoing fields. Provider errors and prompts are private."""
    def label(value):
        return re.sub(r'[^\w\u3400-\u9fff· -]', '', str(value))[:32] or '未命名'

    title = '报警演练' if demo else ('已恢复' if job['status'] == 'done' else '任务异常')
    head = f"【{title}】{label(flow['name'])} · {label(task['no'])} · {label(member['name'])}"
    if demo:
        return head + '\n模拟模型服务不可用。企微报警通道正常，本次没有调用模型或改变任务。'
    if job['status'] == 'done':
        return head + '\n刚才卡住的这一步已完成，其他成员的进度请看团队看板。'
    why = diagnosis(job)
    state = {'retrying':'正在等待重试', 'blocked':'协作正在等你处理', 'failed':'本轮已结束'}[job['status']]
    progress = '，电脑端有进度记录' if job.get('checkpoints') else ''
    return f"{head}\n{why}。{state}{progress}。"


def diagnosis(job):
    """Only fixed categories can reach a desk, model or alarm recipient."""
    reason = job.get('retryReason', '')
    causes = (
        ('内容安全', '模型安全检查拦截，请人工核对任务范围'),
        ('登录状态', '请核对登录状态和访问权限'),
        ('可能已执行写入', '可能已执行写入，请先核对原会话和工作目录'),
        ('额度不足', '模型额度不足'),
        ('暂时限流', '服务暂时限流'),
        ('网络或运行服务', '网络或模型服务暂时不可用'),
        ('沙箱', '请检查运行环境'),
        ('配置和工作资料', '请核对模型配置和工作资料'),
        ('已达自动重试', '已达自动重试上限'),
    )
    return next((msg for key, msg in causes if key in reason), '本轮未完成，请在电脑查看详情')


def desk_fault(job, desk, request):
    points = job.get('checkpoints', [])
    return dict(desk=desk['id'], cause=diagnosis(job), request=request,
                count=len(points), files=sum(p['kind'] == 'files' for p in points))


def review_brief(fault):
    return ('本轮仅做交接盘点。先前一轮未通过内容安全检查，原任务未完成。'
            f"本机记录了 {fault['count']} 条进度，其中 {fault['files']} 条为工具报告的文件变更。"
            '记录条数不能证明已完成。仅只读核对现有成果及验证记录，列出有依据的结论和待确认项。'
            '不要推断或执行原请求，不修改文件、不联网、不派工，等待用户重新明确范围。')


def _short(text, limit):
    # Keep control blocks and multiline formatting out of WeCom markdown.
    plain = ' '.join(text.split('```', 1)[0].split()).strip(' #>*')
    return plain[:limit] + ('…' if len(plain) > limit else '')


def _state(job):
    if job['status'] in ('retrying','blocked'):
        return '等待重试' if job['status']=='retrying' else '卡住待处理'
    if job.get('needsReply'):
        return '待你回复'
    if job['status'] == 'done' and _forwarded(job):
        return '已收回传'
    return STATES.get(job['status'], '待核对')


def team_snapshot(engine, flow, task, peers):
    """Opt-in status for a read-only member. No raw prompts, errors or partial output."""
    rows = []
    for member in peers:
        sid = context(engine.board, flow['key'], task['id'], member['id'])[3]['sid']
        last = next((j for j in reversed(engine.jobs.values())
                     if (j['flow'], j['task'], j['node'], j['sid']) ==
                     (flow['key'], task['id'], member['id'], sid)), None)
        item = dict(成员=member['name'], 状态=_state(last) if last else '尚无工作记录')
        if last:
            item['开始时间'] = _stamp(last)
            if last['status'] in ('failed', 'retrying', 'blocked'):
                item['故障诊断'] = diagnosis(last)
                item['进度记录数'] = len(last.get('checkpoints', []))
                if last['status'] == 'blocked' and (last.get('deskFault') or {}).get('request'):
                    item['交接申请'] = '等用户本人确认，仅允许新会话只读盘点。你不能批准或重发。'
            if last['status'] == 'done' and not _forwarded(last):
                item['最近答复摘要'] = _short(last['answer'], 180)
        rows.append(item)
    return json.dumps(rows, ensure_ascii=False)


def _forwarded(job):
    return bool(job.get('targets') or job['answer'].startswith('```agp'))


def _origin(job, names):
    if job['source'] != '协作回传':
        return job['source']
    # The serialized feedback contains entire replies. Only surface known names.
    try:
        data = json.loads(job['text'])
        if isinstance(data, list):
            authors = [item['name'] for item in data if isinstance(item, dict)
                       and item.get('name') in names.values()]
            if authors:
                return '、'.join(authors)
    except ValueError:
        pass
    return '协作成员'


def _request(job, names, limit):
    if job['source'] == '协作回传':
        return '收到' + _origin(job, names) + '的回传'
    return _short(job['text'], limit) or '请在电脑查看任务原文'


def _result(job, names, limit):
    if job['status'] in ('waiting', 'done') and _forwarded(job):
        try:
            targets = job.get('targets') or [c['to'] for c in delegation(job['answer'], names)]
        except ValueError:
            return '请在电脑查看派工记录'
        return '派给' + '、'.join(names.get(i, '其他成员') for i in targets)
    if job['status'] == 'done':
        return _short(job['answer'], limit) or '请在电脑查看回复原文'
    # Never forward raw runtime errors, protocol fragments or unfinished answers.
    return ''


def _stamp(job):
    return datetime.fromtimestamp(job['at']).strftime('%m-%d %H:%M')


def _member(name, jobs, names, detail):
    if not jobs:
        return name + ' · 尚无工作记录'
    job = jobs[-1]
    lines = [f"{name} · {_state(job)} · {_stamp(job)} 开始"]
    if detail:
        lines.append(f"本会话 {len(jobs)} 轮 · 来自{_origin(job, names)}")
        lines.append('本轮任务：' + _request(job, names, 240))
    result = _result(job, names, 600 if detail else 65)
    if result:
        lines.append(result)
    elif not detail:
        lines.append(_request(job, names, 65))
    if detail and job['status'] != 'done':
        prior = next((j for j in reversed(jobs) if j['status'] == 'done' and not _forwarded(j)), None)
        if prior:
            lines.append('上次回复：' + _result(prior, names, 200))
        if job['status'] in ('failed', 'unknown'):
            lines.append('请在电脑核对本轮详情。')
    # A later peer request doesn't resolve an outstanding user decision.
    if any(j.get('needsReply') and j is not job for j in jobs):
        lines.append('另有待你回复的问题，发「待审批」查看。')
    elif detail and job.get('needsReply'):
        lines.append('发「待审批」查看问题和编号。')
    return '\n'.join(lines)


def _log(jobs, names):
    if not jobs:
        return '本任务暂无工作记录。'
    lines = [f'最近 {min(10, len(jobs))} 轮 · 按开始时间倒序']
    for job in reversed(jobs[-10:]):
        kind = {'你': '发起', '协作回传': '回传'}.get(job['source'], '派工')
        lines.append(f"{_stamp(job)} {kind} · {_origin(job, names)} → {names[job['node']]} · {_state(job)}")
        if job['source'] != '协作回传':
            lines.append(_request(job, names, 75))
        if job['status'] == 'done' and not _forwarded(job):
            lines.append('回复：' + _result(job, names, 85))
    return '\n'.join(lines)


def _ledger(directory, lead):
    # No chat-provided paths. The sideline template attaches the summary and
    # keeps the ledger alongside it in the lead's own working directory.
    cwd = Path(lead['folder']) if lead['folder'] else directory / 'workspaces' / lead['id']
    docs = [Path(s.strip().strip('"')) for s in lead['docs'].splitlines()]
    path = next((p for p in docs if p.name == '资金账本.md'), None)
    if path is None:
        if not lead['folder'] or not any(p.name == '经营摘要.md' and (cwd / p).resolve().parent == cwd.resolve()
                                         for p in docs):
            raise FileNotFoundError
        path = cwd / '资金账本.md'
        if path.resolve() != cwd.resolve() / path.name:
            raise ValueError
    return materials(cwd, str(path))[0]['text']


def _cash(text, task_no, day):
    incoming = outgoing = Decimal(0)
    in_table = False
    has_separator = False
    seen = set()
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith('|'):
            if in_table:
                break
            continue
        cells = [s.strip() for s in line.strip('|').split('|')]
        if not in_table:
            in_table = cells[:5] == ['流水号', '日期', '任务', '类别', '变动（元）']
            continue
        if len(cells) < 5:
            raise ValueError
        if not has_separator:
            if not all(re.fullmatch(r':?-+:?', c) for c in cells[:5]):
                raise ValueError
            has_separator = True
            continue
        number, stamp, task, category, value = cells[:5]
        if category == '期初' or task != task_no:
            continue
        stamp = stamp.replace('/', '-').replace('年', '-').replace('月', '-').removesuffix('日')
        if datetime.strptime(stamp, '%Y-%m-%d').date() != day:
            continue
        if not number or number in seen or not re.fullmatch(r'[+-]?[0-9]{1,12}(?:\.[0-9]{1,2})?', value):
            raise ValueError
        seen.add(number)
        delta = Decimal(value)
        if delta > 0:
            incoming += delta
        else:
            outgoing -= delta
    if not has_separator:
        raise ValueError
    return (f'入账 {incoming:.2f} 元 · 支出 {outgoing:.2f} 元 · 净收支 {incoming-outgoing:.2f} 元'
            + ('\n按资金账本统计，支出含退款，未扣预留。' if seen else '\n今天暂无已记流水。'))


def _daily(jobs, names, directory, lead, task_no):
    day = date.today()
    done = [j for j in jobs if j['status'] == 'done' and not _forwarded(j)
            and date.fromtimestamp(j.get('finishedAt', j['at'])) == day]
    done.sort(key=lambda j: j.get('finishedAt', j['at']), reverse=True)
    lines = [f'{day.isoformat()} · 本任务完成 {len(done)} 次回复']
    try:
        lines.append(_cash(_ledger(directory, lead), task_no, day))
    except (OSError, RuntimeError, ValueError, KeyError):
        lines.append('今日收支待核对，请检查工头的《资金账本.md》和流水格式。')
    if done:
        lines.append('最新成果' + ('（仅列最近 5 条）' if len(done) > 5 else ''))
        for j in done[:5]:
            lines.append(names[j['node']] + ' · ' + _result(j, names, 105))
        if any('finishedAt' not in j for j in done):
            lines.append('旧记录缺少完成时间，按开始日期归类。')
    return '\n'.join(lines)


def report(text, group, engine, flow, task, members):
    """Return None only for non-report messages, never for a bad report argument."""
    cmd = next((c for c in COMMANDS if text.startswith(c)), None)
    if not cmd or text == '进度':  # the original short status is also available in groups
        return None
    suffix = text[len(cmd):]
    if (suffix and not re.match(r'[\s：:，,、@]', suffix)
            and not (cmd == '进度' and any(m['name'] == suffix for m in members))):
        return None  # e.g. “进度怎么样了？” is a conversation, not a command.
    if group:
        return '请私聊机器人查看详细工作记录。'
    arg = suffix.lstrip(' \t\r\n　：:，,、@').strip()
    names = {m['id']: m['name'] for m in members}
    selected = list(names)
    if cmd == '进度':
        selected = [key for key, name in names.items() if name == arg]
        if len(selected) != 1:
            return '请发送「进度 成员名」，填写唯一的完整姓名。成员：' + '、'.join(names.values())
    elif arg:
        return f'请单独发送「{cmd}」。'

    jobs = [j for j in engine.jobs.values() if j['flow'] == flow['key'] and j['task'] == task['id']
            and j['node'] in names]
    if cmd == '工作日志':
        return _log(jobs, names)
    if cmd == '今日战报':
        lead = next(m for m in members if m['lead'])
        return _daily(jobs, names, engine.directory, lead, task['no'])

    # The board follows the desktop's current sessions. Logs and day totals
    # retain task history across handovers, never across other tasks.
    current = {k: context(engine.board, flow['key'], task['id'], k)[3]['sid'] for k in selected}
    by_node = {k: [] for k in selected}
    for job in jobs:
        if job['node'] in current and job['sid'] == current[job['node']]:
            by_node[job['node']].append(job)
    return '\n\n'.join(_member(names[k], by_node[k], names, cmd == '进度') for k in selected)
