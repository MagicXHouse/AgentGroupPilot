"""Small read-only Codex snapshot. Never start or resume a turn here."""
import time

from . import codex_path, models
from .runtimes import Peer, cli_environment, initialize_codex


def windows(snapshot, previous=()):
    # Rolling notifications can omit an entire period or its reset time.
    if not isinstance(snapshot, dict) or snapshot.get('limitId') not in (None, 'codex'):
        return []
    cached = {w['slot']: w for w in previous}
    result = []
    for key in ('primary', 'secondary'):
        old = cached.get(key, {})
        data = snapshot.get(key)
        used = data.get('usedPercent') if isinstance(data, dict) else None
        if type(used) is not int or used < 0:
            if old:
                result.append(old)
            continue
        minutes = data.get('windowDurationMins')
        reset = data.get('resetsAt')
        if type(minutes) is not int or minutes <= 0:
            minutes = old.get('minutes')
        if type(reset) is not int or reset <= 0:
            reset = old.get('reset') if old.get('minutes') == minutes else None
        result.append({
            'slot': key,
            'minutes': minutes,
            'remaining': max(0, 100 - used),
            'reset': reset,
        })
    return result


def read(binary, directory, stop, providers):
    """Ask the configured CLI, exposing only display fields to WebView2."""
    binary = codex_path.resolve(binary)
    if not binary:
        return dict(error='请在运行设置中指定 Codex 路径')
    peer = Peer([binary, 'app-server', '--stdio'], str(directory), cli_environment(), stop)
    peer.timeout = 12
    try:
        initialize_codex(peer)
        info = {}
        try:
            data = peer.call('account/rateLimits/read', {})
            limits = (data.get('rateLimitsByLimitId') or {}).get('codex') or data.get('rateLimits')
            info['windows'] = windows(limits)
            if info['windows']:
                info['checkedAt'] = time.time()
            else:
                info['error'] = '当前账号未提供额度信息'
        except RuntimeError:
            info['error'] = '额度不可用，请检查 Codex 登录'
        try:
            config = peer.call('config/read', {'includeLayers': False, 'excludeOrigins': True})['config']
            info.update(model=config.get('model'), effort=config.get('model_reasoning_effort'))
        except (KeyError, RuntimeError, OSError):
            pass
        try:
            info['models'] = models.catalog(peer)
            default = next((m['model'] for m in info['models'] if m['default']), None)
            info['model'] = info.get('model') or default
        except (KeyError, TypeError, AttributeError, RuntimeError, OSError):
            info['models'] = []
        # Older app versions didn't record model metadata. Never load messages.
        threads = {}
        deadline = time.monotonic() + 4
        for provider in providers:
            if stop.is_set() or time.monotonic() >= deadline:
                break
            try:
                peer.timeout = min(2, deadline - time.monotonic())
                thread = peer.call('thread/read', {'threadId': provider, 'includeTurns': False})['thread']
                if thread.get('id') == provider and thread.get('model'):
                    threads[provider] = dict(model=thread['model'], effort=thread.get('reasoningEffort'))
            except (KeyError, RuntimeError):
                continue
            except OSError:
                break
        info['threads'] = threads
        return info
    finally:
        peer.close(False)
