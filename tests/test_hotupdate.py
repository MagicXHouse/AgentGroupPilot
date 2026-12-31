"""Isolated code copies, actual dispatcher, fake provider and an offline WeCom connection."""
import shutil
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pilot import hotupdate, wecom_wire
import test_studio_review
from test_wecom import callback


class HotUpdates(unittest.TestCase):
    def setUp(self):
        fx = self.fx = test_studio_review.GatedStudio()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.e = fx.d.e
        self.flow = fx.d.f
        self.flow['foreman'] = fx.d.pin['node']
        self.e.board['work'] = self.flow['key']
        self.packets = []
        self.e.emit = self.packets.append
        self.src = fx.root.resolve()/'application'
        self.src.mkdir()
        for name in (*hotupdate.ORDER,*hotupdate.HOST):
            shutil.copyfile(hotupdate.ROOT/(name+'.py'),self.src/(name+'.py'))
        files = patch.object(hotupdate,'ROOT',self.src)
        files.start()
        self.addCleanup(files.stop)

    def change(self,name,code):
        with (self.src/(name+'.py')).open('a',encoding='utf8') as out:
            out.write('\n'+code+'\n')

    def action(self,action='inspect',info=None,group='all',**kw):
        req = dict(window='main',cmd='hotUpdate',action=action,flow=self.e.board['work'],group=group)
        if info:
            req.update({k:info[k] for k in ('version','rev','token') if k in info})
        self.e.handle({**req,**kw})
        return [p for p in self.packets if p['kind']=='hotUpdate'][-1]

    def run_turn(self,flow):
        sid = '0*' if flow=='side' else '0*-work'
        self.e.handle(dict(cmd='send', window='main', rev=self.e.rev, flow=flow, task='a',
                           node='0', sid=sid, draft='', text='hello', auto=False))

    def test_other_flow_keeps_its_worker_and_next_request_uses_only_selected_version(self):
        e=self.e
        e.board['work']='work'
        began,go = threading.Event(),threading.Event()
        prompts=[]
        def runner(config,tool,cwd,writable,session,prompt,stop,track,progress):
            prompts.append(prompt)
            if len(prompts)==1:
                began.set()
                go.wait(10)
            return 'done'
        e.runner=runner
        self.change('coordination', "_orig=build_prompt\ndef build_prompt(*a,**kw):return 'updated '+_orig(*a,**kw)")
        before=e.rev
        self.run_turn('side')
        self.assertTrue(began.wait(3))
        try:
            worker=next(iter(e.threads))
            pending=dict(e.busy)
            info=self.action()
            self.assertEqual(info['changes'],{'flow':['coordination.py']})
            result=self.action('apply',info,'flow')
            self.assertEqual(result.get('applied'),'apply',result)
            self.assertEqual(e.rev,before)
            self.assertEqual(e.busy,pending)
            self.assertTrue(worker.is_alive())
            self.run_turn('work')
            with e.lock:
                new_threads=e.threads-{worker}
            for t in new_threads:
                t.join(5)
            self.assertTrue(prompts[1].startswith('updated '))
            self.assertFalse(prompts[0].startswith('updated '))
            e.board['work']='side'
            info=self.action()
            self.assertIn('协作',info['busy'])
            self.assertIn('error',self.action('apply',info))
        finally:
            go.set()
            self.fx.d.drain()
        self.run_turn('side')
        self.fx.d.drain()
        self.assertFalse(prompts[-1].startswith('updated '))
        self.assertFalse(e.active or e.busy)
        self.assertTrue(all(j['status']=='done' for j in e.jobs.values()))

    def test_desk_and_router_versions_share_original_socket_and_dedup_then_rollback(self):
        e=self.e
        e.wecom.config['secret']='mock-value'
        with patch.object(wecom_wire.Connection,'run',lambda obj:None), patch.object(wecom_wire,'connector',return_value=None):
            e.wecom.open()
        w=e.wecom
        link=w.link
        w.config.update(enabled=True,owner='me')
        ledger=self.fx.studio.path.read_bytes()
        self.change('foreman',"REPLY = 'fresh-desk ' + REPLY")
        self.change('wecom_text',"_split=message_parts\ndef message_parts(text,limit=1800):return _split(text.replace('mock-result','new-format'),limit)")
        self.change('wecom',"_dispatch=WeCom.dispatch\ndef dispatch(self,dest,text):\n    if text=='ping':return 'fresh-router'\n    return _dispatch(self,dest,text)\nWeCom.dispatch=dispatch")
        info=self.action()
        self.assertEqual(set(info['changes']),{'desk','wecom'})
        result=self.action('apply',info,'desk')
        self.assertEqual(result.get('applied'),'apply',result)
        self.assertIs(e.wecom.link,link)
        self.assertIs(e.wecom.config,w.config)
        self.assertFalse(link.stop.is_set())
        packet=callback('预算')
        self.fx.answers.append('mock-result')
        link.receive(link,packet)
        self.fx.d.drain()
        self.assertTrue(self.fx.calls[-1][1].startswith('fresh-desk '))
        self.assertEqual(link.outbox.get_nowait()[1][0]['markdown']['content'],'mock-result')
        second=self.action()
        self.assertEqual(set(second['changes']),{'wecom'})
        applied=self.action('apply',second,'wecom')
        self.assertEqual(applied.get('applied'),'apply',applied)
        self.assertIs(e.wecom.link,link)
        self.assertEqual(e.wecom.link.split_text('mock-result'),['new-format'])
        link.receive(link,packet)
        link.receive(link,callback('ping',owner='other'))
        self.assertTrue(link.outbox.empty())
        link.receive(link,callback('ping'))
        self.assertEqual(link.outbox.get_nowait()[1][0]['markdown']['content'],'fresh-router')
        rolled=self.action('undo',applied)
        self.assertEqual(rolled.get('version'),result['version'],rolled)
        self.assertIs(e.wecom.link,link)
        self.assertEqual(link.split_text('mock-result'),['mock-result'])
        self.assertEqual(self.action()['prior'],'')
        self.assertEqual(ledger,self.fx.studio.path.read_bytes())
        self.assertTrue(e.wecom.snapshot()['paired'])

    def test_bad_file_and_incompatible_interface_keep_last_known_good(self):
        self.change('foreman',"REPLY='valid '+REPLY")
        applied=self.action('apply',self.action())
        self.assertIn('applied',applied)
        modules = self.e.updates.modules(self.flow['key'])
        bridge = self.e.wecom
        before = {n for n in sys.modules if n.startswith('pilot._live_')}
        path = self.src/'foreman.py'
        data=path.read_bytes()
        for code in ['def nope(:', 'Office.dialogue=None', 'raise RuntimeError("do not leak raw text")']:
            path.write_bytes(data)
            self.change('foreman',code)
            result=self.action('apply',self.action())
            self.assertIn('error',result)
            self.assertNotIn('do not leak',result['error'])
            self.assertIs(self.e.wecom,bridge)
            self.assertIs(self.e.updates.modules(self.flow['key']),modules)
            self.assertEqual(before,{n for n in sys.modules if n.startswith('pilot._live_')})
        self.fx.answers.append('old answer')
        with self.e.lock:
            bridge.dispatch(('me',False),'预算')
        self.fx.d.drain()
        self.assertTrue(self.fx.calls[-1][1].startswith('valid '))
        self.assertTrue(self.action()['prior'])

    def test_recheck_busy_during_load_and_decline_pending_offers_or_preview(self):
        w=self.e.wecom
        self.change('foreman',"REPLY='modified '+REPLY")
        info=self.action()
        w.office.offers['offer']=(time.monotonic(),object())
        self.assertIn('确认',self.action('apply',info)['error'])
        w.office.offers.clear()
        w.previews.append(object())
        self.assertIn('预览',self.action('apply',info)['error'])
        w.previews.clear()
        real=hotupdate.load
        def intervening(files):
            pkg=real(files)
            self.e.handoffs['test']=SimpleNamespace(flow=self.flow['key'])
            return pkg
        try:
            with patch.object(hotupdate,'load',side_effect=intervening):
                self.assertIn('交接',self.action('apply',info)['error'])
        finally:
            self.e.handoffs.clear()
        self.assertIs(w,self.e.wecom)
        self.assertEqual(self.action()['version'],info['version'])

    def test_only_local_main_current_flow_and_checked_source_set(self):
        with self.assertRaises(ValueError):
            self.action(window='member')
        self.assertIn('error',self.action(flow='work'))
        self.change('engine','# change to host')
        self.change('foreman','# revision one')
        info=self.action()
        self.assertIn('engine.py',info['restart'])
        self.assertIn('error',self.action('apply',info,'other'))
        self.change('foreman','# revision two')
        self.assertIn('重新检查',self.action('apply',info)['error'])
        self.assertIn('error',self.action('apply',self.action(),rev=-1))
        self.assertIn('error',self.action('undo',info))
        self.assertFalse(self.e.updates.current)
        self.assertFalse(self.e.updates.previous)
