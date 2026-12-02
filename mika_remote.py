#!/usr/bin/env python3
"""
Mika Remote - control Mika on a dedicated Android phone from your other
phone or tablet over home Wi-Fi.

Runs in Termux on the worker phone (e.g. the S20 FE). It talks to Mika's
built-in MCP server (default http://127.0.0.1:8765/mcp) and serves a small,
PIN-protected web page you open on your S26 or tablet.

Standard library only. Python 3.9+.

Security model:
  - Only answers devices on private home-network addresses.
  - Every request needs a PIN-based session.
  - Never forward this port on your router or expose it to the internet.
"""

import hmac
import ipaddress
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
VERSION = "0.1.0"


# ---------------------------------------------------------------- config ---

def load_env_file(path: Path) -> None:
    """Load KEY=VALUE lines from a .env file into os.environ (no overrides)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env_file(HERE / ".env")

MIKA_URL = os.environ.get("MIKA_URL", "http://127.0.0.1:8765/mcp")
MIKA_TOKEN = os.environ.get("MIKA_TOKEN", "")
REMOTE_PIN = os.environ.get("REMOTE_PIN", "")
HOST = os.environ.get("REMOTE_HOST", "0.0.0.0")
PORT = int(os.environ.get("REMOTE_PORT", "8080"))
SESSION_HOURS = float(os.environ.get("SESSION_HOURS", "12"))


# ------------------------------------------------------------ MCP client ---

class MikaError(Exception):
    pass


class MikaClient:
    """Minimal MCP client over Streamable HTTP (JSON-RPC 2.0)."""

    PROTOCOL_VERSION = "2025-06-18"

    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token
        self.session_id = None
        self._next_id = 1
        self._lock = threading.Lock()
        self.tools = {}

    # -- transport --
    def _post(self, payload: dict, expect_reply: bool = True):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.PROTOCOL_VERSION,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(
            self.url, data=json.dumps(payload).encode("utf-8"),
            headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self.session_id = sid
                body = resp.read().decode("utf-8", errors="replace")
                ctype = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise MikaError("Mika rejected the token (401). Check MIKA_TOKEN.")
            if e.code == 404 and self.session_id:
                # Session expired: caller may re-initialize.
                self.session_id = None
                raise MikaError("session-expired")
            raise MikaError(f"Mika returned HTTP {e.code}.")
        except urllib.error.URLError as e:
            raise MikaError(f"Can't reach Mika at {self.url} ({e.reason}). "
                            "Is Mika open and its computer access turned on?")
        if not expect_reply:
            return None
        return self._parse(body, ctype, payload.get("id"))

    @staticmethod
    def _parse(body: str, ctype: str, want_id):
        messages = []
        if "text/event-stream" in ctype:
            data_lines = []
            for line in body.splitlines():
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
                elif line.strip() == "" and data_lines:
                    messages.append("\n".join(data_lines))
                    data_lines = []
            if data_lines:
                messages.append("\n".join(data_lines))
        elif body.strip():
            messages.append(body)
        for raw in messages:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            for m in (msg if isinstance(msg, list) else [msg]):
                if m.get("id") == want_id:
                    if "error" in m:
                        err = m["error"]
                        raise MikaError(err.get("message", "Mika reported an error."))
                    return m.get("result", {})
        raise MikaError("No reply from Mika.")

    def _rpc(self, method: str, params: dict = None):
        rid = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        return self._post(payload)

    # -- protocol --
    def connect(self):
        with self._lock:
            self.session_id = None
            self._rpc("initialize", {
                "protocolVersion": self.PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mika-remote", "version": VERSION},
            })
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"},
                       expect_reply=False)
            result = self._rpc("tools/list", {})
            self.tools = {t["name"]: t for t in result.get("tools", [])}
            return list(self.tools)

    def call(self, name: str, arguments: dict):
        for attempt in range(2):
            try:
                if not self.tools:
                    self.connect()
                with self._lock:
                    result = self._rpc("tools/call",
                                       {"name": name, "arguments": arguments})
                return self._tool_result(result)
            except MikaError as e:
                if str(e) == "session-expired" and attempt == 0:
                    self.tools = {}
                    continue
                raise

    @staticmethod
    def _tool_result(result: dict):
        """Turn an MCP tool result into plain data for the web page."""
        if result.get("structuredContent") is not None:
            data = result["structuredContent"]
        else:
            texts = [c.get("text", "") for c in result.get("content", [])
                     if c.get("type") == "text"]
            joined = "\n".join(texts)
            try:
                data = json.loads(joined)
            except (json.JSONDecodeError, ValueError):
                data = joined
        if result.get("isError"):
            raise MikaError(data if isinstance(data, str) else json.dumps(data))
        return data

    # -- argument helpers: Mika's tool schemas decide the field names --
    def arg_name(self, tool: str, hints: list, fallback: str) -> str:
        schema = self.tools.get(tool, {}).get("inputSchema", {}) or {}
        props = list((schema.get("properties") or {}).keys())
        required = schema.get("required") or []
        for hint in hints:
            for p in props:
                if p.lower() == hint:
                    return p
        for hint in hints:
            for p in props:
                if hint in p.lower():
                    return p
        if len(required) == 1:
            return required[0]
        if len(props) == 1:
            return props[0]
        return fallback


mika = MikaClient(MIKA_URL, MIKA_TOKEN)


# -------------------------------------------------------------- sessions ---

_sessions = {}           # token -> expiry timestamp
_failed = {}             # ip -> (count, first_failure_time)
_sess_lock = threading.Lock()


def new_session() -> str:
    token = secrets.token_urlsafe(32)
    with _sess_lock:
        _sessions[token] = time.time() + SESSION_HOURS * 3600
    return token


def valid_session(token: str) -> bool:
    if not token:
        return False
    with _sess_lock:
        exp = _sessions.get(token)
        if exp and exp > time.time():
            return True
        _sessions.pop(token, None)
    return False


def too_many_failures(ip: str) -> bool:
    count, first = _failed.get(ip, (0, 0))
    if time.time() - first > 900:      # reset after 15 minutes
        _failed.pop(ip, None)
        return False
    return count >= 5


def record_failure(ip: str) -> None:
    count, first = _failed.get(ip, (0, time.time()))
    _failed[ip] = (count + 1, first)


def is_private(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback


# ---------------------------------------------------------------- server ---

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "MikaRemote/" + VERSION

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.address_string(), fmt % args))

    # -- helpers --
    def _send(self, code: int, body, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _session_token(self) -> str:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return cookie["mr_session"].value if "mr_session" in cookie else ""

    def _authed(self) -> bool:
        return valid_session(self._session_token())

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 64_000:
            return {}
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}

    def _guard(self) -> bool:
        if not is_private(self.client_address[0]):
            self._send(403, {"error": "Home network only."})
            return False
        return True

    # -- routes --
    def do_GET(self):
        if not self._guard():
            return
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            if not self._authed():
                return self._send(401, {"error": "Log in first."})
            try:
                names = mika.connect()
                return self._send(200, {"connected": True, "tools": names})
            except MikaError as e:
                return self._send(200, {"connected": False, "error": str(e)})
        if path == "/api/tasks":
            if not self._authed():
                return self._send(401, {"error": "Log in first."})
            return self._tool("mika_list_tasks", {})
        if path == "/api/tools":
            if not self._authed():
                return self._send(401, {"error": "Log in first."})
            try:
                if not mika.tools:
                    mika.connect()
                return self._send(200, {"tools": list(mika.tools.values())})
            except MikaError as e:
                return self._send(502, {"error": str(e)})
        # static files
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (STATIC / name).resolve()
        if STATIC.resolve() not in target.parents or not target.is_file():
            return self._send(404, {"error": "Not found"})
        ctype = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype)

    def do_POST(self):
        if not self._guard():
            return
        path = self.path.split("?", 1)[0]
        ip = self.client_address[0]
        body = self._body()

        if path == "/api/login":
            if too_many_failures(ip):
                return self._send(429, {"error": "Too many tries. Wait 15 minutes."})
            pin = str(body.get("pin", ""))
            if REMOTE_PIN and hmac.compare_digest(pin, REMOTE_PIN):
                _failed.pop(ip, None)
                token = new_session()
                cookie = (f"mr_session={token}; HttpOnly; SameSite=Strict; Path=/; "
                          f"Max-Age={int(SESSION_HOURS * 3600)}")
                return self._send(200, {"ok": True}, headers={"Set-Cookie": cookie})
            record_failure(ip)
            time.sleep(1)
            return self._send(401, {"error": "Wrong PIN."})

        if path == "/api/logout":
            with _sess_lock:
                _sessions.pop(self._session_token(), None)
            return self._send(200, {"ok": True}, headers={
                "Set-Cookie": "mr_session=; Max-Age=0; Path=/; SameSite=Strict"})

        if not self._authed():
            return self._send(401, {"error": "Log in first."})

        # Same-origin check: blocks other websites from posting here.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and origin.split("://", 1)[-1] != host:
            return self._send(403, {"error": "Bad origin."})

        if path == "/api/run":
            text = str(body.get("task", "")).strip()
            if not text:
                return self._send(400, {"error": "Type a task first."})
            arg = mika.arg_name("mika_run_task", ["task", "prompt", "instruction", "goal", "text"], "task")
            return self._tool("mika_run_task", {arg: text})
        if path == "/api/task-status":
            return self._id_tool("mika_task_status", body)
        if path == "/api/cancel":
            return self._id_tool("mika_cancel_task", body)
        if path == "/api/answer":
            args = self._id_args("mika_answer", body)
            ans = mika.arg_name("mika_answer", ["answer", "reply", "response", "text", "message"], "answer")
            args[ans] = str(body.get("answer", ""))
            return self._tool("mika_answer", args)
        if path == "/api/call":
            # Advanced: call any Mika tool with raw JSON arguments.
            name = str(body.get("name", ""))
            args = body.get("arguments") or {}
            if name not in mika.tools or not isinstance(args, dict):
                return self._send(400, {"error": "Unknown tool or bad arguments."})
            return self._tool(name, args)
        return self._send(404, {"error": "Not found"})

    def _id_args(self, tool: str, body: dict) -> dict:
        if not mika.tools:
            mika.connect()
        arg = mika.arg_name(tool, ["task_id", "taskid", "id"], "task_id")
        return {arg: str(body.get("id", ""))}

    def _id_tool(self, tool: str, body: dict):
        try:
            return self._tool(tool, self._id_args(tool, body))
        except MikaError as e:
            return self._send(502, {"error": str(e)})

    def _tool(self, name: str, args: dict):
        try:
            return self._send(200, {"result": mika.call(name, args)})
        except MikaError as e:
            return self._send(502, {"error": str(e)})


def local_ips():
    import socket
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(ips)


def main():
    if not REMOTE_PIN or len(REMOTE_PIN) < 6:
        sys.exit("Set REMOTE_PIN (at least 6 characters) in .env before starting.")
    if not MIKA_TOKEN:
        print("Warning: MIKA_TOKEN is empty. Mika will probably reject requests.")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Mika Remote {VERSION} running.")
    for ip in local_ips():
        print(f"  Open on your S26 or tablet (same Wi-Fi): http://{ip}:{PORT}")
    print("  Home Wi-Fi only. Never forward this port on your router.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
