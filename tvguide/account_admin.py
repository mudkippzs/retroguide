"""Separate loopback-only operator account app; never mounted by the viewer.

The public origin belongs to the separate WARD Tailscale Serve service. Production
requires --operator-login: only Serve's replaced Tailscale-User-Login header on
the direct loopback upstream is trusted. Viewer cookies/roles and alternative
forwarded identity headers never grant operator authority.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import secrets
import socket
import sqlite3
import sys
from urllib.parse import urlsplit

from . import account_file, accounts
from .config import ACCOUNTS_PATH, DB_PATH
from .db import connect, init_db
from .stream.tokens import TOKENS_CSS

STATIC = Path(__file__).parent / "stream" / "static"


def _origin(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password or parsed.path
                or parsed.query or parsed.fragment or parsed.port == 0
                or value != f"{parsed.scheme}://{parsed.netloc}"):
            raise ValueError
        if parsed.scheme == "http" and not ipaddress.ip_address(parsed.hostname).is_loopback:
            raise ValueError
    except ValueError:
        raise accounts.AccountError("Use an exact HTTPS origin (or HTTP loopback origin)") from None
    return parsed


def make_server(*, bind="127.0.0.1", port=0, origin, file=ACCOUNTS_PATH, db_path=DB_PATH,
                operator_login=None):
    if operator_login is not None:
        if accounts._text(operator_login, "operator login", 320) != operator_login:
            raise accounts.AccountError("Invalid operator login")
    if type(port) is not int or not 0 <= port <= 65535:
        raise accounts.AccountError("Invalid account admin listener port")
    try:
        address = ipaddress.ip_address(bind)
        if not address.is_loopback:
            raise ValueError
    except ValueError:
        raise accounts.AccountError("Account admin must bind a numeric loopback address") from None
    public = _origin(origin)

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
        daemon_threads = True

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *_):
            # Do not log request URLs, profile data, PINs, CSRF values or bodies.
            pass

        def parse_request(self):
            if not super().parse_request():
                return False
            # Serve removes client-supplied identity headers and replaces them
            # using the requesting node's user. This assertion is trusted only
            # because this listener is loopback-only, directly behind Serve.
            # Check before dispatch so assets, unknown routes and all methods
            # share the same identity boundary. Local OS users can probe it.
            if (operator_login is not None
                    and self.headers.get_all("Tailscale-User-Login") != [operator_login]):
                self.close_connection = True
                self._send(403, {"error": "Tailscale operator identity required"})
                return False
            return True

        def _send(self, status, data, content_type="application/json"):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; img-src 'self'; base-uri 'none'; "
                "frame-ancestors 'none'; form-action 'self'",
            )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _boundary(self, write=False):
            if self.headers.get_all("Host") != [public.netloc]:
                raise accounts.AccountError("Unexpected account admin Host", 403)
            origins = self.headers.get_all("Origin") or []
            if (origins and origins != [origin]) or (write and origins != [origin]):
                raise accounts.AccountError("Exact same-origin request required", 403)
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                raise accounts.AccountError("Cross-site account admin request denied", 403)
            if write:
                tokens = self.headers.get_all("X-CSRF-Token") or []
                if len(tokens) != 1 or not secrets.compare_digest(
                        tokens[0].encode(), self.server.csrf.encode()):
                    raise accounts.AccountError("Account admin CSRF check failed", 403)
            if self.path not in ("/", "/admin.css", "/admin.js", "/api/config"):
                raise accounts.AccountError("Not found", 404)

        def _connection(self):
            return connect(Path(db_path))

        def do_GET(self):
            try:
                self._boundary()
                if self.path == "/":
                    return self._send(200, (STATIC / "account-admin.html").read_bytes(),
                                      "text/html; charset=utf-8")
                if self.path == "/admin.js":
                    return self._send(200, (STATIC / "account-admin.js").read_bytes(),
                                      "text/javascript; charset=utf-8")
                if self.path == "/admin.css":
                    css = TOKENS_CSS.encode() + (STATIC / "account-admin.css").read_bytes()
                    return self._send(200, css, "text/css; charset=utf-8")
                conn = self._connection()
                try:
                    result = account_file.read(conn, file)
                    result["csrf"] = self.server.csrf
                    result["profiles"] = accounts.list_history_accounts(conn)
                    result["channels"] = [
                        dict(r) for r in conn.execute("SELECT slug,name FROM channels ORDER BY position")
                    ]
                    self._send(200, result)
                finally:
                    conn.close()
            except accounts.AccountError as exc:
                self._send(exc.status, {"error": str(exc)})
            except (OSError, sqlite3.Error):
                self._send(503, {"error": "Local account storage unavailable"})

        def do_POST(self):
            self.close_connection = True
            try:
                self._boundary(write=True)
                if self.path != "/api/config":
                    raise accounts.AccountError("Not found", 404)
                if (self.headers.get_content_type() != "application/json"
                        or self.headers.get("Transfer-Encoding") is not None):
                    raise accounts.AccountError("JSON request body required", 415)
                lengths = self.headers.get_all("Content-Length") or []
                if (len(lengths) != 1 or not lengths[0].isascii()
                        or not lengths[0].isdigit()):
                    raise accounts.AccountError("Content-Length required", 411)
                if len(lengths[0]) > 10:
                    raise accounts.AccountError("Account document too large", 413)
                length = int(lengths[0])
                if not 0 < length <= account_file.MAX_FILE_BYTES:
                    raise accounts.AccountError("Account document too large", 413)
                data = self.rfile.read(length)
                if len(data) != length:
                    raise accounts.AccountError("Incomplete account document")
                document = account_file.decode(data)
                etags = self.headers.get_all("If-Match") or []
                if len(etags) != 1:
                    raise accounts.AccountError("Reload the configuration before saving", 409)
                conn = self._connection()
                try:
                    result = account_file.sync(conn, file, document=document, expected_etag=etags[0])
                    result["csrf"] = self.server.csrf
                    self._send(200, result)
                finally:
                    conn.close()
            except accounts.AccountError as exc:
                self._send(exc.status, {"error": str(exc)})
            except (OSError, sqlite3.Error):
                self._send(503, {"error": "Local account storage unavailable; reload before retrying"})

    server = Server((bind, port), Handler)
    server.csrf = secrets.token_urlsafe(32)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True, help="registered loopback service port")
    parser.add_argument("--origin", required=True, help="exact operator-only Tailscale HTTPS origin")
    parser.add_argument("--file", type=Path, default=ACCOUNTS_PATH)
    parser.add_argument(
        "--operator-login",
        help="exact Tailscale Serve user login; required in production, omitted only for local development",
    )
    args = parser.parse_args(argv)
    try:
        # Validate listener/origin before applying any local data.
        server = make_server(bind=args.bind, port=args.port, origin=args.origin, file=args.file,
                             operator_login=args.operator_login)
        try:
            conn = connect()
            try:
                init_db(conn)
                account_file.sync(conn, args.file)
            finally:
                conn.close()
            print(f"Account admin listening on loopback; public origin {args.origin}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        finally:
            server.server_close()
    except (accounts.AccountError, OSError, sqlite3.Error) as exc:
        message = str(exc) if isinstance(exc, accounts.AccountError) else "Local admin storage/listener unavailable"
        print(f"Error: {message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
