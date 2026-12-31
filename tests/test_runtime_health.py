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
    backend = 'elevated'
    mxc_backend = 'mxc'

    def __init__(self, args, probe, fail_turn=False):
        self.args = args
        self.calls = []
        self.probe = probe
        self.fail_turn = fail_turn
        self.closed = False

    def call(self, method, params, **kwargs):
        self.calls.append((method, params))
        if method == 'config/read':
            backend = self.mxc_backend if 'windows.sandbox="mxc"' in self.args else self.backend
            return dict(config=dict(windows=dict(sandbox=backend) if backend else None))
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

    def test_full_access_preflight_and_thread_match_and_read_only_wins(self):
        config = dict(self.settings, global_access=True)
        def send(writable):
            return runtimes.run(config, 'Codex', self.cwd, writable, '', 'offline', self.stop,
                                lambda *args: None, lambda *args: None)
        with self.fake(OK):
            with self.assertRaisesRegex(RuntimeError, '权限'):
                send(True)
        peer, = self.peers
        self.assertEqual(dict(peer.calls)['command/exec']['sandboxPolicy'], {'type': 'dangerFullAccess'})
        self.assertEqual(dict(peer.calls)['thread/start']['sandbox'], 'danger-full-access')
        self.assertNotIn('turn/start', dict(peer.calls))
        with self.fake(OK):
            self.assertEqual(send(False), 'ok')
        self.assertEqual(dict(self.peers[-1].calls)['thread/start']['sandbox'], 'read-only')

    def test_deepseek_uses_selected_scope_for_launch_initialize_and_resume(self):
        import os
        from unittest.mock import Mock
        for write, full, mode in ((True, True, 'danger-full-access'), (False, True, 'read-only'),
                                  (True, False, 'workspace-write')):
            peer = Mock()
            peer.call.side_effect = [{}, {}, dict(cwd=str(self.cwd)), dict(kind='command', execution=dict(
                result=dict(kind='success', text='preset ' + mode))), {'messageId': 'm'}]
            peer.events.return_value = [dict(method='session.event', params=dict(sessionId='s', event=dict(
                type='sandbox/mode', data={'mode': 'wrong'})))]
            with patch.object(runtimes, 'Peer', return_value=peer) as spawn:
                with self.assertRaisesRegex(RuntimeError, '权限'):
                    runtimes.run(dict(dsh=sys.executable, global_access=full, model='test'), 'DeepSeek',
                                 self.cwd, write, 's', 'offline', self.stop, Mock(), Mock())
            self.assertIsNot(spawn.call_args.args[2], os.environ)
            self.assertEqual(spawn.call_args.args[2]['DSH_PERMISSION_MODE'], mode)
            calls = peer.call.call_args_list
            self.assertEqual([c.args[0] for c in calls],
                             ['initialize', 'session/resume', 'session/working-directory/get',
                              'session/query', 'session/prompt'])
            self.assertEqual(calls[1].args[1], dict(sessionId='s', permissionMode=mode))
            self.assertEqual(calls[3].args[1], dict(sessionId='s', contentBlocks=[
                dict(type='text', text='/permission ' + mode)]))

    def test_deepseek_requires_confirmed_permission_before_sending_any_task(self):
        from unittest.mock import Mock
        for response in (dict(kind='prompt'), dict(kind='command', execution=dict(
                result=dict(kind='success', text='preset danger-full-access')))):
            peer = Mock()
            peer.call.side_effect = [{}, {}, dict(cwd='.'), response]
            with self.assertRaisesRegex(RuntimeError, '权限'):
                runtimes.deepseek(peer, '.', 'read-only', 'm', 'old', 'task', Mock(), Mock())
            self.assertEqual([c.args[0] for c in peer.call.call_args_list],
                             ['initialize', 'session/resume', 'session/working-directory/get', 'session/query'])

    def test_probe_does_not_open_a_thread_or_send(self):
        with self.fake(OK):
            report = runtimes.check_environment(self.settings, self.cwd, True, self.stop)
        self.assertTrue(report['ok'])
        self.assertFalse(report['mxc'])
        self.assertFalse(report['deepseek'])
        peer, = self.peers
        self.assertEqual([method for method, _ in peer.calls],
                         ['initialize', 'initialized', 'config/read', 'command/exec'])
        self.assertEqual(peer.calls[-1][1]['sandboxPolicy'], dict(type='workspaceWrite', networkAccess=False))
        script = peer.calls[-1][1]['command'][-1]
        self.assertIn('Get-ChildItem', script)
        self.assertNotIn('::', script)
        self.assertTrue(peer.closed)

    def test_missing_windows_backend_never_executes_without_confirmed_sandbox(self):
        with patch.object(FakePeer, 'backend', None), self.fake(OK, OK):
            self.assertEqual(self.send(), 'ok')
        first, second = self.peers
        self.assertNotIn('command/exec', dict(first.calls))
        self.assertTrue(first.closed)
        self.assertIn('windows.sandbox="mxc"', second.args)
        self.assertEqual(dict(second.calls)['thread/start']['sandbox'], 'read-only')

    def test_unconfirmed_mxc_blocks_workspace_write_before_probe_or_prompt(self):
        with patch.object(FakePeer, 'backend', None), patch.object(FakePeer, 'mxc_backend', None), self.fake(OK, OK):
            report = runtimes.check_environment(self.settings, self.cwd, True, self.stop)
        self.assertFalse(report['ok'])
        self.assertIn('无法确认 Windows 沙箱', report['message'])
        self.assertEqual(len(self.peers), 2)
        for peer in self.peers:
            self.assertTrue(peer.closed)
            self.assertNotIn('command/exec', dict(peer.calls))
            self.assertNotIn('thread/start', dict(peer.calls))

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
        self.assertEqual([m for m, _ in second.calls], ['config/read', 'command/exec'])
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
