"""One child process per live turn. Only accept correlated completion events."""
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
import uuid

from . import codex_path, models, references
from .recovery import PreflightError, ProviderError

HIDDEN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
WINDOWS = os.name == 'nt'
PROBE_SECONDS = 30
GLOBAL_ACCESS = '全局读写'
SANDBOX_TYPES = {'read-only': 'readOnly', 'workspace-write': 'workspaceWrite',
                 'danger-full-access': 'dangerFullAccess'}


def can_write(permission):
    return permission in ('允许写入', GLOBAL_ACCESS)


def sandbox_mode(writable, global_access):
    # A read-only turn (e.g. handoff) always overrides the node's normal access.
    if not writable:
        return 'read-only'
    return 'danger-full-access' if global_access is True else 'workspace-write'


def detect():
    return {
        'codex': codex_path.resolve(),
        'dsh': os.getenv('AGP_DSH') or shutil.which('dsh') or '',
        'model': 'deepseek-v4-flash',
        'codexModel': '',
        'codexEffort': '',
    }


class Peer:
    timeout = 90

    def __init__(self, args, cwd, env, stop):
        self.stop, self.serial = stop, 0
        self.submitted = False
        self.inbox, self.early = queue.Queue(), []
        self.proc = subprocess.Popen(
            args, cwd=cwd, env=env, creationflags=HIDDEN,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(message, dict):
                    self.inbox.put(message)
        finally:
            self.inbox.put(None)

    def _next(self, deadline):
        while not self.stop.is_set():
            if time.monotonic() >= deadline:
                raise TimeoutError('等待运行时超时，请核对会话后再试')
            try:
                item = self.inbox.get(timeout=.2)
            except queue.Empty:
                continue
            if item is None:
                raise RuntimeError('运行时已退出，请检查工具路径、登录状态与版本')
            if 'method' in item and 'id' in item:
                if item['method'] == 'item/tool/call' and item['params'].get('tool') == references.TOOL['name']:
                    return item
                raise RuntimeError('工具请求授权或人工输入，已停止，未批准 · ' + item['method'])
            return item
        raise InterruptedError('已停止')

    def send(self, data):
        if self.stop.is_set():
            raise InterruptedError('已停止')
        self.proc.stdin.write((json.dumps(data) + '\n').encode())
        self.proc.stdin.flush()

    def call(self, method, params, notify=False):
        data = dict(jsonrpc='2.0', method=method, params=params)
        if not notify:
            self.serial += 1
            data['id'] = self.serial
        if method in ('turn/start', 'session/prompt'):
            # An absent acknowledgement does not prove the prompt wasn't received.
            self.submitted = True
        self.send(data)
        if notify:
            return
        deadline = time.monotonic() + self.timeout
        while True:
            packet = self._next(deadline)
            if 'method' not in packet and packet.get('id') == self.serial:
                if 'error' in packet:
                    error = packet['error']
                    raise ProviderError(method + ' · ' + str(error.get('message'))[:500], error)
                return packet['result']
            self.early.append(packet)

    def events(self):
        yield from self.early
        self.early.clear()
        deadline = time.monotonic() + 3600
        while True:
            yield self._next(deadline)

    def close(self, completed):
        p = self.proc
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(5 if completed else .4)
        except subprocess.TimeoutExpired:
            if os.name == 'nt' and p.poll() is None:
                subprocess.run(['taskkill.exe', '/PID', str(p.pid), '/T', '/F'],
                               capture_output=True, creationflags=HIDDEN)
            if p.poll() is None:
                p.kill()
            p.wait()
        p.stdout.close()


def initialize_codex(peer, experimental=False):
    init = {'clientInfo': {'name': 'agent_group_pilot', 'title': 'AgentGroupPilot', 'version': '0.1.0'}}
    if experimental:
        init['capabilities'] = {'experimentalApi': True}
    peer.call('initialize', init)
    peer.call('initialized', {}, notify=True)


def probe_sandbox(peer, cwd, mode):
    """Exercise process creation and directory access, without creating a turn or writing files."""
    shell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    # Read-only MXC sessions may restrict .NET method calls. Use built-in cmdlets.
    script = ("$ErrorActionPreference = 'Stop'; "
              "Get-ChildItem -LiteralPath . -Force | Select-Object -First 1 | Out-Null; "
              "Write-Output 'AGP_PROBE_OK'")
    policy = dict(type=SANDBOX_TYPES[mode])
    if mode != 'danger-full-access':
        policy['networkAccess'] = False
    result = peer.call('command/exec', dict(
        command=[str(shell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
        cwd=str(cwd), timeoutMs=PROBE_SECONDS * 1000, sandboxPolicy=policy))
    if not isinstance(result, dict):
        raise RuntimeError('运行服务未返回有效的沙箱自检结果。')
    # command/exec returns a normal RPC response with exit code 124 on timeout.
    if result.get('exitCode') == 124:
        raise TimeoutError('沙箱自检命令超时')
    if result.get('exitCode') != 0:
        error = str(result.get('stderr', '')).lower()
        if any(s in error for s in ('access denied', 'access is denied', 'unauthorizedaccess', '拒绝访问')):
            raise PermissionError('沙箱访问工作目录被拒绝，请检查目录权限。')
        raise RuntimeError('沙箱自检命令执行失败，请检查工作目录和 PowerShell。')
    if str(result.get('stdout', '')).strip() != 'AGP_PROBE_OK':
        raise RuntimeError('未收到沙箱自检成功标记，请检查 PowerShell 输出。')


def open_codex(binary, cwd, mode, stop, experimental=False):
    """Retry only the preflight. No thread or prompt has been opened here."""
    args = [binary, 'app-server', '--stdio']
    mxc = retried = False
    while True:
        if stop.is_set():
            raise InterruptedError('已停止')
        options = ['-c', 'windows.sandbox="mxc"'] if mxc else []
        peer = Peer(args + options, str(cwd), cli_environment(), stop)
        ready = False
        try:
            # Leave time for the CLI to report the command's own timeout.
            peer.timeout = PROBE_SECONDS + 5 if WINDOWS else 15
            initialize_codex(peer, experimental)
            if WINDOWS:
                if mode != 'danger-full-access':
                    # With no Windows backend the CLI can report readOnly yet run
                    # without isolation. Check before executing even the probe.
                    result = peer.call('config/read', dict(includeLayers=False, excludeOrigins=True))
                    config = result.get('config') if isinstance(result, dict) else None
                    windows = config.get('windows') if isinstance(config, dict) else None
                    backend = windows.get('sandbox') if isinstance(windows, dict) else None
                    if mxc and backend != 'mxc':
                        raise RuntimeError('无法确认 Windows 沙箱已启用，请检查 Codex 安装和配置。')
                    if backend not in ('elevated', 'unelevated', 'mxc'):
                        mxc = True
                        continue
                try:
                    probe_sandbox(peer, cwd, mode)
                except RuntimeError as exc:
                    if mode != 'danger-full-access' and not mxc and any(reason in str(exc).lower() for reason in (
                            'app runtime provisioning service is unavailable',
                            'orchestrator_helper_exit_nonzero')):
                        mxc = True
                        continue
                    raise
            if stop.is_set():
                raise InterruptedError('已停止')
            peer.timeout = 90
            ready = True
            return peer, mxc
        except InterruptedError:
            raise
        except (OSError, RuntimeError) as exc:
            if WINDOWS and isinstance(exc, TimeoutError):
                if not retried:
                    # Discard the timed-out peer and retry in the same sandbox.
                    retried = True
                    continue
                detail = (f'已自动重试一次，仍然超时（自检命令限时 {PROBE_SECONDS} 秒）。'
                          '请稍后在「运行设置」中重新检查。')
            else:
                detail = str(exc)
            scope = GLOBAL_ACCESS if mode == 'danger-full-access' else ('MXC 沙箱' if mxc else '默认环境')
            raise PreflightError(f'Codex {scope}自检失败，未发送给模型。{detail}') from exc
        finally:
            if not ready:
                peer.close(False)


def check_environment(settings, cwd, writable, stop, global_access=False):
    """Use local settings and discovery only. Never open a model session."""
    saved = settings.get('codex', '')
    binary = codex_path.resolve(saved)
    dsh = Path(settings.get('dsh') or '')
    report = dict(ok=False, deepseek=bool(dsh.is_absolute() and dsh.is_file()))
    if not binary:
        report['message'] = '未找到 Codex，请确认安装完成后重新检查，或在下方填写 codex.exe 的完整路径并保存。'
    else:
        try:
            mode = sandbox_mode(writable, global_access)
            peer, mxc = open_codex(binary, cwd, mode, stop)
            peer.close(True)
            report.update(ok=True, mxc=mxc, message=(
                '已通过 MXC 沙箱验证命令执行和目录读取。' if mxc else
                '已通过命令执行和目录读取检查。' if WINDOWS else '已连接 Codex 服务。'))
            if binary != saved:
                report['codexPath'] = binary
                report['message'] = '已自动找到并验证 Codex 程序。' + report['message']
        except (OSError, RuntimeError) as exc:
            report['message'] = str(exc)[:420]
    return report


class WriterBusy(RuntimeError):
    """The original thread belongs to another client. No prompt was sent."""


def fork_idle_thread(peer, options, previous_turn):
    """Continue at a persisted checkpoint without disturbing the original writer."""
    parent = options['threadId']
    try:
        turns = peer.call('thread/turns/list', dict(threadId=parent, limit=1,
                          sortDirection='desc', itemsView='notLoaded'))['data']
        if not turns or turns[0]['status'] != 'completed':
            raise WriterBusy('Codex 原会话被占用，最后一轮尚未完成。消息未发送，请先核对原会话再重试。')
        # Don't silently carry over later messages from the other client.
        anchor = previous_turn or turns[0]['id']
        result = peer.call('thread/fork', dict(options, lastTurnId=anchor, excludeTurns=True))
        child = result['thread']
        if (not child['id'] or child['id'] == parent or child.get('forkedFromId') != parent
                or Path(result['cwd']).resolve() != Path(options['cwd']).resolve()):
            raise WriterBusy('无法确认 Codex 分支来源或工作目录，消息未发送。')
        return result
    except (WriterBusy, InterruptedError):
        raise
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
        raise WriterBusy('Codex 原会话被占用，未能创建上下文分支。消息未发送，请稍后重试或用新会话接手。') from exc


def codex(peer, cwd, mode, model, session, prompt, track, progress, roots=(), on_limits=None,
          previous_turn=None, on_usage=None, allow_fork=True, reasoning='', on_activity=None,
          on_checkpoint=None):
    options = dict(cwd=cwd, sandbox=mode, approvalPolicy='never')
    if model:
        options['model'] = model
    if reasoning:
        options['config'] = dict(model_reasoning_effort=reasoning)
    if session:
        options['threadId'] = session
    elif roots:
        options['dynamicTools'] = [references.TOOL]
    # Only recover a specific resume rejection, never replay a started turn.
    forked = False
    try:
        result = peer.call('thread/resume' if session else 'thread/start', options)
    except RuntimeError as exc:
        if not session or f'thread {session} already has an active writer' not in str(exc):
            raise
        if not allow_fork:
            raise WriterBusy('交接会话正被其他客户端占用，请稍后重试或手动接手。') from exc
        result = fork_idle_thread(peer, options, previous_turn)
        forked = True
    expected = SANDBOX_TYPES[mode]
    reported = (result.get('sandbox') or {}).get('type')
    if reported != expected:
        raise RuntimeError(f'Codex 返回权限 {reported}，与所选的 {mode} 不符，未发送。请检查本机权限设置。')
    if session:
        # A resumed thread can carry its former workspace. Check the effective
        # launch directory and writable roots before tracking or sending a turn.
        actual = result.get('cwd')
        workspace_roots = result.get('runtimeWorkspaceRoots')
        sandbox = result['sandbox']
        if (not actual or Path(actual).resolve() != Path(cwd).resolve()
                or (mode == 'workspace-write' and (
                    not workspace_roots or any(Path(p).resolve() != Path(cwd).resolve()
                                               for p in [*workspace_roots, *sandbox.get('writableRoots', [])])))):
            raise RuntimeError('Codex 未确认新的工作目录或写入范围，未发送。请核对配置。')
        if mode != 'danger-full-access' and sandbox.get('networkAccess'):
            raise RuntimeError('Codex 返回的联网权限与配置不符，未发送。')
    thread = result['thread']['id']
    if session and not forked and thread != session:
        raise RuntimeError('恢复的 Codex 会话不匹配')
    resolved = result.get('model') or result['thread'].get('model')
    effort = result.get('reasoningEffort') or result['thread'].get('reasoningEffort')
    if reasoning and (effort != reasoning or (model and resolved != model)):
        raise RuntimeError('Codex 返回的模型或推理强度与选择不一致，未发送。请核对配置。')
    track(thread, '', resolved, effort)
    request = dict(threadId=thread, input=[dict(type='text', text=prompt)])
    if reasoning:
        request.update(model=resolved, effort=reasoning)
    turn = peer.call('turn/start', request)['turn']['id']
    track(thread, turn, resolved, effort)
    answer = partial = ''
    usage_total = None
    for packet in peer.events():
        method, data = packet.get('method'), packet.get('params') or {}
        if method == 'account/rateLimits/updated' and on_limits:
            on_limits(data.get('rateLimits'))
            continue
        if method == 'item/tool/call':
            if (data.get('threadId') != thread or data.get('turnId') != turn
                    or data.get('tool') != references.TOOL['name'] or data.get('namespace')):
                raise RuntimeError('资料读取请求与当前会话不符，已停止')
            peer.send(dict(jsonrpc='2.0', id=packet['id'], result=references.result(roots, data['arguments'])))
            continue
        if data.get('threadId') != thread:
            continue
        if method == 'turn/completed' and data['turn']['id'] == turn:
            end = data['turn']
            if end['status'] != 'completed':
                error = end.get('error') or {}
                raise ProviderError('Codex · ' + str(error.get('message', end['status']))[:500], error)
            return answer
        if data.get('turnId') != turn:
            continue
        if on_activity and method in ('item/started','item/completed'):
            item = data.get('item') or {}
            kind = {'commandExecution':'本地命令','fileChange':'修改文件','webSearch':'检索资料',
                    'imageView':'查看图片','mcpToolCall':'使用工具','dynamicToolCall':'使用工具',
                    'imageGeneration':'生成图片'}.get(item.get('type'))
            if kind:
                state = ('开始' if method=='item/started' else
                         '失败' if item.get('status') in ('failed','declined','cancelled') or
                         item.get('exitCode') not in (None,0) else '结束')
                # Send only categories. No commands, arguments, private output or reasoning.
                on_activity(kind,state)
        if method == 'thread/tokenUsage/updated' and on_usage:
            usage = data.get('tokenUsage') or {}
            total = (usage.get('total') or {}).get('totalTokens')
            last = (usage.get('last') or {}).get('totalTokens')
            if type(total) is int and type(last) is int and total >= last >= 0:
                if usage_total is None or total > usage_total:
                    on_usage(last if usage_total is None else total - usage_total)
                    usage_total = total
            continue
        if method == 'model/rerouted' and data.get('toModel'):
            track(thread, turn, data['toModel'], effort)
        if method == 'item/agentMessage/delta':
            partial += data['delta']
            progress(partial)
        if method == 'item/completed':
            item = data['item']
            if item['type'] == 'agentMessage':
                if item.get('phase') in ('final_answer', None):
                    answer = item['text']
                elif on_checkpoint and item.get('phase') == 'commentary':
                    on_checkpoint('progress', item.get('text') or partial)
                partial = ''
            elif on_checkpoint and item['type'] == 'fileChange' and item.get('status') == 'completed':
                # Only record reported paths. Never include patch contents or tool output.
                paths = [c['path'] for c in item.get('changes') or []
                         if isinstance(c, dict) and isinstance(c.get('path'), str)]
                if paths:
                    on_checkpoint('files', '\n'.join(paths))


def deepseek(peer, cwd, mode, model, session, prompt, track, progress):
    if mode not in SANDBOX_TYPES:
        raise ValueError('未知的 DeepSeek 权限模式，未发送。')
    peer.call('initialize', dict(cwd=cwd, provider='deepseek-official', model=model,
                                 approvalRequests=True))
    sid = session or 'session-' + uuid.uuid4().hex
    if session:
        peer.call('session/resume', dict(sessionId=sid, permissionMode=mode))
        # initialize(cwd) does not replace the restored directory in Harness.
        # The host separately enforces the session's original write root.
        current = peer.call('session/working-directory/get', dict(sessionId=sid))
        if current.get('cwd') and Path(current['cwd']).resolve() != Path(cwd).resolve():
            peer.call('session/working-directory/set', dict(sessionId=sid, path=cwd))
            current = peer.call('session/working-directory/get', dict(sessionId=sid))
        if not current.get('cwd') or Path(current['cwd']).resolve() != Path(cwd).resolve():
            raise RuntimeError('DeepSeek 未确认当前工作目录，未发送。请核对配置。')
    # Harness restores the session's persisted preset on resume. The process
    # default alone cannot downgrade a writable session for a read-only turn.
    grant = peer.call('session/query', dict(sessionId=sid, contentBlocks=[
        dict(type='text', text='/permission ' + mode)]))
    result = (grant.get('execution') or {}).get('result') or {}
    if (grant.get('kind') != 'command' or result.get('kind') != 'success'
            or result.get('text') != 'preset ' + mode):
        raise RuntimeError('无法核实 DeepSeek 本轮权限，未发送任务。请检查 Harness 版本和权限预设。')
    # Preserve permission notifications from resume, ignore historical turns until our inbox receipt.
    message = peer.call('session/prompt', dict(sessionId=sid, contentBlocks=[
        dict(type='text', text=prompt)]))['messageId']
    track(sid, message)
    inserted, root, answer = False, None, ''
    for packet in peer.events():
        data = packet.get('params') or {}
        if packet.get('method') != 'session.event' or data.get('sessionId') != sid:
            continue
        event = data['event']
        kind, info = event['type'], event.get('data') or {}
        if kind == 'sandbox/mode' and info.get('mode') != mode:
            raise RuntimeError('DeepSeek 运行时目录权限与所选模式不符，已停止')
        if kind == 'agent/inbox/spliced':
            inserted |= any(m['id'] == message for m in info.get('inserted', []))
        if kind == 'turn/start' and inserted and root is None:
            root = info['turn']
        if root is None or info.get('turn') != root:
            continue
        if kind == 'assistant/message':
            actual = (info['message'].get('source') or {}).get('model')
            if actual:
                track(sid, message, actual, None)
            answer = '\n'.join(b['text'] for b in info['message']['content'] if b['type'] == 'text')
            progress(answer)
        if kind == 'turn/end':
            reason = info['reason']
            if reason['kind'] != 'completed':
                raise ProviderError('DeepSeek · ' + str(reason)[:400], reason)
            return answer


def cli_environment():
    env = os.environ.copy()
    # Keep desktop configuration out of child sessions.
    for key in ('AGP_HOME', 'AGP_CODEX', 'AGP_DSH', 'AGP_WEBVIEW2_SDK'):
        env.pop(key, None)
    return env


def run(config, tool, cwd, writable, session, prompt, stop, track, progress):
    is_codex = tool == 'Codex'
    saved = config.get('codex', '')
    binary = codex_path.resolve(saved) if is_codex else config['dsh']
    if not binary or not Path(binary).is_absolute() or not Path(binary).is_file():
        raise ValueError('未找到 ' + tool + '，请在画布的「运行设置」指定程序路径')
    mode = sandbox_mode(writable, config.get('global_access'))
    if is_codex:
        peer, _ = open_codex(binary, cwd, mode, stop, bool(config.get('references')))
        model = config.get('codexModel', '')
    else:
        args = [binary, '--profile', 'sdk']
        env = cli_environment()
        env['DSH_PERMISSION_MODE'] = mode
        model = config['model'] or 'deepseek-v4-flash'
        peer = Peer(args, str(cwd), env, stop)
    completed = False
    try:
        if is_codex:
            model, reasoning = models.for_turn(peer, model, config.get('codexEffort'), bool(session))
        params = (peer, str(cwd), mode, model, session, prompt, track, progress)
        if is_codex:
            if binary != saved and config.get('on_codex_path'):
                config['on_codex_path'](saved, binary)
            answer = codex(*params, roots=config.get('references', ()), on_limits=config.get('on_limits'),
                           previous_turn=config.get('previous_turn'), on_usage=config.get('on_usage'),
                           allow_fork=config.get('allow_fork', True), reasoning=reasoning,
                           on_activity=config.get('on_activity'), on_checkpoint=config.get('on_checkpoint'))
        else:
            answer = deepseek(*params)
        if not answer or not answer.strip():
            raise RuntimeError('运行时没有返回最终文本，自动协作已停止')
        completed = True
        return answer.strip()
    except (TimeoutError, ConnectionError, ProviderError) as exc:
        if getattr(peer, 'submitted', True) is False:
            raise ProviderError(str(exc), getattr(exc, 'details', {}), before_send=True) from exc
        raise
    finally:
        peer.close(completed)
