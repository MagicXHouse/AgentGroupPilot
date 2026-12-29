"""Handoff integration tests with two simulated CLI sessions in a temporary home."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock

from pilot import runtimes
from pilot.engine import Engine
from pilot.handoff import CONFIRM, READY


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name).resolve()
        self.events, self.calls = [], []
        self.steps = iter(['plan', 'ready\n' + READY, 'verified\n' + CONFIRM])
        self.e = Engine(self.cwd, self.events.append, self.runner)
        self.addCleanup(self.e.close)
        self.node = dict(id='n', name='Architect', share=True, lead=True, job='review', to=[],
                         perm='允许写入', docs='', folder=str(self.cwd),
                         runs={'*': [dict(num=1, sid='old', tool='Codex', note='prior')]})
        flow = dict(key='f', name='team', goal='test', task='a', members=[self.node],
                    tasks=[dict(id=t, name=t, goal='plan', no=t) for t in 'ab'])
        binding = dict(flow='f', node='n', task='a', sid='old', follow=False)
        self.board = dict(work='f', flows=[flow], settings={}, windows={'left': binding}, presets=[])
        self.e.handle(dict(cmd='save', window='main', rev=0, board=self.board))
        with self.e.db:
            self.e.db.execute('INSERT INTO sessions VALUES(?,?,?,?)',
                              ('old', 'provider-1', str(self.cwd), self.node['perm']))
        self.req = dict(window='main', cmd='handoff', flow='f', task='a', node='n', sid='old',
                        original='left', rev=1, tool='DeepSeek', note='focus on risks')

    def runner(self, cfg, tool, cwd, write, session, prompt, stop, track, progress):
        self.calls.append((tool, session, write, prompt))
        track(session or 'provider-2', 'turn')
        result = next(self.steps)
        if isinstance(result, Exception):
            raise result
        return result

    def finish(self):
        with self.e.lock:
            threads = list(self.e.threads)
        for t in threads:
            t.join(3)
            self.assertFalse(t.is_alive())
        self.assertFalse(self.e.handoffs)
        return next(event for event in reversed(self.events) if event['kind'] == 'handoffEnd')

    def unchanged(self):
        self.assertEqual(self.e.rev, 1)
        self.assertEqual(self.e.board, self.board)
        self.assertEqual(self.e.db.execute('SELECT sid FROM sessions').fetchall(), [('old',)])
        self.assertFalse(self.e.active or self.e.busy or self.e.jobs)

    def test_question_correction_confirmation_then_resume_new_provider(self):
        self.steps = iter(['plan', 'why?', 'evidence', 'draft\n' + READY, 'fix scope',
                           'final\n' + READY, 'verified\n' + CONFIRM, 'first real answer'])
        self.e.handle(self.req)
        done = self.finish()
        self.assertFalse(done['error'])
        self.assertEqual(len(done['handoff']['messages']), 7)
        self.assertEqual([c[1] for c in self.calls], ['provider-1', '', 'provider-1', 'provider-2',
                                                      'provider-1', 'provider-2', 'provider-1'])
        self.assertTrue(all(not c[2] for c in self.calls))
        self.assertIn('focus on risks', self.calls[0][3])
        self.assertIn('why?', self.calls[2][3])
        self.assertIn('fix scope', self.calls[5][3])
        self.assertFalse(self.e.jobs)
        board = json.loads(self.e.db.execute('SELECT value FROM board').fetchone()[0])
        old, new = board['flows'][0]['members'][0]['runs']['*']
        self.assertEqual((old['sid'], new['note'], new['tool']), ('old', 'final', 'DeepSeek'))
        self.assertEqual(board['windows'][done['handoff']['right']]['sid'], new['sid'])
        req = dict(self.req, cmd='send', task='b', rev=2, text='hello', draft='draft', auto=False)
        with self.assertRaisesRegex(ValueError, '旧会话只读'):
            self.e.handle(req)
        self.e.handle(dict(req, sid=new['sid']))
        self.finish()
        self.assertEqual(self.calls[-1][:3], ('DeepSeek', 'provider-2', True))
        self.assertIn('final', self.calls[-1][3])

    def test_incomplete_confirmation_and_errors_leave_original_live(self):
        for steps in (['plan', 'summary\n' + READY, RuntimeError('timeout')], ['plan'] * 7,
                      ['plan', 'ask', 'yes\n' + CONFIRM] + ['ask'] * 4, ['plan', READY]):
            self.steps = iter(steps)
            self.e.handle(self.req)
            self.assertTrue(self.finish()['error'])
            self.unchanged()

    def test_both_codex_sessions_use_the_task_model_during_exchange(self):
        self.board['flows'][0]['tasks'][0]['codexByMember'] = {
            'n': dict(codexModel='small', codexEffort='low')}
        self.e.runner = Mock(wraps=self.runner)
        self.e.handle(dict(self.req, tool='Codex'))
        self.assertFalse(self.finish()['error'])
        self.assertEqual([(call.args[0]['codexModel'], call.args[0]['codexEffort'])
                          for call in self.e.runner.call_args_list], [('small', 'low')] * 3)

    def test_archived_provider_gives_manual_fallback_without_creating_new_session(self):
        self.steps = iter([RuntimeError('thread/resume · session test is archived')])
        self.e.handle(self.req)
        self.assertIn('取消归档', self.finish()['error'])
        self.assertEqual(len(self.calls), 1)
        self.unchanged()

    def test_following_window_transfers_follow_to_the_new_pane_only(self):
        self.board['windows']['left']['follow'] = True
        self.e.handle(self.req)
        done = self.finish()
        self.assertFalse(done['error'])
        self.assertFalse(self.e.board['windows']['left']['follow'])
        self.assertTrue(self.e.board['windows'][done['handoff']['right']]['follow'])

    def test_board_write_failure_rolls_back_candidate_session_too(self):
        self.e.db.execute("""CREATE TRIGGER fail_save BEFORE UPDATE ON board BEGIN
                             SELECT RAISE(ABORT,'simulated failure'); END;""")
        self.e.handle(self.req)
        self.assertIn('simulated failure', self.finish()['error'])
        self.unchanged()

    def test_manual_handoff_cannot_change_a_future_recipient(self):
        self.e.active['other'] = Mock(flow='f', task='a')
        try:
            changed = deepcopy(self.board)
            changed['flows'][0]['members'][0]['runs']['*'].append(dict(sid='next', tool='Codex'))
            self.e.handle(dict(cmd='save', window='main', rev=1, board=changed))
            self.assertEqual(self.events[-1]['kind'], 'reset')
        finally:
            self.e.active.clear()
        self.unchanged()

    def test_cancel_is_safe_even_if_provider_finishes_late(self):
        arrived, release = threading.Event(), threading.Event()

        def wait(*args):
            result = self.runner(*args)
            if len(self.calls) == 3:
                arrived.set()
                release.wait(4)
            return result

        self.e.runner = wait
        self.e.handle(self.req)
        try:
            self.assertTrue(arrived.wait(2))
            self.e.handle(dict(window='right', cmd='hello'))
            h, = self.events[-1]['handoffs']
            self.assertEqual(len(h['messages']), 2)
            self.assertEqual(self.e.rev, 1)
            with self.assertRaisesRegex(ValueError, '交接'):
                self.e.handle(dict(self.req, cmd='send', task='b'))
            with self.assertRaisesRegex(ValueError, '交接'):
                self.e.handle(self.req)
            self.e.handle(dict(window='main', cmd='deleteFlow', rev=1, flow='f'))
            self.assertEqual(self.events[-1]['kind'], 'reset')
            self.e.handle(dict(window='main', cmd='save', rev=1, board=dict(self.board, settings={'x': 1})))
            self.assertEqual(self.events[-1]['kind'], 'reset')
            self.e.handle(dict(cmd='cancelHandoff', window=h['right'], id=h['id']))
        finally:
            release.set()
        self.assertTrue(self.finish()['cancelled'])
        self.unchanged()

    def test_shared_session_rejects_inflight_sibling_task_and_old_request(self):
        self.e.active['other'] = Mock(flow='f', task='b')
        try:
            with self.assertRaisesRegex(ValueError, '协作'):
                self.e.handle(self.req)
        finally:
            self.e.active.clear()
        with self.assertRaisesRegex(ValueError, '变化'):
            self.e.handle(dict(self.req, rev=0))
        self.assertFalse(self.calls)
        self.unchanged()

    def test_other_task_and_window_changes_survive_independent_session_handoff(self):
        self.node.update(share=False, runs={'a': self.node['runs']['*'],
                                            'b': [dict(sid='other', tool='Codex')]})
        self.e.active['other'] = Mock(flow='f', task='b')
        try:
            with self.e.lock:
                self.e.handle(dict(self.req, original='', tool='Codex'))
                moved = deepcopy(self.board)
                moved['flows'][0]['members'][0]['x'] = 202
                self.e.handle(dict(cmd='save', window='main', rev=1, board=moved))
            self.assertFalse(self.finish()['error'])
            node = self.e.board['flows'][0]['members'][0]
            self.assertEqual(node['x'], 202)
            self.assertEqual(node['runs']['b'][0]['sid'], 'other')
            self.assertEqual(node['runs']['a'][-1]['note'], 'ready')
        finally:
            self.e.active.clear()

    def test_writer_busy_does_not_fork_during_handoff(self):
        peer = Mock()
        peer.call.side_effect = RuntimeError('thread/resume · thread old already has an active writer')
        with self.assertRaises(runtimes.WriterBusy):
            runtimes.codex(peer, '.', 'read-only', '', 'old', 'test', Mock(), Mock(), allow_fork=False)
        self.assertEqual(peer.call.call_count, 1)

    def pause_after(self, number):
        paused = threading.Event()

        def watch(event):
            self.events.append(event)
            if event.get('handoff', {}).get('stage') == '等待工作流继续':
                paused.set()

        def ask(*args):
            result = self.runner(*args)
            if len(self.calls) == number:
                self.e.handle(dict(cmd='pauseFlow', window='main', flow='f'))
            return result

        self.e.emit, self.e.runner = watch, ask
        self.e.handle(self.req)
        self.assertTrue(paused.wait(2))
        self.assertEqual(len(self.calls), number)
        self.unchanged()

    def test_resume_dialogue_without_repeating_old_turn(self):
        self.pause_after(1)
        self.e.handle(dict(cmd='resumeFlow', window='main', flow='f'))
        self.assertFalse(self.finish()['error'])
        self.assertEqual([c[1] for c in self.calls], ['provider-1', '', 'provider-1'])
        self.assertEqual(self.e.rev, 2)

    def test_stop_after_last_confirmation_does_not_promote_new_session(self):
        self.pause_after(3)
        self.e.handle(dict(cmd='stopFlow', window='main', flow='f'))
        self.assertTrue(self.finish()['cancelled'])
        self.assertEqual(self.e.flow_modes, {'f': 'stopped'})
        self.unchanged()
