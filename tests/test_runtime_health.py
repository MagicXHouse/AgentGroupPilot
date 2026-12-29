"""No CLI, model, or live workspaces are used."""
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pilot import runtimes
from pilot.engine import Engine

UNAVAILABLE = 'command/exec · windows sandbox: app runtime provisioning service is unavailable'
OK = dict(exitCode=0, stdout='AGP_PROBE_OK\r\n')
TIMED_OUT = dict(exitCode=124, stdout='', stderr='')


class FakePeer:
    def __init__(self, args, probe, fail_turn=False):
        self.args = args
        self.calls = []
        self.probe = probe
        self.fail_turn = fail_turn
        self.closed = False

    def call(self, method, params, **kwargs):
        self.calls.append((method, params))
        if method == 'command/exec':
            self.probe_timeout = self.timeout
            if isinstance(self.probe, Exception):
                raise self.probe
            return self.probe
        if method == 'thread/start':
            return dict(thread=dict(id='s'), sandbox=dict(type='readOnly'))
        if method == 'turn/start':
            if self.fail_turn:
                raise RuntimeError(UNAVAILABLE)
            return dict(turn=dict(id='t'))

    def events(self):
        yield dict(method='item/completed', params=dict(threadId='s', turnId='t',
                   item=dict(type='agentMessage', text='ok')))
        yield dict(method='turn/completed', params=dict(threadId='s', turn=dict(id='t', status='completed')))

    def close(self, completed):
        self.closed = True


@patch.object(runtimes, 'WINDOWS', True)
class HealthTests(unittest.TestCase):
    def setUp(self):
        self.peers = []
        self.stop = threading.Event()
        self.settings = dict(codex=sys.executable)
        self.cwd = Path.cwd()

    def fake(self, *results, fail_turn=False):
        probes = iter(results)

        def spawn(args, cwd, env, stop):
            self.assertEqual(cwd, str(self.cwd))
            peer = FakePeer(args, next(probes), fail_turn)
            self.peers.append(peer)
            return peer

        return patch.object(runtimes, 'Peer', side_effect=spawn)

    def send(self):
        return runtimes.run(self.settings, 'Codex', self.cwd, False, '', 'offline', self.stop,
                            lambda *args: None, lambda *args: None)

    def test_probe_does_not_open_a_thread_or_send(self):
        with self.fake(OK):
            report = runtimes.check_environment(self.settings, self.cwd, True, self.stop)
        self.assertTrue(report['ok'])
        self.assertFalse(report['mxc'])
        self.assertFalse(report['deepseek'])
        peer, = self.peers
        self.assertEqual([method for method, _ in peer.calls], ['initialize', 'initialized', 'command/exec'])
        self.assertEqual(peer.calls[-1][1]['sandboxPolicy'], dict(type='workspaceWrite', networkAccess=False))
        script = peer.calls[-1][1]['command'][-1]
        self.assertIn('Get-ChildItem', script)
        self.assertNotIn('::', script)
        self.assertTrue(peer.closed)

    def test_recover_before_prompt_with_same_restrictions(self):
        with self.fake(RuntimeError(UNAVAILABLE), OK):
            self.assertEqual(self.send(), 'ok')
        first, second = self.peers
        self.assertNotIn('thread/start', dict(first.calls))
        self.assertIn('windows.sandbox="mxc"', second.args)
        self.assertTrue(first.closed and second.closed)
        self.assertEqual(dict(first.calls)['command/exec'], dict(second.calls)['command/exec'])
        params = dict(second.calls)
        self.assertEqual(params['command/exec']['sandboxPolicy'], dict(type='readOnly', networkAccess=False))
        self.assertEqual(params['thread/start']['sandbox'], 'read-only')
        self.assertEqual([m for m, _ in second.calls].count('turn/start'), 1)

    def test_no_session_if_both_probes_fail(self):
        with self.fake(RuntimeError('orchestrator_helper_exit_nonzero'), RuntimeError('not supported')):
            with self.assertRaisesRegex(RuntimeError, 'MXC.*未发送'):
                self.send()
        self.assertEqual(len(self.peers), 2)
        for peer in self.peers:
            self.assertTrue(peer.closed)
            self.assertNotIn('thread/start', dict(peer.calls))

    def test_mxc_timeout_retries_only_the_probe_before_sending_once(self):
        with self.fake(RuntimeError(UNAVAILABLE), TIMED_OUT, OK):
            self.assertEqual(self.send(), 'ok')
        first, timed_out, recovered = self.peers
        self.assertIn('windows.sandbox="mxc"', timed_out.args)
        self.assertEqual(timed_out.args, recovered.args)
        self.assertEqual(dict(timed_out.calls)['command/exec'], dict(recovered.calls)['command/exec'])
        for peer in self.peers:
            probe = dict(peer.calls)['command/exec']
            self.assertEqual(probe['timeoutMs'], 30000)
            self.assertGreater(peer.probe_timeout, 30)
            self.assertEqual(probe['sandboxPolicy'], dict(type='readOnly', networkAccess=False))
            self.assertTrue(peer.closed)
        self.assertEqual(recovered.timeout, 90)
        for peer in (first, timed_out):
            self.assertNotIn('thread/start', dict(peer.calls))
        self.assertEqual([m for m, _ in recovered.calls].count('turn/start'), 1)

    def test_rpc_timeout_retries_same_sandbox_and_write_policy(self):
        with self.fake(TimeoutError('late RPC'), OK):
            report = runtimes.check_environment(self.settings, self.cwd, True, self.stop)
        self.assertTrue(report['ok'])
        self.assertFalse(report['mxc'])
        first, second = self.peers
        self.assertEqual(first.args, second.args)
        self.assertEqual(first.calls, second.calls)
        self.assertEqual(first.calls[-1][1]['sandboxPolicy'], dict(type='workspaceWrite', networkAccess=False))
        self.assertTrue(first.closed and second.closed)

    def test_slow_initialization_gets_a_fresh_peer_before_probing(self):
        with self.fake(OK, OK), patch.object(runtimes, 'initialize_codex', side_effect=[TimeoutError(), None]):
            report = runtimes.check_environment(self.settings, self.cwd, False, self.stop)
        self.assertTrue(report['ok'])
        first, second = self.peers
        self.assertGreater(first.timeout, 30)
        self.assertFalse(first.calls)
        self.assertEqual([m for m, _ in second.calls], ['command/exec'])
        self.assertTrue(first.closed and second.closed)

    def test_second_timeout_explains_failure_without_sending(self):
        with self.fake(TIMED_OUT, TIMED_OUT):
            with self.assertRaisesRegex(RuntimeError, '未发送.*重试一次.*超时.*30 秒') as failure:
                self.send()
        self.assertNotIn('目录权限', str(failure.exception))
        self.assertEqual(len(self.peers), 2)
        for peer in self.peers:
            self.assertTrue(peer.closed)
            self.assertNotIn('thread/start', dict(peer.calls))

    def test_stop_between_probes_prevents_retry(self):
        with self.fake(TIMED_OUT), patch.object(FakePeer, 'close', side_effect=lambda _: self.stop.set()):
            with self.assertRaises(InterruptedError):
                self.send()
        self.assertEqual(len(self.peers), 1)

    def test_access_denied_reports_permissions_without_retry(self):
        with self.fake(dict(exitCode=1, stderr='UnauthorizedAccessException')):
            report = runtimes.check_environment(self.settings, self.cwd, True, self.stop)
        self.assertFalse(report['ok'])
        self.assertIn('目录权限', report['message'])
        self.assertNotIn('超时', report['message'])
        self.assertEqual(len(self.peers), 1)

    def test_dont_switch_on_access_denial_or_invalid_output(self):
        for result in (RuntimeError('access denied'), dict(exitCode=0, stdout=''),
                       dict(exitCode=1, stdout='AGP_PROBE_OK')):
            with self.subTest(result=result), self.fake(result):
                with self.assertRaisesRegex(RuntimeError, '未发送'):
                    self.send()
                self.assertTrue(self.peers[-1].closed)

    def test_never_replay_a_started_turn(self):
        with self.fake(OK, fail_turn=True):
            with self.assertRaisesRegex(RuntimeError, 'provisioning'):
                self.send()
        self.assertEqual(len(self.peers), 1)
        self.assertTrue(self.peers[0].closed)

    def test_diagnostics_run_outside_engine_lock_for_saved_member_only(self):
        with TemporaryDirectory() as folder:
            events = []
            engine = Engine(folder, events.append)
            release, started = threading.Event(), threading.Event()
            member = dict(id='n', name='评委', perm='只读', folder=folder, share=True,
                          runs={'*': [dict(tool='Codex', sid='s')]})
            engine.board = dict(work='f', settings=self.settings,
                                flows=[dict(key='f', task='t', tasks=[dict(id='t')], members=[member])])

            def check(*args):
                started.set()
                release.wait(3)
                return dict(ok=True, mxc=True)

            try:
                with patch.object(runtimes, 'check_environment', side_effect=check) as probe:
                    engine.handle(dict(cmd='checkRuntime', window='child'))
                    self.assertFalse(events)
                    engine.handle(dict(cmd='checkRuntime', window='main', codex='other', folder='other'))
                    self.assertTrue(started.wait(1))
                    self.assertTrue(events[-1]['pending'])
                    self.assertEqual(probe.call_args.args[:3], (self.settings, Path(folder).resolve(), False))
                    self.assertFalse(engine.jobs or engine.busy or engine.active)
                    release.set()
                    engine.check_thread.join(2)
                    self.assertTrue(events[-1]['mxc'])
                    self.assertEqual(events[-1]['label'], '评委 · 只读')
            finally:
                release.set()
                engine.close()
