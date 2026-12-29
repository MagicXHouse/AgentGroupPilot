"""Exercise installation changes without using the real CLI, account or database."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from pilot import account, codex_path, runtimes
from pilot.engine import Engine


class CodexPathTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = str(self.root / 'obsolete' / 'codex.exe')
        self.exe = self.root / '安装 目录' / 'codex.exe'
        self.exe.parent.mkdir()
        self.exe.touch()
        env = patch.dict(os.environ, AGP_CODEX='', PATH='')
        env.start()
        self.addCleanup(env.stop)
        packages = patch.object(codex_path, '_packages', return_value=[self.old, self.exe])
        self.packages = packages.start()
        self.addCleanup(packages.stop)

    def test_existing_setting_then_override_then_current_package(self):
        custom = self.root / 'custom.exe'
        custom.touch()
        os.environ['AGP_CODEX'] = str(custom)
        self.assertEqual(codex_path.resolve(self.exe.as_posix()), self.exe.as_posix())
        self.assertEqual(codex_path.resolve(self.old), str(custom))
        self.packages.assert_not_called()
        custom.unlink()
        self.assertEqual(runtimes.detect()['codex'], str(self.exe))
        self.assertEqual(codex_path.resolve(self.old), str(self.exe))

    def test_first_setup_uses_absolute_path_entries_but_not_current_directory(self):
        self.packages.return_value = []
        name = 'codex.exe' if os.name == 'nt' else 'codex'
        (self.root / name).touch()
        cli = self.exe.parent / name
        cli.touch()
        os.environ['PATH'] = os.pathsep.join(['.', str(self.root), str(cli.parent)])
        with patch.object(Path, 'cwd', return_value=self.root):
            self.assertEqual(codex_path.resolve(), str(cli))
            self.assertFalse(codex_path.resolve(self.old))

    @patch('pilot.account.Peer')
    def test_account_uses_new_path_without_opening_a_turn(self, peer):
        peer.return_value.call.side_effect = [None, None, RuntimeError(), {'config': {}}, {'data': []}]
        account.read(self.old, self.root, threading.Event(), [])
        self.assertEqual(peer.call_args.args[0][0], str(self.exe))
        self.assertEqual([c.args[0] for c in peer.return_value.call.call_args_list],
                         ['initialize', 'initialized', 'account/rateLimits/read', 'config/read', 'model/list'])

    def setup_engine(self):
        self.events = []
        self.engine = Engine(self.root, self.events.append)
        self.addCleanup(self.engine.close)
        self.settings = dict(codex=self.old, codexModel='chosen', dsh='unchanged', model='other')
        self.engine.handle(dict(window='main', cmd='save', rev=0,
                                board=dict(settings=self.settings, work=None, flows=[])))

    def check(self):
        self.engine.handle(dict(window='main', cmd='checkRuntime', codex='ignored'))
        self.engine.check_thread.join(2)
        self.assertFalse(self.engine.check_thread.is_alive())
        return self.events[-1]

    @patch('pilot.runtimes.open_codex')
    def test_only_a_verified_path_is_saved_and_published_once(self, start):
        self.setup_engine()
        self.packages.return_value = []
        self.assertFalse(self.check()['ok'])
        start.assert_not_called()
        self.packages.return_value = [self.exe]
        start.side_effect = RuntimeError('probe failed')
        self.assertFalse(self.check()['ok'])
        self.assertEqual(self.engine.rev, 1)
        self.assertEqual(self.engine.board['settings']['codex'], self.old)
        start.side_effect = None
        start.return_value = (Mock(), True)
        report = self.check()
        self.assertTrue(report['ok'] and report['mxc'])
        self.assertEqual(report['codexPath'], str(self.exe))
        self.assertEqual(start.call_args.args[0], str(self.exe))
        self.assertTrue(self.events[-2]['codexRepaired'])
        self.assertTrue(self.check()['ok'])
        rev, data = self.engine.db.execute('SELECT rev, value FROM board').fetchone()
        self.assertEqual(rev, 2)
        self.assertEqual(json.loads(data)['settings'], dict(self.settings, codex=str(self.exe)))
        self.assertFalse(self.engine.jobs)

    def test_late_probe_cannot_replace_new_user_setting(self):
        self.setup_engine()
        manual = self.root / 'manual.exe'
        manual.touch()

        def change_setting(*args):
            board = dict(self.engine.board, settings=dict(self.settings, codex=str(manual)))
            self.engine.handle(dict(window='main', cmd='save', rev=1, board=board))
            return dict(ok=True, codexPath=str(self.exe))

        with patch.object(runtimes, 'check_environment', side_effect=change_setting):
            self.check()
        self.assertEqual(self.engine.rev, 2)
        self.assertEqual(self.engine.board['settings']['codex'], str(manual))
