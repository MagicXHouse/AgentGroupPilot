"""Offline session-boundary tests. Only temporary workspaces and mock providers."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock

from pilot import runtimes
from pilot.engine import Engine
from pilot.handoff import CONFIRM, READY
from test_pilot import board


class AccessSwitchTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.a, self.b = self.base / 'A space', self.base / '新目录'
        self.a.mkdir()
        self.b.mkdir()
        self.events, self.calls = [], []
        self.open()
        initial = board()
        for n in initial['flows'][0]['members']:
            n['folder'] = str(self.a)
        self.e.handle(dict(cmd='save', window='main', rev=0, board=initial))

    def open(self):
        self.e = Engine(self.base, self.events.append, self.runner)
        self.addCleanup(self.e.close)

    def runner(self, config, tool, cwd, write, session, prompt, stop, track, progress):
        self.calls.append((tool, cwd, write, config['global_access'], session))
        track(session or tool + '-provider', 'turn')
        return 'ok'

    def change(self, name, path, perm, mode='keep', **extra):
        proposed = deepcopy(self.e.board)
        node = next(n for n in proposed['flows'][0]['members'] if n['id'] == name)
        node.update(folder=str(path), perm=perm)
        if mode == 'fresh':
            node['runs']['a'].append(dict(sid='fresh', tool='DeepSeek'))
        req = dict(cmd='save', window='main', rev=self.e.rev, board=proposed,
                   accessChange=dict(node=name, mode=mode, confirmed=True))
        self.e.handle({**req, **extra})
        return self.events[-1]['kind']

    def start(self, name, sid, task='a'):
        self.e.handle(dict(window='w', cmd='send', rev=self.e.rev, flow='f', task=task,
                           node=name, sid=sid, draft='', text='test', auto=False))

    def finish(self):
        with self.e.lock:
            pending = list(self.e.threads)
        for thread in pending:
            thread.join(3)
        self.assertFalse(self.e.busy)
        self.assertEqual(list(self.e.jobs.values())[-1]['status'], 'done')

    def test_keep_codex_across_restart_and_downgrade_without_automatic_turns(self):
        self.start('boss', 'boss*')
        self.finish()
        for invalid in [dict(window='child'), dict(rev=0),
                        dict(accessChange=dict(node='boss', mode='keep', confirmed=False))]:
            self.assertEqual(self.change('boss', self.b, '允许写入', **invalid), 'reset')
        self.assertEqual(self.change('boss', self.b, '全局读写'), 'reset')
        self.assertEqual(self.change('boss', self.b, '全局读写', grantGlobal='boss'), 'board')
        self.assertEqual(len(self.calls), 1)
        self.e.close()
        self.open()
        self.start('boss', 'boss*', 'b')
        self.finish()
        self.assertEqual(self.calls[-1], ('Codex', self.b, True, True, 'Codex-provider'))
        self.assertEqual(self.change('boss', self.a, '只读'), 'board')
        self.start('boss', 'boss*')
        self.finish()
        self.assertEqual(self.calls[-1], ('Codex', self.a, False, False, 'Codex-provider'))
        self.assertEqual({j['sid'] for j in self.e.jobs.values()}, {'boss*'})

    def test_deepseek_retains_initial_write_root_even_after_readonly_move(self):
        self.start('one', 'onea')
        self.finish()
        self.assertEqual(self.change('one', self.a, '允许写入'), 'board')
        self.start('one', 'onea')
        self.finish()
        self.assertEqual(self.calls[-1], ('DeepSeek', self.a, True, False, 'DeepSeek-provider'))
        self.assertEqual(self.change('one', self.b, '允许写入'), 'reset')
        self.assertEqual(self.change('one', self.b, '只读'), 'board')
        self.start('one', 'onea')
        self.finish()
        self.assertEqual(self.calls[-1], ('DeepSeek', self.b, False, False, 'DeepSeek-provider'))
        self.e.close()
        self.open()
        self.assertEqual(self.change('one', self.b, '允许写入'), 'reset')
        self.assertEqual(self.change('one', self.b, '允许写入', 'fresh'), 'board')
        self.start('one', 'fresh')
        self.finish()
        self.assertEqual(self.calls[-1], ('DeepSeek', self.b, True, False, ''))
        self.assertEqual(self.e.db.execute('SELECT count(*) FROM sessions').fetchone()[0], 2)

    def test_busy_team_rejects_change_without_stopping_or_restarting_turn(self):
        started, release = threading.Event(), threading.Event()
        def wait(*args):
            started.set()
            release.wait(5)
            return self.runner(*args)
        self.e.runner = wait
        self.start('boss', 'boss*')
        try:
            self.assertTrue(started.wait(3))
            self.assertEqual(self.change('one', self.b, '允许写入'), 'reset')
            self.assertEqual(self.change('boss', self.b, '允许写入'), 'reset')
            self.assertEqual(self.e.rev, 1)
            self.assertFalse(next(iter(self.e.active.values())).stop.is_set())
        finally:
            release.set()
        self.finish()
        self.assertEqual(self.calls, [('Codex', self.a, False, False, '')])

    def test_wrong_codex_root_is_rejected_before_send_or_track(self):
        for cwd, roots in [(self.a, [self.b]), (self.b, [self.a]), (self.b, [self.a, self.b])]:
            peer, track = Mock(), Mock()
            peer.call.return_value = dict(cwd=str(cwd), runtimeWorkspaceRoots=list(map(str, roots)),
                                          sandbox=dict(type='workspaceWrite'), thread=dict(id='s'))
            with self.assertRaisesRegex(RuntimeError, '工作目录'):
                runtimes.codex(peer, str(self.b), 'workspace-write', '', 's', 'task', track, Mock())
            track.assert_not_called()
            self.assertEqual(peer.call.call_count, 1)

    def test_codex_resume_keeps_reference_folders_separate_from_workspace(self):
        (self.a / 'note.txt').write_text('selected material')
        (self.b / 'note.txt').write_text('workspace file')
        peer = Mock()
        peer.call.side_effect = [
            dict(cwd=str(self.b), runtimeWorkspaceRoots=[str(self.b)],
                 sandbox=dict(type='workspaceWrite'), thread=dict(id='s')),
            dict(turn=dict(id='t'))]
        peer.events.return_value = [
            dict(method='item/tool/call', id=1, params=dict(threadId='s', turnId='t', tool='read_reference',
                                                           arguments=dict(folder=1, path='note.txt'))),
            dict(method='turn/completed', params=dict(threadId='s', turn=dict(id='t', status='completed')))]
        runtimes.codex(peer, str(self.b), 'workspace-write', '', 's', 'task', Mock(), Mock(), roots=[str(self.a)])
        self.assertIn('selected material', peer.send.call_args.args[0]['result']['contentItems'][0]['text'])

    def test_handoff_before_first_turn_after_move_stays_read_only(self):
        self.start('boss', 'boss*')
        self.finish()
        self.assertEqual(self.change('boss', self.b, '允许写入'), 'board')
        replies = iter(['plan', 'ready\n' + READY, 'confirmed\n' + CONFIRM])
        def exchange(config, tool, cwd, write, session, prompt, stop, track, progress):
            self.calls.append((cwd, write, session))
            track(session or 'new', 'turn')
            return next(replies)
        self.e.runner = exchange
        self.e.handle(dict(cmd='handoff', window='main', rev=self.e.rev, flow='f', task='a',
                           node='boss', sid='boss*', tool='DeepSeek'))
        self.finish()
        done = next(ev for ev in self.events if ev['kind'] == 'handoffEnd')
        self.assertFalse(done['error'])
        self.assertEqual(self.calls[1:], [(self.b, False, 'Codex-provider'), (self.b, False, ''),
                                          (self.b, False, 'Codex-provider')])
        self.assertEqual(self.e.db.execute("SELECT cwd,perm FROM sessions WHERE provider_id='new'").fetchone(),
                         (str(self.b), '允许写入'))

    def test_deepseek_get_set_get_mismatch_stops_before_prompt(self):
        peer, track = Mock(), Mock()
        peer.call.side_effect = [{}, {}, dict(cwd=str(self.a)), dict(cwd=str(self.b)), dict(cwd=str(self.a))]
        with self.assertRaisesRegex(RuntimeError, '工作目录'):
            runtimes.deepseek(peer, str(self.b), 'read-only', 'model', 's', 'task', track, Mock())
        self.assertEqual([c.args[0] for c in peer.call.call_args_list],
                         ['initialize', 'session/resume', 'session/working-directory/get',
                          'session/working-directory/set', 'session/working-directory/get'])
        self.assertEqual(peer.call.call_args_list[3].args[1], dict(sessionId='s', path=str(self.b)))
        track.assert_not_called()
