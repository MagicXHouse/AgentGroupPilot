"""Bilibili Open Platform API. All requests are issued by the host, never by a model."""
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

from .wecom_wire import protect

API = 'https://member.bilibili.com/arcopen/fn/'
UP = 'https://openupos.bilivideo.com/video/v2/'
OAUTH = 'https://api.bilibili.com/x/account-oauth2/v1/'
SCOPES = {'USER_INFO', 'ARC_BASE', 'ARC_DATA'}


class Error(ValueError):
    """Safe to display in a job. Do not include any transport URLs or raw responses."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, *, params=None, data=None, headers=None, timeout=25):
    if params:
        url += '?' + urlencode(params)
    try:
        req = Request(url, data=data, headers=headers or {})
        with build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            result = json.loads(r.read(8 * 1024 * 1024))
    except Exception as exc:
        code = getattr(exc, 'code', None)
        raise Error('B站连接失败或响应异常' + (f'（HTTP {code}）' if isinstance(code, int) else '') +
                    '。请核对网络和授权，未自动重试。') from None
    if not isinstance(result, dict) or result.get('code') != 0:
        code = result.get('code') if isinstance(result, dict) else None
        raise Error('B站拒绝了请求，错误码 ' + (str(code) if type(code) is int else '未知') +
                    '。请检查授权、应用权限和接口 IP 白名单。')
    return result.get('data') or {}


def begin(client_id, callback):
    u = urlsplit(callback)
    if (not u.hostname or u.username is not None or u.fragment or u.query or
            (u.scheme != 'https' and not (u.scheme == 'http' and u.hostname in ('127.0.0.1','localhost')))):
        raise Error('请用本应用已登记的 HTTPS 回调地址或本机回调，不带参数和片段。')
    state = secrets.token_hex(24)
    query = urlencode(dict(client_id=client_id, gourl=callback, state=state))
    return state, 'https://account.bilibili.com/pc/account-pc/auth/oauth?' + query


def callback_code(callback, state, returned):
    u = urlsplit(returned)
    p = parse_qs(u.query)
    if (not state or u._replace(query='', fragment='').geturl() != callback or
            p.get('state') != [state] or len(p.get('code', [])) != 1):
        raise Error('回调地址或本次授权标识不匹配。请使用本窗口发起授权后的完整回调网址。')
    return p['code'][0]


def exchange(cfg, code=None):
    args = dict(client_id=cfg['client_id'], client_secret=cfg['secret'])
    if code:
        args.update(grant_type='authorization_code', code=code)
    else:
        args.update(grant_type='refresh_token', refresh_token=cfg['refresh_token'])
    data = request(OAUTH + ('token' if code else 'refresh_token'), params=args, data=b'',
                   headers={'Content-Type':'application/x-www-form-urlencoded'})
    if not all(data.get(k) for k in ('access_token', 'refresh_token', 'expires_in')):
        raise Error('授权响应不完整，请重新授权。')
    return dict(cfg, **{k:data[k] for k in ('access_token','refresh_token','expires_in','scopes') if k in data})


def sign(client_id, secret, body):
    headers = {
        'x-bili-accesskeyid': client_id,
        'x-bili-content-md5': hashlib.md5(body or b'', usedforsecurity=False).hexdigest(),
        'x-bili-signature-method': 'HMAC-SHA256',
        'x-bili-signature-nonce': str(uuid.uuid4()),
        'x-bili-signature-version': '2.0',
        'x-bili-timestamp': str(int(time.time())),
    }
    material = '\n'.join(f'{k}:{headers[k]}' for k in sorted(headers))
    headers['Authorization'] = hmac.new(secret.encode(), material.encode(), hashlib.sha256).hexdigest()
    return headers


def vault(directory, flow):
    # Only the application profile owns the binding. Never derive a path from a message.
    key = hashlib.sha256(flow.encode()).hexdigest()[:24]
    return Path(directory) / ('bilibili-' + key + '.dpapi')


def save(path, cfg):
    tmp = path.with_suffix('.tmp')
    tmp.write_bytes(protect(json.dumps(cfg).encode()))
    tmp.replace(path)


def load(path):
    if not path.is_file():
        raise Error('尚未连接 B 站，请在电脑打开「连接B站.pyw」完成授权。')
    try:
        return json.loads(protect(path.read_bytes(), decrypt=True))
    except (OSError, ValueError):
        raise Error('本机 B 站授权不可用，请用原 Windows 账户重新连接。') from None


class Client:
    def __init__(self, path, cfg=None):
        self.path = path
        self.cfg = cfg if cfg is not None else load(path)

    def api(self, name, *, query=None, payload=None, cover=None, post=False):
        kind = 'application/json'
        body = b'' if post else None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
        headers = sign(self.cfg['client_id'], self.cfg['secret'], body)
        if cover is not None:
            boundary = uuid.uuid4().hex
            kind = 'multipart/form-data; boundary=' + boundary
            head = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="cover.png"'
                    '\r\nContent-Type: image/png\r\n\r\n')
            body = head.encode() + cover + f'\r\n--{boundary}--\r\n'.encode()
        headers.update({'Access-Token': self.cfg['access_token'], 'Accept':'application/json', 'Content-Type':kind})
        return request(API + name, params=query, data=body, headers=headers)

    def verify(self, required, *, initial=False):
        if not initial:
            remaining = int(self.cfg['expires_in']) - time.time()
            if remaining <= 0:
                raise Error('B 站授权已到期，请在电脑重新授权。')
            if remaining < 3600:
                self.cfg = exchange(self.cfg)
                save(self.path, self.cfg)
        identity = self.api('user/account/info')
        grants = self.api('user/account/scopes')
        if not identity.get('name') or not identity.get('openid') or identity['openid'] != grants.get('openid'):
            raise Error('无法核实 B 站账号，已停止。')
        if not initial and self.cfg.get('openid') != identity['openid']:
            raise Error('B 站账号已变化，请重新授权。')
        self.cfg.update(name=identity['name'], openid=identity['openid'], scopes=grants['scopes'])
        missing = required - set(self.cfg['scopes'])
        if missing:
            raise Error('缺少应用或用户授权：' + '、'.join(sorted(missing)) + '。开通后需要重新授权。')
        return self.cfg['name']

    def categories(self):
        result = self.api('archive/type/list')
        return {child['id']:child['name'] for group in result for child in group.get('children') or []}

    def history(self, count, stop):
        rows, seen = [], set()
        page = 1
        while count is None or len(rows) < count:
            if stop.is_set():
                raise InterruptedError
            obj = self.api('archive/viewlist', query=dict(pn=page, ps=50, status='pubed'))
            items = obj['list']
            if not items:
                break
            prior = len(seen)
            for item in items:
                if stop.is_set():
                    raise InterruptedError
                rid = item['resource_id']
                if rid in seen:
                    continue
                seen.add(rid)
                stat = self.api('data/arc/stat', query={'resource_id':rid})
                rows.append(dict(resource_id=rid, title=item['title'], ptime=item.get('ptime'),
                                 duration=(item.get('video_info') or {}).get('duration'), tid=item['tid'],
                                 **{k:stat.get(k) for k in ('view','like','coin','favorite','share','danmaku','reply')}))
                if count is not None and len(rows) >= count:
                    break
                if stop.wait(.3):
                    raise InterruptedError
            if len(seen) == prior:
                raise Error('稿件分页重复，已停止。')
            if len(seen) >= int(obj['page']['total']):
                break
            page += 1
        return rows
