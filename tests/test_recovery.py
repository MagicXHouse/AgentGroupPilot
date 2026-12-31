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

    def test_progress_is_durable_before_failure_and_survives_retry_restart_and_takeover(self):
        self.answers = dict(lead=[dispatch('one'), 'summary'], one=['finished'])
        attempts = []

        def runner(config, tool, cwd, writable, session, prompt, stop, track, progress):
            if cwd.name == 'one' and len(attempts) < 2:
                attempts.append(session)
                track('provider-one', 'turn-' + str(len(attempts)))
                if len(attempts) == 1:
                    save = config['on_checkpoint']
                    save('progress', 'checked version')
                    save('progress', 'checked version')
                    save('files', 'src/scene.cpp')
                    # Read the actual backing file while the turn is still live.
                    with sqlite3.connect(self.engine.directory / 'pilot.sqlite3') as disk:
                        rows = [json.loads(row[0]) for row in disk.execute('SELECT value FROM jobs')]
                    disk.close()
                    self.live = next(j for j in rows if j['node'] == 'one')
                    progress('mid')
                    progress('mid-sentence marker')
                    raise TimeoutError('timeout')
                raise RuntimeError('human check')
            return self.run_turn(config, tool, cwd, writable, session, prompt, stop, track, progress)

        self.engine.runner = runner
        self.start()
        child = self.wait('one', 'retrying')
        self.assertEqual([p['text'] for p in self.live['checkpoints']], ['checked version', 'src/scene.cpp'])
        self.assertEqual(child['answer'], 'mid-sentence marker')
        self.control(child)
        old = self.wait('one', 'blocked', 2)
        self.assertEqual(old['answer'], '')
        self.assertEqual([p['kind'] for p in old['checkpoints']], ['progress', 'files', 'partial'])
        self.restart()
        saved = self.engine.jobs[old['id']]
        self.assertEqual(saved['checkpoints'], old['checkpoints'])
        self.assertIn(saved['id'], self.engine.restorable)
        self.takeover(saved, note='verified version, finish remaining tests')
        jobs = self.finish()
        self.assertEqual(jobs[-1]['answer'], 'summary')
        self.assertNotIn('checkpoints', jobs[-2])
        self.assertIn('finish remaining tests', self.calls[-2][2])
        self.assertNotIn('mid-sentence marker', self.calls[-2][2])
        self.assertNotIn('src/scene.cpp', self.calls[-2][2])

    def test_deepseek_history_is_bounded_and_excludes_dispatches(self):
        self.members['one']['runs']['t'][0]['tool'] = 'DeepSeek'

        def runner(config, tool, cwd, writable, session, prompt, stop, track, progress):
            track('provider', 'turn')
            for i in range(10):
                progress(str(i) + 'x' * 1200 + 'tail')
            progress(dispatch('secret-recipient'))
            return 'final'

        self.engine.runner = runner
        self.start('one')
        job, = self.finish()
        self.assertEqual(job['tool'], 'DeepSeek')
        self.assertEqual(job['answer'], 'final')
        points = job['checkpoints']
        self.assertEqual([p['text'][0] for p in points], list('456789'))
        self.assertTrue(all(len(p['text']) <= 800 and p['text'].endswith('tail') for p in points))
        self.assertNotIn('secret-recipient', str(points))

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

    def takeover(self, job, **kwargs):
        options = dict(cmd='takeover', window='main', jobId=job['id'], rev=self.engine.rev,
                       sid=job['sid'], status=job['status'], attempt=job['attempt'],
                       confirmed=True, note='independent fresh assignment')
        self.engine.handle({**options, **kwargs})

    def restart(self):
        path = self.engine.directory
        self.engine.close()
        self.engine = Engine(path, self.emit, self.run_turn)
        self.addCleanup(self.engine.close)
        self.assertFalse(self.engine.active or self.engine.busy)

    def test_live_takeover_replaces_one_slot_and_leaves_original_history(self):
        self.answers = dict(relay=[dispatch('lead'), 'delivered'], lead=[dispatch('one', 'two'), 'summary'],
                            one=[RuntimeError('flagged for possible cybersecurity risk'), 'fresh-result'],
                            two=['sibling-answer'])
        self.start('relay')
        old = self.wait('one', 'blocked')
        self.wait('two', 'done')
        self.assertTrue(old['canTakeover'])
        for invalid in [dict(confirmed=False), dict(note=' '), dict(note=old['text']),
                        dict(sid='wrong'), dict(attempt=2), dict(rev=0)]:
            with self.assertRaises(ValueError):
                self.takeover(old, **invalid)
        self.engine.handle(dict(cmd='pauseFlow', flow='f', window='main'))
        with self.assertRaises(ValueError):
            self.takeover(old)
        self.engine.handle(dict(cmd='resumeFlow', flow='f', window='main'))
        self.takeover(old)
        with self.assertRaises(ValueError):
            self.takeover(old)
        jobs = self.finish()
        self.assertEqual(self.count, dict(relay=2, lead=2, one=2, two=1))
        archived = self.engine.jobs[old['id']]
        new = self.engine.jobs[archived['replacedBy']]
        self.assertEqual(archived['status'], 'stopped')
        self.assertEqual(archived['retryLog'], old['retryLog'])
        self.assertEqual(new['chain'], old['chain'])
        self.assertEqual(new['takeoverOf'], old['id'])
        self.assertNotEqual(new['sid'], old['sid'])
        self.assertEqual(jobs[-1]['answer'], 'delivered')
        _, session, prompt = [c for c in self.calls if c[0] == 'one'][-1]
        self.assertEqual(session, '')
        self.assertIn('independent fresh assignment', prompt)
        for hidden in ('sibling-answer', 'partial-one', old['text']):
            self.assertNotIn(hidden, prompt)
        self.assertIn('fresh-result', jobs[-2]['text'])
        self.assertIn('sibling-answer', jobs[-2]['text'])
        self.restart()
        self.assertFalse(self.engine.restorable)

    def test_resume_legacy_exit_after_two_batches_in_original_chain(self):
        self.answers = dict(relay=[dispatch('lead'), 'delivered'],
                            lead=[dispatch('one'), dispatch('two'), dispatch('one', 'two'), 'summary'],
                            one=['development', RuntimeError('flagged'), 'fresh-result'],
                            two=['tests', 'saved-review'])
        self.start('relay')
        old = self.wait('one', 'blocked')
        # The first batch also has a completed 'two'. Wait for the sibling of
        # the blocked turn before simulating exit, not the earlier test result.
        with self.changes:
            self.assertTrue(self.changes.wait_for(lambda: any(
                j['node']=='two' and j['status']=='done' and j['answer']=='saved-review'
                for j in self.events), 3))
        # Legacy versions did not persist a takeover capability.
        with self.engine.lock:
            self.engine.jobs[old['id']].pop('canTakeover', None)
        self.restart()
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(self.engine.restorable, {old['id']: ['lead', 'relay']})
        self.takeover(self.engine.jobs[old['id']])
        jobs = self.finish()
        self.assertEqual([n for n, *_ in self.calls[8:]], ['one', 'lead', 'relay'])
        self.assertEqual([s for _, s, _ in self.calls[8:]], ['', 'provider-lead', 'provider-relay'])
        self.assertNotIn('可主动联系', self.calls[-2][2])
        self.assertEqual(json.loads(jobs[-2]['text']), [dict(name='one', reply='fresh-result'),
                                                        dict(name='two', reply='saved-review')])
        self.assertEqual(jobs[-1]['answer'], 'delivered')
        self.assertEqual(len({j['chain'] for j in jobs}), 1)

    def test_resume_rejects_stale_history_and_mismatched_batch(self):
        self.answers = dict(lead=[dispatch('one', 'two')], one=[RuntimeError('flagged')], two=['ok'])
        self.start()
        old = self.wait('one', 'blocked')
        self.wait('two', 'done')
        self.restart()
        job = self.engine.jobs[old['id']]
        self.assertIn(job['id'], self.engine.restorable)
        sibling = next(j for j in self.engine.jobs.values() if j['node'] == 'two')
        with patch.dict(sibling, text='unrelated'):
            with self.assertRaises(ValueError):
                self.takeover(job)
        with patch.dict(self.engine.jobs, later=dict(job, id='later', chain='other')):
            with self.assertRaises(ValueError):
                self.takeover(job)
        with self.engine.db:
            self.engine.db.execute("UPDATE sessions SET perm='changed' WHERE sid='lead'")
        with self.assertRaises(ValueError):
            self.takeover(job)
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(self.engine.busy or self.engine.active)

    def test_second_rejection_waits_again_and_archived_member_can_resume_after_restart(self):
        self.answers = dict(lead=[dispatch('one'), dispatch('one', 'two'), 'combined'],
                            one=['first result', RuntimeError('flagged'), RuntimeError('flagged'), 'fixed'],
                            two=['other review'])
        self.start()
        old = self.wait('one', 'blocked')
        self.wait('two', 'done')
        self.takeover(old)
        with self.changes:
            self.assertTrue(self.changes.wait_for(lambda: any(
                j['status'] == 'blocked' and j.get('takeoverOf') == old['id'] for j in self.events), 3))
        self.assertEqual(self.count['one'], 3)
        self.restart()
        replacement = self.engine.jobs[self.engine.jobs[old['id']]['replacedBy']]
        self.assertEqual(set(self.engine.restorable), {replacement['id']})
        self.takeover(replacement, note='new human decision')
        self.assertEqual(self.finish()[-1]['answer'], 'combined')
        self.assertEqual(self.count, dict(lead=3, one=4, two=1))

    def test_failed_commit_does_not_switch_or_release_session(self):
        self.answers = dict(lead=[dispatch('one'), 'summary'], one=[RuntimeError('flagged'), 'ok'])
        self.start()
        job = self.wait('one', 'blocked')
        with patch.object(self.engine, '_write_job', side_effect=sqlite3.OperationalError('mock transaction')):
            with self.assertRaises(sqlite3.OperationalError):
                self.takeover(job)
        self.assertEqual(self.engine.db.execute('SELECT rev FROM board').fetchone(), (1,))
        self.assertEqual(self.engine.busy[job['sid']], job['chain'])
        self.assertEqual(self.engine.jobs[job['id']]['status'], 'blocked')
        self.takeover(job)
        self.assertEqual(self.finish()[-1]['answer'], 'summary')

    def test_new_conversation_supersedes_an_unclaimed_return_path(self):
        self.answers = dict(lead=[dispatch('one'), 'other work'], one=[RuntimeError('flagged')])
        self.start()
        old = self.wait('one', 'blocked')
        self.restart()
        self.assertIn(old['id'], self.engine.restorable)
        self.start()
        self.finish()
        self.assertFalse(self.engine.restorable)
        with self.assertRaises(ValueError):
            self.takeover(self.engine.jobs[old['id']])
        self.assertEqual(self.count['one'], 1)

    def test_explicit_stop_is_not_a_recovery_candidate(self):
        self.answers = dict(lead=[dispatch('one')], one=[RuntimeError('flagged')])
        self.start()
        self.wait('one', 'blocked')
        self.engine.handle(dict(cmd='stopFlow', flow='f', window='main'))
        self.finish()
        self.restart()
        self.assertFalse(self.engine.restorable)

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
