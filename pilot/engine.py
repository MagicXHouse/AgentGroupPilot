"""SQLite is the source of truth. One reservation covers an entire conversation branch."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from . import account, codex_path, runtimes
from .coordination import build_prompt, check_session_scope, context, delegation, materials, split_reply, workspace
from .handoff import Handoff
from .models import selection
from .recovery import MAX_ATTEMPTS, plan

ACTIVE = ('running', 'waiting', 'paused', 'stopping', 'retrying', 'blocked')
BUDGET = 100


def uid():
    return uuid.uuid4().hex


class Chain:
    def __init__(self, board, flow, task, auto):
        self.id, self.stop = uid(), threading.Event()
        self.board, self.flow, self.task, self.auto = board, flow, task, auto
        self.chat_only = False
        self.remaining = BUDGET

    def get(self, node):
        return context(self.board, self.flow, self.task, node)


def _prune_windows(board, flow, node=None):
    """A saved layout may also contain panes from other teams or workflows."""
    def prune(windows):
        removed = [wid for wid, w in windows.items()
                   if w.get('flow') == flow and (node is None or w.get('node') == node)]
        for wid in removed:
            del windows[wid]
        for w in windows.values():
            pair = w.get('compare') or {}
            if pair.get('a') in removed or pair.get('b') in removed:
                w.pop('compare', None)
        return removed

    closed = prune(board['windows'])
    for layout in [*board['presets'], board.get('last')]:
        if layout:
            removed = prune(layout['wins'])
            layout['rows'] = [r for r in layout['rows'] if r['id'] not in removed]
    return closed


class Engine:
    def __init__(self, directory, emit, runner=runtimes.run):
        self.directory, self.emit, self.runner = Path(directory), emit, runner
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.flow_changed = threading.Condition(self.lock)
        self.flow_modes = {}
        self.active, self.busy, self.threads = {}, {}, set()
        self.handoffs = {}
        self.account_info = {}
        self.account_stop = threading.Event()
        self.account_reader = None
        self.account_binary = None
        self.check_stop = threading.Event()
        self.check_thread = None
        self.pending_codex = None
        self.db = sqlite3.connect(self.directory / 'pilot.sqlite3', check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS board(rev INTEGER, value TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, provider_id TEXT, cwd TEXT, perm TEXT);
            CREATE TABLE IF NOT EXISTS session_changes(
                sid TEXT PRIMARY KEY, provider_id TEXT, cwd TEXT, perm TEXT, dsh_root TEXT);
        """)
        row = self.db.execute('SELECT * FROM board').fetchone()
        self.rev, self.board = (row[0], json.loads(row[1])) if row else (0, None)
        self.jobs = {}
        for (value,) in self.db.execute('SELECT value FROM jobs ORDER BY rowid').fetchall():
            job = json.loads(value)
            if job['status'] in ACTIVE:
                job.pop('retryAt', None)
                job.pop('retryLeft', None)
                job.update(status='unknown', error='上次运行中断，结果待核对。未自动重派。')
                self._save(job)
            self.jobs[job['id']] = job

    def _save(self, job):
        with self.db:
            self.db.execute('INSERT INTO jobs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                            (job['id'], json.dumps(job, ensure_ascii=False)))

    def update(self, job, **changes):
        with self.lock:
            job.update(changes)
            self._save(job)
            self.emit(dict(kind='job', job=job.copy()))

    def handle(self, request):
        source, cmd = request['window'], request['cmd']
        if cmd == 'checkDocs':
            error = ''
            try:
                folder = request['folder']
                cwd = Path(folder) if folder else self.directory / 'workspaces' / request['node']
                if folder and (not cwd.is_absolute() or not cwd.is_dir()):
                    raise ValueError('请填写有效的工作目录绝对路径，或留空')
                materials(cwd.resolve(), request['docs'])
            except (OSError, ValueError, RuntimeError) as exc:
                error = str(exc)
            self.emit(dict(kind='docsChecked', target=source, token=request['token'], error=error))
            return
        with self.lock:
            if cmd == 'hello':
                self.emit(dict(kind='hello', target=source, board=self.board, rev=self.rev, turnBudget=BUDGET,
                               flowModes=self.flow_modes.copy(), modelPicker=True, globalAccess=True,
                               accessSwitch=True, dshRoots=self._dsh_roots(), deleteNode=True,
                               handoffs=[h.snapshot() for h in self.handoffs.values()],
                               jobs=list(self.jobs.values()), defaults=runtimes.detect(), account=self.account_info,
                               bookmarks=True, runtimeCheck=True))
            elif cmd in ('pauseFlow', 'resumeFlow', 'stopFlow'):
                if source != 'main' or not self.board or request['flow'] != self.board['work'] or not request['flow']:
                    raise ValueError('请在主画布核对当前工作流后再操作。')
                self._control_flow(request['flow'], cmd)
            elif cmd == 'handoff':
                if self.flow_modes.get(request['flow']) in ('paused', 'stopping'):
                    raise ValueError('工作流暂停或停止中，暂时不能发起交接。')
                handoff = Handoff(self, request)
                self._begin_flow(handoff.flow)
                worker = threading.Thread(target=handoff.run, daemon=True)
                self.handoffs[handoff.id] = handoff
                self.threads.add(worker)
                handoff.publish('准备交接')
                worker.start()
            elif cmd == 'cancelHandoff':
                handoff = self.handoffs.get(request['id'])
                if handoff:
                    handoff.cancel()
            elif cmd == 'checkRuntime' and source == 'main' and self.board:
                self._check_runtime()
            elif cmd == 'handled':
                job = self.jobs.get(request['jobId'])
                if job and job.get('needsReply'):
                    self.update(job, needsReply=False)
            elif cmd == 'bookmark':
                job = self.jobs.get(request['jobId'])
                if not job or type(request.get('value')) is not bool:
                    raise ValueError('这条对话已不可用')
                updated = dict(job, bookmarked=request['value'])
                self._save(updated)
                job.update(updated)
                self.emit(dict(kind='bookmark', jobId=job['id'], value=job['bookmarked']))
            elif cmd == 'refreshAccount' and source == 'main' and self.board:
                self._refresh_account()
            elif cmd in ('save', 'deleteFlow', 'deleteNode'):
                try:
                    if cmd == 'deleteNode':
                        if source != 'main' or request.get('confirmed') is not True:
                            raise ValueError('请在主画布确认删除节点。')
                        self._delete_node(request)
                    elif cmd == 'deleteFlow':
                        if source != 'main':
                            raise ValueError('请在主画布删除工作流')
                        self._delete_flow(request['flow'], request['rev'])
                    else:
                        grant = request.get('grantGlobal') if source == 'main' else None
                        change = request.get('accessChange')
                        if change is not None and source != 'main':
                            raise ValueError('请在主画布确认会话权限和目录。')
                        self._store(request['board'], request['rev'], grant=grant, change=change)
                except Exception as exc:
                    self.emit(dict(kind='reset', target=source, board=self.board, rev=self.rev,
                                   message=str(exc)))
            elif cmd == 'stop':
                chain = self.active.get(request['chain'])
                if chain:
                    self._stop_chains([chain])
            elif cmd in ('retryNow', 'cancelRetry'):
                self._control_retry(request)
            elif cmd in ('send', 'retry'):
                if request['rev'] != self.rev:
                    raise ValueError('配置有变化，请核对后再发送')
                if cmd == 'retry':
                    request = self._retry_request(request)
                self.start(request, source)

    def _set_mode(self, key, mode):
        # Freeze the remaining delay synchronously, including a quick pause/resume.
        if mode in ('paused', 'running'):
            now = time.time()
            for job in self.jobs.values():
                if job['flow'] == key and job['status'] == 'retrying':
                    if mode == 'paused':
                        self.update(job, retryLeft=max(0, job['retryAt'] - now), retryAt=None)
                    elif job.get('retryLeft') is not None:
                        self.update(job, retryAt=now + job['retryLeft'], retryLeft=None)
        if mode == 'running':
            self.flow_modes.pop(key, None)
        else:
            self.flow_modes[key] = mode
        self.emit(dict(kind='flowState', flow=key, mode=mode))
        self.flow_changed.notify_all()

    def _begin_flow(self, key):
        if self.flow_modes.get(key) == 'stopped':
            self._set_mode(key, 'running')

    def finish_flow_stop(self, key):
        if (self.flow_modes.get(key) == 'stopping'
                and not any(c.flow == key for c in self.active.values())
                and not any(h.flow == key for h in self.handoffs.values())):
            self._set_mode(key, 'stopped')

    def _stop_chains(self, chains):
        ids = {c.id for c in chains}
        for chain in chains:
            chain.stop.set()
        self.flow_changed.notify_all()
        for job in self.jobs.values():
            if job['chain'] in ids and job['status'] in ACTIVE:
                self.update(job, status='stopping', retryAt=None, retryLeft=None)

    def _control_flow(self, key, cmd):
        mode = self.flow_modes.get(key)
        if mode == 'stopping':
            return
        chains = [c for c in self.active.values() if c.flow == key]
        if cmd == 'pauseFlow':
            if mode != 'paused':
                self._set_mode(key, 'paused')
        elif cmd == 'resumeFlow':
            if mode == 'paused':
                if any(c.chat_only for c in chains):
                    raise ValueError('请等暂停期间的单聊完成，再继续工作流。')
                self._set_mode(key, 'running')
        else:
            self._set_mode(key, 'stopping')
            self._stop_chains(chains)
            for handoff in self.handoffs.values():
                if handoff.flow == key:
                    handoff.cancel()
            self.finish_flow_stop(key)

    def wait_for_flow(self, key, stop, on_pause):
        """Called with the engine lock. Waiting releases it, including nested acquisitions."""
        if not stop.is_set() and self.flow_modes.get(key) == 'paused':
            on_pause()
            self.flow_changed.wait_for(lambda: stop.is_set() or self.flow_modes.get(key) != 'paused')
        if stop.is_set():
            raise InterruptedError('已停止')

    def _checkpoint(self, chain, job, reason):
        if chain.chat_only:
            if chain.stop.is_set():
                raise InterruptedError('已停止')
            return
        before = job['status']
        self.wait_for_flow(chain.flow, chain.stop,
                           lambda: self.update(job, status='paused', pauseReason=reason))
        if job['status'] == 'paused':
            self.update(job, status=before, pauseReason='')

    def _check_runtime(self):
        # Probe the selected Codex session (or another Codex member of this team).
        # Ignore any executable or folder supplied by the caller.
        board = self.board
        flow = next((f for f in board['flows'] if f['key'] == board['work']), None)
        member = None
        task = flow and next((t for t in flow['tasks'] if t['id'] == flow.get('task')), None)
        if task:
            members = [n for n in flow['members'] if n.get('teamId') == task.get('teamId')]
            for node in sorted(members, key=lambda n: n['id'] != flow.get('selected')):
                run = node['runs']['*' if node['share'] else task['id']][-1]
                if run['tool'] == 'Codex':
                    member = node
                    break
        writable = bool(member and runtimes.can_write(member['perm']))
        full = bool(member and member['perm'] == runtimes.GLOBAL_ACCESS)
        label = member['name'] + ' · ' + member['perm'] if member else '本机目录 · 只读'
        self.check_stop.set()
        stop = self.check_stop = threading.Event()
        self.emit(dict(kind='runtimeCheck', target='main', pending=True, label=label))

        def check():
            try:
                cwd = workspace(self.directory, member) if member else self.directory
                result = runtimes.check_environment(board['settings'], cwd, writable, stop, full)
            except Exception as exc:
                result = dict(ok=False, message=str(exc)[:420] or '检查失败，请重试。')
            with self.lock:
                if not stop.is_set():
                    if result.get('ok') and result.get('codexPath'):
                        self._verified_codex(board['settings'].get('codex', ''), result['codexPath'])
                    self.emit(dict(kind='runtimeCheck', target='main', label=label, checkedAt=time.time(), **result))

        self.check_thread = threading.Thread(target=check, daemon=True)
        self.check_thread.start()

    def _verified_codex(self, saved, binary):
        with self.lock:
            if self.board['settings'].get('codex', '') == saved:
                self.pending_codex = saved, binary
                self._save_codex_if_idle()

    def _save_codex_if_idle(self):
        # An active chain owns its settings snapshot. Merge only the path into
        # the latest board once all chains finish, without closing open editors.
        if self.active or self.handoffs or not self.pending_codex:
            return
        saved, binary = self.pending_codex
        self.pending_codex = None
        settings = self.board['settings']
        if (settings.get('codex', '') != saved or codex_path.valid(saved)
                or not codex_path.valid(binary)):
            return
        board = dict(self.board, settings=dict(settings, codex=binary))
        try:
            self._store(board, self.rev, codex_repaired=True)
        except sqlite3.Error:
            self.emit(dict(kind='error', target='main', message='已找到 Codex，路径保存失败，请稍后重新检查。'))

    def _publish_account(self, **changes):
        self.account_info = {**self.account_info, **changes}
        self.emit(dict(kind='account', account=self.account_info))

    def _refresh_account(self):
        # Called under lock. Only one CLI reads account data for all windows.
        if self.account_info.get('pending') or self.account_stop.is_set():
            return
        binary = self.board['settings'].get('codex', '')
        if binary != self.account_binary:
            self.account_binary, self.account_info = binary, {}
        known = self.account_info.get('threads', {})
        providers = list(dict.fromkeys(
            j['provider'] for j in reversed(self.jobs.values())
            if j['tool'] == 'Codex' and j.get('provider') and not j.get('model')
            and j['provider'] not in known))[:24]
        self._publish_account(pending=True)
        started = time.time()

        def read():
            try:
                info = account.read(binary, self.directory, self.account_stop, providers)
            except Exception:
                info = dict(error='暂时无法读取 Codex 额度')
            with self.lock:
                if self.account_stop.is_set():
                    return
                if self.board['settings'].get('codex', '') != binary:
                    self.account_info = {}
                    self._refresh_account()
                    return
                # A running turn may already have supplied fresher limits.
                if self.account_info.get('checkedAt', 0) > info.get('checkedAt', started):
                    info = {k: v for k, v in info.items() if k not in ('checkedAt', 'error', 'windows')}
                else:
                    info.setdefault('windows', [])
                    info.setdefault('error', '')
                    info.setdefault('checkedAt', 0)
                info['threads'] = {**known, **info.get('threads', {})}
                self._publish_account(pending=False, **info)

        self.account_reader = threading.Thread(target=read, daemon=True)
        self.account_reader.start()

    def _limits_updated(self, snapshot):
        with self.lock:
            windows = account.windows(snapshot, self.account_info.get('windows', []))
            if windows and windows != self.account_info.get('windows'):
                self._publish_account(windows=windows, checkedAt=time.time(), error='')

    def _delete_flow(self, key, rev):
        if rev != self.rev or self.board['work'] != key:
            raise ValueError('当前工作流有变化，请核对后再删除')
        if any(h.flow == key for h in self.handoffs.values()):
            raise ValueError('此工作流正在交接，请完成或取消交接后再删除。')
        if any(chain.flow == key for chain in self.active.values()):
            raise ValueError('此工作流还有成员正在工作，请先停止协作或等它完成')
        board = deepcopy(self.board)
        target = next((f for f in board['flows'] if f['key'] == key), None)
        if target is None:
            raise ValueError('找不到要删除的工作流')
        board['flows'].remove(target)
        board['work'] = board['flows'][0]['key'] if board['flows'] else None

        board['presets'] = [p for p in board['presets'] if p['flow'] != key]
        if board.get('last', {}).get('flow') == key:
            del board['last']
        closed = _prune_windows(board, key)

        ids = [j['id'] for j in self.jobs.values() if j['flow'] == key]
        sessions = {r['sid'] for node in target['members']
                    for runs in node['runs'].values() for r in runs}
        sessions.update(self.jobs[jid]['sid'] for jid in ids)
        # Never touch files or provider-side threads. Publish only after commit.
        with self.db:
            self.db.executemany('DELETE FROM jobs WHERE id=?', ((i,) for i in ids))
            self.db.executemany('DELETE FROM sessions WHERE sid=?', ((s,) for s in sessions))
            self.db.executemany('DELETE FROM session_changes WHERE sid=?', ((s,) for s in sessions))
            self.db.execute('UPDATE board SET rev=?, value=?',
                            (rev + 1, json.dumps(board, ensure_ascii=False)))
        for jid in ids:
            del self.jobs[jid]
        self.rev, self.board = rev + 1, board
        self.flow_modes.pop(key, None)
        self.emit(dict(kind='flowDeleted', flow=key, closed=closed, board=board, rev=self.rev))

    def _check_team_idle(self, flow, member):
        key = flow['key']
        team = {t['id'] for t in flow['tasks'] if t.get('teamId') == member.get('teamId')}
        if (any(c.flow == key and c.task in team for c in self.active.values())
                or any(h.flow == key and h.task in team for h in self.handoffs.values())):
            raise ValueError('团队仍在协作或交接，请等本轮结束后再操作。')
        return team

    def _delete_node(self, request):
        key, task, ident = request['flow'], request['task'], request['node']
        if not self.board or request['rev'] != self.rev or self.board['work'] != key:
            raise ValueError('画布已变化，请重新确认要删除的节点。')
        board = deepcopy(self.board)
        flow, current, member, _, _ = context(board, key, task, ident)
        if flow['task'] != task:
            raise ValueError('当前任务已切换，请重新确认要删除的节点。')
        team = self._check_team_idle(flow, member)

        flow['members'].remove(member)
        for other in flow['members']:
            if ident in other.get('to', []):
                other['to'].remove(ident)
        for item in flow['tasks']:
            if item['id'] in team:
                item.get('codexByMember', {}).pop(ident, None)
        if flow.get('selected') == ident:
            flow['selected'] = next((n['id'] for n in flow['members']
                                     if n.get('teamId') == current.get('teamId')), None)
        closed = _prune_windows(board, key, ident)

        # Keep the original messages and display name. Drop only local session
        # bindings, never the provider's threads or the member's files.
        if any(j.get('flow') == key and j.get('node') == ident for j in self.jobs.values()):
            flow.setdefault('removedNames', {})[ident] = member['name']
        sessions = [(r['sid'],) for runs in member['runs'].values() for r in runs]
        with self.db:
            self.db.executemany('DELETE FROM sessions WHERE sid=?', sessions)
            self.db.executemany('DELETE FROM session_changes WHERE sid=?', sessions)
            self.db.execute('UPDATE board SET rev=?, value=?',
                            (self.rev + 1, json.dumps(board, ensure_ascii=False)))
        self.rev, self.board = self.rev + 1, board
        self.emit(dict(kind='nodeDeleted', flow=key, node=ident, closed=closed,
                       board=board, rev=self.rev, dshRoots=self._dsh_roots()))

    def _dsh_roots(self):
        # The UI represents the per-member managed workspace by a blank field.
        managed = (self.directory / 'workspaces').resolve()
        return {sid: '' if Path(root).parent == managed else root
                for sid, root in self.db.execute('SELECT sid,dsh_root FROM session_changes WHERE dsh_root IS NOT NULL')}

    def session_scope(self, sid, saved):
        """Keep the last verified provider binding until the next successful resume."""
        with self.lock:
            change = self.db.execute('SELECT cwd,perm FROM session_changes WHERE sid=? AND provider_id=?',
                                     (sid, saved[0])).fetchone()
            return change or saved[1:]

    def _access_change(self, board, change):
        # Called under the engine lock. Only bind the current sessions of this
        # member, never archived sessions or a provider supplied by the client.
        if (not isinstance(change, dict) or change.get('confirmed') is not True
                or board['work'] != self.board['work'] or change.get('mode') not in ('keep', 'fresh')):
            raise ValueError('请重新确认会话处理方式。')
        key = board['work']
        flow = next(f for f in self.board['flows'] if f['key'] == key)
        updated = next(f for f in board['flows'] if f['key'] == key)
        old, new = (next(n for n in f['members'] if n['id'] == change['node']) for f in (flow, updated))
        if new['perm'] not in ('只读', '允许写入', runtimes.GLOBAL_ACCESS):
            raise ValueError('未知的权限设置。')
        self._check_team_idle(flow, old)
        cwd = str(workspace(self.directory, new))
        changes = []
        for scope, runs in old['runs'].items():
            if not runs:
                continue
            previous = runs[-1]
            sid = previous['sid']
            current = new['runs'][scope][-1]
            row = self.db.execute(
                'SELECT s.provider_id,coalesce(c.dsh_root,s.cwd) FROM sessions s '
                'LEFT JOIN session_changes c ON c.sid=s.sid AND c.provider_id=s.provider_id WHERE s.sid=?',
                (sid,)).fetchone()
            if not row:
                continue
            # Harness 0.2.2 restores its original writable root even after
            # working-directory/set. Remember it across read-only moves and restarts.
            root = row[1] if previous['tool'] == 'DeepSeek' else None
            requires_new = root and new['perm'] == '允许写入' and Path(root) != Path(cwd)
            if requires_new and sid == current['sid']:
                raise ValueError('DeepSeek 的写入范围仍在原目录，请选择新建会话。')
            if change['mode'] == 'fresh' or requires_new:
                if sid == current['sid'] or self.db.execute('SELECT 1 FROM sessions WHERE sid=?',
                                                           (current['sid'],)).fetchone():
                    raise ValueError('请为已使用的会话创建空白会话。')
                continue
            if current['sid'] != sid or current['tool'] != previous['tool']:
                raise ValueError('会话或工具已变化，请重新核对。')
            changes.append((sid, row[0], cwd, new['perm'], root))
        return changes

    def _store(self, board, rev, *, codex_repaired=False, grant=None, change=None):
        if rev != self.rev:
            raise ValueError('其他窗口刚保存了修改，本窗已同步，请重试')
        # A general board save or template must not grant full access implicitly.
        def grants(data):
            return {(f['key'], n['id']) for f in (data or {}).get('flows', [])
                    for n in f.get('members', []) if n.get('perm') == runtimes.GLOBAL_ACCESS}
        added = grants(board) - grants(self.board)
        if added and (not grant or added != {(board['work'], grant)}):
            raise ValueError('请在主画布的节点配置中单独确认该成员的全局读写权限。')
        if self.board and not {f['key'] for f in self.board['flows']}.issubset(
                f['key'] for f in board['flows']):
            raise ValueError('请使用「删除当前工作流」并确认删除')
        if self.board:
            members = {(f['key'], n['id']) for f in board['flows'] for n in f['members']}
            if any((f['key'], n['id']) not in members for f in self.board['flows'] for n in f['members']):
                raise ValueError('请在主画布右键选择「删除节点」并确认。')
        for handoff in self.handoffs.values():
            handoff.validate(board)
        changes = self._access_change(board, change) if change is not None else []
        for chain in self.active.values():
            # A manual switch can race a sender which hasn't reserved its recipients yet.
            team = next(f for f in self.board['flows'] if f['key'] == chain.flow)
            task = next(t for t in team['tasks'] if t['id'] == chain.task)
            for member in team['members']:
                if member.get('teamId') != task.get('teamId'):
                    continue
                sid = member['runs']['*' if member['share'] else chain.task][-1]['sid']
                if context(board, chain.flow, chain.task, member['id'])[3]['sid'] != sid:
                    raise ValueError('相关任务仍在协作，请等它完成再交接。')
            # Window positions, task selection and unrelated tasks remain editable.
            for sid, owner in self.busy.items():
                if owner != chain.id:
                    continue
                job = next(j for j in reversed(self.jobs.values()) if j['sid'] == sid)
                new = context(board, chain.flow, chain.task, job['node'])
                old = chain.get(job['node'])
                def settings(ctx):
                    flow, task, node, run, _ = ctx
                    fields = {k: v for k, v in node.items() if k not in ('x', 'y', 'runs')}
                    return flow['goal'], task, fields, run['sid']
                if settings(new) != settings(old) or board['settings'] != chain.board['settings']:
                    raise ValueError('成员正在工作，请先停止协作再修改它的配置或交接')
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO session_changes VALUES(?,?,?,?,?)', changes)
            self.db.execute('DELETE FROM board')
            self.db.execute('INSERT INTO board VALUES(?,?)',
                            (rev + 1, json.dumps(board, ensure_ascii=False)))
        self.rev, self.board = rev + 1, board
        self.emit(dict(kind='board', board=board, rev=self.rev, codexRepaired=codex_repaired,
                       dshRoots=self._dsh_roots()))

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

    def start(self, req, source):
        if any(h.covers(req['flow'], req['task']) for h in self.handoffs.values()):
            raise ValueError('此任务有成员正在交接，请等交接结束再发送。')
        chain = Chain(self.board, req['flow'], req['task'], bool(req['auto']))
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
        self._begin_flow(chain.flow)
        self.active[chain.id] = chain
        self.busy[sid] = chain.id
        retry = req.get('retryOf') if req.get('cmd') == 'retry' else None
        pending = next((j for j in reversed(self.jobs.values())
                        if j.get('needsReply') and j['sid'] == sid and j['task'] == chain.task), None)
        job = self._new(chain, ctx, '你', req['text'], targets, retry)
        if pending and not chain.chat_only:
            self.update(pending, needsReply=False)
        if retry:
            self.emit(dict(kind='retried', target=source, retryOf=retry))
        elif not targets:
            self.emit(dict(kind='sent', target=source, draft=req['draft'], text=req['text']))
        worker = threading.Thread(target=self._root, args=(chain, ctx, job), daemon=True)
        self.threads.add(worker)
        worker.start()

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
                    job['requestedModel'] = settings.get('model') or 'deepseek-v4-flash'
            self.jobs[job['id']] = job
            self.update(job)
            return job

    def _root(self, chain, ctx, job):
        try:
            self._branch(chain, ctx, job, [])
        finally:
            with self.lock:
                self.active.pop(chain.id, None)
                self.busy = {k: v for k, v in self.busy.items() if v != chain.id}
                self.threads.discard(threading.current_thread())
                self.finish_flow_stop(chain.flow)
                self._save_codex_if_idle()

    def _branch(self, chain, ctx, job, ancestors):
        node, run = ctx[2:4]
        route = ancestors + [node['id']]
        try:
            for step in range(4):
                peers = {m['id'] for m in ctx[4]} - set(route)
                can_send = chain.auto and len(route) < 4 and step < 3
                if job['targets']:
                    calls = [dict(to=k, message=job['text']) for k in job['targets']]
                    names = [chain.get(c['to'])[2]['name'] for c in calls]
                    answer = '由你指定协作 · ' + '、'.join(names)
                else:
                    answer = self._turn(chain, ctx, job, peers if can_send else set(), not ancestors)
                    if chain.auto and answer.startswith('```agp'):
                        self.update(job, answer=answer)
                    calls = delegation(answer, peers if can_send else set()) if chain.auto else []
                with self.lock:
                    if chain.stop.is_set():
                        raise InterruptedError('已停止')
                    if not calls:
                        answer, requested = split_reply(answer)
                        self.update(job, status='done', answer=answer,
                                    needsReply=requested and not ancestors and not chain.chat_only)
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
                if not all(text for _, text in replies):
                    failed = '、'.join(name for name, text in replies if not text)
                    raise RuntimeError(f'{failed} 没有完成，请查看原对话。未自动汇总。')
                results = [dict(name=k, reply=v) for k, v in replies]
                if job['targets']:
                    results.insert(0, dict(name='用户指定的评审内容', reply=job['text']))
                feedback = json.dumps(results, ensure_ascii=False)
                if len(feedback) > 96000:
                    raise ValueError('回传内容超过 96000 字，请查看原对话后手动处理')
                with self.lock:
                    self._checkpoint(chain, job, '待汇总')
                    prior = job
                    job = self._new(chain, ctx, '协作回传', feedback)
                    self.update(prior, status='done')
        except Exception as exc:
            cancelled = chain.stop.is_set()
            self.update(job, status='stopped' if cancelled else 'failed',
                        writerBusy=isinstance(exc, runtimes.WriterBusy),
                        error='已停止本次协作' if cancelled else (str(exc)[:600] or '运行失败'))
        finally:
            with self.lock:
                self.busy.pop(run['sid'], None)

    def _reserve(self, chain, calls, source):
        # Validate the entire batch before starting any one recipient.
        with self.lock:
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
            if job['status'] == 'blocked' and req.get('confirmed') is not True:
                raise ValueError('请核对原会话和工作目录，确认可以重试。')
            self._begin_retry(job)
        self.flow_changed.notify_all()

    def _begin_retry(self, job):
        self.update(job, status='running', attempt=job['attempt'] + 1, answer='', error='',
                    retryAt=None, retryLeft=None, retryReason='')

    def _turn(self, chain, ctx, job, permissions, facing_user):
        # Keep the same job, parent futures, session and dispatch budget. No replay
        # of the root request, already completed siblings or delegation parsing.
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
                                            facing_user and job['source'] == '你'):
                        raise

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
        # Standalone questions retain edit/resend. Peer requests and summaries
        # stay attached to the original collaboration until recovery or stop.
        if delay is None and direct:
            return False
        paused = self.flow_modes.get(chain.flow) == 'paused'
        self.update(job, status='retrying' if delay is not None else 'blocked', error=error,
                    retryAt=time.time() + delay if delay is not None and not paused else None,
                    retryLeft=delay if paused else None)
        while not chain.stop.is_set():
            if job['status'] == 'running':
                return True
            if direct and job['status'] == 'blocked':
                return False
            deadline = job.get('retryAt')
            remaining = deadline - time.time() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                self._begin_retry(job)
                return True
            self.flow_changed.wait(remaining)
        raise InterruptedError('已停止')

    def _attempt(self, chain, ctx, job, permissions, facing_user):
        flow, task, node, run, peers = ctx
        with self.lock:
            self._checkpoint(chain, job, '待发送')
        if chain.chat_only:
            node = dict(node, perm='只读')
        sid = run['sid']
        cwd = workspace(self.directory, node)
        writable = runtimes.can_write(node['perm'])
        with self.lock:
            row = self.db.execute('SELECT * FROM sessions WHERE sid=?', (sid,)).fetchone()
            previous_turn = None
            if row and run['tool'] == 'Codex':
                previous_turn = next((j['turn'] for j in reversed(self.jobs.values())
                                      if j['sid'] == sid and j.get('provider') == row[1] and j.get('turn')), None)
        if row:
            check_session_scope(self, sid, row[1:], cwd, ctx[2]['perm'])
        filtered = [m for m in peers if m['id'] in permissions]
        docs = materials(cwd, node['docs'])
        config = dict(chain.board['settings'], references=[d['folder'] for d in docs if 'folder' in d],
                      global_access=writable and node['perm'] == runtimes.GLOBAL_ACCESS,
                      on_limits=self._limits_updated, previous_turn=previous_turn,
                      on_codex_path=self._verified_codex)
        if run['tool'] == 'Codex':
            config.update(codexModel=job['requestedModel'], codexEffort=job['requestedEffort'])
        prompt = build_prompt((flow, task, node, run, filtered), cwd, job['source'],
                              job['text'], bool(permissions), docs, facing_user=facing_user)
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

        def progress(text):
            nonlocal last
            if text and time.monotonic() - last > .35:
                last = time.monotonic()
                self.update(job, answer=split_reply(text)[0])

        # Loading reference files can take long enough for a pause or stop to arrive.
        with self.lock:
            self._checkpoint(chain, job, '待发送')
        return self.runner(config, run['tool'], cwd, writable,
                           row[1] if row else '', prompt, chain.stop, track, progress)

    def close(self):
        with self.lock:
            self.check_stop.set()
            self.account_stop.set()
            for handoff in self.handoffs.values():
                handoff.cancel()
            for chain in self.active.values():
                chain.stop.set()
            self.flow_changed.notify_all()
            pending = list(self.threads)
        for worker in pending:
            worker.join(timeout=8)
        if self.account_reader:
            self.account_reader.join(timeout=2)
        if self.check_thread:
            self.check_thread.join(timeout=2)
        if not self.threads:
            self.db.close()
