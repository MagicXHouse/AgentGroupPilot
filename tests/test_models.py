"""Protocol regression tests using only synthetic models and local mocks."""
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from pilot import models, runtimes


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.peer = Mock()
        self.peer.call.side_effect = self.respond
        self.peer.events.return_value = [
            dict(method='item/completed', params=dict(threadId='s', turnId='t',
                 item=dict(type='agentMessage', text='ok'))),
            dict(method='turn/completed', params=dict(threadId='s', turn=dict(id='t', status='completed')))]
        self.calls = {}
        self.config = dict(model='normal', model_reasoning_effort='high')
        self.track = Mock()
        self.mismatch = False

    def respond(self, method, params):
        self.calls[method] = params
        if method == 'model/list':
            if not params.get('cursor'):
                return dict(data=[dict(model='normal', isDefault=True, defaultReasoningEffort='medium',
                                 supportedReasoningEfforts=[dict(reasoningEffort='medium'),
                                                            dict(reasoningEffort='high')])], nextCursor='second')
            return dict(data=[dict(model='small', supportedReasoningEfforts=[dict(reasoningEffort='low')])])
        if method == 'config/read':
            return dict(config=self.config)
        if method in ('thread/start', 'thread/resume'):
            return dict(thread=dict(id='s'), cwd=params['cwd'], sandbox=dict(type='readOnly'), model=params['model'],
                        reasoningEffort='high' if self.mismatch else params['config']['model_reasoning_effort'])
        if method == 'turn/start':
            return dict(turn=dict(id='t'))
        raise AssertionError(method)

    def run_turn(self, session, **kwargs):
        with patch.object(runtimes, 'open_codex', return_value=(self.peer, False)):
            return runtimes.run(dict(codex=sys.executable, **kwargs), 'Codex', Path.cwd(), False, session,
                                'test', threading.Event(), self.track, Mock())

    def test_model_and_effort_applied_to_new_and_existing_thread(self):
        for session in ('', 's'):
            self.assertEqual(self.run_turn(session, codexModel='small', codexEffort='low'), 'ok')
            thread = self.calls['thread/resume' if session else 'thread/start']
            self.assertEqual(thread['config'], {'model_reasoning_effort': 'low'})
            self.assertEqual(thread['model'], 'small')
            self.assertEqual(thread['sandbox'], 'read-only')
            self.assertEqual(self.calls['turn/start']['effort'], 'low')
            self.assertEqual(self.calls['turn/start']['model'], 'small')
            self.track.assert_called_with('s', 't', 'small', 'low')

    def test_resuming_without_overrides_explicitly_restores_local_defaults(self):
        self.assertEqual(self.run_turn('s'), 'ok')
        self.track.assert_called_with('s', 't', 'normal', 'high')
        self.config.clear()
        self.assertEqual(self.run_turn('s'), 'ok')
        self.track.assert_called_with('s', 't', 'normal', 'medium')

    def test_unknown_choice_or_wrong_effort_never_starts_a_turn(self):
        for model, effort in [('unknown', 'low'), ('small', 'high')]:
            with self.assertRaisesRegex(ValueError, '不支持'):
                self.run_turn('s', codexModel=model, codexEffort=effort)
        self.assertNotIn('thread/resume', self.calls)
        self.mismatch = True
        with self.assertRaisesRegex(RuntimeError, '不一致'):
            self.run_turn('s', codexModel='small', codexEffort='low')
        self.assertNotIn('turn/start', self.calls)
        self.track.assert_not_called()

    def test_override_and_inherit_each_field_independently(self):
        task = dict(codexByMember={'n': dict(codexEffort='medium')})
        member = dict(id='n', codexModel='node', codexEffort='high')
        cfg = dict(codexModel='global')
        self.assertEqual(models.selection(cfg, task, member), dict(codexModel='node', codexEffort='medium'))
        self.assertEqual(models.selection(cfg, task, dict(id='w')), dict(codexModel='global', codexEffort=''))
