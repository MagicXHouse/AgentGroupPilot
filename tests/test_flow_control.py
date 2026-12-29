"""Exercise real engine scheduling with blocking, offline turns only."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import threading
import unittest

from pilot.engine import Engine


def workflow(key):
    def member(name):
        return dict(id=name, name=name, lead=name == 'lead', share=False, job='review', to=[],
                    folder='', perm='允许写入', docs='', runs={
                        t: [dict(sid=key + t + name, tool='Codex')] for t in 'ab'})
    return dict(key=key, name=key, task='a', goal='compare', members=[member(n) for n in ('lead', 'one', 'two')],
                tasks=[dict(id=t, name=t, no=t, goal='review') for t in 'ab'])


def dispatch(*names):
    return '```agp\n' + json.dumps({'send': [dict(to=n, message='check') for n in names]}) + '\n```'


class FlowControlTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.events, self.calls = [], []
        self.paused = threading.Event()
        self.e = Engine(tmp.name, self.emit, self.run_turn)
        self.addCleanup(self.e.close)
        board = dict(work='f', flows=[workflow('f'), workflow('g')], settings={}, windows={}, presets=[])
        self.e.handle(dict(cmd='save', board=board, window='main', rev=0))
        self.reply = lambda name, stop: 'ok'

    def emit(self, event):
        self.events.append(event)
        if event.get('job', {}).get('status') == 'paused':
            self.paused.set()

    def run_turn(self, cfg, tool, cwd, writable, session, prompt, stop, track, progress):
        name = Path(cwd).name
        self.calls.append((name, writable, prompt))
        track(session or ('provider-' + name), 'turn')
        return self.reply(name, stop)

    def ask(self, node='lead', task='a', flow='f', **kwargs):
        req = dict(cmd='send', window='child', flow=flow, task=task, node=node, draft='d', auto=True,
                   text='user', sid=flow + task + node, rev=self.e.rev)
        self.e.handle({**req, **kwargs})

    def control(self, cmd, flow='f', window='main'):
        self.e.handle(dict(cmd=cmd + 'Flow', window=window, flow=flow))

    def finish(self):
        with self.e.lock:
            pending = list(self.e.threads)
        for thread in pending:
            thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertFalse(self.e.busy or self.e.active)
        return list(self.e.jobs.values())

    def test_pause_before_dispatch_preserves_budget_and_resumes_exactly_once(self):
        entered, release = threading.Event(), threading.Event()

        def reply(name, stop):
            if len(self.calls) == 1:
                entered.set()
                release.wait(4)
                return dispatch('one')
            return 'reviewed'

        self.reply = reply
        self.ask()
        self.assertTrue(entered.wait(2))
        self.control('pause')
        release.set()
        self.assertTrue(self.paused.wait(2))
        job, = self.e.jobs.values()
        self.assertEqual(job['pauseReason'], '待派工')
        self.assertEqual(self.e.active[job['chain']].remaining, 99)
        self.e.handle(dict(window='new', cmd='hello'))
        self.assertEqual(self.events[-1]['flowModes'], {'f': 'paused'})
        self.assertEqual(len(self.calls), 1)
        self.control('resume')
        self.control('resume')
        self.assertEqual([job['status'] for job in self.finish()], ['done'] * 3)
        self.assertEqual([name for name, *_ in self.calls], ['lead', 'one', 'lead'])
        self.assertIn('reviewed', self.calls[-1][2])

    def test_pause_collects_parallel_results_before_summary(self):
        both, release = threading.Barrier(3), threading.Event()

        def reply(name, stop):
            if name == 'lead':
                return dispatch('one', 'two') if len(self.calls) == 1 else 'final'
            both.wait(3)
            release.wait(4)
            return 'result-' + name

        self.reply = reply
        self.ask()
        both.wait(3)
        self.control('pause')
        release.set()
        self.assertTrue(self.paused.wait(2))
        parent, a, b = self.e.jobs.values()
        self.assertEqual(parent['pauseReason'], '待汇总')
        self.assertEqual((a['status'], b['status']), ('done', 'done'))
        self.assertEqual(len(self.calls), 3)
        self.control('resume')
        self.assertEqual(self.finish()[-1]['answer'], 'final')
        self.assertEqual(len(self.calls), 4)
        for value in ('result-one', 'result-two'):
            self.assertEqual(self.calls[-1][2].count(value), 1)

    def test_stop_wakes_paused_dispatch_and_other_tasks_but_not_other_workflow(self):
        started = threading.Barrier(4)
        release = threading.Event()

        def reply(name, stop):
            started.wait(4)
            if name == 'lead':
                release.wait(3)
                return dispatch('one')
            if name == 'two':
                stop.wait(4)
            return 'done'

        self.reply = reply
        self.ask()
        self.ask('two', task='b')
        self.ask('one', flow='g')
        started.wait(4)
        self.control('pause')
        release.set()
        self.assertTrue(self.paused.wait(2))
        self.control('stop')
        jobs = self.finish()
        self.assertEqual([(j['flow'], j['status']) for j in jobs],
                         [('f', 'stopped'), ('f', 'stopped'), ('g', 'done')])
        self.assertEqual(self.e.flow_modes, {'f': 'stopped'})
        self.control('resume')
        self.assertEqual(len(self.calls), 3)
        self.reply = lambda *_: 'new request'
        self.ask()
        self.assertEqual(self.finish()[-1]['answer'], 'new request')
        self.assertFalse(self.e.flow_modes)

    def test_only_explicit_read_only_chat_allowed_during_pause(self):
        self.control('pause')
        for opts in ({}, dict(auto=False), dict(auto=False, chatOnly=True, targets=['one'])):
            with self.assertRaisesRegex(ValueError, '暂停'):
                self.ask(**opts)
        self.assertFalse(self.calls)
        self.reply = lambda *_: dispatch('one')
        self.ask(auto=False, chatOnly=True)
        only, = self.finish()
        self.assertTrue(only['chatOnly'])
        self.assertFalse(self.calls[0][1])
        self.assertNotIn('可主动联系', self.calls[0][2])
        self.control('resume')
        self.reply = lambda *_: 'normal'
        self.ask()
        self.finish()
        self.assertTrue(self.calls[-1][1])

    def test_paused_job_can_be_stopped_alone_or_on_close(self):
        for cmd in ['stop', 'close']:
            self.paused.clear()
            with self.e.lock:
                self.ask(targets=['one'], auto=False)
                self.control('pause')
            self.assertTrue(self.paused.wait(2))
            if cmd == 'stop':
                self.e.handle(dict(cmd='stop', window='child', chain=next(iter(self.e.active))))
                self.control('resume')
            else:
                self.e.close()
            self.assertEqual(self.finish()[-1]['status'], 'stopped')
            self.assertFalse(self.calls)

    def test_stale_window_cannot_control_another_flow(self):
        self.control('pause')
        moved = deepcopy(self.e.board)
        moved['work'] = 'g'
        self.e.handle(dict(window='main', cmd='save', rev=1, board=moved))
        with self.assertRaises(ValueError):
            self.control('resume')
        with self.assertRaises(ValueError):
            self.control('stop', flow='g', window='child')
        self.assertEqual(self.e.flow_modes, {'f': 'paused'})
        self.ask(flow='g')
        self.assertEqual(self.finish()[0]['status'], 'done')

    def test_pause_chat_cannot_consume_prior_question_or_be_retried_with_write_access(self):
        self.reply = lambda *_: 'approve?\n[[AGP_NEEDS_REPLY]]'
        self.ask()
        question, = self.finish()
        self.control('pause')
        self.ask(auto=False, chatOnly=True)
        chat = self.finish()[-1]
        self.assertIn('仅限只读讨论', self.calls[-1][2])
        self.assertTrue(question['needsReply'])
        self.assertFalse(chat['needsReply'])
        started = threading.Event()

        def wait(name, stop):
            started.set()
            stop.wait(3)
            return 'late'

        self.reply = wait
        self.ask(auto=False, chatOnly=True)
        self.assertTrue(started.wait(2))
        with self.assertRaisesRegex(ValueError, '单聊'):
            self.control('resume')
        self.control('stop')
        cancelled = self.finish()[-1]
        self.assertEqual(cancelled['status'], 'stopped')
        with self.assertRaisesRegex(ValueError, '只读'):
            self.ask(cmd='retry', retryOf=cancelled['id'])
        self.assertTrue(question['needsReply'])
