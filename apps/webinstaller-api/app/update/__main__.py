import argparse
import json
import os
import sys
from pathlib import Path

from update.drift import DB_CREDENTIALS_MESSAGE, check, db_credentials_missing, exit_code, fingerprint, to_json
from update.installation import COMPOSE
from update.keycloak import DEFAULT_URL as KEYCLOAK_URL
from update.keycloak import SCOPE, KeycloakError, KeycloakLoginError, assign_admin_api_scope
from update.migrations import MIGRATIONS
from update.runner import UpdateError, apply, init, migrate
from update.templates import history, target_compose, target_version

DEFAULT_DIR = "/edulution-ui"
# Set by update.sh. An environment variable, not an option: images without this check ignore it.
RESOLVED_CONFIG_ENV = "EDULUTION_UPDATE_RESOLVED_CONFIG"
# The admin credentials of the master realm do not log in.
KEYCLOAK_LOGIN_EXIT = 7


STATUS_DE = {
    "current": "aktuell",
    "outdated": "veraltet",
    "modified": "lokal geändert",
    "unknown": "unbekannt",
}


def _print_report(report) -> None:
    installed = report.installed_version or "unbekannt"
    print(f"Status: {STATUS_DE.get(report.status, report.status)}")
    print(f"Installierte Version: {installed}")
    print(f"Zielversion: {report.target_version}")
    if report.status == "current" and not report.header_current and not report.downgrade:
        print(f"Die Versionskennung in {COMPOSE} wird auf {report.target_version} gesetzt.")
    if report.restart_pending:
        print("Der Neustart der Dienste nach dem letzten Update steht noch aus.")
    if report.pending:
        print("Ausstehende Migrationen:")
        for m in report.pending:
            print(f"  {m.id} ({m.kind})")
    if report.db_credentials_missing:
        print("Blockiert: " + DB_CREDENTIALS_MESSAGE)
    if report.blocked_by:
        print("Blockiert durch: " + ", ".join(m.id for m in report.blocked_by))
    if report.available_majors:
        print("Verfügbare größere Migrationen: " + ", ".join(m.id for m in report.available_majors))
    if report.recreate:
        print("Neu zu erstellende Dienste: " + ", ".join(report.recreate))
    if report.diff:
        print()
        print(report.diff)


def _summary(outcome) -> None:
    if not outcome.applied and not outcome.template_installed:
        print("Bereits aktuell, nichts geändert.")
        return
    if outcome.template_installed:
        print(f"Vorlage {outcome.report.target_version} installiert.")
    if outcome.applied:
        print("Ausgeführte Migrationen: " + ", ".join(outcome.applied))
    if outcome.recreate:
        print("Neu zu erstellende Dienste: " + ", ".join(outcome.recreate))
    if outcome.report.blocked_by:
        print("Weitere Migration nötig: " + ", ".join(m.id for m in outcome.report.blocked_by))
    elif exit_code(outcome.report) != 0:
        print("Ein Update der Installation steht noch aus.")


def _service_env(service: str = "edu-api") -> dict[str, str] | None:
    """A service's environment from `docker compose config --format json`, which update.sh passes."""
    path = os.environ.get(RESOLVED_CONFIG_ENV)
    if not path:
        return None
    try:
        env = json.loads(Path(path).read_text(encoding="utf-8"))["services"][service].get("environment") or {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if isinstance(env, list):
        env = dict(item.split("=", 1) if "=" in item else (item, "") for item in env)
    return {str(key): "" if value is None else str(value) for key, value in env.items()}


def _run(args) -> int:
    root = Path(args.dir)
    version = target_version()
    if args.command == "check":
        report = check(
            root,
            target_compose(),
            version,
            history(),
            MIGRATIONS,
            restart_pending=args.restart_pending,
            service_env=_service_env(),
        )
        if args.json:
            print(json.dumps(to_json(report), ensure_ascii=False, indent=2))
        else:
            _print_report(report)
        return exit_code(report)
    if args.command == "restart-check":
        # What a restart starts is the installed files, whichever release wrote them.
        if db_credentials_missing(root, (root / COMPOSE).read_bytes().decode("utf-8"), _service_env()):
            print("Blockiert: " + DB_CREDENTIALS_MESSAGE)
            return 6
        return 0
    if args.command == "expect":
        print(fingerprint(root))
        return 0
    if args.command == "init":
        init(root, target_version=version, registry=MIGRATIONS)
        print(f"Installation für Updates vorbereitet (Version {version}).")
        return 0
    if args.command == "keycloak-scope":
        try:
            assigned = assign_admin_api_scope(
                root,
                args.url,
                service_env=_service_env("edu-keycloak"),
                login_only=args.login_only,
                wait_seconds=args.wait,
            )
        except KeycloakLoginError as err:
            print(str(err), file=sys.stderr)
            return KEYCLOAK_LOGIN_EXIT
        except KeycloakError as err:
            print(str(err), file=sys.stderr)
            return 1
        if assigned:
            print(f"Keycloak: Client-Scope {SCOPE} für {', '.join(assigned)} gesetzt.")
        return 0

    if not args.yes:
        print("Ohne --yes wird nichts geändert.", file=sys.stderr)
        return 2
    text = target_compose()
    hist = history()
    if args.command == "apply":
        outcome = apply(
            root,
            expect=args.expect,
            discard_local_changes=args.discard_local_changes,
            target_text=text,
            target_version=version,
            history=hist,
            registry=MIGRATIONS,
            service_env=_service_env(),
        )
    else:
        outcome = migrate(
            root,
            args.id,
            expect=args.expect,
            target_text=text,
            target_version=version,
            history=hist,
            discard_local_changes=args.discard_local_changes,
            registry=MIGRATIONS,
            service_env=_service_env(),
        )
    _summary(outcome)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m update", description="edulution Compose-Update")
    parser.add_argument("--dir", default=DEFAULT_DIR, help="Installationsverzeichnis")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="Zustand prüfen")
    p.add_argument("--json", action="store_true")
    p.add_argument("--restart-pending", action="store_true", help="update.sh: Neustart steht noch aus")

    sub.add_parser("restart-check", help="update.sh: vor dem Neustart den Datenbank-Benutzer prüfen")
    sub.add_parser("expect", help="Fingerabdruck der Dateien ausgeben")

    p = sub.add_parser("apply", help="Update anwenden")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--expect", required=True)
    p.add_argument("--discard-local-changes", action="store_true")

    p = sub.add_parser("migrate", help="Größere Migration ausführen")
    p.add_argument("--id", required=True)
    p.add_argument("--yes", action="store_true")
    p.add_argument("--expect", required=True)
    p.add_argument("--discard-local-changes", action="store_true")

    sub.add_parser("init", help="Frische Installation markieren (nur für den Installer)")

    p = sub.add_parser(
        "keycloak-scope", help="update.sh: edu-api und edu-mailcow-sync den Admin-API-Scope von Keycloak geben"
    )
    p.add_argument("--url", default=KEYCLOAK_URL, help="Keycloak inklusive /auth")
    p.add_argument("--login-only", action="store_true", help="update.sh: nur die Admin-Anmeldung prüfen")
    p.add_argument("--wait", type=float, default=300, help="Sekunden, die auf Keycloak gewartet wird")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    try:
        return _run(args)
    except UpdateError as err:
        print(err.message, file=sys.stderr)
        return err.code
    except FileNotFoundError as err:
        print(f"Datei nicht gefunden: {err.filename or err}", file=sys.stderr)
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        print(f"Datei ist nicht lesbar oder beschädigt: {err}", file=sys.stderr)
    except Exception as err:
        print(f"Unerwarteter Fehler: {str(err) or type(err).__name__}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
