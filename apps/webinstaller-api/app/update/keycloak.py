"""Gives edu-api and edu-mailcow-sync the client scope kc-admin-api in an existing realm.

Since Keycloak 26.8.2 the Admin REST API accepts only tokens that carry the scope kc-admin-api. The
migration of 26.8.2 creates the scope in every realm but assigns it to admin-cli and
security-admin-console only. Both service clients read users and groups over the Admin API, so without
the scope every call answers 401. A fresh installation gets it from the realm template; the realm of an
existing installation is not imported again, so update.sh runs this on every run that may restart the
services, and checks the admin login before a restart. Once the token of both service accounts carries the
scope, the step is done without the admin login, so a replaced bootstrap admin stops no later update.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from update.envfile import EnvFile
from update.installation import ENV

SCOPE = "kc-admin-api"
REALM = "edulution"
# Each service client with the variable in edulution.env that holds its secret.
CLIENTS = {"edu-api": "KEYCLOAK_EDU_API_CLIENT_SECRET", "edu-mailcow-sync": "KEYCLOAK_EDU_MAILCOW_SYNC_SECRET"}
# Keycloak's own port, reached from a container in its network namespace.
DEFAULT_URL = "http://localhost:8080/auth"


class KeycloakError(Exception):
    pass


class KeycloakLoginError(KeycloakError):
    """The master realm refuses the admin credentials."""


class _Admin:
    def __init__(self, base: str, timeout: float):
        # urllib also opens file:// and ftp:// URLs; only Keycloak over HTTP is meant here.
        if urllib.parse.urlsplit(base).scheme not in ("http", "https"):
            raise KeycloakError(f"Keycloak-URL muss mit http:// oder https:// beginnen: {base}")
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.token = None
        # Keycloak is reached in its own network namespace; a proxy the Docker CLI hands in must not catch it.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(
        self, method: str, path: str, data: bytes | None = None, headers: dict | None = None
    ) -> Any:
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        # The scheme is checked in __init__, the paths are fixed.
        with self.opener.open(request, timeout=self.timeout) as response:
            body = response.read()
        return json.loads(body) if body else None

    def login(self, user: str, password: str) -> None:
        form = urllib.parse.urlencode(
            {"grant_type": "password", "client_id": "admin-cli", "username": user, "password": password}
        ).encode()
        try:
            answer = self._request(
                "POST",
                "/realms/master/protocol/openid-connect/token",
                form,
                {"Content-Type": "application/x-www-form-urlencoded"},
            )
        except urllib.error.HTTPError as err:
            # 26.8.2 answers OAuth's invalid_grant (wrong password, disabled user) with 400; earlier versions with 401.
            if err.code in (400, 401):
                raise KeycloakLoginError(
                    f"Keycloak lehnt die Anmeldung von {user} am Master-Realm ab (HTTP {err.code})."
                ) from None
            raise
        self.token = answer["access_token"]

    def granted_scopes(self, client_id: str, secret: str) -> set[str]:
        form = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret}
        ).encode()
        answer = self._request(
            "POST",
            f"/realms/{REALM}/protocol/openid-connect/token",
            form,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        return set(answer.get("scope", "").split()) if isinstance(answer, dict) else set()

    def get(self, path: str) -> Any:
        return self._request("GET", path)

    def put(self, path: str) -> None:
        self._request("PUT", path)


def _wait(admin: _Admin, wait_seconds: float, interval: float) -> None:
    # After the restart Keycloak migrates its database before it answers.
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            admin.get("/realms/master")
            return
        except (urllib.error.URLError, OSError) as err:
            if time.monotonic() >= deadline:
                raise KeycloakError(f"Keycloak antwortet nicht unter {admin.base}: {err}") from None
        time.sleep(interval)


def _scope_in_place(admin: _Admin, setting: Callable[[str], str | None]) -> bool:
    # A client-credentials token lists the default scopes of its client; no admin access is needed to read them.
    for client_id, variable in CLIENTS.items():
        secret = setting(variable)
        if not secret:
            return False
        try:
            if SCOPE not in admin.granted_scopes(client_id, secret):
                return False
        except (urllib.error.URLError, OSError, ValueError, AttributeError):
            return False
    return True


def _credentials(env: EnvFile, service_env: dict[str, str]) -> tuple[str, str]:
    # Compose's view of edu-keycloak resolves references between variables, which edulution.env alone does not.
    if service_env.get("KEYCLOAK_ADMIN") and service_env.get("KEYCLOAK_ADMIN_PASSWORD"):
        return service_env["KEYCLOAK_ADMIN"], service_env["KEYCLOAK_ADMIN_PASSWORD"]
    user, password = env.get("KEYCLOAK_ADMIN"), env.get("KEYCLOAK_ADMIN_PASSWORD")
    if not user or not password:
        raise KeycloakError(f"KEYCLOAK_ADMIN und KEYCLOAK_ADMIN_PASSWORD fehlen in {ENV}.")
    return user, password


def assign_admin_api_scope(
    root: Path,
    base: str = DEFAULT_URL,
    *,
    service_env: dict[str, str] | None = None,
    login_only: bool = False,
    wait_seconds: float = 300,
    interval: float = 3,
    timeout: float = 30,
) -> list[str]:
    """Assign the scope as a default scope to the clients that lack it; return their client IDs.

    With login_only, only check that the admin credentials log in, before a restart migrates Keycloak.
    Neither logs in while both service accounts already get the scope.
    """
    admin = _Admin(base, timeout)
    _wait(admin, wait_seconds, interval)
    service_env = service_env or {}
    try:
        env = EnvFile.parse((root / ENV).read_bytes().decode("utf-8"))
    except OSError:
        env = EnvFile.parse("")
    if _scope_in_place(admin, lambda name: service_env.get(name) or env.get(name)):
        return []
    user, password = _credentials(env, service_env)
    try:
        admin.login(user, password)
        if login_only:
            return []
        realm = f"/admin/realms/{REALM}"
        scope = next((s for s in admin.get(f"{realm}/client-scopes") if s.get("name") == SCOPE), None)
        if scope is None:
            # Keycloak before 26.8.2: neither the scope nor the audience check exists.
            return []
        assigned = []
        for client_id in CLIENTS:
            query = urllib.parse.urlencode({"clientId": client_id})
            for client in admin.get(f"{realm}/clients?{query}"):
                path = f"{realm}/clients/{client['id']}/default-client-scopes"
                if any(s.get("id") == scope["id"] for s in admin.get(path)):
                    continue
                admin.put(f"{path}/{scope['id']}")
                assigned.append(client_id)
        return assigned
    except urllib.error.HTTPError as err:
        raise KeycloakError(f"Keycloak antwortet {err.code} auf {err.filename}.") from None
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as err:
        raise KeycloakError(f"Keycloak-Anfrage fehlgeschlagen: {err}") from None
