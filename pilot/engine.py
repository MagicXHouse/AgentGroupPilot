"""SQLite is the source of truth. One reservation covers an entire conversation branch."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import threading
import time

from . import account, codex_path, foreman, rejoin, runtimes, studio_install, hotupdate
from .coordination import context, materials, workspace
from .workflow import BUDGET
from .wecom import WeCom

ACTIVE = ('running', 'waiting', 'paused', 'stopping', 'retrying', 'blocked')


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
        self.default_runner = runtimes.run
        self.updates = hotupdate.Updates()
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
        studio_install.activate(self.db)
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
        # Recovery is offered only. Startup never schedules work or reserves a session.
        self.restorable = {
            job['id']: [frame.job['node'] for frame in frames]
            for job in self.jobs.values()
            if (frames := rejoin.interrupted(self.board, self.jobs, job))
        }
        with self.lock:
            for flow in (self.board or {}).get('flows', []):
                try:
                    foreman.reconcile(self, flow)
                except (KeyError,TypeError,ValueError,OSError,StopIteration):
                    # An unavailable studio must not prevent unrelated workflows from opening.
                    continue
            self.wecom = WeCom(self)

    def _save(self, job):
        with self.db:
            self._write_job(job)

    def _write_job(self, job):
        self.db.execute('INSERT INTO jobs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                        (job['id'], json.dumps(job, ensure_ascii=False)))

    def _check_restorable(self):
        # An ordinary new message or a manual handoff can supersede a saved path.
        for key in list(self.restorable):
            if key not in self.jobs or not rejoin.interrupted(self.board, self.jobs, self.jobs[key]):
                self.restorable.pop(key)
                self.emit(dict(kind='forgetRecovery', jobId=key))

    def update(self, job, **changes):
        with self.lock:
            if changes.get('status') in ('done', 'failed', 'stopped') and job['status'] in ACTIVE:
                changes['finishedAt'] = time.time()
            job.update(changes)
            self._save(job)
            self.emit(dict(kind='job', job=job.copy()))
            # Observe committed transitions, not streamed tokens. A notification
            # failure must never re-run a model or turn successful work into failure.
            if not changes or 'status' in changes:
                chain = self.active.get(job.get('chain'))
                if chain:
                    try:
                        self.wecom.job_status(chain, job)
                    except Exception:
                        self.wecom.state, self.wecom.detail = 'warning', '异常通知未能入队，请在电脑核对任务。'

    def handle(self, request):
        source, cmd = request['window'], request['cmd']
        if cmd == 'hotUpdate':
            self.updates.handle(self, request)
            return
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
                               handoffs=[h.snapshot() for h in self.handoffs.values()], restorable=self.restorable.copy(),
                               jobs=list(self.jobs.values()), defaults=runtimes.detect(), account=self.account_info,
                               bookmarks=True, runtimeCheck=True, hotUpdate=True, wecom=self.wecom.snapshot() if source == 'main' else None))
            elif cmd in ('pauseFlow', 'resumeFlow', 'stopFlow'):
                if source != 'main' or not self.board or request['flow'] != self.board['work'] or not request['flow']:
                    raise ValueError('请在主画布核对当前工作流后再操作。')
                self._control_flow(request['flow'], cmd)
            elif cmd == 'handoff':
                if self.flow_modes.get(request['flow']) in ('paused', 'stopping'):
                    raise ValueError('工作流暂停或停止中，暂时不能发起交接。')
                handoff = self.updates.modules(request['flow']).handoff.Handoff(self, request)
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
            elif cmd == 'wecom':
                if request.get('action')=='connect' and source=='main':
                    self.updates.bind(self,request.get('flow'))
                self.wecom.configure(request)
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
            elif cmd in ('takeover', 'deskTakeover'):
                self.workflow(self.jobs.get(request.get('jobId'),{}).get('flow'))._takeover(request)
            elif cmd in ('retryNow', 'cancelRetry'):
                self.workflow(self.jobs.get(request.get('jobId'),{}).get('flow'))._control_retry(request)
            elif cmd in ('send', 'retry'):
                if request['rev'] != self.rev:
                    raise ValueError('配置有变化，请核对后再发送')
                if cmd == 'retry':
                    request = self.workflow(request['flow'])._retry_request(request)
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
                self.update(job, status='stopping', userStopped=True, retryAt=None, retryLeft=None)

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
        detach = self.wecom.config.get('flow') == key
        with self.db:
            if detach:
                self.db.execute('DELETE FROM wecom_config')
            self.db.executemany('DELETE FROM jobs WHERE id=?', ((i,) for i in ids))
            self.db.executemany('DELETE FROM sessions WHERE sid=?', ((s,) for s in sessions))
            self.db.executemany('DELETE FROM session_changes WHERE sid=?', ((s,) for s in sessions))
            self.db.execute('UPDATE board SET rev=?, value=?',
                            (rev + 1, json.dumps(board, ensure_ascii=False)))
        for jid in ids:
            del self.jobs[jid]
        self.rev, self.board = rev + 1, board
        if detach:
            self.wecom.detached()
        self.updates.forget(self,key)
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
        pin = flow.get('liaison') or {}
        if ident == pin.get('node') or ident in pin.get('members', []):
            raise ValueError('该节点已绑定制片联络台，请先调整联络台绑定。')
        cfg = self.wecom.config
        for bound in (cfg, cfg.get('studio') or {}):
            if bound.get('flow') == key and ident in bound.get('members', []):
                raise ValueError('该节点已绑定企业微信，请先在企业微信设置中解除绑定。')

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
        self._check_restorable()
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
        self._check_restorable()
        self.emit(dict(kind='board', board=board, rev=self.rev, codexRepaired=codex_repaired,
                       dshRoots=self._dsh_roots()))

    def workflow(self, key):
        return self.updates.modules(key).workflow.Workflow(self)

    def start(self, req, source, **options):
        return self.workflow(req['flow']).start(req, source, **options)

    def prepare_handoff_turn(self, flow, task, config):
        self.workflow(flow['key']).prepare_handoff_turn(flow, task, config)

    def _receive_wecom(self, link, body):
        # Resolve the router at delivery time, under the same lock as the version switch.
        with self.lock:
            self.wecom.receive(link, body)

    def _wecom_status(self, link, state, message):
        with self.lock:
            self.wecom.status(link, state, message)

    def close(self):
        with self.lock:
            self.wecom.close()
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
            self.updates.close()
            self.db.close()
