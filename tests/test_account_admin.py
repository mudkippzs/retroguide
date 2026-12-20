"""The operator app is separate, exact-origin, revisioned and loopback-only."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import configparser
import http.client
import json
from pathlib import Path
import shlex
import threading

import pytest

from tvguide import account_admin as admin, account_file as af, accounts
from test_account_file import local, profile  # noqa: F401 - shared isolated fixture
from test_accounts import _open

ORIGIN = "https://operator.retroguide.test"
HOST = "operator.retroguide.test"
OPERATOR_LOGIN = "mudkippzs@gmail.com"


@pytest.fixture
def operator(local):  # noqa: F811
    conn, path, db = local
    af.sync(conn, path)
    server = admin.make_server(origin=ORIGIN, file=path, db_path=db)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, conn, path, db
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.fixture
def protected_operator(local):  # noqa: F811
    conn, path, db = local
    af.sync(conn, path)
    server = admin.make_server(
        origin=ORIGIN, file=path, db_path=db, operator_login=OPERATOR_LOGIN,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, conn, path, db
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def request(server, path="/api/config", body=None, headers=None, method=None):
    client = http.client.HTTPConnection(*server.server_address, timeout=10)
    default = {"Host": HOST}
    if body is not None:
        default["Content-Type"] = "application/json"
    default.update(headers or {})
    payload = json.dumps(body).encode() if body is not None else None
    try:
        client.request(method or ("POST" if body is not None else "GET"), path,
                       body=payload, headers=default)
        response = client.getresponse()
        data = response.read()
        return response.status, data, dict(response.getheaders())
    finally:
        client.close()


def state(server):
    status, data, _ = request(server)
    assert status == 200
    return json.loads(data)


def save(server, current, value=None, headers=None):
    return request(server, body=current["document"] if value is None else value, headers={
        "Origin": ORIGIN, "X-CSRF-Token": current["csrf"], "If-Match": current["etag"],
        **(headers or {}),
    })


@pytest.mark.parametrize("bind", ["0.0.0.0", "10.53.1.90", "::", "localhost", "attacker.test"])
def test_nonlocal_and_hostname_listener_rejected(bind):
    with pytest.raises(accounts.AccountError, match="loopback"):
        admin.make_server(bind=bind, origin=ORIGIN)


@pytest.mark.parametrize("origin", [
    "https://operator.test/", "https://operator.test/path", "https://operator.test?q=1",
    "https://operator.test#fragment", "https://user:pass@operator.test", "null",
    "http://operator.test", "https://operator.test:99999", "https://operator.test:0",
    "https://operator.test\n", "http://10.53.1.90",
])
def test_origin_must_be_exact_and_http_only_for_loopback(origin):
    with pytest.raises(accounts.AccountError):
        admin.make_server(origin=origin)


def test_loopback_http_is_supported_for_local_operation():
    server = admin.make_server(origin="http://127.0.0.1:12345")
    server.server_close()


@pytest.mark.parametrize("port", [-1, 65536, True])
def test_invalid_listener_port_is_rejected(port):
    with pytest.raises(accounts.AccountError, match="port"):
        admin.make_server(port=port, origin=ORIGIN)


@pytest.mark.parametrize("login", ["", " ", " name", "name ", "name\nvalue", 123, False])
def test_invalid_configured_operator_login_rejected(login):
    with pytest.raises(accounts.AccountError, match="operator login"):
        admin.make_server(origin=ORIGIN, operator_login=login)


@pytest.mark.parametrize("path", ["/", "/admin.css", "/admin.js", "/api/config", "/unknown"])
@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"])
def test_operator_identity_required_before_every_route_and_method(
        protected_operator, path, method, monkeypatch):
    server, _, file, _ = protected_operator
    before = file.read_bytes()
    monkeypatch.setattr(admin, "connect", lambda *_: pytest.fail("Unauthorized storage access"))
    status, data, headers = request(server, path, method=method)
    assert status == 403
    assert b"0123" not in data
    assert headers["Cache-Control"] == "no-store"
    assert file.read_bytes() == before


@pytest.mark.parametrize("headers", [
    {"Tailscale-User-Login": ""},
    {"Tailscale-User-Login": "family@example.test"},
    {"Tailscale-User-Login": "Mudkippzs@gmail.com"},
    {"Tailscale-User-Login": OPERATOR_LOGIN + ", " + OPERATOR_LOGIN},
    {"X-Forwarded-User": OPERATOR_LOGIN, "X-Forwarded-Email": OPERATOR_LOGIN},
    {"X-Auth-Request-Email": OPERATOR_LOGIN, "Remote-User": OPERATOR_LOGIN},
    {"Tailscale-User-Name": OPERATOR_LOGIN},
    {"Tailscale-User-Login": "family@example.test", "X-Forwarded-User": OPERATOR_LOGIN,
     "X-Forwarded-Host": HOST},
])
def test_missing_tagged_or_unapproved_identity_cannot_use_alternative_headers(
        protected_operator, headers):
    assert request(protected_operator[0], headers=headers)[0] == 403


@pytest.mark.parametrize("second", [OPERATOR_LOGIN, "family@example.test"])
def test_duplicate_serve_identity_headers_are_denied(protected_operator, second):
    server = protected_operator[0]
    client = http.client.HTTPConnection(*server.server_address, timeout=10)
    try:
        client.putrequest("GET", "/api/config", skip_host=True)
        client.putheader("Host", HOST)
        client.putheader("Tailscale-User-Login", OPERATOR_LOGIN)
        client.putheader("tailscale-user-login", second)
        client.endheaders()
        assert client.getresponse().status == 403
    finally:
        client.close()


def test_approved_serve_identity_retains_host_origin_csrf_and_crud_checks(protected_operator):
    server, conn, file, _ = protected_operator
    identity = {"Tailscale-User-Login": OPERATOR_LOGIN}
    for path in ("/", "/admin.js", "/admin.css"):
        assert request(server, path, headers=identity)[0] == 200
    status, data, _ = request(server, headers={"tailscale-user-login": OPERATOR_LOGIN})
    assert status == 200
    current = json.loads(data)
    assert current["document"]["accounts"][0]["pin"] == "0123"
    assert request(server, headers={**identity, "Host": "attacker.test"})[0] == 403
    assert save(server, current)[0] == 403
    assert save(server, current, headers={**identity, "Origin": "https://attacker.test"})[0] == 403
    assert save(server, current, headers={**identity, "X-CSRF-Token": ""})[0] == 403
    current["document"]["accounts"][0]["username"] = "Operator-updated profile"
    assert save(server, current, headers=identity)[0] == 200
    assert accounts.get_account(conn, 1)["name"] == "Operator-updated profile"
    assert json.loads(file.read_text())["accounts"][0]["username"] == "Operator-updated profile"


def test_ward_system_unit_requires_explicit_identity_and_matches_viewer_python_environment():
    root = Path(__file__).resolve().parents[1]
    unit = configparser.ConfigParser(interpolation=None)
    viewer = configparser.ConfigParser(interpolation=None)
    unit.read(root / "deploy" / "retroguide-accounts.service")
    viewer.read(root / "deploy" / "retroguide.service")
    service = unit["Service"]
    assert service["User"] == service["Group"] == "dev"
    assert service["WorkingDirectory"] == "/home/dev/Code/tvguide"
    assert service["Environment"] == viewer["Service"]["Environment"]
    command = shlex.split(service["ExecStart"])
    assert command == [
        "/usr/bin/python3.14", "-m", "tvguide.account_admin", "--port", "8724",
        "--origin", "https://ward.tail6c6b32.ts.net",
        "--file", "/home/dev/.config/RetroGuide/accounts.json",
        "--operator-login", OPERATOR_LOGIN,
    ]


def test_operator_page_separate_assets_cleartext_snapshot_and_private_headers(operator):
    server, _, _, _ = operator
    current = state(server)
    assert current["document"]["accounts"][0]["pin"] == "0123"
    assert current["profiles"][0]["pin_set"]
    assert "pin_hash" not in repr(current)
    assert current["next_id"] == 3
    for path, content in (
        ("/", b"Kids channel designations"),
        ("/admin.js", b"X-CSRF-Token"),
        ("/admin.css", b"--bg:"),
    ):
        status, data, headers = request(server, path)
        assert status == 200 and content in data
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Frame-Options"] == "DENY"
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
        assert "Access-Control-Allow-Origin" not in headers
    for path in ("/api/accounts", "/api/login", "/api/accounts/create", "/api/config?other=1"):
        assert request(server, path)[0] == 404


@pytest.mark.parametrize("headers", [
    {"Host": "attacker.test"},
    {"Host": "operator.retroguide.test.evil"},
    {"Host": HOST + ":443"},
    {"Origin": "https://attacker.test"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_cross_origin_reads_and_unexpected_hosts_rejected(operator, headers):
    assert request(operator[0], headers=headers)[0] == 403


@pytest.mark.parametrize("headers", [
    {"Origin": ""},
    {"Origin": "https://attacker.test"},
    {"Origin": ORIGIN + "/"},
    {"X-CSRF-Token": ""},
    {"X-CSRF-Token": "invalid"},
    {"X-CSRF-Token": "\xff"},
    {"Host": "127.0.0.1"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_write_boundary_requires_origin_host_and_csrf_without_viewer_cookie(operator, headers):
    server, _, path, _ = operator
    current = state(server)
    before = path.read_bytes()
    assert save(server, current, headers=headers)[0] == 403
    assert path.read_bytes() == before


def test_missing_write_origin_or_token_is_denied(operator):
    server, _, _, _ = operator
    current = state(server)
    assert request(server, body=current["document"], headers={
        "X-CSRF-Token": current["csrf"], "If-Match": current["etag"],
    })[0] == 403
    assert request(server, body=current["document"], headers={
        "Origin": ORIGIN, "If-Match": current["etag"], "Cookie": "retroguide_session=adult",
    })[0] == 403


def test_create_update_disable_remove_and_archive_preserve_existing_history(operator):
    server, conn, _, _ = operator
    token = accounts.authenticate(conn, 1, "0123")
    accounts.record_history(conn, 1, "film:9", "Kept history")
    current = state(server)
    current["document"]["accounts"].append(profile(3, username="New adult", pin="0099"))
    assert save(server, current)[0] == 200
    assert accounts.authenticate(conn, 3, "0099")
    current = state(server)
    adult = current["document"]["accounts"][0]
    adult.update(username="Renamed", role="kid", channels={"allowed": "designated"},
                 customization={"era": "70s", "bw": True})
    current["document"]["kids_channels"] = ["audited"]
    assert save(server, current)[0] == 200
    assert accounts.session_account(conn, token) is None
    assert accounts.get_account(conn, 1)["role"] == "kid"
    assert accounts.channel_allowed(conn, {"id": 1}, "audited")
    assert not accounts.channel_allowed(conn, {"id": 1}, "toonworld")
    current = state(server)
    current["document"]["accounts"][0]["enabled"] = False
    assert save(server, current)[0] == 200
    assert not accounts.get_account(conn, 1)["enabled"]
    current = state(server)
    current["document"]["accounts"].pop(0)
    assert save(server, current)[0] == 200
    assert accounts.get_account(conn, 1)["archived_at"] is not None
    assert accounts.history(conn, 1)[0]["title"] == "Kept history"
    assert accounts.get_account(conn, 1)["customization"] == {"era": "70s", "bw": True}


def test_invalid_whole_snapshot_etag_and_stale_viewer_pin_change_are_safe(operator):
    server, conn, path, _ = operator
    current = state(server)
    bad = deepcopy(current["document"])
    bad["accounts"][0]["username"] = "Must not apply"
    bad["accounts"][1]["channels"]["allowed"] = "all"
    before = path.read_bytes()
    assert save(server, current, bad)[0] == 400
    assert path.read_bytes() == before
    assert save(server, current, headers={"If-Match": "stale"})[0] == 409
    accounts.change_pin(conn, 1, "0123", "9988")
    assert save(server, current)[0] == 409
    assert state(server)["document"]["accounts"][0]["pin"] == "9988"


def test_two_operator_editors_have_one_winner_without_lost_update(operator):
    server, _, _, _ = operator
    current = state(server)

    def edit(name):
        value = deepcopy(current["document"])
        value["accounts"][0]["username"] = name
        return save(server, current, value)[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ("Editor one", "Editor two")))
    assert sorted(results) == [200, 409]
    assert state(server)["document"]["accounts"][0]["username"] in ("Editor one", "Editor two")


def test_duplicate_host_headers_rejected(operator):
    server, _, _, _ = operator
    client = http.client.HTTPConnection(*server.server_address, timeout=10)
    try:
        client.putrequest("GET", "/api/config", skip_host=True)
        client.putheader("Host", HOST)
        client.putheader("Host", HOST)
        client.endheaders()
        assert client.getresponse().status == 403
    finally:
        client.close()


def test_content_type_and_size_limits(operator):
    server, _, _, _ = operator
    current = state(server)
    assert save(server, current, headers={"Content-Type": "text/plain"})[0] == 415
    assert save(server, current, headers={"Content-Length": str(af.MAX_FILE_BYTES + 1)})[0] == 413
    assert save(server, current, headers={"Content-Length": "9" * 5000})[0] == 413
    assert save(server, current, headers={"Content-Length": "invalid"})[0] == 411
    assert save(server, current, headers={"Content-Length": "\xb2"})[0] == 411
    assert save(server, current, headers={"Transfer-Encoding": "chunked"})[0] == 415
    assert request(server, "/", body=current["document"], headers={
        "Origin": ORIGIN, "X-CSRF-Token": current["csrf"],
    })[0] == 404
    assert request(server, body=current["document"], headers={
        "Origin": ORIGIN, "X-CSRF-Token": current["csrf"],
    })[0] == 409


def test_storage_errors_are_safe_and_do_not_echo_operator_data(operator, monkeypatch):
    server, _, _, _ = operator
    current = state(server)
    import sqlite3

    def fail(_):
        raise sqlite3.OperationalError("private storage details")

    monkeypatch.setattr(admin, "connect", fail)
    for result in (request(server), save(server, current)):
        status, body, _ = result
        assert status == 503
        assert b"private" not in body and b"0123" not in body


def test_operator_entrypoint_syncs_before_serve_and_closes_without_production_access(
        local, monkeypatch, capsys):  # noqa: F811
    _, path, db = local
    events = []

    class Server:
        def serve_forever(self):
            check = _open(db)
            try:
                assert len(accounts.list_profiles(check)) == 2
                assert af.configured_path(check) == path
            finally:
                check.close()
            events.append("serve")
            raise KeyboardInterrupt

        def server_close(self):
            events.append("close")

    def make_server(**kwargs):
        assert kwargs["operator_login"] == OPERATOR_LOGIN
        return Server()

    monkeypatch.setattr(admin, "make_server", make_server)
    monkeypatch.setattr(admin, "connect", lambda: _open(db))
    args = ["--port", "12345", "--origin", ORIGIN, "--file", str(path),
            "--operator-login", OPERATOR_LOGIN]
    assert admin.main(args) == 0
    assert events == ["serve", "close"]
    assert "0123" not in capsys.readouterr().out
    path.unlink()
    events.clear()
    assert admin.main(args) == 1
    assert events == ["close"]
    assert "Cannot read" in capsys.readouterr().err


def test_listener_validation_precedes_database_access(monkeypatch, capsys):
    monkeypatch.setattr(admin, "connect", lambda: pytest.fail("No database access expected"))
    assert admin.main(["--bind", "0.0.0.0", "--port", "1", "--origin", ORIGIN]) == 1
    assert "loopback" in capsys.readouterr().err


def test_restart_recovery_keeps_db_and_json_pin_consistent(operator):
    server, conn, path, db = operator
    accounts.reset_pin(conn, 2)
    accounts.authenticate(conn, 2, "0004", setup=True)
    fresh = _open(db)
    try:
        af.sync(fresh, path)
        assert accounts.authenticate(fresh, 2, "0004")
    finally:
        fresh.close()
    assert state(server)["document"]["accounts"][1]["pin"] == "0004"
