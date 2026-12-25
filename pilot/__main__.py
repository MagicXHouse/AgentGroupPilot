"""UTF-8 JSON lines over the desktop host's private stdio pipes."""
import json
import sys
import threading

from .engine import Engine

output = threading.Lock()


def emit(event):
    with output:
        try:
            print(json.dumps(event, ensure_ascii=False, separators=(',', ':')), flush=True)
        except BrokenPipeError:
            pass


def main():
    sys.stdin.reconfigure(encoding='utf-8-sig')
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    engine = Engine(sys.argv[1], emit)
    try:
        for line in sys.stdin:
            request = {}
            try:
                request = json.loads(line)
                engine.handle(request)
            except Exception as exc:
                emit(dict(kind='error', target=request.get('window'), message=str(exc)[:600]))
    finally:
        engine.close()


if __name__ == '__main__':
    main()
