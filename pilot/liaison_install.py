"""Offline, transactional migration from a dual-route bridge to a private studio desk."""
import json
from pathlib import Path
import uuid

from . import liaison, wecom_wire
from .coordination import materials, workspace
from .wecom import team


def attach(flow, task, crew):
    if 'liaison' in flow or any(m['name'] == '狗腿子' for m in flow['members']):
        raise ValueError('联络员已存在。')
    node, desk, group, sid = [uuid.uuid4().hex for _ in range(4)]
    root = Path(flow['studio']['root'])
    model = dict(codexModel='gpt-6-luna', codexEffort='low')
    agent = dict(id=node, name='狗腿子', teamId=group, tool='Codex', color='lead', lead=True,
                 share=False, perm='只读', to=[], folder=str(root / '联络台'),
                 docs=str(root / '岗位' / '狗腿子.md'), **model,
                 job='独立工头。平时只查窗口记录，向老板简报进度。企微明确点名才单独咨询本人，只读、不派工、不算正式审核。需要传话时联系总导演。',
                 runs={desk:[dict(sid=sid, num=1, tool='Codex', note='', origin=desk, rounds=0)]})
    materials(workspace(root, agent),agent['docs'])
    number = max([int(t['no'][2:]) for t in flow['tasks'] if t['no'].startswith('T-') and t['no'][2:].isdigit()] or [0])+1
    flow['tasks'].append(dict(id=desk, teamId=group, no=f'T-{number:03}', name='企微联络台 · 狗腿子',
                              goal='查进度不打扰制作组。企微发「帮我问问逻辑评委，……」只读咨询本人。要转交总导演发「传话 具体内容」。'))
    flow['members'].append(agent)
    flow['liaison'] = dict(task=desk, node=node, production=task['id'],
                           director=next(m['id'] for m in crew if m['lead']),
                           members=sorted(m['id'] for m in crew))
    flow['selected'], flow['task'] = node, desk
    liaison.bound(flow)
    return flow['liaison']


def migrate(db, old_key, studio_key):
    """Run only after the desktop exits. Recheck pairing and busy state inside the transaction."""
    with db:
        db.execute('BEGIN IMMEDIATE')
        rev, raw = db.execute('SELECT rev,value FROM board').fetchone()
        board = json.loads(raw)
        cfg = json.loads(wecom_wire.protect(db.execute(
            'SELECT protected FROM wecom_config WHERE id=1').fetchone()[0], decrypt=True))
        route = cfg.get('studio') or {}
        if (old_key == studio_key or cfg.get('flow') != old_key or route.get('flow') != studio_key
                or not cfg.get('owner') or not cfg.get('enabled') or cfg.get('group')):
            raise ValueError('原配对或授权范围已变化。')
        old, _, old_crew = team(board, old_key, cfg['task'])
        flow, task, crew = team(board, studio_key, route['task'])
        if (old['name'] != '200元 AI 创业实验' or flow['name'] != 'AI 短视频制片厂' or flow.get('studioPreview')
                or cfg['members'] != sorted(m['id'] for m in old_crew)
                or route['members'] != sorted(m['id'] for m in crew) or len(crew) != 6):
            raise ValueError('工作流或成员有变化。')
        jobs = [json.loads(row[0]) for row in db.execute('SELECT value FROM jobs')]
        if any(j['status'] in ('running','waiting','stopping','paused') for j in jobs):
            raise ValueError('尚有运行中的任务。')
        pin = attach(flow, task, crew)
        cfg.pop('studio')
        cfg.update(flow=studio_key, task=pin['task'], members=[pin['node']], liaison=pin, notify=True)
        protected = wecom_wire.protect(json.dumps(cfg).encode())
        db.execute('UPDATE wecom_config SET protected=? WHERE id=1', (protected,))
        board['flows'].remove(old)
        board['work'] = studio_key
        def prune(entries):
            ids = {wid for wid,w in entries.items() if w['flow'] == old_key}
            for wid in ids:
                del entries[wid]
            return ids
        prune(board['windows'])
        board['presets'] = [p for p in board['presets'] if p['flow'] != old_key]
        if board.get('last',{}).get('flow') == old_key:
            del board['last']
        layouts = board['presets'] + ([board['last']] if board.get('last') else [])
        for layout in layouts:
            removed = prune(layout['wins'])
            layout['rows'] = [r for r in layout['rows'] if r['id'] not in removed]
        sessions = {r['sid'] for m in old['members'] for pages in m['runs'].values() for r in pages}
        victims = [j for j in jobs if j['flow'] == old_key]
        sessions.update(j['sid'] for j in victims)
        keep = {r['sid'] for f in board['flows'] for m in f['members'] for pages in m['runs'].values() for r in pages}
        keep.update(j['sid'] for j in jobs if j['flow'] != old_key)
        db.executemany('DELETE FROM jobs WHERE id=?', [(j['id'],) for j in victims])
        db.executemany('DELETE FROM sessions WHERE sid=?', [(sid,) for sid in sessions-keep])
        db.execute('UPDATE board SET rev=?,value=?', (rev+1, json.dumps(board,ensure_ascii=False)))
        return flow, len(victims)
