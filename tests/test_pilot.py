"""Offline tests. No CLI, account or network is used."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from pilot import runtimes
from pilot.coordination import context, delegation, materials
from pilot.engine import Engine


def board():
    def member(key, lead=False):
        scopes = ['*'] if lead else ['a', 'b']
        return dict(id=key, name=key, lead=lead, share=lead, job='Review', to=[],
                    folder='', perm='只读', docs='', runs={
                        k: [dict(sid=key + k, tool='Codex' if lead else 'DeepSeek')] for k in scopes})
    return dict(settings={}, flows=[dict(key='f', name='Team', goal='Discuss',
                                         tasks=[dict(id=k, name=k, no=k, goal='Compare') for k in 'ab'],
                                         members=[member('boss', True), member('one'), member('two')])])


def send(*keys):
    return '```agp\n' + json.dumps({'send': [dict(to=k, message='review ' + k) for k in keys]}) + '\n```'


class PilotTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.events = []
        self.engine = Engine(self.path, self.events.append, self.run_cli)
        self.addCleanup(self.engine.close)
        self.engine.handle(dict(window='main', cmd='save', rev=0, board=board()))
        self.calls = []
        self.reply = lambda text: 'ok'

    def run_cli(self, cfg, tool, cwd, write, session, prompt, stop, track, progress):
        self.calls.append((tool, session, prompt))
        track(session or 'session-' + cwd.name, 'turn-' + str(len(self.calls)))
        return self.reply(prompt)

    def ask(self, key='boss', task='a', **opts):
        sid = context(self.engine.board, 'f', task, key)[3]['sid']
        request = dict(cmd='send', window='w', rev=self.engine.rev, node=key, task=task,
                       flow='f', sid=sid, text='test', draft='draft', auto=True)
        self.engine.handle({**request, **opts})

    def finish(self):
        with self.engine.lock:
            threads = list(self.engine.threads)
        for thread in threads:
            thread.join(4)
            self.assertFalse(thread.is_alive())
        self.assertFalse(self.engine.busy)
        return list(self.engine.jobs.values())

    def test_concurrent_reply_and_return_to_original_thread(self):
        barrier = threading.Barrier(2, timeout=2)

        def reply(text):
            if '来自协作回传' in text:
                return 'summary'
            if '来自boss' in text:
                barrier.wait()
                return 'reply-' + text[-3:]
            return send('one', 'two')

        self.reply = reply
        self.ask()
        jobs = self.finish()
        self.assertEqual([j['status'] for j in jobs], ['done'] * 4)
        self.assertEqual(jobs[-1]['answer'], 'summary')
        self.assertEqual(self.calls[-1][1], 'session-boss')
        self.assertEqual(json.loads(jobs[-1]['text']), [
            dict(name='one', reply='reply-one'), dict(name='two', reply='reply-two')])

    def test_failed_child_does_not_trigger_summary(self):
        def reply(text):
            if '来自你' in text:
                return send('one', 'two')
            if text.endswith('one'):
                raise RuntimeError('offline')
            return 'ok'
        self.reply = reply
        self.ask()
        jobs = self.finish()
        self.assertEqual([j['status'] for j in jobs], ['failed', 'failed', 'done'])
        self.assertEqual(len(self.calls), 3)

    def test_all_or_nothing_permissions(self):
        self.reply = lambda text: send('one', 'unknown')
        self.ask()
        self.assertEqual(self.finish()[0]['status'], 'failed')
        self.assertEqual(len(self.calls), 1)
        self.ask('one')
        self.assertEqual(self.finish()[-1]['status'], 'failed')
        with self.assertRaises(ValueError):
            self.ask('one', targets=['two'])

    def test_manual_forward_does_not_redelegate(self):
        self.reply = lambda text: send('one')
        self.ask(targets=['two'])
        jobs = self.finish()
        self.assertEqual([j['node'] for j in jobs], ['boss', 'two', 'boss'])
        self.assertEqual(len(self.calls), 2)
        self.assertIn('用户指定的评审内容', self.calls[-1][2])

    def test_same_session_busy_and_stop(self):
        entered = threading.Event()
        def slow(cfg, tool, cwd, write, session, prompt, stop, track, progress):
            entered.set()
            stop.wait(3)
            return 'late result'
        self.engine.runner = slow
        self.ask()
        self.assertTrue(entered.wait(1))
        with self.assertRaises(ValueError):
            self.ask(task='b')
        other = deepcopy(self.engine.board)
        other['flows'][0]['members'][0]['to'] = ['one']
        self.engine.handle(dict(window='main', cmd='save', rev=1, board=other))
        self.assertEqual(self.events[-1]['kind'], 'reset')
        chain = next(iter(self.engine.active))
        self.engine.handle(dict(window='w', cmd='stop', chain=chain))
        self.assertEqual(self.finish()[0]['status'], 'stopped')

    def test_task_scopes_and_resume(self):
        for node in ('boss', 'one'):
            for task in ('a', 'b'):
                self.ask(node, task)
                self.finish()
        self.assertEqual([c[1] for c in self.calls], ['', 'session-boss', '', ''])
        with self.assertRaises(ValueError):
            self.ask(sid='old')

    def test_persistence_and_no_automatic_replay(self):
        self.ask()
        job = self.finish()[0]
        self.engine.update(job, status='waiting')
        reopened = Engine(self.path, self.events.append, self.run_cli)
        try:
            self.assertEqual(reopened.jobs[job['id']]['status'], 'unknown')
            self.assertEqual(len(self.calls), 1)
            self.assertFalse(reopened.active)
            self.assertEqual(reopened.board, self.engine.board)
        finally:
            reopened.close()

    def test_documents_and_handoff(self):
        root = self.path / 'work'
        root.mkdir()
        (root / 'spec.txt').write_text('hello', encoding='utf-8')
        (self.path / 'outside.txt').write_text('outside')
        with self.assertRaises(ValueError):
            materials(root, '../outside.txt')
        node = self.engine.board['flows'][0]['members'][0]
        node.update(folder=str(root), docs='spec.txt')
        node['runs']['*'].append(dict(sid='replacement', tool='DeepSeek', note='handoff'))
        self.ask()
        self.finish()
        self.assertIn('handoff', self.calls[-1][-1])
        self.assertIn('hello', self.calls[-1][-1])
        self.assertEqual(self.calls[-1][:2], ('DeepSeek', ''))

    def test_explicit_control_only(self):
        self.assertEqual(delegation('example\n' + send('one'), {'one'}), [])
        for invalid in (send('one', 'one'), '```agp\n{}\n```', send('one') + ' extra'):
            with self.assertRaises(ValueError):
                delegation(invalid, {'one'})
        self.reply = lambda text: send('one')
        self.ask(auto=False)
        self.assertEqual(len(self.finish()), 1)


class ProtocolTests(unittest.TestCase):
    def test_codex_ignores_commentary_and_foreign_turn(self):
        class Peer:
            def call(self, method, params, **kwargs):
                return {'thread': {'id': 's'}, 'turn': {'id': 't'}, 'sandbox': {'type': 'readOnly'}}

            def events(self):
                for turn, phase in [('t', 'final_answer'), ('foreign', None), ('t', 'commentary')]:
                    yield dict(method='item/completed', params=dict(threadId='s', turnId=turn,
                               item=dict(type='agentMessage', text=str(phase), phase=phase)))
                yield dict(method='turn/completed',
                           params=dict(threadId='s', turn=dict(id='t', status='completed')))
        result = runtimes.codex(Peer(), '.', 'read-only', '', 's', 'test', lambda *a: None, print)
        self.assertEqual(result, 'final_answer')

    def test_codex_permission_mismatch_before_prompt(self):
        calls = []
        class Peer:
            def call(self, method, params, **kwargs):
                calls.append(method)
                return {'thread': {'id': 's'}, 'sandbox': {'type': 'workspaceWrite'}}
        with self.assertRaises(RuntimeError):
            runtimes.codex(Peer(), '.', 'read-only', '', '', 'test', lambda *a: None, print)
        self.assertNotIn('turn/start', calls)

    def test_deepseek_requires_correct_root_and_final_status(self):
        class Peer:
            early = []

            def call(self, method, params):
                return {'messageId': 'm'}

            def events(self):
                def event(kind, **data):
                    return dict(method='session.event', params=dict(
                        sessionId='s', event=dict(type=kind, data=data)))
                yield event('turn/end', turn=0, reason=dict(kind='completed'))
                yield event('agent/inbox/spliced', inserted=[dict(id='m')])
                yield event('turn/start', turn=1)
                yield event('turn/end', turn=2, reason=dict(kind='completed'))
                yield event('turn/end', turn=1, reason=dict(kind='error'))
        with self.assertRaises(RuntimeError):
            runtimes.deepseek(Peer(), '.', 'read-only', 'm', 's', 'test', lambda *a: None, print)
