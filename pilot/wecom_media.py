"""Private studio previews. No paths, destinations or upload IDs come from a model or chat."""
from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from .studio import Studio, read, submission
from . import studio_review
from .wecom_wire import MediaError


@dataclass(frozen=True)
class Request:
    kind: str
    ep: str = ''
    version: str = ''


@dataclass
class Preview:
    label: str
    items: list
    code: tuple | None = None


NAMES = {
    '形象': '人物形象|角色形象|角色设计图|人物设计图|形象图|人物图|人设图|形象|人设',
    '分镜': '分镜图片|分镜图|分镜头|分镜',
    '画面': '制作截图|画面截图|最新截图|截图|画面|图片|剧照|抽帧',
    '封面': '投稿封面|视频封面|封面图片|封面图|封面',
    '成片': '视频预览版|视频预览|视频样片|成片预览|预览视频|视频|成片|样片',
    '送审包': '送审包|审片包|送审版|审片|送审材料',
}


def parse(text):
    """Match a whole request. A mention like '封面做得怎么样' is still a question."""
    text = re.sub(r'\s+', '', text).rstrip('。！!？?')
    text = re.sub(r'^(?:请|麻烦)?(?:帮我|给我|让我)?(?:把|看看|看一下|看下|看|发给我|发我|发一下|发来|发|查看|预览|我想看看|我想看)?'
                  r'(?:(?:目前|现在|最新|本期|这期|制作好|做完|做完了|做好的|当前)的?)?', '', text)
    text = re.sub(r'(?:发给我看看|发给我|发我|给我看看|给我|传给我|传我|发来|给我发一下|看看|发一下|发过来|发我看看)$', '', text)
    for kind, words in NAMES.items():
        match = re.fullmatch(f'(?:{words})(EP[0-9]{{3,8}})?(v[1-9][0-9]{{0,6}})?', text, re.I)
        if match:
            return Request(kind, (match[1] or '').upper(), (match[2] or '').lower())


def _checked(root, path, limit=None):
    """Reject redirections (including NTFS junctions), aliases and non-regular sources."""
    if not path.is_relative_to(root) or not root.is_absolute():
        raise MediaError('仅能查看制片厂指定目录的素材。')
    p = root
    for part in ('', *path.relative_to(root).parts):
        p = p / part
        s = p.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise MediaError('不发送链接或重定向目录里的素材。')
    if path.resolve(strict=True) != root.resolve(strict=True) / path.relative_to(root):
        raise MediaError('素材路径不符合要求。')
    if limit is not None:
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or not 0 < s.st_size <= limit:
            raise MediaError('素材不是独立的普通文件、仍为空或过大，请核对后重试。')
    elif not stat.S_ISDIR(s.st_mode):
        raise MediaError('素材目录无效。')
    return s


def _copy(root, source, folder, limit):
    s = _checked(root, source, limit)
    result = folder / source.name
    with source.open('rb') as src, result.open('xb') as dst:
        opened = os.fstat(src.fileno())
        if not os.path.samestat(s, opened):
            raise MediaError('素材发生变化，请稍后重试。')
        shutil.copyfileobj(src, dst, 1024*1024)
    end = _checked(root, source, limit)
    if (s.st_size, s.st_mtime_ns, s.st_ino) != (end.st_size, end.st_mtime_ns, end.st_ino):
        raise MediaError('素材正在更新，请稍后重试。')
    return result


def _children(root, folder):
    try:
        _checked(root, folder)
        return list(folder.iterdir())
    except FileNotFoundError:
        return []


def _images(root, folder, keyword=None, depth=2):
    paths = []
    for p in _children(root, folder):
        if p.name.startswith(('.', '~')):
            continue
        if p.is_dir() and depth:
            nested = None if keyword and re.search(keyword, p.name, re.I) else keyword
            paths.extend(_images(root, p, nested, depth-1))
        elif p.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp'):
            if not keyword or re.search(keyword, p.relative_to(folder).as_posix(), re.I):
                paths.append(p)
    return paths


def _picture(path):
    from PIL import Image, ImageOps
    with Image.open(path, formats=['PNG', 'JPEG', 'WEBP']) as im:
        if im.width * im.height > 40_000_000:
            raise MediaError('图片分辨率过大，请先导出缩略图。')
        im.thumbnail((1920, 1920))
        im = ImageOps.exif_transpose(im).convert('RGBA')
        bg = Image.new('RGB', im.size, 'white')
        bg.paste(im, mask=im.getchannel('A'))
        return bg


def _jpeg(image):
    out = BytesIO()
    image.thumbnail((2160, 2160))
    image.convert('RGB').save(out, format='JPEG', quality=89)
    return out.getvalue()


def _sheet(paths):
    from PIL import Image
    if len(paths) == 1:
        return _jpeg(_picture(paths[0]))
    sheet = Image.new('RGB', (1920, 680*((len(paths)+1)//2)), '#ededed')
    for i, path in enumerate(paths):
        im = _picture(path)
        im.thumbnail((948, 668))
        sheet.paste(im, (i%2 * 960 + (960-im.width)//2, i//2 * 680 + (680-im.height)//2))
    return _jpeg(sheet)


def _frame(video):
    import av
    with av.open(str(video), format='mov') as src:
        if not src.streams.video or not src.duration or not 0 < src.duration <= 120 * av.time_base:
            raise MediaError('尚无可读的短视频画面。')
        mid = src.duration // 2
        src.seek(mid, backward=True)
        for frame in src.decode(video=0):
            if frame.time is None or frame.time * av.time_base >= mid - 50000:
                return _jpeg(frame.to_image())
    raise MediaError('未能从成片抽取画面。')


def _video(video, directory):
    """Transcode an isolated copy, without inheriting metadata or embedded tracks."""
    import av
    binaries = directory / 'wecom-media' / 'imageio_ffmpeg' / 'binaries'
    ffmpeg = next(binaries.glob('ffmpeg*.exe'), None) or shutil.which('ffmpeg')
    if not ffmpeg:
        raise MediaError('本机未找到 FFmpeg，暂时只能看图片。')
    with av.open(str(video), format='mov') as src:
        if not src.duration or not src.streams.video or not src.streams.audio:
            raise MediaError('成片需要可读的画面、声音和时长。')
        seconds = src.duration / av.time_base
        if not 0 < seconds <= 120:
            raise MediaError('成片超过两分钟或时长异常，未发送。')
    target = video.with_name('phone.mp4')
    # Leave room for AAC, the muxer and encoder bursts. Retry smaller, never truncate a delivery.
    rate = min(1900, int(8 * 8_400 / seconds) - 82)
    for cap, maxrate in ((960, rate), (640, int(rate * .72))):
        scale = f'scale=min({cap}\\,iw):min({cap}\\,ih):force_original_aspect_ratio=decrease:force_divisible_by=2'
        args = [str(ffmpeg), '-nostdin', '-loglevel', 'error', '-y', '-protocol_whitelist', 'file',
                '-threads', '2', '-f', 'mov', '-i', str(video), '-map', '0:v:0', '-map', '0:a:0',
                '-map_metadata', '-1', '-map_chapters', '-1', '-vf', scale, '-fpsmax', '30',
                '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-preset', 'fast', '-threads', '2',
                '-crf', '21', '-maxrate', f'{maxrate}k', '-bufsize', f'{maxrate*2}k',
                '-c:a', 'aac', '-ac', '2', '-b:a', '72k', '-movflags', '+faststart', '-t', '120',
                '-fs', '10500000', str(target)]
        run = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=180,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if run.returncode or not target.exists() or not 0 < target.stat().st_size <= 9_000_000:
            continue
        with av.open(str(target)) as check:
            if (check.streams.video and check.streams.audio and check.duration
                    and abs(check.duration / av.time_base - seconds) < .35):
                return target.read_bytes()
    raise MediaError('无法生成完整的 9 MB 以内预览，高清原片仍保留在电脑。')


def _charge(studio, ep):
    used = studio.spent
    if ep != studio.ep:
        ledger = studio.root / '账本' / (ep + '.json')
        try:
            _checked(studio.root, ledger, 2_000_000)
            used = read(ledger)['已用']
        except (OSError, ValueError, KeyError, TypeError):
            return '该期成本暂无记录'
    return (f"账面含预留：本期音视频 {float(used['音视频元']):g} 元，"
            f"本期 Token {int(used['Token']):,}，形象累计 {float(used['形象元']):g} 元")


def _select(root, paths, limit):
    valid = [(_checked(root, p, 48_000_000).st_mtime_ns, p) for p in paths]
    return [p for _, p in sorted(valid, reverse=True)[:limit]]


def resolve_episode(studio, request):
    ep = request.ep or studio.ep
    if not ep and studio.s.get('序号'):
        ep = 'EP%03d' % studio.s['序号']
    if ep and not re.fullmatch(r'EP[0-9]{3,8}', ep):
        raise MediaError('期号无效，请核对制片状态。')
    if not ep and request.kind != '形象':
        raise MediaError('还没有开工的期次，暂无可看的' + request.kind + '。')
    return Request(request.kind, ep, request.version)


def prepare(config, directory, request, *, automatic=False, seen=lambda key: False):
    """Build all parts from one snapshot before starting delivery. No Engine lock."""
    root = Path(config['root'])
    work = root / '制作'
    _checked(root, work)
    studio = Studio(config)
    kind, ep, version = request.kind, request.ep, request.version
    if automatic and (ep != studio.ep or not ep):
        return None
    if ep and not re.fullmatch(r'EP[0-9]{3,8}', ep):
        raise MediaError('期号无效。')
    folder = work / '分期' / ep
    visual, edit = folder / '视觉', folder / '后期'
    prefix = ep or '素材库'
    if version and (kind not in ('封面', '成片', '送审包') or not re.fullmatch(r'v[1-9][0-9]{0,6}', version)):
        raise MediaError('只有封面、成片和送审包能指定版本。')
    if kind in ('形象', '分镜', '画面'):
        if kind == '形象':
            pattern = '形象|角色|人物|人设|character|avatar'
            paths = _images(root, visual, pattern) if ep else []
            if not paths:
                paths = _images(root, work / '素材库', pattern)
                prefix = '共用素材库'
        elif kind == '分镜':
            paths = _images(root, visual, '分镜|storyboard')
        else:
            paths = _images(root, edit, '画面|截图|抽帧|预览|frame|shot') + _images(root, visual)
        selected = _select(root, paths, 1 if kind == '画面' else 6)
        if selected:
            selected.sort()
            label = f'{prefix} · {kind}' + (f'（最近 {len(selected)} 张拼图）' if len(selected) > 1 else '')
            return Preview(label, [('image', _sheet(selected))])
        if kind != '画面':
            raise MediaError(f'{prefix} 暂无{kind}图片，我没有叫醒制作组。')

    versions = [p for p in _children(root, folder / '送审') if re.fullmatch(r'v[1-9][0-9]{0,6}', p.name)]
    chosen = version or (max(versions, key=lambda p: int(p.name[1:])).name if versions else '')
    package = folder / '送审' / chosen
    if chosen:
        try:
            _checked(root, package)
        except FileNotFoundError:
            raise MediaError(f'{ep} 未找到送审版本 {chosen}。') from None
    label = f'{ep} {chosen}' if chosen else f'{ep} 工作稿'
    if studio_review.enabled(studio) and kind != '送审包':
        label += ' · 内部预览，审核状态另查'
    if kind == '封面':
        covers = ([package / '封面.png'] if chosen else
                  _select(root, _images(root, folder / '运营', '封面|cover'), 1))
        if not covers or not covers[0].is_file():
            raise MediaError(f'{label} 暂无封面。')
        _checked(root, covers[0], 48_000_000)
        return Preview(label + ' · 封面', [('image', _sheet(covers))])

    if kind == '送审包' and not chosen:
        if automatic:
            return None
        raise MediaError(f'{ep} 暂无送审版本，稍后可发「看送审包」。')
    origin = (package if chosen else edit) / '成片.mp4'
    if not origin.is_file():
        if automatic:
            return None
        raise MediaError(f'{label} 暂无成片，稍后再试。')
    with tempfile.TemporaryDirectory(prefix='agp-preview-', dir=directory) as tmp:
        stage = Path(tmp)
        movie = _copy(root, origin, stage, 512_000_000)
        if kind == '画面':
            return Preview(label + ' · 成片中段抽帧', [('image', _frame(movie))])
        items, code = [], ''
        if kind == '送审包':
            cover = _copy(root, package / '封面.png', stage, 48_000_000)
            _copy(root, package / '投稿.json', stage, 1_000_000)
            try:
                code, seconds, info = submission(stage)
            except ValueError:
                raise MediaError(f'{label} 送审校验未通过，未发预览，请检查成片、封面和投稿资料。') from None
            if studio_review.enabled(studio):
                ok = studio_review.approved(studio, ep, chosen, code)
                if automatic and not ok:
                    return None
                label += ' · 剧本和成片均已通过复核' if ok else ' · 仅供内部预览，未通过同版复核'
            if automatic and seen((ep, chosen, code)):
                return None
            name = ' '.join(info['标题'].split())[:90]
            name = re.sub(r'[<>@\\\[\]()\x60*_#]', ' ', name)
            label += (f' · {name}\n时长 {seconds:.1f} 秒 · 校验码 {code}\n' + _charge(studio, ep)
                      + '\n仅供审片，未授权投稿。')
            items.append(('image', _sheet([cover])))
        movie_bytes = _video(movie, directory)
        items.append(('video', movie_bytes))
        label += f'\n手机预览约 {len(movie_bytes)/1_000_000:.2f} MB，高清原片留在电脑。'
        return Preview(label, items, (ep, chosen, code) if code else None)
