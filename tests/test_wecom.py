"""Offline WeCom tests. No bot account, external requests or model calls."""
from copy import deepcopy
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from pilot import wecom_wire as wire
from pilot.coordination import REPLY_MARKER, context
from pilot.engine import Engine


def pilot_board():
    members = []
    for i, name in enumerate(['工头', '市场猎手', '反方评委', '销售员', '执行员']):
        key = str(i)
        runs = {t: [dict(sid=key + t, tool='Codex')] for t in (['*'] if not i else ['a', 'b'])}
        members.append(dict(name=name, lead=i == 0, share=i == 0, id=key, runs=runs, job='角色',
                            folder='', docs='', perm='只读', to=['0'] if i else []))
    flow = dict(key='side', name='创业', goal='试验', members=members, task='a',
                tasks=[dict(id=k, name=k, no=k, goal='讨论') for k in 'ab'])
    other = dict(deepcopy(flow), key='work', name='其他工作流')
    for n in other['members']:
        for runs in n['runs'].values():
            runs[0]['sid'] += '-work'
    return dict(work='work', flows=[flow, other], settings={}, windows={}, presets=[])


def callback(text, owner='me', group=None, **extra):
    body = dict(msgid=uuid.uuid4().hex, aibotid='bot', msgtype='text', chattype='group' if group else 'single',
                text=dict(content=text), chatid=group)
    body['from'] = dict(userid=owner)
    return {**body, **extra}


class WireTests(unittest.TestCase):
    def test_windows_legacy_socks_uses_configured_https_proxy_only(self):
        class InvalidProxy(Exception):
            proxy = 'socks://localhost:9999'

        uri = 'wss://openws.work.weixin.qq.com'
        proxies = {'socks': InvalidProxy.proxy, 'https': 'http://localhost:8888'}
        socket = object()
        connect = Mock(side_effect=[InvalidProxy(), socket])
        modules = {'websockets.exceptions': SimpleNamespace(InvalidProxy=InvalidProxy),
                   'websockets.sync.client': SimpleNamespace(connect=connect)}
        with patch.dict('sys.modules', modules), patch.object(wire.sys, 'path', wire.sys.path.copy()), \
                patch.object(wire.urllib.request, 'getproxies', return_value=proxies):
            open_socket = wire.connector(Path('test-only'))
            self.assertIs(open_socket(uri, open_timeout=10), socket)
            self.assertEqual(connect.call_count, 2)
            connect.assert_called_with(uri, open_timeout=10, proxy=proxies['https'])
            # Explicit WSS settings and missing HTTPS proxies must never fall
            # back to a direct connection or to a different proxy.
            connect.side_effect = InvalidProxy()
            for settings in [dict(proxies, wss=InvalidProxy.proxy), {'socks': InvalidProxy.proxy},
                             dict(proxies, socks='socks5h://localhost:9999')]:
                connect.reset_mock()
                with patch.object(wire.urllib.request, 'getproxies', return_value=settings):
                    with self.assertRaises(InvalidProxy):
                        open_socket(uri)
                connect.assert_called_once_with(uri)
            connect.side_effect = TimeoutError()
            connect.reset_mock()
            with self.assertRaises(TimeoutError):
                open_socket(uri)
            connect.assert_called_once_with(uri)

    def test_auth_callback_heartbeat_post_and_kick(self):
        frames, incoming, events = [], [], []
        now = [0]
        link = wire.Connection(None, 'bot', 'not-real', lambda _, b: events.append(b['msgid']),
                               lambda _, s, msg: events.append(s))

        class FakeSocket:
            def send(self, raw):
                data = json.loads(raw)
                frames.append(data)
                if len(frames) == 1:
                    incoming.append(dict(cmd='aibot_msg_callback', body=callback('early')))
                incoming.append(dict(headers=data['headers'], errcode=0))

            def recv(self, timeout):
                if incoming:
                    return json.dumps(incoming.pop(0))
                if not now[0]:
                    now[0] += 31
                    return json.dumps(dict(cmd='aibot_msg_callback', body=callback('ok', msgid='message')))
                return json.dumps(dict(cmd='aibot_event_callback', body=dict(event=dict(eventtype='disconnected_event'))))

        link.post(('g', True), '长' * 8000)
        with patch.object(wire.time, 'monotonic', lambda: now[0]), self.assertRaises(wire.Disconnected):
            link.session(FakeSocket())
        self.assertEqual(events, ['online', 'message'])
        self.assertEqual([p['cmd'] for p in frames],
                         ['aibot_subscribe']+['aibot_send_msg']*len(wire.message_parts('长'*8000))+['ping'])
        self.assertEqual(frames[1]['body']['chat_type'], 2)
        self.assertLessEqual(len(frames[1]['body']['markdown']['content'].encode()), 20480)
        parts = [p['body']['markdown']['content'] for p in frames[1:-1]]
        self.assertEqual(''.join(p.split('\n',1)[1] for p in parts),'长'*8000)

    def test_private_long_text_round_trip_and_order(self):
        msg = ('中文🙂，包含数字 1,000，段落内的 **重点** 必须保留。\n\n'*500)+'尾句不能丢。'
        link = wire.Connection(None,'fake','test',Mock(),Mock())
        self.assertEqual(wire.message_parts('中文🙂'),['中文🙂'])
        link.post(('me',False),msg)
        link.post(('me',False),'下一条')
        self.assertEqual(link.outbox.qsize(),2)
        _,batch=link.outbox.get_nowait()
        self.assertGreater(len(batch),1)
        chunks=[]
        for i,part in enumerate(batch,1):
            self.assertEqual((part['chatid'],part['chat_type']),('me',1))
            content=part['markdown']['content']
            self.assertLessEqual(len(content.encode()),1800)
            label,body=content.split('\n',1)
            self.assertEqual(label,f'（{i}/{len(batch)}）')
            chunks.append(body)
        self.assertEqual(''.join(chunks),msg)
        self.assertEqual(link.outbox.get_nowait()[1][0]['markdown']['content'],'下一条')

    def test_auth_rejection_fails_closed(self):
        class Reject:
            def send(self, text):
                self.header = json.loads(text)['headers']

            def recv(self, timeout):
                return json.dumps(dict(headers=self.header, errcode=1, errmsg='private upstream details'))

        link = wire.Connection(None, 'bot', 'fake', None, None)
        with self.assertRaises(wire.Disconnected) as exc:
            link.session(Reject())
        self.assertNotIn('private', str(exc.exception))
