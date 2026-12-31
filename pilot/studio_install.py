"""One-time local installation. The running desktop can still save its old board."""
import hashlib
import json
from copy import deepcopy
from pathlib import Path

from . import wecom_wire


def preview(flow):
    """Render the pending team on an older desktop without enabling unmetered turns."""
    stage = deepcopy(flow)
    stage['studioPreview'] = True
    stage['goal'] = '预览中 · 下次正常启动后启用制片、预算和企微。' + stage['goal']
    stage['tasks'][0]['name'] = '总导演制片台（待启用）'
    for node in stage['members']:
        node['perm'] = '只读'
        # The legacy runner requires a directory. Point at the configuration file
        # so that even a direct send from a pre-upgrade window cannot start work.
        node['folder'] = str(Path(flow['studio']['root']) / '工作流配置.json')
    return stage


def _append(db, flow):
    rev, raw = db.execute('SELECT rev,value FROM board').fetchone()
    board = json.loads(raw)
    existing = next((f for f in board['flows'] if f['key'] == flow['key']), None)
    if existing and existing.get('studioPreview'):
        check = deepcopy(existing)
        check['selected'] = flow.get('selected')
        for node in check.get('members', []):
            node.pop('x', None)
            node.pop('y', None)
        if check != preview(flow):
            return False
        upgraded = deepcopy(flow)
        upgraded['selected'] = existing.get('selected', flow.get('selected'))
        for new, old in zip(upgraded['members'], existing['members']):
            new.update({k:old[k] for k in ('x','y') if k in old})
        board['flows'][board['flows'].index(existing)] = upgraded
    elif existing:
        return existing == flow
    elif any(f['name'] == flow['name'] for f in board['flows']):
        return False
    else:
        board['flows'].append(flow)
    db.execute('UPDATE board SET rev=?,value=?', (rev + 1, json.dumps(board, ensure_ascii=False)))
    return True


def stage(db, flow, primary):
    """Append only. Replay once on startup if the old process overwrites the board."""
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS studio_install(id INTEGER PRIMARY KEY, flow TEXT, binding BLOB)')
        if db.execute('SELECT 1 FROM studio_install').fetchone() or not _append(db, flow):
            raise ValueError('已存在同名工作流或待安装任务')
        row = db.execute('SELECT protected FROM wecom_config WHERE id=1').fetchone()
        binding = None
        if row:
            cfg = json.loads(wecom_wire.protect(row[0], decrypt=True))
            if cfg.get('owner') and cfg['flow'] == primary and not cfg.get('studio'):
                binding = hashlib.sha256(row[0]).digest()
        db.execute('INSERT INTO studio_install VALUES(1,?,?)', (json.dumps(flow), binding))
        return bool(binding)


def activate(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_install'").fetchone():
        return
    with db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT flow,binding FROM studio_install WHERE id=1').fetchone()
        if not row:
            return
        flow, digest = json.loads(row[0]), row[1]
        installed = _append(db, flow)
        if not installed:
            return  # Never overwrite edited previews or discard an unresolved import.
        if installed and digest:
            current = db.execute('SELECT protected FROM wecom_config WHERE id=1').fetchone()
            if current and hashlib.sha256(current[0]).digest() == digest:
                try:
                    cfg = json.loads(wecom_wire.protect(current[0], decrypt=True))
                    cfg['studio'] = dict(flow=flow['key'], task=flow['studio']['task'],
                                         members=sorted(m['id'] for m in flow['members']))
                    protected = wecom_wire.protect(json.dumps(cfg).encode())
                except (ValueError, OSError, RuntimeError):
                    return  # Keep pending until the same Windows user can restore the pairing.
                db.execute('UPDATE wecom_config SET protected=? WHERE id=1', (protected,))
        db.execute('DROP TABLE studio_install')
