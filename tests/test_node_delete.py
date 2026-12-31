"""Only ephemeral boards and local fake providers. No live windows or model calls."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock

from pilot.engine import Engine
from test_pilot import board


class DeleteNodeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.events = []
        self.engine = Engine(self.path, self.events.append, self.answer)
        self.addCleanup(self.engine.close)
        data = board()
        f = data['flows'][0]
        f.update(task='a', selected='one')
        f['members'][0]['to'] = ['one', 'two']
        f['members'][2]['to'] = ['one']
        for t in f['tasks']:
            t['codexByMember'] = {'one': {}, 'two': {}}
        extra = dict(deepcopy(f['members'][2]), id='other', teamId='second', to=[],
                     runs={'c': [dict(sid='otherc', tool='Codex')]})
        f['members'].append(extra)
        f['tasks'].append(dict(id='c', teamId='second', no='T-003', name='other', goal='test'))
        data['windows'] = {
            'p': dict(flow='f', node='one', task='a', sid='onea'),
            'q': dict(flow='f', node='one', task='b', sid='oneb'),
            'r': dict(flow='f', node='two', task='a', sid='twoa'),
        }
        layout = dict(flow='elsewhere', wins=deepcopy(data['windows']),
                      rows=[dict(id=k) for k in ('main', 'p', 'q', 'r')])
        data.update(last=deepcopy(layout), presets=[layout], teamTemplates=[dict(id='tpl', members=[dict(id='one')])])
        self.engine.handle(dict(window='main', cmd='save', rev=0, board=data))
        self.request = dict(window='main', cmd='deleteNode', flow='f', task='a', node='one',
                            rev=1, confirmed=True)

    def answer(self, config, tool, cwd, write, session, prompt, stop, track, progress):
        track(session or 'provider', 'turn')
        return 'reply'

    def start(self, node, sid, task='a'):
        self.engine.handle(dict(window='w', cmd='send', rev=self.engine.rev, flow='f', task=task,
                                node=node, sid=sid, text='original', auto=False, draft=''))

    def finish(self):
        with self.engine.lock:
            threads = list(self.engine.threads)
        for thread in threads:
            thread.join(4)
            self.assertFalse(thread.is_alive())
        self.assertEqual(list(self.engine.jobs.values())[-1]['status'], 'done')

    def delete(self, **overrides):
        self.engine.handle(dict(self.request, **overrides))
        return self.events[-1]['kind']

    def test_remove_across_tasks_keep_history_files_templates_and_unrelated_windows(self):
        self.start('one', 'onea')
        self.finish()
        self.start('two', 'twoa')
        self.finish()
        with self.engine.db:
            self.engine.db.execute("INSERT INTO session_changes VALUES('onea','provider','path','只读',NULL)")
        file = self.path / 'workspaces' / 'one' / 'note.txt'
        file.write_text('untouched')
        self.assertEqual(self.delete(), 'nodeDeleted')
        self.assertEqual(self.events[-1]['closed'], ['p', 'q'])
        reopened = Engine(self.path, self.events.append, self.answer)
        self.addCleanup(reopened.close)
        data = reopened.board
        self.assertEqual(reopened.rev, 2)
        f = data['flows'][0]
        self.assertEqual(f['selected'], 'boss')
        self.assertEqual([m['id'] for m in f['members']], ['boss', 'two', 'other'])
        self.assertEqual([m['to'] for m in f['members']], [['two'], [], []])
        self.assertTrue(all(t['codexByMember'] == {'two': {}} for t in f['tasks'][:2]))
        self.assertEqual(list(data['windows']), ['r'])
        for saved in [data['last'], *data['presets']]:
            self.assertEqual(list(saved['wins']), ['r'])
            self.assertEqual([r['id'] for r in saved['rows']], ['main', 'r'])
        self.assertEqual(f['removedNames'], {'one': 'one'})
        self.assertEqual(len(reopened.jobs), 2)
        self.assertEqual(list(reopened.jobs.values())[0]['answer'], 'reply')
        self.assertEqual(reopened.db.execute('SELECT sid FROM sessions').fetchall(), [('twoa',)])
        self.assertFalse(reopened.db.execute('SELECT * FROM session_changes').fetchall())
        self.assertEqual(file.read_text(), 'untouched')
        self.assertEqual(data['teamTemplates'][0]['members'][0]['id'], 'one')
        self.assertEqual(self.delete(node='boss', rev=2), 'nodeDeleted')
        self.assertEqual(self.delete(node='two', rev=3), 'nodeDeleted')
        self.assertIsNone(self.engine.board['flows'][0]['selected'])

    def test_wrong_window_stale_request_wrong_team_and_save_cannot_delete(self):
        before = deepcopy(self.engine.board)
        for options in [dict(window='w'), dict(rev=0), dict(confirmed=False), dict(task='b'),
                        dict(flow='other'), dict(node='other'), dict(node='missing')]:
            self.assertEqual(self.delete(**options), 'reset')
        modified = deepcopy(before)
        modified['flows'][0]['members'].pop(1)
        self.engine.handle(dict(window='main', cmd='save', board=modified, rev=1))
        self.assertEqual(self.events[-1]['kind'], 'reset')
        self.assertEqual(self.engine.board, before)
        self.assertEqual(self.engine.rev, 1)

    def test_bound_member_and_handoff_are_protected(self):
        self.engine.handoffs['h'] = Mock(flow='f', task='b')
        self.assertEqual(self.delete(), 'reset')
        self.engine.handoffs.clear()
        self.engine.wecom.config = dict(flow='f', members=['one'])
        self.assertEqual(self.delete(), 'reset')
        self.engine.wecom.config = {}
        self.engine.board['flows'][0]['liaison'] = dict(node='one')
        self.assertEqual(self.delete(), 'reset')
        self.assertEqual(self.engine.rev, 1)

    def test_racing_work_blocks_only_its_own_team_and_finishes_normally(self):
        started, release = threading.Event(), threading.Event()
        def delayed(*args):
            started.set()
            release.wait(5)
            return self.answer(*args)
        self.engine.runner = delayed
        for node, sid, task, outcome in [('boss', 'boss*', 'b', 'reset'), ('other', 'otherc', 'c', 'nodeDeleted')]:
            started.clear()
            release.clear()
            self.start(node, sid, task)
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.delete(), outcome)
                self.assertFalse(next(iter(self.engine.active.values())).stop.is_set())
            finally:
                release.set()
            self.finish()
