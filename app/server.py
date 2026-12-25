"""크롬 확장 프로그램과 통신하는 로컬 HTTP 서버 (127.0.0.1 전용).

- GET  /ping  : 앱이 켜져 있는지 확인
- POST /add   : 다운로드 추가 (확장 프로그램 Origin에서 온 요청만 허용)
- POST /show  : 이미 켜진 창을 앞으로 가져오기 (앱을 두 번 실행했을 때)
- POST /hello : 확장 프로그램이 살아 있다는 신호 (5분마다). 끊기면 앱이 안내한다
"""
import json
import socket
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from config import APP_NAME, APP_VERSION

MAX_BODY = 1 << 20
EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://")


def _clean(value, limit):
    return str(value or "").replace("\r", " ").replace("\n", " ")[:limit]


class _Handler(BaseHTTPRequestHandler):
    server_version = APP_NAME

    def log_message(self, *args):
        pass

    def _host_ok(self):
        # DNS 리바인딩 공격 방지: Host가 정확히 이 서버 주소일 때만 응답
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _origin(self):
        return self.headers.get("Origin") or ""

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        origin = self._origin()
        if origin.startswith(EXTENSION_ORIGINS):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length <= 0 or length > MAX_BODY:
            return None
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        return obj if isinstance(obj, dict) else None

    def do_OPTIONS(self):
        origin = self._origin()
        if not (self._host_ok() and origin.startswith(EXTENSION_ORIGINS)):
            self._send(403, {"error": "forbidden"})
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._host_ok():
            self._send(403, {"error": "forbidden"})
        elif self.path.split("?")[0] == "/ping":
            self._send(200, {"app": APP_NAME, "version": APP_VERSION})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            self._send(403, {"error": "forbidden"})
            return
        path = self.path.split("?")[0]
        origin = self._origin()

        if path == "/add":
            # 일반 웹페이지가 몰래 다운로드를 추가하지 못하도록 확장 프로그램 Origin만 허용
            if not origin.startswith(EXTENSION_ORIGINS):
                self._send(403, {"error": "forbidden"})
                return
            data = self._read_json()
            if data is None:
                self._send(400, {"error": "bad request"})
                return
            url = _clean(data.get("url"), 8192).strip()
            if not url.lower().startswith(("http://", "https://")):
                self._send(400, {"error": "unsupported url"})
                return
            self.server.on_request({
                "type": "add",
                "url": url,
                "filename": _clean(data.get("filename"), 255).strip(),
                "referrer": _clean(data.get("referrer"), 8192),
                "cookies": _clean(data.get("cookies"), 65536),
                "userAgent": _clean(data.get("userAgent"), 1024),
                "media": bool(data.get("media")),     # 동영상 페이지 주소 (yt-dlp로 받기)
            })
            self._send(200, {"ok": True})

        elif path == "/hello":
            if not origin.startswith(EXTENSION_ORIGINS):
                self._send(403, {"error": "forbidden"})
                return
            data = self._read_json() or {}
            self.server.on_request({"type": "hello", "origin": _clean(origin, 200),
                                    "version": _clean(data.get("version"), 32)})
            self._send(200, {"ok": True, "version": APP_VERSION})

        elif path == "/show":
            # 브라우저가 아닌 프로그램(두 번째 실행된 MyDM)만 보낼 수 있는 요청
            if origin or self.headers.get("X-MyDM-Instance") != "1":
                self._send(403, {"error": "forbidden"})
                return
            self.server.on_request({"type": "show"})
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False     # Windows에서 같은 포트를 두 프로그램이 함께 쓰지 않도록
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class BridgeServer:
    def __init__(self, port, on_request):
        self.port = port
        self.on_request = on_request
        self.httpd = None

    def start(self):
        self.httpd = _Server(("127.0.0.1", self.port), _Handler)
        self.httpd.on_request = self.on_request
        threading.Thread(target=self.httpd.serve_forever, name="bridge", daemon=True).start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
