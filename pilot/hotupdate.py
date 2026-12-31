"""Manual, in-process updates of trusted application sources, isolated per flow.

No file names, paths or code come from the UI. Never reload a module in place:
an old worker (including its imports) must keep the version it started with.
"""
from dataclasses import dataclass
from hashlib import sha256
import inspect
from pathlib import Path
import sys
import threading
import time
from types import ModuleType
import uuid

from . import codex_path, handoff, wecom, wecom_wire, workflow

ROOT = Path(__file__).resolve().parent
# Dependency order for the private package. These modules have no startup work.
GROUPS = {
    'flow': ('models', 'references', 'recovery', 'runtimes', 'coordination', 'rejoin',
             'studio', 'studio_review', 'handoff', 'workflow'),
    'wecom': ('wecom_reports', 'wecom_text', 'wecom_media', 'wecom'),
    'desk': ('liaison', 'foreman'),
}
ORDER = (*GROUPS['flow'][:-1], *GROUPS['wecom'][:-1], *GROUPS['desk'], 'wecom', 'workflow')
HOST = ('__main__', 'engine', 'hotupdate', 'account', 'codex_path', 'wecom_wire', 'studio_install')
BASE = sys.modules[__package__]


def sources(names):
    snapshot = {}
    for name in names:
        path = ROOT / (name + '.py')
        if path.resolve() != path or not path.is_file():
            raise ValueError(f'{name}.py 缺失或不在程序目录内。')
        snapshot[name] = path.read_bytes()
    return snapshot


def digest(files):
    h = sha256()
    for name in sorted(files):
        h.update(name.encode('ascii') + b'\0' + sha256(files[name]).digest())
    return h.hexdigest()


@dataclass
class Version:
    files: dict
    modules: ModuleType

    @property
    def code(self):
        return digest(self.files)

    def release(self):
        if self.modules is BASE:
            return
        root = self.modules.__name__
        for name in (*ORDER, 'wecom_wire', 'codex_path'):
            sys.modules.pop(root + '.' + name, None)
        sys.modules.pop(root, None)


def preview_token(files, groups):
    # Rebinding the bot between inspection and "all" must not widen the file set.
    return digest({name:files[name] for group in groups for name in GROUPS[group]})


def validate(pkg):
    """Check host entry points and a pure text round trip. No DB, sockets, or model calls."""
    for old, new, names in (
        (workflow.Workflow, pkg.workflow.Workflow,
         ('__init__','start','_retry_request','_takeover','_control_retry','prepare_handoff_turn')),
        (handoff.Handoff, pkg.handoff.Handoff, ('__init__','run','covers','snapshot','cancel')),
        (wecom.WeCom, pkg.wecom.WeCom,
         ('__init__','receive','dispatch','status','configure','bound_team','snapshot','close','finished')),
        (BASE.foreman.Office, pkg.foreman.Office, ('__init__','incoming','finished','reset','confirm','dialogue')),
        (BASE.foreman, pkg.foreman, ('prompt','decode','enabled','notes')),
        (BASE.runtimes,pkg.runtimes,('run',)),
    ):
        for name in names:
            before, after = getattr(old,name), getattr(new,name)
            if not callable(after) or inspect.signature(before) != inspect.signature(after):
                raise ValueError(f'{name} 接口与当前宿主不兼容，需要重启。')
    if pkg.workflow.BUDGET != workflow.BUDGET or pkg.runtimes.GLOBAL_ACCESS != BASE.runtimes.GLOBAL_ACCESS:
        raise ValueError('协作轮数或权限定义已改变，需要重启。')
    # The live socket must not be recreated, so a new constructor that expects
    # different state requires a full application start.
    before, after = wecom.WeCom.__init__.__code__, pkg.wecom.WeCom.__init__.__code__
    if any(getattr(before, field) != getattr(after, field) for field in ('co_code','co_names','co_consts')):
        raise ValueError('企微初始化逻辑已改变，需要重启应用。')
    test = '只读检查🙂'
    if pkg.wecom_text.message_parts(test) != [test]:
        raise ValueError('企微短消息自检失败。')
    long_text = test * 450
    chunks = pkg.wecom_text.message_parts(long_text)
    if not chunks or ''.join(part.partition('\n')[2] for part in chunks) != long_text:
        raise ValueError('企微长消息分段自检失败。')


def load(files):
    """Compile a complete immutable snapshot under a unique relative-import namespace."""
    name = __package__ + '._live_' + uuid.uuid4().hex
    package = ModuleType(name)
    package.__package__ = name
    package.__path__ = []  # no path search or accidental imports from newer disk files
    candidate = Version(files, package)
    sys.modules[name] = package
    try:
        for shared in (wecom_wire, codex_path):
            short = shared.__name__.rsplit('.',1)[1]
            setattr(package, short, shared)
            sys.modules[name + '.' + short] = shared
        for short in ORDER:
            path = str(ROOT / (short + '.py'))
            module = ModuleType(name + '.' + short)
            module.__package__, module.__file__ = name, path
            sys.modules[module.__name__] = module
            setattr(package,short,module)
            # Never consult a stale bytecode cache, including same-size edits in one second.
            exec(compile(files[short], path, 'exec', dont_inherit=True), module.__dict__)
        validate(package)
        return candidate
    except BaseException as exc:
        candidate.release()
        if isinstance(exc,SyntaxError):
            raise ValueError(f'{short}.py 第 {exc.lineno} 行语法检查失败。') from None
        if isinstance(exc,ValueError) and short == ORDER[-1]:
            raise
        raise ValueError(f'{short}.py 加载失败（{type(exc).__name__}）。') from None


class Updates:
    def __init__(self):
        self.base = Version(sources(ORDER),BASE)
        self.host = sources(HOST)
        self.current = {}
        self.previous = {}
        self.mutex = threading.Lock()

    def modules(self,key):
        return self.current.get(key,self.base).modules

    def close(self):
        for version in [*self.current.values(),*self.previous.values()]:
            version.release()
        self.current.clear()
        self.previous.clear()

    def forget(self,engine,key):
        if not engine.wecom.config and type(engine.wecom) is self.modules(key).wecom.WeCom:
            self._route(engine,BASE)
        for versions in (self.current,self.previous):
            version = versions.pop(key,None)
            if version:
                version.release()

    @staticmethod
    def _route(engine,pkg):
        """Switch just the router. Its constructor would open a second connection."""
        old = engine.wecom
        if type(old) is pkg.wecom.WeCom:
            return
        new = object.__new__(pkg.wecom.WeCom)
        vars(new).update(vars(old))
        new.office = pkg.foreman.Office(new)
        if new.config.get('flow'):
            new.bound_team()
        if new.link:
            new.link.split_text = pkg.wecom_text.message_parts
        engine.wecom = new

    def bind(self,engine,key):
        if not engine.wecom.config:
            self._route(engine,self.modules(key))

    @staticmethod
    def _target(engine,key):
        board = engine.board or {}
        flow = next((f for f in board.get('flows',[]) if f['key']==key),None)
        if not flow or board.get('work')!=key:
            raise ValueError('当前工作流已切换，请重新检查。')
        return flow

    @staticmethod
    def _groups(engine,flow):
        groups = ['flow']
        if engine.wecom.config.get('flow') == flow['key']:
            if BASE.foreman.enabled(flow):
                groups.append('desk')
            groups.append('wecom')
        return groups

    @staticmethod
    def _blocked(engine,key):
        if any(c.flow==key for c in engine.active.values()) or engine.flow_modes.get(key)=='stopping':
            return '该工作流仍有协作（含暂停、等回传或重试）。请等本工作流空闲再更新。'
        if any(h.flow==key for h in engine.handoffs.values()):
            return '该工作流正在交接，请等交接完成。'
        w = engine.wecom
        if w.config.get('flow')==key:
            if w.previews or w.preview_worker or w.office.queue or w.interpreting:
                return '联络台仍有待处理消息或预览，请等它处理完。'
            if any(time.monotonic()-created <= 600 for created,_ in w.office.offers.values()):
                return '狗腿子还在等你确认，请先处理或等确认过期。'
        return ''


    def handle(self,engine,request):
        if request.get('window')!='main':
            raise ValueError('热更新仅在主画布可用。')
        key = request.get('flow')
        packet = dict(kind='hotUpdate',target='main',flow=key)
        with self.mutex:
            try:
                packet.update(self._handle(engine,key,request))
            except Exception as exc:
                packet.update(error=str(exc) if isinstance(exc,ValueError) else '检查或加载失败，请核对程序文件。')
        engine.emit(packet)

    def _handle(self,engine,key,request):
        action = request.get('action')
        with engine.lock:
            flow = self._target(engine,key)
            groups = self._groups(engine,flow)
            old = self.current.get(key,self.base)
            prior = self.previous.get(key)
            busy = self._blocked(engine,key)
            revision = engine.rev
        if action=='inspect':
            disk = sources(ORDER)
            host = sources(HOST)
            changes = {}
            for group in groups:
                names = GROUPS[group]
                files = [n+'.py' for n in names if old.files[n]!=disk[n]]
                if files:
                    changes[group] = files
            return dict(version=old.code[:10], prior=prior.code[:10] if prior else '',
                        changes=changes, groups=groups, busy=busy, token=preview_token(disk,groups),rev=revision,
                        restart=[n+'.py' for n in HOST if self.host[n]!=host[n]])
        if busy:
            raise ValueError(busy)
        if request.get('rev')!=revision or request.get('version')!=old.code[:10]:
            raise ValueError('配置或运行版本已改变，请重新检查。')
        if action=='undo' and prior:
            candidate = prior
        elif action=='apply':
            group = request.get('group')
            if group not in [*groups,'all']:
                raise ValueError('不支持这个更新范围。')
            disk = sources(ORDER)
            if request.get('token')!=preview_token(disk,groups):
                raise ValueError('检查后文件又有变化，请重新检查。')
            names = [n for g in groups if group in (g,'all') for n in GROUPS[g]]
            files = dict(old.files,**{name:disk[name] for name in names})
            if files==old.files:
                raise ValueError('该范围没有需要加载的改动。')
            candidate = load(files)
        else:
            raise ValueError('该操作不可用，请重新检查。')
        try:
            # The expensive work above holds no engine lock. Recheck every guard before commit.
            if action=='apply' and sources(names)!={n:files[n] for n in names}:
                raise ValueError('加载时文件又有变化，请重新检查。')
            with engine.lock:
                current = self._target(engine,key)
                if (engine.rev!=revision or groups!=self._groups(engine,current)
                        or engine.account_stop.is_set() or old is not self.current.get(key,self.base)):
                    raise ValueError('工作流或绑定已改变，请重新检查。')
                busy = self._blocked(engine,key)
                if busy:
                    raise ValueError(busy)
                if 'wecom' in groups:
                    self._route(engine,candidate.modules)
                self.current[key] = candidate
                if action=='apply':
                    self.previous[key] = old
                else:
                    del self.previous[key]
        except BaseException:
            if action=='apply':
                candidate.release()
            raise
        retired = prior if action=='apply' else old
        if retired:
            retired.release()
        return dict(applied=action, version=candidate.code[:10], rev=revision,
                    prior=old.code[:10] if action=='apply' else '')
