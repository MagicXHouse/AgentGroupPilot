"""Codex app-server tool for the current node's user-selected reference folders."""
from itertools import islice
import json
import os
from pathlib import Path

TOOL = {
    'type': 'function',
    'name': 'read_reference',
    'description': ('Read a user-selected reference folder by 1-based number in the current prompt. '
                    'Use path "." to list entries, a subdirectory for its listing, or a relative '
                    'file path for UTF-8 text. Use next_start to continue. No writes.'),
    'inputSchema': {
        'type': 'object',
        'properties': {
            'folder': {'type': 'integer', 'description': '1-based index among folder entries'},
            'path': {'type': 'string', 'description': 'Relative path within the selected folder'},
            'start': {'type': 'integer', 'description': 'Zero-based entry or character offset, initially 0'},
        },
        'additionalProperties': False,
        'required': ['folder', 'path', 'start'],
    },
}


def _permitted(part):
    return (not part.startswith('.') and ':' not in part
            and not part.endswith((' ', '.'))
            and part.lower() not in ('desktop.ini', 'credentials', 'id_rsa', 'id_ed25519')
            and not part.lower().endswith(('.pem', '.pfx', '.key', '.p12')))


def read(roots, args):
    index, path, start = args['folder'], args['path'], args.get('start', 0)
    if type(index) is not int or not 1 <= index <= len(roots):
        raise ValueError('请选择当前配置中的参考文件夹编号')
    if type(start) is not int or not 0 <= start <= 8_000_000 or not isinstance(path, str):
        raise ValueError('无效的路径或起始位置')
    root = Path(roots[index - 1])
    relative = Path(path)
    if relative.anchor or not all(map(_permitted, relative.parts)):
        raise ValueError('请使用参考文件夹内的相对路径')
    # Never follow links, junctions or other reparse points in a selected tree.
    target = root
    for part in relative.parts:
        target = target / part
        if target.is_symlink() or getattr(target.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('参考资料不跟随链接或联接点')
    if not target.resolve(strict=True).is_relative_to(root):
        raise ValueError('超出参考文件夹')
    if target.is_dir():
        with os.scandir(target) as items:
            entries = (item.name + ('/' if item.is_dir(follow_symlinks=False) else '')
                       for item in items if _permitted(item.name))
            page = list(islice(entries, start, start + 201))
        return dict(entries=page[:200], next_start=start + 200 if len(page) > 200 else None)
    if not target.is_file():
        raise ValueError('请选择文件或文件夹')
    with target.open('r', encoding='utf-8-sig') as stream:
        text = stream.read(start + 16001)
    if '\0' in text:
        raise ValueError('仅支持 UTF-8 文本')
    end = start + 16000
    return dict(text=text[start:end], next_start=end if len(text) > end else None)


def result(roots, args):
    try:
        content = json.dumps(read(roots, args), ensure_ascii=False)
        success = True
    except (OSError, TypeError, KeyError, ValueError, RuntimeError):
        content = '无法读取。请检查本轮文件夹编号、相对路径和 UTF-8 文本格式。'
        success = False
    return dict(success=success, contentItems=[dict(type='inputText', text=content)])
