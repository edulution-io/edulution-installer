import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from update.__main__ import main
from update.installation import ENV
from update.keycloak import KeycloakError, KeycloakLoginError, assign_admin_api_scope

SCOPE_ID = "scope-1"
ENV_TEXT = (
    "KEYCLOAK_ADMIN=admin\nKEYCLOAK_ADMIN_PASSWORD='p#w'\n"
    "KEYCLOAK_EDU_API_CLIENT_SECRET=s-api\nKEYCLOAK_EDU_MAILCOW_SYNC_SECRET=s-mail\n"
)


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
        self.login_status = 200
        self.secrets = {"edu-api": "s-api", "edu-mailcow-sync": "s-mail"}
        self.probes = []
        self.logins = 0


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
            form = urllib.parse.parse_qs(self.rfile.read(length).decode())
            if self.path == "/auth/realms/edulution/protocol/openid-connect/token":
                # A client-credentials token names the default scopes of its client.
                client_id = form["client_id"][0]
                state.probes.append(client_id)
                if state.secrets.get(client_id) != form["client_secret"][0]:
                    return self._send(401, {"error": "invalid_client"})
                names = {s["id"]: s["name"] for s in state.scopes}
                granted = [names[s["id"]] for s in state.defaults[state.clients[client_id]]]
                return self._send(200, {"access_token": "sa", "scope": " ".join(granted)})
            state.login_form = form
            if self.path == "/auth/realms/master/protocol/openid-connect/token":
                state.logins += 1
                if state.login_status != 200:
                    return self._send(state.login_status, {"error": "invalid_grant"})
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


@pytest.mark.parametrize("login_only", [False, True])
def test_no_admin_login_once_both_service_accounts_get_the_scope(keycloak, root, login_only):
    assign_admin_api_scope(root, keycloak.url)
    keycloak.logins = 0
    # A replaced bootstrap admin no longer stops the update.
    keycloak.login_status = 401
    assert assign_admin_api_scope(root, keycloak.url, login_only=login_only) == []
    assert keycloak.logins == 0
    assert keycloak.probes[-2:] == ["edu-api", "edu-mailcow-sync"]


def test_one_service_account_without_the_scope_needs_the_admin(keycloak, root):
    keycloak.defaults["c-api"].append({"id": SCOPE_ID})
    assert assign_admin_api_scope(root, keycloak.url) == ["edu-mailcow-sync"]
    assert keycloak.logins == 1


@pytest.mark.parametrize(
    "env_text",
    [
        ENV_TEXT.replace("s-mail", "wrong"),
        "KEYCLOAK_ADMIN=admin\nKEYCLOAK_ADMIN_PASSWORD=pw\nKEYCLOAK_EDU_API_CLIENT_SECRET=s-api\n",
    ],
    ids=["wrong secret", "missing secret"],
)
def test_without_a_working_secret_the_admin_decides(keycloak, root, env_text):
    assign_admin_api_scope(root, keycloak.url)
    (root / ENV).write_text(env_text, encoding="utf-8")
    keycloak.logins = 0
    assert assign_admin_api_scope(root, keycloak.url) == []
    assert keycloak.logins == 1


def test_secrets_as_compose_resolves_them(keycloak, root):
    assign_admin_api_scope(root, keycloak.url)
    (root / ENV).write_text("KEYCLOAK_EDU_API_CLIENT_SECRET=${REF}\n", encoding="utf-8")
    env = {"KEYCLOAK_EDU_API_CLIENT_SECRET": "s-api", "KEYCLOAK_EDU_MAILCOW_SYNC_SECRET": "s-mail"}
    keycloak.logins = 0
    assert assign_admin_api_scope(root, keycloak.url, service_env=env) == []
    assert keycloak.logins == 0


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


@pytest.mark.parametrize("status", [400, 401])
def test_refused_login_is_its_own_error(keycloak, root, status):
    keycloak.login_status = status
    with pytest.raises(KeycloakLoginError, match=f"admin am Master-Realm ab \\(HTTP {status}\\)"):
        assign_admin_api_scope(root, keycloak.url)
    assert keycloak.puts == []


def test_login_only_changes_nothing(keycloak, root):
    assert assign_admin_api_scope(root, keycloak.url, login_only=True) == []
    assert keycloak.login_form["username"] == ["admin"]
    assert keycloak.puts == []


def test_credentials_as_compose_resolves_them(keycloak, root):
    (root / ENV).write_text("KEYCLOAK_ADMIN=admin\nKEYCLOAK_ADMIN_PASSWORD=${SECRET}\n", encoding="utf-8")
    env = {"KEYCLOAK_ADMIN": "boss", "KEYCLOAK_ADMIN_PASSWORD": "resolved"}
    assign_admin_api_scope(root, keycloak.url, service_env=env)
    assert keycloak.login_form["username"] == ["boss"]
    assert keycloak.login_form["password"] == ["resolved"]


def test_env_file_when_compose_names_no_credentials(keycloak, root):
    assign_admin_api_scope(root, keycloak.url, service_env={"KC_DB": "postgres"})
    assert keycloak.login_form["password"] == ["p#w"]


def test_proxy_settings_are_ignored(keycloak, root, monkeypatch):
    # A proxy that does not exist: the call to Keycloak must not go through it.
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert assign_admin_api_scope(root, keycloak.url, wait_seconds=0) == ["edu-api", "edu-mailcow-sync"]


def test_cli_refused_login_exits_7(keycloak, root, capsys):
    keycloak.login_status = 401
    assert main(["--dir", str(root), "keycloak-scope", "--url", keycloak.url, "--login-only"]) == 7
    assert "Master-Realm" in capsys.readouterr().err


def test_cli_reads_the_resolved_config_of_keycloak(keycloak, root, tmp_path, monkeypatch):
    config = tmp_path / "resolved.json"
    services = {"edu-keycloak": {"environment": {"KEYCLOAK_ADMIN": "boss", "KEYCLOAK_ADMIN_PASSWORD": "resolved"}}}
    config.write_text(json.dumps({"services": services}), encoding="utf-8")
    monkeypatch.setenv("EDULUTION_UPDATE_RESOLVED_CONFIG", str(config))
    assert main(["--dir", str(root), "keycloak-scope", "--url", keycloak.url, "--login-only", "--wait", "0"]) == 0
    assert keycloak.login_form["password"] == ["resolved"]
