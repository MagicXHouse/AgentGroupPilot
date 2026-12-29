"""Offline checks for the read-only Codex status query."""
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from pilot import account


class AccountTests(unittest.TestCase):
    def test_windows_are_identified_by_duration_and_zero_is_real(self):
        snapshot = dict(limitId='codex',
                        primary=dict(usedPercent=87, windowDurationMins=10080, resetsAt=1730000000),
                        secondary=dict(usedPercent=100, windowDurationMins=300))
        self.assertEqual(account.windows(snapshot), [
            dict(slot='primary', remaining=13, minutes=10080, reset=1730000000),
            dict(slot='secondary', remaining=0, minutes=300, reset=None)])
        updated = account.windows(dict(primary=dict(usedPercent=88)), account.windows(snapshot))
        self.assertEqual(updated[0], dict(slot='primary', remaining=12, minutes=10080, reset=1730000000))
        self.assertEqual(updated[1], account.windows(snapshot)[1])
        self.assertEqual(account.windows(dict(snapshot, limitId='another')), [])
        self.assertEqual(account.windows(dict(primary={}, secondary=dict(usedPercent=-1))), [])
        self.assertEqual(account.windows(None), [])

    @patch('pilot.account.Peer')
    def test_metadata_only_and_no_turns(self, peer):
        calls = []
        def respond(method, params, **kwargs):
            calls.append(method)
            if method == 'account/rateLimits/read':
                return dict(rateLimits=dict(primary=dict(usedPercent=80)),
                            rateLimitsByLimitId=dict(codex=dict(primary=dict(usedPercent=0))))
            if method == 'config/read':
                return dict(config=dict(model='default', model_reasoning_effort='high', other='private'))
            if method == 'model/list':
                return dict(data=[dict(model='default', description='private', isDefault=True,
                                       defaultReasoningEffort='low',
                                       supportedReasoningEfforts=[dict(reasoningEffort='low')]),
                                  dict(model='private', hidden=True)])
            if method == 'thread/read':
                self.assertEqual(params, dict(threadId='old', includeTurns=False))
                return dict(thread=dict(id='old', model='actual', reasoningEffort='low', preview='private'))
        peer.return_value.call.side_effect = respond
        info = account.read(str(Path(__file__).resolve()), Path.cwd(), threading.Event(), ['old'])
        self.assertEqual(calls, ['initialize', 'initialized', 'account/rateLimits/read', 'config/read',
                                 'model/list', 'thread/read'])
        self.assertEqual(info['models'], [dict(model='default', efforts=['low'], default=True, recommended='low')])
        self.assertEqual(info['windows'][0]['remaining'], 100)
        self.assertEqual(info['model'], 'default')
        self.assertEqual(info['threads']['old'], dict(model='actual', effort='low'))
        self.assertNotIn('private', str(info))
        peer.return_value.close.assert_called_once()

    @patch('pilot.account.Peer')
    def test_no_quota_can_still_show_model(self, peer):
        peer.return_value.call.side_effect = [None, None, RuntimeError('private'), {'config': {'model': 'local'}},
                                              RuntimeError('model/list unavailable')]
        info = account.read(str(Path(__file__).resolve()), Path.cwd(), threading.Event(), [])
        self.assertNotIn('private', info['error'])
        self.assertNotIn('checkedAt', info)
        self.assertEqual(info['model'], 'local')
        self.assertEqual(info['models'], [])
