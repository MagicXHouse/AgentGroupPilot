"""Offline tests. No CLI, account or network is used."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from pilot import references, runtimes
from pilot.coordination import REPLY_MARKER, context, delegation, materials, split_reply
from pilot.engine import Engine


def board():
    def member(key, lead=False):
        scopes = ['*'] if lead else ['a', 'b']
        return dict(id=key, name=key, lead=lead, share=lead, job='Review', to=[],
                    folder='', perm='只读', docs='', runs={
                        k: [dict(sid=key + k, tool='Codex' if lead else 'DeepSeek')] for k in scopes})
    return dict(work='f', windows={}, presets=[], settings={}, flows=[dict(key='f', name='Team', goal='Discuss',
                                         tasks=[dict(id=k, name=k, no=k, goal='Compare') for k in 'ab'],
                                         members=[member('boss', True), member('one'), member('two')])])


def send(*keys):
    return '```agp\n' + json.dumps({'send': [dict(to=k, message='review ' + k) for k in keys]}) + '\n```'


class PilotTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.events = []
        self.engine = Engine(self.path, self.events.append, self.run_cli)
        self.addCleanup(self.engine.close)
        self.engine.handle(dict(window='main', cmd='save', rev=0, board=board()))
        self.calls = []
        self.reply = lambda text: 'ok'

    def run_cli(self, cfg, tool, cwd, write, session, prompt, stop, track, progress):
        self.calls.append((tool, session, prompt))
        track(session or 'session-' + cwd.name, 'turn-' + str(len(self.calls)), 'test-model', 'high')
        return self.reply(prompt)

    def ask(self, key='boss', task='a', **opts):
        sid = context(self.engine.board, 'f', task, key)[3]['sid']
        request = dict(cmd='send', window='w', rev=self.engine.rev, node=key, task=task,
                       flow='f', sid=sid, text='test', draft='draft', auto=True)
        self.engine.handle({**request, **opts})

    def finish(self):
        with self.engine.lock:
            threads = list(self.engine.threads)
        for thread in threads:
            thread.join(4)
            self.assertFalse(thread.is_alive())
        self.assertFalse(self.engine.busy)
        return list(self.engine.jobs.values())

    def test_only_confirmed_member_receives_global_access_even_when_delegated(self):
        proposed = deepcopy(self.engine.board)
        _, one, two = proposed['flows'][0]['members']
        one['perm'] = two['perm'] = '全局读写'
        request = dict(cmd='save', window='main', board=proposed, rev=1, grantGlobal='one')
        self.engine.handle(request)
        self.assertEqual(self.events[-1]['kind'], 'reset')
        two['perm'] = '允许写入'
        for override in (dict(window='w'), dict(grantGlobal=None), dict(grantGlobal='two')):
            self.engine.handle(dict(request, **override))
            self.assertEqual(self.events[-1]['kind'], 'reset')
            self.assertEqual(self.engine.rev, 1)
        self.engine.handle(request)
        self.assertEqual(self.engine.rev, 2)
        self.engine.handle(dict(cmd='save', window='w', board=deepcopy(proposed), rev=2))
        self.assertEqual(self.engine.rev, 3)  # unrelated window saves do not need a new grant
        self.engine.runner = Mock(wraps=self.run_cli)
        self.ask(targets=['one', 'two'])
        jobs = self.finish()
        self.assertTrue(all(j['status'] == 'done' for j in jobs))
        turns = {c.args[2].name: c.args for c in self.engine.runner.call_args_list}
        self.assertEqual({n: (args[3], args[0]['global_access']) for n, args in turns.items()},
                         {'boss': (False, False), 'one': (True, True), 'two': (True, False)})
        self.assertIn('跨目录读写', turns['one'][5])
        self.assertNotIn('跨目录读写', turns['two'][5])

    def test_global_access_cannot_upgrade_old_session_or_replay_uncertain_write(self):
        self.ask()
        self.finish()
        proposed = deepcopy(self.engine.board)
        lead = proposed['flows'][0]['members'][0]
        lead['perm'] = '全局读写'
        self.engine.handle(dict(cmd='save', window='main', rev=1, board=proposed, grantGlobal='boss'))
        self.ask()
        self.assertIn('权限已变', self.finish()[-1]['error'])
        self.assertEqual(len(self.calls), 1)
        new = deepcopy(proposed)
        new['flows'][0]['members'][0]['runs']['*'].append(dict(sid='fresh', tool='Codex'))
        self.engine.handle(dict(cmd='save', window='main', rev=2, board=new))
        self.engine.runner = Mock(wraps=self.run_cli)
        self.engine.handle(dict(cmd='pauseFlow', flow='f', window='main'))
        self.ask(auto=False, chatOnly=True)
        self.finish()
        args = self.engine.runner.call_args.args
        self.assertFalse(args[3] or args[0]['global_access'])
        self.assertNotIn('全局读写', args[5])
        self.engine.handle(dict(cmd='resumeFlow', flow='f', window='main'))
        self.reply = Mock(side_effect=TimeoutError('连接超时'))
        self.ask()
        job = self.finish()[-1]
        self.assertEqual(job['status'], 'failed')
        self.assertIn('写入', job['retryReason'])
        self.assertEqual(self.reply.call_count, 1)

    def test_shared_turn_budget_allows_summary_after_twelve_turns(self):
        self.engine.handle(dict(cmd='hello', window='chat'))
        self.assertEqual(self.events[-1]['turnBudget'], 100)
        self.engine.board['flows'][0]['members'][1]['to'] = ['two']
        answers = iter([send('one'), send('two'), 'review', 'feedback'] * 3 + ['summary'])
        self.reply = lambda text: next(answers)
        self.ask()
        jobs = self.finish()
        self.assertEqual(len(jobs), 13)
        self.assertTrue(all(j['status'] == 'done' for j in jobs))
        self.assertEqual(jobs[-1]['answer'], 'summary')

    def test_task_model_isolated_on_shared_thread_and_through_delegation(self):
        cfg = board()
        cfg['settings'].update(codexModel='global', codexEffort='high')
        flow = cfg['flows'][0]
        lead, worker, _ = flow['members']
        lead.update(codexModel='lead')
        worker['runs']['a'][0]['tool'] = 'Codex'
        worker.update(codexModel='review', codexEffort='medium')
        flow['tasks'][0]['codexByMember'] = {'boss': dict(codexModel='light', codexEffort='low')}
        self.engine.handle(dict(window='main', cmd='save', rev=self.engine.rev, board=cfg))
        self.engine.runner = Mock(wraps=self.run_cli)
        answers = iter([send('one'), 'r', 'summary', 'second task', 'back'])
        self.reply = lambda _: next(answers)
        for task in 'aba':
            self.ask(task=task)
            jobs = self.finish()
        expected = [('light', 'low'), ('review', 'medium'), ('light', 'low'), ('lead', 'high'), ('light', 'low')]
        self.assertEqual([(j['requestedModel'], j['requestedEffort']) for j in jobs], expected)
        self.assertEqual([(c.args[0]['codexModel'], c.args[0]['codexEffort'])
                          for c in self.engine.runner.call_args_list], expected)
        self.assertEqual({j['provider'] for j in jobs if j['node'] == 'boss'}, {'session-boss'})
        self.assertTrue(all(j['model'] == 'test-model' and j['effort'] == 'high' for j in jobs))
        self.assertEqual(cfg['settings']['codexModel'], 'global')

    def test_template_team_isolated_while_original_is_working(self):
        started, release = threading.Event(), threading.Event()

        def pause(prompt):
            started.set()
            return 'original' if release.wait(4) else 'timed out'

        self.reply = pause
        self.ask()
        try:
            self.assertTrue(started.wait(2))
            saved = deepcopy(self.engine.board)
            flow = saved['flows'][0]
            flow['task'] = 'new'
            flow['tasks'].append(dict(flow['tasks'][0], id='new', teamId='other'))
            for original in flow['members'][:2]:
                node = dict(original, id='copy-' + original['id'], teamId='other',
                            to=['boss', 'copy-boss'], runs={
                                '*' if original['share'] else 'new': [
                                    dict(sid='fresh-' + original['id'], tool='Codex')]})
                flow['members'].append(node)
            self.engine.handle(dict(window='main', cmd='save', rev=1, board=saved))
            self.assertEqual(self.events[-1]['kind'], 'board')
            self.assertEqual([m['id'] for m in context(saved, 'f', 'a', 'boss')[4]], ['one', 'two'])
            self.assertEqual([m['id'] for m in context(saved, 'f', 'new', 'copy-boss')[4]], ['copy-one'])
            self.assertEqual([m['id'] for m in context(saved, 'f', 'new', 'copy-one')[4]], ['copy-boss'])
            with self.assertRaises(ValueError):
                context(saved, 'f', 'new', 'boss')
            with self.assertRaises(ValueError):
                self.ask('copy-boss', 'new', targets=['one'])
        finally:
            release.set()
        self.assertEqual(self.finish()[0]['answer'], 'original')
        self.assertEqual(len(self.calls), 1)

    def test_reply_required_only_for_final_human_answer(self):
        answers = iter([send('one'), '请转告用户\n' + REPLY_MARKER, '请确认方案\r\n' + REPLY_MARKER + '\n'])
        self.reply = lambda text: next(answers)
        self.ask()
        jobs = self.finish()
        self.assertEqual([j.get('needsReply', False) for j in jobs], [False, False, True])
        self.assertNotIn(REPLY_MARKER, self.calls[1][2])
        self.assertIn(REPLY_MARKER, self.calls[2][2])
        self.assertEqual(jobs[2]['answer'], '请确认方案')
        self.assertNotIn(REPLY_MARKER, jobs[2]['text'])
        self.assertFalse(self.engine.busy)
        self.reply = lambda text: '收到'
        self.ask(task='b')
        self.finish()
        self.assertTrue(jobs[2]['needsReply'])
        self.ask()
        self.finish()
        self.assertFalse(jobs[2]['needsReply'])
        self.assertEqual(jobs[2]['answer'], '请确认方案')

    def test_mark_handled_is_persistent_and_does_not_call_model(self):
        self.reply = lambda text: '选 A 还是 B？\n' + REPLY_MARKER
        self.ask('one', auto=False)
        job = self.finish()[0]
        self.assertTrue(job['needsReply'])
        self.engine.handle(dict(window='w', cmd='handled', jobId=job['id']))
        self.assertFalse(self.events[-1]['job']['needsReply'])
        reopened = Engine(self.path, self.events.append, self.run_cli)
        self.addCleanup(reopened.close)
        self.assertFalse(reopened.jobs[job['id']]['needsReply'])
        self.assertEqual(len(self.calls), 1)

    def test_reply_marker_requires_a_separate_last_line(self):
        for text in ('完成。', '什么是实例表？这是标题。', '示例 ' + REPLY_MARKER,
                     '```\n' + REPLY_MARKER + '\n```', send('one') + '\n' + REPLY_MARKER):
            self.assertEqual(split_reply(text), (text, False))

    def test_concurrent_reply_and_return_to_original_thread(self):
        barrier = threading.Barrier(2, timeout=2)

        def reply(text):
            if '来自协作回传' in text:
                return 'summary'
            if '来自boss' in text:
                barrier.wait()
                return 'reply-' + text[-3:]
            return send('one', 'two')

        self.reply = reply
        self.ask()
        jobs = self.finish()
        self.assertEqual([j['status'] for j in jobs], ['done'] * 4)
        self.assertEqual(jobs[-1]['answer'], 'summary')
        self.assertEqual(self.calls[-1][1], 'session-boss')
        self.assertEqual(json.loads(jobs[-1]['text']), [
            dict(name='one', reply='reply-one'), dict(name='two', reply='reply-two')])

    def test_failed_child_does_not_trigger_summary(self):
        failed, finished = threading.Event(), threading.Event()
        def observe(event):
            status = event.get('job', {}).get('status')
            if status == 'retrying':
                failed.set()
            elif status == 'done':
                finished.set()
        self.engine.emit = observe
        def reply(text):
            if '来自你' in text:
                return send('one', 'two')
            if text.endswith('one'):
                raise RuntimeError('offline')
            return 'ok'
        self.reply = reply
        self.ask()
        self.assertTrue(failed.wait(3) and finished.wait(3))
        with self.engine.lock:
            parent, child, other = self.engine.jobs.values()
            self.assertEqual((parent['status'], child['status']), ('waiting', 'retrying'))
        self.engine.handle(dict(window='w', cmd='stop', chain=parent['chain']))
        jobs = self.finish()
        self.assertEqual([j['status'] for j in jobs], ['stopped', 'stopped', 'done'])
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(any('来自协作回传' in call[2] for call in self.calls))

    def test_all_or_nothing_permissions(self):
        self.reply = lambda text: send('one', 'unknown')
        self.ask()
        self.assertEqual(self.finish()[0]['status'], 'failed')
        self.assertEqual(len(self.calls), 1)
        self.ask('one')
        self.assertEqual(self.finish()[-1]['status'], 'failed')
        with self.assertRaises(ValueError):
            self.ask('one', targets=['two'])

    def test_manual_forward_does_not_redelegate(self):
        self.reply = lambda text: send('one')
        self.ask(targets=['two'])
        jobs = self.finish()
        self.assertEqual([j['node'] for j in jobs], ['boss', 'two', 'boss'])
        self.assertEqual(len(self.calls), 2)
        self.assertIn('用户指定的评审内容', self.calls[-1][2])

    def test_same_session_busy_and_stop(self):
        entered = threading.Event()
        def slow(cfg, tool, cwd, write, session, prompt, stop, track, progress):
            entered.set()
            stop.wait(3)
            return 'late result'
        self.engine.runner = slow
        self.ask()
        self.assertTrue(entered.wait(1))
        with self.assertRaises(ValueError):
            self.ask(task='b')
        self.engine.handle(dict(window='main', cmd='deleteFlow', rev=1, flow='f'))
        self.assertEqual(self.events[-1]['kind'], 'reset')
        self.assertIn('正在工作', self.events[-1]['message'])
        self.assertEqual(self.engine.rev, 1)
        other = deepcopy(self.engine.board)
        other['flows'][0]['members'][0]['to'] = ['one']
        self.engine.handle(dict(window='main', cmd='save', rev=1, board=other))
        self.assertEqual(self.events[-1]['kind'], 'reset')
        chain = next(iter(self.engine.active))
        self.engine.handle(dict(window='w', cmd='stop', chain=chain))
        self.assertEqual(self.finish()[0]['status'], 'stopped')

    def test_task_scopes_and_resume(self):
        for node in ('boss', 'one'):
            for task in ('a', 'b'):
                self.ask(node, task)
                self.finish()
        self.assertEqual([c[1] for c in self.calls], ['', 'session-boss', '', ''])
        with self.assertRaises(ValueError):
            self.ask(sid='old')

    def test_retry_preserves_original_and_rebinds_session_after_fork(self):
        self.ask()
        original = self.finish()[0]
        def occupied(*args):
            raise runtimes.WriterBusy('会话被占用')
        self.engine.runner = occupied
        self.ask(text='original', auto=False)
        failed = self.finish()[-1]
        self.assertTrue(failed['writerBusy'])
        retry = dict(cmd='retry', retryOf=failed['id'])
        with self.assertRaises(ValueError):
            self.ask(task='b', **retry)
        def fork(cfg, tool, cwd, write, session, prompt, stop, track, progress):
            self.assertEqual(cfg['previous_turn'], original['turn'])
            self.assertEqual(session, original['provider'])
            self.assertIn('edited', prompt)
            track('branch', 'second', 'model', 'high')
            return 'done'
        self.engine.runner = fork
        self.ask(text='edited', **retry)
        child = self.finish()[-1]
        self.assertEqual(child['status'], 'done')
        self.assertEqual(child['forkedFrom'], original['provider'])
        self.assertEqual(child['sid'], original['sid'])
        self.assertFalse(child['auto'])
        self.assertEqual(failed['text'], 'original')
        self.assertIn('retried', [e['kind'] for e in self.events])
        with self.assertRaises(ValueError):
            self.ask(**retry)
        self.engine.runner = self.run_cli
        self.ask()
        self.finish()
        self.assertEqual(self.calls[-1][1], 'branch')

    def test_retry_replays_user_text_only_and_refuses_private_feedback(self):
        failed = threading.Event()
        self.engine.emit = lambda e: failed.set() if e.get('job', {}).get('status') == 'blocked' else None
        def reply(text):
            if '来自协作回传' in text:
                raise RuntimeError('failed summary')
            return 'review' if '来自boss' in text else send('one')
        self.reply = reply
        self.ask(text='user request')
        self.assertTrue(failed.wait(3))
        root, peer, summary = self.engine.jobs.values()
        self.assertEqual(summary['status'], 'blocked')
        self.engine.handle(dict(window='w', cmd='stop', chain=root['chain']))
        root, peer, summary = self.finish()
        self.assertEqual(summary['status'], 'stopped')
        for job in (peer, summary):
            with self.assertRaises(ValueError):
                self.ask(job['node'], cmd='retry', retryOf=job['id'])
        self.reply = lambda text: 'ok'
        self.engine.handle(dict(cmd='retry', window='w', retryOf=root['id'], auto=True,
                                rev=1, flow='f', task='a', sid=root['sid'], node='boss'))
        retried = self.finish()[-1]
        self.assertEqual(retried['text'], 'user request')
        self.assertEqual(retried['status'], 'done')
        with self.assertRaises(ValueError):
            self.ask(cmd='retry', retryOf=retried['id'])

    def test_bookmark_survives_restart_without_replaying_the_message(self):
        self.ask()
        job = self.finish()[0]
        request = dict(cmd='bookmark', window='w', jobId=job['id'], value=True)
        self.engine.handle(request)
        self.assertEqual(self.events[-1], dict(kind='bookmark', jobId=job['id'], value=True))
        reopened = Engine(self.path, self.events.append, self.run_cli)
        try:
            self.assertTrue(reopened.jobs[job['id']]['bookmarked'])
            reopened.handle(dict(request, value=False))
            self.assertFalse(reopened.jobs[job['id']]['bookmarked'])
            self.assertEqual(reopened.rev, self.engine.rev)
            self.assertEqual(len(self.calls), 1)
            with self.assertRaises(ValueError):
                reopened.handle(dict(request, jobId='removed'))
        finally:
            reopened.close()

    def test_persistence_and_no_automatic_replay(self):
        self.ask()
        job = self.finish()[0]
        self.engine.update(job, status='waiting')
        reopened = Engine(self.path, self.events.append, self.run_cli)
        try:
            self.assertEqual(reopened.jobs[job['id']]['status'], 'unknown')
            self.assertEqual(reopened.jobs[job['id']]['model'], 'test-model')
            self.assertEqual(reopened.jobs[job['id']]['effort'], 'high')
            self.assertEqual(len(self.calls), 1)
            self.assertFalse(reopened.active)
            self.assertEqual(reopened.board, self.engine.board)
        finally:
            reopened.close()

    def test_codex_update_mid_session_waits_for_idle_and_keeps_other_changes(self):
        self.engine.runner = runtimes.run
        self.engine.board['settings'] = dict(codex='missing', codexModel='chosen')
        binary = self.path / 'new.exe'
        binary.touch()
        started, release = threading.Event(), threading.Event()

        def chat(*args, **kwargs):
            started.set()
            return 'done' if release.wait(4) else 'timed out'

        with patch.dict('os.environ', AGP_CODEX=str(binary)), patch.object(runtimes, 'open_codex') as start, \
                patch.object(runtimes, 'codex', side_effect=chat) as turn:
            start.return_value = (Mock(), False)
            self.ask()
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.engine.rev, 1)
                self.assertEqual(self.engine.board['settings']['codex'], 'missing')
                moved = deepcopy(self.engine.board)
                moved['flows'][0]['members'][0]['x'] = 123
                self.engine.handle(dict(window='main', cmd='save', rev=1, board=moved))
                self.assertEqual(self.engine.rev, 2)
            finally:
                release.set()
            job, = self.finish()
            self.assertEqual(job['answer'], 'done')
            turn.assert_called_once()
            self.assertEqual(start.call_args.args[0], str(binary))
            self.assertEqual(self.engine.rev, 3)
            self.assertEqual(self.engine.board['settings'], dict(codex=str(binary), codexModel='chosen'))
            self.assertEqual(self.engine.board['flows'][0]['members'][0]['x'], 123)

    def test_account_refresh_is_shared_nonblocking_and_keeps_newer_limits(self):
        release = threading.Event()
        def lookup(*args):
            release.wait(3)
            return dict(windows=[], checkedAt=1, model='local-default')

        request = dict(cmd='refreshAccount', window='main')
        with patch('pilot.account.read', side_effect=lookup) as read:
            self.engine.handle(dict(cmd='refreshAccount', window='chat'))
            self.assertFalse(self.engine.account_info)
            self.engine.handle(request)
            self.engine.handle(request)
            self.assertTrue(self.engine.account_info['pending'])
            self.ask()
            self.assertEqual(self.finish()[0]['status'], 'done')
            self.engine._limits_updated(dict(primary=dict(usedPercent=38)))
            release.set()
            self.engine.account_reader.join(3)
            read.assert_called_once()
        self.engine.handle(dict(cmd='hello', window='chat'))
        snapshot = self.events[-1]['account']
        self.assertFalse(snapshot['pending'])
        self.assertEqual(snapshot['windows'][0]['remaining'], 62)
        self.assertEqual(snapshot['model'], 'local-default')
        self.assertEqual(self.engine.rev, 1)

    def test_refresh_timeout_does_not_expose_details_or_stale_limits(self):
        request = dict(cmd='refreshAccount', window='main')
        with patch('pilot.account.read', return_value=dict(windows=[dict(remaining=15)], checkedAt=1)):
            self.engine.handle(request)
            self.engine.account_reader.join(3)
        with patch('pilot.account.read', side_effect=TimeoutError('private')):
            self.engine.handle(request)
            self.engine.account_reader.join(3)
        info = self.events[-1]['account']
        self.assertFalse(info['pending'])
        self.assertFalse(info['windows'])
        self.assertNotIn('private', info['error'])

    def test_documents_and_handoff(self):
        root = self.path / 'work'
        root.mkdir()
        (root / 'spec.txt').write_text('hello', encoding='utf-8')
        external = self.path / '外部 规范.txt'
        external.write_text('outside', encoding='utf-8-sig')
        node = self.engine.board['flows'][0]['members'][0]
        node.update(folder=str(root), docs=f'spec.txt\n"{external}"\n../{external.name}')
        node['runs']['*'].append(dict(sid='replacement', tool='DeepSeek', note='handoff'))
        self.ask()
        self.finish()
        self.assertIn('handoff', self.calls[-1][-1])
        self.assertIn('hello', self.calls[-1][-1])
        self.assertEqual(self.calls[-1][-1].count('outside'), 1)
        self.assertEqual(self.engine.db.execute('SELECT cwd,perm FROM sessions').fetchone(),
                         (str(root.resolve()), '只读'))
        self.assertEqual(self.calls[-1][:2], ('DeepSeek', ''))

    def test_check_docs_is_local_and_matches_send(self):
        doc = self.path / 'guide.md'
        def check(path):
            self.engine.handle(dict(cmd='checkDocs', window='main', folder='', node='boss',
                                    docs=str(path), token='request'))
            event = self.events[-1]
            self.assertEqual(event['kind'], 'docsChecked')
            self.assertEqual(event['token'], 'request')
            self.assertNotIn('private text', str(event))
            return event['error']
        self.assertFalse(check(self.path))
        self.assertIn('找不到', check(doc))
        doc.write_bytes(b'\xff')
        self.assertIn('UTF-8', check(doc))
        doc.write_bytes(b'a' * 96001)
        self.assertIn('96 KB', check(doc))
        doc.write_text('private text', encoding='utf-8')
        self.assertFalse(check(doc))
        self.assertFalse(self.calls)
        self.engine.board['flows'][0]['members'][0]['docs'] = str(doc)
        doc.unlink()
        self.ask()
        self.assertEqual(self.finish()[0]['status'], 'failed')
        self.assertFalse(self.calls)

    def test_directory_references_and_inline_files_share_one_prompt(self):
        workspace = self.path / 'work'
        workspace.mkdir()
        repo = self.path / '源码 仓库'
        repo.mkdir()
        (repo / 'large.bin').write_bytes(b'\x00' * 200000)
        (repo / 'nested.txt').write_text('do not inline', encoding='utf-8')
        sub = workspace / 'docs'
        sub.mkdir()
        (sub / 'intro.md').write_text('inline reference', encoding='utf-8')
        node = self.engine.board['flows'][0]['members'][0]
        node.update(folder=str(workspace), docs=f'"{repo}"\ndocs\n{repo}/\ndocs/intro.md')
        self.ask()
        self.assertEqual(self.finish()[-1]['status'], 'done')
        prompt = self.calls[-1][-1]
        info = json.loads(prompt.split('\n\n')[1])
        self.assertEqual(info['必读资料'], [
            {'folder': str(repo.resolve()), 'access': '只读'},
            {'folder': str(sub.resolve()), 'access': '只读'},
            {'file': str(Path('docs') / 'intro.md'), 'text': 'inline reference'}])
        self.assertNotIn('do not inline', prompt)
        self.assertIn('查阅', prompt)
        self.assertEqual(info['工作目录'], str(workspace.resolve()))
        self.assertEqual(info['权限'], '只读')

    def test_preexisting_folder_only_reference_in_both_tools(self):
        folder = self.path / 'references'
        folder.mkdir()
        for node in self.engine.board['flows'][0]['members'][:2]:
            node['docs'] = str(folder)
            self.ask(node['id'])
            self.assertEqual(self.finish()[-1]['status'], 'done')
            self.assertIn(json.dumps(str(folder.resolve())), self.calls[-1][-1])
        self.assertEqual([call[0] for call in self.calls], ['Codex', 'DeepSeek'])
        folder.rmdir()
        self.ask()
        self.assertIn('找不到', self.finish()[-1]['error'])
        self.assertEqual(len(self.calls), 2)

    def test_delete_flow_cleans_cross_flow_layouts_and_persists(self):
        saved = deepcopy(self.engine.board)
        saved['teamTemplates'] = [dict(name='Review', id='review', members=[dict(name='Reviewer')])]
        saved['flows'].append(dict(key='other', members=[], tasks=[]))
        saved['windows'] = {'dead': {'flow': 'f'}, 'live': {'flow': 'other'}}
        layout = dict(flow='other', wins=deepcopy(saved['windows']),
                      rows=[dict(id=k) for k in ['main', 'live', 'dead']])
        saved.update(last=deepcopy(layout), presets=[layout, dict(flow='f')])
        self.engine.handle(dict(window='main', cmd='save', rev=1, board=saved))
        self.ask()
        self.finish()
        self.engine.update(dict(id='kept', flow='other', sid='different', status='done'))
        self.engine.jobs['kept'] = dict(id='kept', flow='other', sid='different', status='done')
        file = self.path / 'workspaces' / 'boss' / 'work.txt'
        file.write_text('preserved')
        for window, rev in [('w', 2), ('main', 1)]:
            self.engine.handle(dict(window=window, cmd='deleteFlow', rev=rev, flow='f'))
            self.assertEqual(self.events[-1]['kind'], 'reset')
            self.assertEqual(self.engine.rev, 2)
        self.engine.handle(dict(window='main', cmd='deleteFlow', rev=2, flow='f'))
        self.assertEqual(self.events[-1]['closed'], ['dead'])
        self.assertEqual(file.read_text(), 'preserved')
        reopened = Engine(self.path, self.events.append, self.run_cli)
        self.addCleanup(reopened.close)
        state = reopened.board
        self.assertEqual(state['work'], 'other')
        self.assertEqual(state['teamTemplates'], saved['teamTemplates'])
        self.assertEqual(set(state['windows']), {'live'})
        self.assertEqual(len(state['presets']), 1)
        for item in [state['last'], *state['presets']]:
            self.assertEqual(set(item['wins']), {'live'})
            self.assertEqual([r['id'] for r in item['rows']], ['main', 'live'])
        self.assertEqual(set(reopened.jobs), {'kept'})
        self.assertFalse(reopened.db.execute('SELECT * FROM sessions').fetchall())

    def test_last_flow_deleted_only_by_explicit_command(self):
        cleared = {**board(), 'work': None, 'flows': []}
        self.engine.handle(dict(window='main', cmd='save', rev=1, board=cleared))
        self.assertEqual(self.events[-1]['kind'], 'reset')
        self.engine.handle(dict(window='main', cmd='deleteFlow', rev=1, flow='f'))
        self.assertEqual(self.engine.board, cleared)
        self.engine.handle(dict(window='main', cmd='save', rev=2, board=board()))
        self.assertEqual(self.engine.board, board())

    def test_explicit_control_only(self):
        self.assertEqual(delegation('example\n' + send('one'), {'one'}), [])
        for invalid in (send('one', 'one'), '```agp\n{}\n```', send('one') + ' extra'):
            with self.assertRaises(ValueError):
                delegation(invalid, {'one'})
        self.reply = lambda text: send('one')
        self.ask(auto=False)
        self.assertEqual(len(self.finish()), 1)


class ReferenceTests(unittest.TestCase):
    def test_browse_and_read_selected_tree_in_chunks(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            docs = root / '资料'
            docs.mkdir()
            (docs / 'guide.md').write_text('a' * 16000 + '第二段', encoding='utf-8')
            roots = [str(root)]
            self.assertEqual(references.read(roots, dict(folder=1, path='.'))['entries'], ['资料/'])
            args = dict(folder=1, path='资料/guide.md', start=0)
            part = references.read(roots, args)
            self.assertEqual(len(part['text']), 16000)
            args['start'] = part['next_start']
            self.assertEqual(references.read(roots, args), dict(text='第二段', next_start=None))

    def test_only_current_folders_and_text_are_available(self):
        with TemporaryDirectory() as folder:
            parent = Path(folder).resolve()
            root = parent / 'selected'
            root.mkdir()
            (parent / 'elsewhere.txt').write_text('other')
            (root / '.env').write_text('hidden')
            (root / 'file.bin').write_bytes(b'\x00')
            for path in ['../elsewhere.txt', str(parent / 'elsewhere.txt'), '.env', 'file.bin']:
                self.assertFalse(references.result([str(root)], dict(folder=1, path=path))['success'])
            self.assertFalse(references.result([], dict(folder=1, path='.'))['success'])
            self.assertFalse(references.result([str(root)], dict(folder=0, path='.'))['success'])


class ProtocolTests(unittest.TestCase):
    def test_writer_recovery_forks_only_before_send_and_checks_the_branch(self):
        class Peer:
            status, parent, sandbox = 'completed', 'old', 'readOnly'
            error = 'thread/resume · thread old already has an active writer'

            def call(self, method, params, **kwargs):
                calls.append((method, params))
                if method == 'thread/resume':
                    raise RuntimeError(self.error)
                if method == 'thread/turns/list':
                    return dict(data=[dict(id='last', status=self.status)])
                if method == 'thread/fork':
                    return dict(thread=dict(id='new', forkedFromId=self.parent), cwd='.',
                                sandbox=dict(type=self.sandbox))
                if method == 'turn/start':
                    return dict(turn=dict(id='turn'))

            def events(self):
                yield dict(method='item/completed', params=dict(threadId='new', turnId='turn',
                           item=dict(type='agentMessage', text='ok')))
                yield dict(method='turn/completed', params=dict(threadId='new', turn=dict(id='turn',status='completed')))

        peer, calls, tracked = Peer(), [], []
        def run():
            return runtimes.codex(peer, '.', 'read-only', 'model', 'old', 'hi',
                                  lambda *args: tracked.append(args), print, previous_turn='checkpoint')
        self.assertEqual(run(), 'ok')
        self.assertEqual([args['threadId'] for method, args in calls if method == 'turn/start'], ['new'])
        self.assertEqual(dict(calls)['thread/fork']['lastTurnId'], 'checkpoint')
        self.assertEqual(dict(calls)['thread/fork']['sandbox'], 'read-only')
        self.assertEqual(tracked[-1][:2], ('new', 'turn'))
        for field, value in [('status', 'inProgress'), ('parent', 'other'), ('sandbox', 'workspaceWrite'),
                             ('error', 'permission denied')]:
            calls.clear()
            tracked.clear()
            peer = Peer()
            setattr(peer, field, value)
            with self.assertRaises(RuntimeError):
                run()
            self.assertFalse(tracked)
            self.assertNotIn('turn/start', dict(calls))
            if field in ('status', 'error'):
                self.assertNotIn('thread/fork', dict(calls))

    def test_codex_separates_progress_from_answer_and_ignores_foreign_events(self):
        class Peer:
            def call(self, method, params, **kwargs):
                return {'thread': {'id': 's'}, 'turn': {'id': 't'}, 'cwd': '.', 'sandbox': {'type': 'readOnly'},
                        'model': 'reported', 'reasoningEffort': 'xhigh'}

            def events(self):
                yield dict(method='account/rateLimits/updated', params=dict(rateLimits={'limitId': 'codex'}))
                for turn in ('t', 'foreign'):
                    yield dict(method='model/rerouted', params=dict(threadId='s', turnId=turn, toModel=turn+'-model'))
                for turn, phase in [('t', 'final_answer'), ('foreign', 'commentary'), ('t', 'commentary')]:
                    yield dict(method='item/completed', params=dict(threadId='s', turnId=turn,
                               item=dict(type='agentMessage', text=str(phase), phase=phase)))
                for sid, turn, status in [('other', 't', 'completed'), ('s', 'foreign', 'completed'),
                                          ('s', 't', 'failed'), ('s', 't', 'completed')]:
                    yield dict(method='item/completed', params=dict(threadId=sid, turnId=turn,
                               item=dict(type='fileChange', status=status,
                                         changes=[dict(path='file.cpp', diff='private contents')])))
                yield dict(method='item/completed', params=dict(threadId='s', turnId='t',
                           item=dict(type='reasoning', text='private')))
                yield dict(method='turn/completed',
                           params=dict(threadId='s', turn=dict(id='t', status='completed')))
        models, limits, points = [], [], []
        result = runtimes.codex(Peer(), '.', 'read-only', 'requested', 's', 'test',
                                lambda *a: models.append(a), print, on_limits=limits.append,
                                on_checkpoint=lambda *args: points.append(args))
        self.assertEqual(result, 'final_answer')
        self.assertEqual(points, [('progress', 'commentary'), ('files', 'file.cpp')])
        self.assertEqual(limits, [{'limitId': 'codex'}])
        self.assertEqual(models[1:], [('s', 't', 'reported', 'xhigh'), ('s', 't', 't-model', 'xhigh')])

    def test_codex_permission_mismatch_before_prompt(self):
        calls = []
        class Peer:
            def call(self, method, params, **kwargs):
                calls.append(method)
                return {'thread': {'id': 's'}, 'sandbox': {'type': 'workspaceWrite'}}
        with self.assertRaises(RuntimeError):
            runtimes.codex(Peer(), '.', 'read-only', '', '', 'test', lambda *a: None, print)
        self.assertNotIn('turn/start', calls)

    def test_deepseek_requires_correct_root_and_final_status(self):
        class Peer:
            early = []

            def call(self, method, params):
                if method == 'session/working-directory/get':
                    return dict(cwd='.')
                if method == 'session/query':
                    return dict(kind='command', execution=dict(result=dict(kind='success', text='preset read-only')))
                return {'messageId': 'm'}

            def events(self):
                def event(kind, **data):
                    return dict(method='session.event', params=dict(
                        sessionId='s', event=dict(type=kind, data=data)))
                yield event('turn/end', turn=0, reason=dict(kind='completed'))
                yield event('agent/inbox/spliced', inserted=[dict(id='m')])
                yield event('turn/start', turn=1)
                for turn in (1, 2):
                    yield event('assistant/message', turn=turn, message=dict(source=dict(model='deep-'+str(turn)),
                                content=[dict(type='text', text='result')]))
                yield event('turn/end', turn=2, reason=dict(kind='completed'))
                yield event('turn/end', turn=1, reason=dict(kind='error'))
        models = []
        with self.assertRaises(RuntimeError):
            runtimes.deepseek(Peer(), '.', 'read-only', 'm', 's', 'test', lambda *a: models.append(a), lambda t: None)
        self.assertEqual(models[-1], ('s', 'm', 'deep-1', None))
