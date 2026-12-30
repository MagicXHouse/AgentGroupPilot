"""Retry only recognised transient failures. Never infer success from a partial reply."""
import math
import re
import time


DELAY = 5 * 60
MAX_ATTEMPTS = 3


class ProviderError(RuntimeError):
    """Keep the provider's error code and backoff hint out of display text."""

    def __init__(self, message, details, *, before_send=False):
        super().__init__(message)
        self.details = details if isinstance(details, dict) else {}
        self.before_send = before_send


class PreflightError(RuntimeError):
    """The sandbox failed before the model was contacted."""


def _positive(value):
    try:
        seconds = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if math.isfinite(seconds) and 0 < seconds <= 365 * 86400:
        return max(1, math.ceil(seconds))


def _backoff(details, message):
    for data in (details, details.get('data'), details.get('headers')):
        if not isinstance(data, dict):
            continue
        for key in ('retryAfterSeconds', 'retry_after', 'retryAfter', 'retry-after', 'Retry-After'):
            seconds = _positive(data.get(key))
            if seconds:
                return seconds
        ms = _positive(data.get('retryAfterMs'))
        if ms:
            return math.ceil(ms / 1000)
    hint = re.search(r'(?:retry[- ]after|(?:try again|retry) in|请等待)[: =]*(\d+(?:\.\d+)?)\s*'
                     r'(ms|minutes?|mins?|m|hours?|h|秒|分钟|小时|seconds?|s)?', message)
    if hint:
        unit = hint[2] or 's'
        scale = (.001 if unit == 'ms' else 60 if unit.startswith(('m', '分钟'))
                 else 3600 if unit.startswith(('h', '小时')) else 1)
        return _positive(float(hint[1]) * scale)


def plan(exc, writable, windows):
    """Return (seconds or None for human review, short reason). Denials take priority."""
    details = getattr(exc, 'details', {})
    fields = ('code', 'type', 'kind', 'codexErrorInfo', 'httpStatusCode', 'message')
    parts = [str(exc)]
    for data in (details, details.get('data'), details.get('error')):
        if isinstance(data, dict):
            parts.extend(str(data[k]) for k in fields if k in data)
    message = ' '.join(parts).lower()
    if re.search(r'cyber|flagged|safety|policy|content[_ ]?(?:filter|blocked)|moderation|安全审查|内容安全|违规', message):
        return None, '内容安全检查未通过，请人工核对本轮任务'
    if isinstance(exc, PermissionError) or re.search(
            r'\b40[13]\b|authenticat|unauthorized|forbidden|access denied|permission denied|'
            r'login required|sign in|登录|权限|未批准|拒绝访问|需要授权', message):
        return None, '请检查登录状态、权限或授权要求'
    if isinstance(exc, ValueError):
        return None, '请核对当前配置和工作资料'
    if writable and not isinstance(exc, PreflightError) and not getattr(exc, 'before_send', False):
        return None, '可能已执行写入，请先核对工作目录和原会话'
    hint = _backoff(details, message)
    if re.search(r'quota|usage[_ ]?limit|out of credits|余额不足|额度(?:不足|用尽|耗尽|已用完)', message):
        reset_at = details.get('resetsAt') or details.get('resetAt')
        resets = [w['reset'] for w in windows if w.get('remaining') == 0 and w.get('reset')]
        if type(reset_at) in (int, float):
            resets.append(reset_at)
        reset = _positive(max(resets) - time.time()) if resets else None
        return max(hint or 0, reset or 0) or None, '额度不足，等待额度恢复'
    if re.search(r'\b429\b|too many requests|rate[_ ]?limit|限流|请求过于频繁', message):
        return hint or DELAY, '服务暂时限流'
    if isinstance(exc, PreflightError):
        if isinstance(exc.__cause__, TimeoutError) or re.search(
                r'provisioning service is unavailable|orchestrator_helper_exit_nonzero|超时', message):
            return DELAY, '沙箱启动失败或自检超时，尚未发送'
        return None, '请检查沙箱和工作目录'
    if isinstance(exc.__cause__ or exc, (TimeoutError, ConnectionError)) or re.search(
            r'\b(408|500|502|503|504|offline|econnreset|etimedout|eai_again|enotfound)\b|'
            r'network (?:error|unreachable|is unreachable)|connection (?:reset|refused|aborted|closed|lost|failed)|'
            r'stream (?:disconnected|closed)|error sending request|failed to (?:connect|lookup address)|'
            r'service unavailable|temporarily unavailable|overloaded|internal server error|bad gateway|'
            r'timed? ?out|网络(?:错误|异常|中断|断开|不可用)|连接(?:失败|重置|中断)|超时|服务暂时不可用', message):
        return hint or DELAY, '网络或运行服务暂时不可用'
    return None, '请核对错误原因和执行结果'
