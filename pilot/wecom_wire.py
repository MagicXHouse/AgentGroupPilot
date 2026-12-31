"""One outbound WeCom smart-bot connection. No listener or public callback URL."""
import base64
from collections import deque
import ctypes
import hashlib
import json
import queue
import sys
import threading
import time
import urllib.request
import uuid

from .wecom_text import message_parts


def protect(data, *, decrypt=False):
    """Windows DPAPI, current user, no UI. Never fall back to plaintext."""
    class Blob(ctypes.Structure):
        _fields_ = [('length', ctypes.c_uint32), ('data', ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buffer))
    output = Blob()
    api = ctypes.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output.data, output.length)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(output.data))


def _https_fallback(rejected):
    # Windows can list both a legacy socks:// entry and an HTTPS proxy.
    # websockets prefers SOCKS but can't parse its unversioned scheme.
    proxies = urllib.request.getproxies()
    https = proxies.get('https', '')
    if ('wss' not in proxies and rejected == proxies.get('socks')
            and rejected.startswith('socks://') and https.startswith(('http://', 'https://'))):
        return https
    return None


def connector(directory):
    # Optional app-local install. Don't change the CLI's environment or require
    # a third-party package for desktop-only users.
    lib = str(directory / 'wecom-lib')
    if lib not in sys.path:
        sys.path.append(lib)
    from websockets.exceptions import InvalidProxy
    from websockets.sync.client import connect

    def open_socket(uri, **options):
        try:
            return connect(uri, **options)
        except InvalidProxy as exc:
            # Automatic selection already honored the system bypass list.
            # Don't override explicit settings or retry a rejected connection.
            proxy = _https_fallback(exc.proxy)
            if not proxy or 'proxy' in options:
                raise
            return connect(uri, proxy=proxy, **options)

    return open_socket


class Disconnected(Exception):
    """A permanent failure. Don't fight another client for the same bot."""


class MediaError(Exception):
    """Safe to report to the paired owner. Never include server messages or filenames."""


class _Upload:
    """One private upload. Advance only on the matching request's receipt."""
    chunk_size = 512 * 1024

    def __init__(self, owner, kind, filename, data, allowed):
        self.owner, self.kind, self.data, self.allowed = owner, kind, data, allowed
        self.parts = (len(data) + self.chunk_size - 1) // self.chunk_size
        self.init = dict(type=kind, filename=filename, total_size=len(data), total_chunks=self.parts,
                         md5=hashlib.md5(data, usedforsecurity=False).hexdigest())
        self.done = threading.Event()
        self.error = None
        self.index = self.retries = 0
        self.request = None

    def finish(self, error=None):
        self.error = error
        self.done.set()

    def advance(self, send, cmd=None, ok=True, body=None):
        if self.done.is_set() or not self.allowed():
            self.finish('连接或授权已变更，已停止发送。')
            return
        if not ok:
            if cmd == 'aibot_upload_media_chunk' and self.retries < 2:
                self.retries += 1
            else:
                self.finish('企微未接受这份预览，请稍后私聊重试。')
                return
        elif cmd is None:
            self.request = send('aibot_upload_media_init', self.init)
            return
        elif cmd == 'aibot_upload_media_init':
            self.upload_id = body.get('upload_id')
            if not self.upload_id:
                self.finish('企微没有返回上传凭据，请稍后重试。')
                return
        elif cmd == 'aibot_upload_media_chunk':
            self.index += 1
            self.retries = 0
        elif cmd == 'aibot_upload_media_finish':
            if not body.get('media_id') or body.get('type', self.kind) != self.kind:
                self.finish('企微没有确认素材，请稍后重试。')
                return
            payload = {self.kind: dict(media_id=body['media_id'])}
            self.request = send('aibot_send_msg', dict(chatid=self.owner, chat_type=1,
                                                       msgtype=self.kind, **payload))
            return
        elif cmd == 'aibot_send_msg':
            self.finish()
            return
        if self.index == self.parts:
            self.request = send('aibot_upload_media_finish', dict(upload_id=self.upload_id))
        else:
            start = self.index * self.chunk_size
            encoded = base64.b64encode(self.data[start:start+self.chunk_size]).decode('ascii')
            self.request = send('aibot_upload_media_chunk', dict(upload_id=self.upload_id,
                                chunk_index=self.index, base64_data=encoded))


class Connection:
    def __init__(self, connect, bot, secret, receive, status):
        self.connect, self.bot, self.secret = connect, bot, secret
        self.receive, self.status = receive, status
        self.stop = threading.Event()
        self.split_text = message_parts
        self.outbox = queue.Queue(maxsize=100)
        self.parts = deque()
        self.uploads = queue.Queue(maxsize=1)
        self.upload = None
        self.worker = threading.Thread(target=self.run, name='wecom', daemon=True)

    def post(self, destination, text):
        chat, group = destination
        messages = [dict(chatid=chat, chat_type=2 if group else 1, msgtype='markdown',
                         markdown=dict(content=part)) for part in self.split_text(text)]
        try:
            # A logical reply occupies one queue slot. Never enqueue half a reply.
            self.outbox.put_nowait((time.monotonic(), messages))
        except queue.Full:
            self.status(self, 'warning', '消息队列已满，部分回复请在电脑查看')
            return False

    def post_media(self, destination, kind, filename, data, allowed):
        """Called by the preview worker, never from the socket loop or with Engine.lock held."""
        owner, group = destination
        if group or not owner or kind not in ('image', 'video') or not 0 < len(data) <= 9_000_000:
            raise MediaError('收件人、格式或预览大小不符合要求。')
        item = _Upload(owner, kind, filename, data, allowed)
        try:
            self.uploads.put_nowait(item)
        except queue.Full:
            raise MediaError('上一份预览还在发送，请稍后再试。') from None
        deadline = time.monotonic() + 150
        while not item.done.wait(.25):
            if self.stop.is_set() or time.monotonic() >= deadline:
                item.finish('预览发送超时，未确认收件，请检查后再试。')
        if item.error:
            raise MediaError(item.error)

    def run(self):
        delay = 2
        while not self.stop.is_set():
            try:
                self.status(self, 'connecting', '正在连接企业微信')
                with self.connect('wss://openws.work.weixin.qq.com', open_timeout=10,
                                  close_timeout=2, max_size=1024 * 1024) as ws:
                    if self.stop.is_set():
                        return
                    self.session(ws)
                return
            except Disconnected as exc:
                self.status(self, 'error', str(exc))
                return
            except Exception as exc:
                # Don't log raw packets, credentials, connection URLs or exceptions.
                reason = {'InvalidProxy': '系统代理格式不受支持', 'InvalidProxyStatus': '代理未接受连接',
                          'SSLCertVerificationError': '企微连接证书验证失败', 'gaierror': '无法解析连接地址',
                          'TimeoutError': '连接或回执超时'}.get(type(exc).__name__, '连接中断')
                self.status(self, 'retry', f'{reason}，{delay} 秒后重试。未确认的回复请在电脑查看')
                self.stop.wait(delay)
                delay = min(delay * 2, 60)

    def session(self, ws):
        try:
            self._session(ws)
        finally:
            if self.upload:
                self.upload.finish('连接中断，未确认收件，请检查后再试。')
                self.upload = None

    def _session(self, ws):
        pending = {}

        def send(cmd, body=None):
            rid = uuid.uuid4().hex
            frame = dict(cmd=cmd, headers=dict(req_id=rid))
            if body is not None:
                frame['body'] = body
            ws.send(json.dumps(frame, ensure_ascii=False))
            pending[rid] = (cmd, time.monotonic() + 15)
            return rid

        send('aibot_subscribe', dict(bot_id=self.bot, secret=self.secret))
        ready = False
        text_request = None
        ping_at = time.monotonic() + 30
        while not self.stop.is_set():
            now = time.monotonic()
            if any(now > deadline for _, deadline in pending.values()):
                raise TimeoutError()
            if ready and now >= ping_at:
                send('ping')
                ping_at = now + 30
            if ready:
                if not text_request:
                    if not self.parts:
                        try:
                            created, messages = self.outbox.get_nowait()
                        except queue.Empty:
                            pass
                        else:
                            if now - created < 300:
                                self.parts.extend(messages)
                            else:
                                self.status(self, 'warning', '离线过久，过期消息请在电脑查看')
                    if self.parts:
                        text_request = send('aibot_send_msg', self.parts.popleft())
                if not self.upload:
                    try:
                        self.upload = self.uploads.get_nowait()
                    except queue.Empty:
                        pass
                    else:
                        self.upload.advance(send)
                        if self.upload.done.is_set():
                            self.upload = None
            try:
                data = ws.recv(timeout=.25)
            except TimeoutError:
                continue
            packet = json.loads(data)
            body = packet.get('body') or {}
            if packet.get('cmd') == 'aibot_event_callback':
                if body.get('event', {}).get('eventtype') == 'disconnected_event':
                    raise Disconnected('机器人已在其他地方连接。请核对后手动重连')
            elif packet.get('cmd') == 'aibot_msg_callback':
                if ready and body.get('aibotid') == self.bot:
                    self.receive(self, body)
            else:
                rid = packet.get('headers', {}).get('req_id')
                cmd, _ = pending.pop(rid, (None, None))
                if rid == text_request:
                    text_request = None
                ok = packet.get('errcode') == 0
                if self.upload and cmd and rid == self.upload.request:
                    self.upload.advance(send, cmd, ok, body)
                    if self.upload.done.is_set():
                        self.upload = None
                elif cmd == 'aibot_subscribe':
                    if not ok:
                        raise Disconnected('订阅失败，请核对 Bot ID、Secret 和长连接模式')
                    ready = True
                    self.status(self, 'online', '已连接')
                elif cmd == 'ping' and not ok:
                    raise ConnectionError()
                elif cmd == 'aibot_send_msg' and not ok:
                    self.status(self, 'warning', '企微未接受一条回复，请在电脑查看并检查机器人权限')
