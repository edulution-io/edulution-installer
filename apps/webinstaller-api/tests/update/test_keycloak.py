import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from update.__main__ import main
from update.installation import ENV
from update.keycloak import KeycloakError, assign_admin_api_scope

SCOPE_ID = "scope-1"
ENV_TEXT = "KEYCLOAK_ADMIN=admin\nKEYCLOAK_ADMIN_PASSWORD='p#w'\n"


class FakeKeycloak:
    """Just the part of the Admin REST API the step uses, with the state of a realm from before 26.8.2."""

    def __init__(self, with_scope=True):
        self.scopes = [{"id": "other", "name": "profile"}]
        if with_scope:
            self.scopes.append({"id": SCOPE_ID, "name": "kc-admin-api"})
        self.clients = {"edu-api": "c-api", "edu-mailcow-sync": "c-mail", "edu-ui": "c-ui"}
        self.defaults = {"c-api": [{"id": "other"}], "c-mail": [{"id": "other"}], "c-ui": [{"id": "other"}]}
        self.puts = []
        self.login_form: dict = {}
        self.url = ""
        self.fail = {}


@pytest.fixture
def keycloak():
    state = FakeKeycloak()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send(self, code, body=None):
            data = b"" if body is None else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self):
            return self.headers.get("Authorization") == "Bearer t0ken"

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            if url.path in state.fail:
                return self._send(state.fail[url.path])
            if url.path == "/auth/realms/master":
                return self._send(200, {"realm": "master"})
            if not self._authorized():
                return self._send(401)
            realm = "/auth/admin/realms/edulution"
            if url.path == f"{realm}/client-scopes":
                return self._send(200, state.scopes)
            if url.path == f"{realm}/clients":
                client_id = urllib.parse.parse_qs(url.query)["clientId"][0]
                found = state.clients.get(client_id)
                return self._send(200, [{"id": found, "clientId": client_id}] if found else [])
            for client, scopes in state.defaults.items():
                if url.path == f"{realm}/clients/{client}/default-client-scopes":
                    return self._send(200, scopes)
            return self._send(404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            state.login_form = urllib.parse.parse_qs(self.rfile.read(length).decode())
            if self.path == "/auth/realms/master/protocol/openid-connect/token":
                return self._send(200, {"access_token": "t0ken"})
            return self._send(404)

        def do_PUT(self):
            if not self._authorized():
                return self._send(401)
            state.puts.append(self.path)
            client = self.path.split("/clients/")[1].split("/")[0]
            state.defaults[client].append({"id": self.path.rsplit("/", 1)[1]})
            return self._send(204)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}/auth"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def root(tmp_path):
    (tmp_path / ENV).write_text(ENV_TEXT, encoding="utf-8")
    return tmp_path


def test_assigns_the_scope_to_both_service_clients(keycloak, root):
    assert assign_admin_api_scope(root, keycloak.url) == ["edu-api", "edu-mailcow-sync"]
    realm = "/auth/admin/realms/edulution/clients"
    assert keycloak.puts == [
        f"{realm}/c-api/default-client-scopes/{SCOPE_ID}",
        f"{realm}/c-mail/default-client-scopes/{SCOPE_ID}",
    ]
    # Logs in to the master realm with the credentials from edulution.env, as Compose reads them.
    assert keycloak.login_form["username"] == ["admin"]
    assert keycloak.login_form["password"] == ["p#w"]
    assert keycloak.login_form["client_id"] == ["admin-cli"]


def test_second_run_changes_nothing(keycloak, root):
    assign_admin_api_scope(root, keycloak.url)
    keycloak.puts.clear()
    assert assign_admin_api_scope(root, keycloak.url) == []
    assert keycloak.puts == []


def test_keycloak_before_26_8_2_has_no_scope(keycloak, root):
    keycloak.scopes = [s for s in keycloak.scopes if s["name"] != "kc-admin-api"]
    assert assign_admin_api_scope(root, keycloak.url) == []
    assert keycloak.puts == []


def test_missing_client_is_skipped(keycloak, root):
    del keycloak.clients["edu-mailcow-sync"]
    assert assign_admin_api_scope(root, keycloak.url) == ["edu-api"]


def test_waits_until_keycloak_answers(keycloak, root):
    keycloak.fail["/auth/realms/master"] = 503
    timer = threading.Timer(0.3, keycloak.fail.clear)
    timer.start()
    try:
        assert assign_admin_api_scope(root, keycloak.url, interval=0.05) == ["edu-api", "edu-mailcow-sync"]
    finally:
        timer.cancel()


def test_gives_up_when_keycloak_does_not_answer(keycloak, root):
    keycloak.fail["/auth/realms/master"] = 503
    with pytest.raises(KeycloakError, match="antwortet nicht"):
        assign_admin_api_scope(root, keycloak.url, wait_seconds=0.2, interval=0.05)


def test_http_error_names_the_code(keycloak, root):
    keycloak.fail["/auth/admin/realms/edulution/client-scopes"] = 403
    with pytest.raises(KeycloakError, match="403"):
        assign_admin_api_scope(root, keycloak.url)


def test_only_http_urls(root):
    with pytest.raises(KeycloakError, match="http"):
        assign_admin_api_scope(root, "file:///etc")


def test_missing_admin_credentials(keycloak, tmp_path):
    (tmp_path / ENV).write_text("KEYCLOAK_ADMIN=admin\n", encoding="utf-8")
    with pytest.raises(KeycloakError, match="KEYCLOAK_ADMIN_PASSWORD"):
        assign_admin_api_scope(tmp_path, keycloak.url)


def test_cli(keycloak, root, capsys):
    assert main(["--dir", str(root), "keycloak-scope", "--url", keycloak.url]) == 0
    assert "edu-api, edu-mailcow-sync" in capsys.readouterr().out
    assert main(["--dir", str(root), "keycloak-scope", "--url", keycloak.url]) == 0
    assert capsys.readouterr().out == ""


def test_cli_error_exits_1(keycloak, root, capsys):
    keycloak.fail["/auth/admin/realms/edulution/client-scopes"] = 500
    assert main(["--dir", str(root), "keycloak-scope", "--url", keycloak.url]) == 1
    assert "500" in capsys.readouterr().err
