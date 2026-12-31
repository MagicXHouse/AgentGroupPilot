"""Budget and lifecycle controls for a single explicitly configured production task."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re

from .coordination import REPLY_MARKER


HELP = """发「制片 做一期视频」先核预算，确认后才派工。
「制片 预算」查账。「制片 调整预算 经费 0.8 Token 50万 形象 10」填任意项，设置的是新上限。
「制片 确认开工」「制片 继续精简」「制片 继续制作」「制片 结束本期」
直接问「制片 现在做到了哪一步？」或发「制片 进度」「制片 停止协作」「制片 待审批」「制片 拍板 你的意见」。
只有按送审单明确批准后才安排投稿。需要分析数据时发「制片 复盘 最近5期」。"""

FIELDS = {'经费': '音视频元', '音视频': '音视频元', '形象': '形象元', 'token': 'Token'}
AMOUNT = re.compile(r'(经费|音视频|形象|token)\s*[=：:]?\s*(\d+(?:\.\d+)?)\s*([元万亿]?)', re.I)


def number(value, tokens=False):
    try:
        d = Decimal(str(value))
        if (not d.is_finite() or d < 0 or d > 2**53 - 1 or
                d != d.quantize(Decimal('1' if tokens else '0.01'))):
            raise ValueError
        return int(d) if tokens else float(d)
    except (InvalidOperation, ValueError, OverflowError):
        raise ValueError('金额请用非负数并精确到分，Token 请用非负整数。') from None


def adjustments(text):
    changes = {}
    while text:
        m = AMOUNT.match(text)
        if not m:
            raise ValueError('格式示例「调整预算 经费 0.8 Token 50万 形象 10」，可只填一项。')
        key, unit = FIELDS[m[1].lower()], m[3]
        token = key == 'Token'
        if key in changes or (unit and (unit == '元') == token):
            raise ValueError('项目重复或单位不匹配。')
        changes[key] = number(Decimal(m[2]) * {'亿': 10**8, '万': 10**4}.get(unit, 1), token)
        text = text[m.end():].lstrip(' \t\n，,、')
    return changes


def read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (ValueError, OSError):
        raise ValueError('请检查制片目录的 ' + path.name + '，未继续制作。') from None


def write(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp.replace(path)


def submission(folder):
    """Hash exactly the video, thumbnail and posting metadata shown for approval."""
    import av
    from PIL import Image
    files = ('成片.mp4', '封面.png', '投稿.json')
    try:
        info = read(folder / files[-1])
        if not all(isinstance(info.get(k), str) and info[k].strip()
                   for k in ('账号', '标题', '简介', '分区', '标签', 'AI标识', '素材授权')):
            raise ValueError('投稿资料不全。')
        with Image.open(folder / files[1]) as cover:
            cover.verify()
        with av.open(str(folder / files[0])) as video:
            if not video.streams.video or not video.streams.audio or not video.duration:
                raise ValueError('缺少音轨、视频轨或时长。')
            duration = video.duration / av.time_base
            if not 0 < duration <= 120:
                raise ValueError('成片时长必须大于 0 且不超过 120 秒。')
        digest = hashlib.sha256()
        for name in files:
            part = hashlib.sha256()
            with (folder / name).open('rb') as source:
                for block in iter(lambda: source.read(1024 * 1024), b''):
                    part.update(block)
            digest.update(part.digest())
        return digest.hexdigest()[:16], duration, info
    except (OSError, AttributeError, TypeError) as exc:
        raise ValueError('送审文件缺失或无法读取，未批准。') from exc


class Studio:
    """Called under Engine.lock. Writable production files never carry user approvals."""
    def __init__(self, config):
        self.root = Path(config['root'])
        self.work = self.root / '制作'
        self.path = self.root / '制片状态.json'
        self.s = read(self.path)
        self.defaults = read(self.root / '预算.json')
        try:
            self.ratio = float(self.defaults['预警比例'])
            caps = self.s.get('上限') or self.defaults
            self.limits = {k: number(caps[k], k == 'Token') for k in ('形象元', '音视频元', 'Token')}
            if not 0 < self.ratio <= 1:
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError('请核对预算文件的三项上限和预警比例，比例应大于 0 且不超过 1。') from None
        self.ep = self.s.get('期号', '')
        self.phase = self.s['状态']
        self.spent = self.expenses()

    def expenses(self):
        # Latest entry for an order replaces its prior reservation. Never count both.
        rows = {}
        try:
            for line in (self.work / '费用.jsonl').read_text(encoding='utf-8-sig').splitlines():
                if not line.strip():
                    continue
                item = json.loads(line)
                code, ep, kind = item['编号'], item['期号'], item['项目']
                if not code or not ep or kind not in ('音视频元', '形象元'):
                    raise ValueError
                rows[ep, kind, code] = number(item['金额'])
        except (KeyError, OSError, ValueError, TypeError):
            raise ValueError('费用记录有误，请先核对 制作/费用.jsonl。') from None
        used = {'Token': self.s.get('已用Token', 0), '音视频元': 0, '形象元': 0}
        for (ep, kind, _), amount in rows.items():
            if kind == '形象元' or ep == self.ep:
                used[kind] = round(used[kind] + amount, 2)
        return used

    def save(self, event=None):
        self.s.update(状态=self.phase, 期号=self.ep, 上限=self.limits)
        if event:
            self.s.setdefault('记录', []).append(dict(时间=datetime.now().isoformat(timespec='seconds'),
                                                   操作=event, 上限=self.limits.copy()))
        write(self.path, self.s)

    def summary(self):
        parts = [f'{self.ep or "下期建议"} · {self.phase}（已用含预留 / 上限，{self.ratio:.0%} 预警）']
        for k, label in [('音视频元', '本期音视频'), ('形象元', '初始形象累计'), ('Token', '本期 Token')]:
            a, b = self.spent[k], self.limits[k]
            unit = '' if k == 'Token' else '元'
            parts.append(f'{label} {a:,} / {b:,}{unit}，余 {round(b-a, 2):,}{unit}')
        if self.s.get('计量缺失'):
            parts.append('部分轮次未返回 Token 用量，实际用量可能更高。')
        return '\n'.join(parts)

    def warnings(self):
        reasons = []
        for k, used in self.spent.items():
            limit = self.limits[k]
            if k == '形象元' and used <= self.s.get('期初形象已用', 0) and used <= limit:
                continue  # Reusing a paid asset in later episodes doesn't incur a new cost.
            if used and used >= limit * self.ratio and used >= self.s.get('下次提醒', {}).get(k, 0):
                reasons.append(k)
        if self.s.get('计量缺失') and not self.s.get('知悉缺失'):
            reasons.append('计量缺失')
        return reasons

    def pause(self):
        if self.phase == '制作中' and self.warnings():
            self.phase = '预算待决定'
            self.save('预警')
        if self.phase == '预算待决定':
            if not self.warnings():
                return self.summary() + '\n已解除预警。发「制片 继续制作」恢复派工。\n' + REPLY_MARKER
            return (self.summary() + '\n已暂停新派工。可发「制片 调整预算 经费 新上限 Token 新上限」后发'
                    '「制片 继续制作」，或「制片 继续精简」改用现有素材、减少镜头和返工。'
                    '只须填写要改的项，Token 用尽须先调高。\n' + REPLY_MARKER)

    def command(self, text):
        """Return a local reply, or None for an explicit model request."""
        text = text.strip()
        if text in ('帮助', '菜单', '/help'):
            return HELP
        if text in ('预算', '查看预算', '余额', '查看余额'):
            return self.summary()
        change = re.fullmatch(r'(调整预算|预算|确认开工)(?:[\s，,：:]+(.*))?', text, re.S)
        if self.phase in ('制作中', '预算待决定') and (
                text in ('做一期视频', '做一期', '开始制作', '开工') or change and change[1] == '确认开工'):
            hint = ('请先处理预算预警。' if self.phase == '预算待决定' else
                    '如果上次开工失败，请发「制片 继续制作」恢复本期。')
            return f'{self.ep} 已确认过开工，本期尚未结束。这条消息没有派工，也没有改预算。' + hint + '\n' + self.summary()
        if text in ('做一期视频', '做一期', '开始制作', '开工'):
            if self.phase not in ('待开工', '待确认'):
                return self.summary() + '\n本期尚未结束，不会重复开工。'
            if self.phase == '待开工':
                self.s['序号'] += 1
                self.ep = 'EP%03d' % self.s['序号']
                self.phase = '待确认'
                self.save('拟定预算')
            return self.summary() + '\n先核对预算。可发「制片 调整预算 经费 0.8 Token 50万」改上限。发「制片 确认开工」才制作，不含支付或发布授权。'
        if change:
            start = change[1] == '确认开工'
            if start and self.phase != '待确认':
                return self.summary() + '\n请先发「制片 做一期视频」核对预算，同一期只开工一次。'
            values = adjustments((change[2] or '').strip())
            if not start and not values:
                return self.summary()
            self.limits.update(values)
            for k in values:
                self.s.get('下次提醒', {}).pop(k, None)
            if not start or not self.limits['Token']:
                self.save('调整上限')
                hint = '当前 Token 为零，开工前请调高。' if not self.limits['Token'] else ''
                if self.phase == '待确认' and not hint:
                    hint = '核对后发「制片 确认开工」。'
                return self.pause() or self.summary() + '\n只更新上限，未派工。' + hint
            folder = self.work / '分期' / self.ep
            for part in ('导演', '编剧', '视觉', '后期', '运营', '送审'):
                (folder / part).mkdir(parents=True, exist_ok=True)
            self.phase = '制作中'
            self.s['期初形象已用'] = self.spent['形象元']
            self.save('确认开工')
            return self.pause()
        if text in ('继续制作', '继续精简'):
            if self.phase not in ('制作中', '预算待决定'):
                return '请先核对本期预算并确认开工。'
            if self.spent['Token'] >= self.limits['Token']:
                return '本期 Token 已用尽，请先调整上限。'
            if text == '继续精简':
                self.s['精简'] = True
                self.s['下次提醒'] = {k: self.limits[k] if v < self.limits[k] else v + 0.01
                                  for k, v in self.spent.items() if v >= self.limits[k] * self.ratio}
                self.s['知悉缺失'] = True
            self.phase = '制作中'
            self.save(text)
            return self.pause()
        if text == '结束本期':
            if self.phase == '待开工':
                return '当前没有在制期次。'
            self.phase = '已结束'
            self.save('结束本期')
            write(self.root / '账本' / (self.ep + '.json'), dict(self.s, 已用=self.spent))
            write(self.path, {'序号': self.s['序号'], '状态': '待开工'})
            return self.ep + ' 已归档。不会自动复盘或制作下一期。'
        return None

    def meter(self, delta, missing=False):
        if self.phase not in ('制作中', '预算待决定'):
            return
        self.spent['Token'] += delta
        self.s['已用Token'] = self.spent['Token']
        if missing:
            self.s['计量缺失'] = True
            self.s['知悉缺失'] = False
        self.save()

    def approval(self, text):
        match = re.fullmatch(r'批准发布 (EP[0-9]+) (v[1-9][0-9]*) ([a-f0-9]{16})', text)
        if not match or match[1] != self.ep or self.phase != '制作中':
            raise ValueError('请核对送审单的本期期号、版本和校验码。未授权投稿。')
        folder = self.work / '分期' / self.ep / '送审' / match[2]
        code, seconds, info = submission(folder)
        from . import studio_review
        if studio_review.enabled(self) and not studio_review.approved(self, self.ep, match[2], code):
            raise ValueError('同版剧本或成片未通过逻辑评委复核，未授权投稿。')
        if info['账号'].strip() == '待确认':
            raise ValueError('请先确认目标账号，重新生成送审单。')
        if code != match[3] or code in self.s.get('已批版本', []):
            raise ValueError('送审内容已变化或已批准过此版本。不会重复投稿。')
        self.s.setdefault('已批版本', []).append(code)
        self.save(text)
        return f'仅本轮可交运营按送审单向 B 站账号「{info["账号"]}」投稿一次。{text}。时长 {seconds:.2f} 秒。'
