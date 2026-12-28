"""Локальный HTTP-сервер приложения «Сигнатура». Python 3.11+."""
import argparse
import copy
import json
import os
import secrets
import threading
import time
import webbrowser
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from agents import (CONTRACT, ROOT, SAMPLE, InputError, ProviderError, Session, advance,
                    demo_author, function_node, router_author)


@dataclass
class Entry:
    session: Session
    touched: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)


sessions = {}
store_lock = threading.Lock()
LIVE_SAMPLE = (ROOT / "examples" / "category_totals.py").read_text(encoding="utf-8").strip()
LIVE_CONTEXT = ("expenses содержит пары из названия категории (str) и суммы в копейках (int). "
                "Возвраты задаются отрицательной суммой. minimum задаётся в целых копейках.")
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


def field_text(data, name, limit, required=True):
    value = data.get(name, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise InputError(f"Проверьте поле {name}. Максимальная длина - {limit} символов.")
    return value.strip("\r\n") if name == "source" else value.strip()


def handle(data):
    sid = data.get("session_id")
    now = time.monotonic()
    with store_lock:
        expired = [k for k, e in sessions.items() if now - e.touched > 3600 and not e.lock.locked()]
        for k in expired:
            del sessions[k]
        entry = sessions.get(sid) if isinstance(sid, str) else None
        if entry:
            entry.touched = now

    def run(session, reply=None):
        if session.mode == "demo":
            advance(session, demo_author, reply)
            return
        key = field_text(data, "key", 1024, False) or os.environ.get("OPENROUTER_API_KEY", "").strip()
        if key and (not key.isascii() or not key.isprintable() or " " in key):
            raise InputError("Проверьте формат API-ключа.")
        advance(session, lambda s, f: router_author(s, f, key), reply)

    if sid is None:
        source = field_text(data, "source", 14000)
        function_node(source)
        mode = data.get("mode")
        if mode not in ("demo", "live"):
            raise InputError("Выберите режим запуска.")
        model = field_text(data, "model", 180, required=mode == "live") if mode == "live" else ""
        session = Session(source, field_text(data, "context", 4000, False), mode, model)
        run(session)
        sid = secrets.token_urlsafe(24)
        with store_lock:
            if len(sessions) >= 150:
                raise InputError("Достигнут предел локальных сеансов. Перезапустите приложение.")
            sessions[sid] = Entry(session)
    else:
        if not entry:
            raise InputError("Сеанс истёк. Начните новый разбор.")
        if not entry.lock.acquire(blocking=False):
            raise InputError("Ответ уже обрабатывается.")
        try:
            if data.get("turn") != len(entry.session.answers) or len(entry.session.answers) >= 16:
                raise InputError("Устаревший ответ или достигнут предел уточнений. Начните новый разбор.")
            session = copy.deepcopy(entry.session)
            run(session, field_text(data, "reply", 4000))
            entry.session, entry.touched = session, time.monotonic()
        finally:
            entry.lock.release()
    return dict(session_id=sid, **asdict(session))


class Handler(BaseHTTPRequestHandler):
    def send_data(self, code, body, mime):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, code, data):
        self.send_data(code, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def local_request(self):
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in allowed or (origin is not None and origin != f"http://{host}"):
            self.send_json(403, {"error": "Доступно только из локального приложения."})
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        path = urlsplit(self.path).path
        if path == "/api/config":
            self.send_json(200, {"sample": SAMPLE, "context": CONTRACT,
                                "live_sample": LIVE_SAMPLE, "live_context": LIVE_CONTEXT,
                                "model": os.getenv("OPENROUTER_MODEL") or DEFAULT_MODEL,
                                "has_key": bool(os.getenv("OPENROUTER_API_KEY", "").strip())})
        elif path in ASSETS:
            filename, mime = ASSETS[path]
            self.send_data(200, (ROOT / "web" / filename).read_bytes(), mime)
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.local_request():
            return
        if self.path != "/api/run":
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if self.headers.get_content_type() != "application/json" or not 0 < size <= 100000:
                raise InputError("Нужен JSON-запрос размером до 100 КБ.")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise InputError("Неверный формат запроса.")
            result = handle(data)
        except (ValueError, RecursionError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) if isinstance(exc, InputError) else "Проверьте содержимое запроса."})
            return
        except ProviderError as exc:
            self.send_json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            return
        self.send_json(200, result)

    def log_message(self, fmt, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="открыть приложение в браузере")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        parser.exit(1, f"Не удалось занять порт {args.port}. Выберите другой через --port. {exc}\n")
    with server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Сигнатура · {url}", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
