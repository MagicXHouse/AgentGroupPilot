"""Offline failure injection at the real scheduler / runtime boundary."""
from collections import Counter
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from pilot import recovery, runtimes
from pilot.engine import Engine


def dispatch(*nodes):
    return '```agp\n' + json.dumps({'send': [dict(to=n, message='review ' + n) for n in nodes]}) + '\n```'


class RetryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.changes = threading.Condition()
        self.events, self.calls = [], []
        self.count = Counter()
        self.engine = Engine(tmp.name, self.emit, self.run_turn)
        self.addCleanup(self.engine.close)
        self.members = {
            name: dict(id=name, name=name, share=False, lead=name == 'lead', job='review',
                       to=['lead'] if name == 'relay' else [], folder='', docs='', perm='只读',
                       runs={'t': [dict(sid=name, tool='Codex')]})
            for name in ['relay', 'lead', 'one', 'two']}
        team = dict(key='f', name='team', goal='review', members=list(self.members.values()),
                    tasks=[dict(id='t', name='task', no='T', goal='review')])
        self.engine.handle(dict(cmd='save', window='main', rev=0, board=dict(
            work='f', windows={}, presets=[], settings={}, flows=[team])))

    def emit(self, event):
        if 'job' in event:
            with self.changes:
                self.events.append(event['job'])
                self.changes.notify_all()

    def wait(self, node, status, attempt=1):
        with self.changes:
            def find():
                return next((j for j in self.events if j['node'] == node and j['status'] == status
                             and j.get('attempt', 1) == attempt), None)
            self.assertTrue(self.changes.wait_for(find, 3), (node, status, self.count))
            return find()

    def run_turn(self, config, tool, cwd, writable, session, prompt, stop, track, progress):
        name = cwd.name
        self.count[name] += 1
        index = self.count[name]
        self.calls.append((name, session, prompt))
        answer = self.answers[name][index - 1]
        if isinstance(answer, recovery.PreflightError):
            raise answer
        track('provider-' + name, name + str(index))
        if isinstance(answer, Exception):
            progress('partial-' + name)
            raise answer
        return answer

    def start(self, node='lead', **kwargs):
        self.engine.handle(dict(cmd='send', window='w', rev=1, flow='f', task='t', node=node,
                                sid=node, draft='d', text='review', auto=True, **kwargs))

    def control(self, job, cmd='retryNow', confirmed=False):
        self.engine.handle(dict(cmd=cmd, window='w', jobId=job['id'], status=job['status'],
                                attempt=job['attempt'], confirmed=confirmed))

    def finish(self):
        with self.engine.lock:
            pending = list(self.engine.threads)
        for thread in pending:
            thread.join(3)
        self.assertFalse(self.engine.active or self.engine.busy)
        return list(self.engine.jobs.values())

    def test_parallel_nested_recovery_waits_for_exactly_the_failed_member(self):
        self.answers = dict(relay=[dispatch('lead'), 'delivered'], lead=[dispatch('one', 'two'), 'summary'],
                            one=[ConnectionResetError(), 'one-result'], two=['two-result'])
        self.start('relay')
        child = self.wait('one', 'retrying')
        self.wait('two', 'done')
        self.assertAlmostEqual(child['retryAt'] - time.time(), 300, delta=3)
        self.assertEqual([j['status'] for j in self.engine.jobs.values()], ['waiting', 'waiting', 'retrying', 'done'])
        self.control(child)
        with self.assertRaises(ValueError):
            self.control(child)
        jobs = self.finish()
        self.assertTrue(all(j['status'] == 'done' for j in jobs))
        self.assertEqual(self.count, dict(relay=2, lead=2, one=2, two=1))
        self.assertEqual(len({j['chain'] for j in jobs}), 1)
        self.assertEqual(jobs[2]['retryLog'][0]['turn'], 'one1')
        self.assertEqual(jobs[2]['answer'], 'one-result')
        self.assertEqual([c[1] for c in self.calls if c[0] == 'one'], ['', 'provider-one'])
        self.assertEqual(json.loads(jobs[-2]['text']), [
            dict(name='one', reply='one-result'), dict(name='two', reply='two-result')])
        self.assertEqual(json.loads(jobs[-1]['text']), [dict(name='lead', reply='summary')])
        self.assertEqual(jobs[-1]['answer'], 'delivered')

    def test_three_failures_stop_then_confirm_only_this_node(self):
        self.answers = dict(one=[TimeoutError('timeout')] * 3 + ['fixed'], lead=['summary'])
        with patch.object(recovery, 'DELAY', .01):
            self.start(targets=['one'])
            child = self.wait('one', 'blocked', 3)
            self.assertEqual(self.count, dict(one=3))
            self.assertIn('上限', child['retryReason'])
            with self.assertRaises(ValueError):
                self.control(child)
            self.control(child, confirmed=True)
            jobs = self.finish()
        self.assertEqual(len(jobs), 3)
        self.assertEqual(jobs[-1]['answer'], 'summary')
        self.assertEqual(len(jobs[1]['retryLog']), 3)
        self.assertEqual(self.count, dict(one=4, lead=1))

    def test_timer_recovers_preflight_even_with_write_permission(self):
        self.members['one']['perm'] = '允许写入'
        self.answers = dict(one=[recovery.PreflightError('沙箱自检超时'), 'success'], lead=['complete'])
        with patch.object(recovery, 'DELAY', .01):
            self.start(targets=['one'])
            jobs = self.finish()
        self.assertEqual(self.count, dict(one=2, lead=1))
        self.assertEqual([j['status'] for j in jobs], ['done'] * 3)
        self.assertEqual(jobs[1]['attempt'], 2)
        self.assertFalse(jobs[1]['error'])
        self.assertNotIn('partial-one', jobs[-1]['text'])

    def test_standalone_failure_releases_reservation_after_three_attempts(self):
        self.answers = dict(lead=[RuntimeError('503 service unavailable')] * 3)
        with patch.object(recovery, 'DELAY', .01):
            self.start()
            failed, = self.finish()
        self.assertEqual((failed['status'], self.count['lead']), ('failed', 3))
        self.assertFalse(failed.get('retryAt'))

    def test_cancel_timer_keeps_sibling_result_and_waits_for_confirmation(self):
        self.answers = dict(one=[TimeoutError(), 'fixed'], two=['saved'], lead=['ok'])
        self.start(targets=['one', 'two'])
        child = self.wait('one', 'retrying')
        self.control(child, 'cancelRetry')
        with self.assertRaises(ValueError):
            self.control(child)
        blocked = self.wait('one', 'blocked')
        self.assertIsNone(blocked['retryAt'])
        self.control(blocked, confirmed=True)
        jobs = self.finish()
        self.assertEqual(self.count['two'], 1)
        self.assertIn('saved', jobs[-1]['text'])

    def test_safety_rejection_and_uncertain_writes_never_schedule_a_replay(self):
        self.members['two']['perm'] = '允许写入'
        self.answers = dict(one=[RuntimeError('flagged for possible cybersecurity risk (503)')],
                            two=[TimeoutError('timeout')])
        self.start(targets=['one', 'two'])
        flagged = self.wait('one', 'blocked')
        write = self.wait('two', 'blocked')
        self.assertIn('内容安全', flagged['retryReason'])
        self.assertIn('写入', write['retryReason'])
        self.assertFalse(flagged['retryAt'] or write['retryAt'])
        self.engine.handle(dict(cmd='stopFlow', flow='f', window='main'))
        self.assertTrue(all(j['status'] == 'stopped' for j in self.finish()))
        self.assertEqual(self.count, dict(one=1, two=1))

    def test_summary_can_recover_without_repeating_the_original_dispatch(self):
        self.answers = dict(lead=[dispatch('one'), RuntimeError('login required'), 'final'], one=['answer'])
        self.start()
        summary = self.wait('lead', 'blocked')
        self.control(summary, confirmed=True)
        jobs = self.finish()
        self.assertEqual(self.count, dict(lead=3, one=1))
        self.assertEqual(self.calls[-1][2], self.calls[-2][2])
        self.assertEqual(jobs[-1]['answer'], 'final')

    def test_pause_freezes_retry_and_resume_then_stop_cancels(self):
        self.answers = dict(lead=[TimeoutError(), 'unexpected'])
        self.start()
        job = self.wait('lead', 'retrying')
        self.engine.handle(dict(cmd='pauseFlow', flow='f', window='main'))
        current = self.engine.jobs[job['id']]
        self.assertIsNone(current['retryAt'])
        left = current['retryLeft']
        with self.assertRaises(ValueError):
            self.control(job)
        self.engine.handle(dict(cmd='resumeFlow', flow='f', window='main'))
        self.assertAlmostEqual(current['retryAt'] - time.time(), left, delta=1)
        self.engine.handle(dict(cmd='stopFlow', flow='f', window='main'))
        self.assertEqual(self.finish()[0]['status'], 'stopped')
        self.assertEqual(self.count['lead'], 1)

    def test_no_replay_of_pending_work_on_restart(self):
        self.answers = dict(one=[TimeoutError()], two=[RuntimeError('permission denied')])
        self.start(targets=['one', 'two'])
        self.wait('one', 'retrying')
        self.wait('two', 'blocked')
        with TemporaryDirectory() as tmp:
            copy = sqlite3.connect(Path(tmp) / 'pilot.sqlite3')
            with self.engine.lock:
                self.engine.db.backup(copy)
            copy.close()
            restarted = Engine(tmp, self.emit, self.run_turn)
            try:
                self.assertTrue(all(j['status'] == 'unknown' and not j.get('retryAt')
                                    for j in restarted.jobs.values()))
                self.assertFalse(restarted.active)
            finally:
                restarted.close()

    def test_known_delays_and_denials(self):
        def delay(exc, writable=False, windows=()):
            return recovery.plan(exc, writable, windows)[0]
        self.assertEqual(delay(recovery.ProviderError('429', {'retryAfterMs': 12500})), 13)
        self.assertIsNone(delay(recovery.ProviderError('429', {'data': {'code': 'cyber_policy'}})))
        self.assertIsNone(delay(recovery.ProviderError('503', {}), writable=True))
        self.assertEqual(delay(recovery.ProviderError('503', {}, before_send=True), writable=True), 300)
        self.assertEqual(delay(RuntimeError('rate limit, try again in 2 minutes')), 120)
        self.assertEqual(delay(RuntimeError('usage limit'), windows=[
            dict(remaining=0, reset=time.time() + 900)]), 900)
        self.assertIsNone(delay(RuntimeError('insufficient_quota (429)')))
        self.assertIsNone(delay(PermissionError('connection failed')))
        self.assertIsNone(delay(RuntimeError('unknown error')))
        self.assertIsNone(delay(ValueError('bad file 503')))
        self.assertIsNone(delay(RuntimeError('timeout'), writable=True))
        self.assertEqual(delay(runtimes.PreflightError('自检超时'), writable=True), 300)

    def test_lost_acknowledgement_is_treated_as_possible_write(self):
        for method in ('turn/start', 'session/prompt'):
            peer = object.__new__(runtimes.Peer)
            peer.serial = 0
            peer.submitted = False
            def disconnect(_):
                raise ConnectionResetError()
            peer.send = disconnect
            with self.assertRaises(ConnectionResetError):
                peer.call(method, {})
            self.assertTrue(peer.submitted)
