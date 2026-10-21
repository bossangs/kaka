"""Regression coverage for authentication and the interactive admin reset CLI.

All state is held in a temporary SQLite database; no external fixtures or
production credentials are used.
"""
import getpass
import sqlite3
from unittest.mock import patch

import click.testing
import pytest
from werkzeug.security import check_password_hash, generate_password_hash

from shop import create_app

ADMIN_EMAIL = "admin@example.test"
ADMIN_PASSWORD = "StrongAdminPass9"
RESET_PASSWORD = "ResetAdminPass9"
USER_EMAIL = "user@example.test"


@pytest.fixture
def app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "auth-regression-secret-" + "x" * 24,
            "DATABASE": str(tmp_path / "auth.sqlite"),
            "PUBLIC_BASE_URL": "http://127.0.0.1:8080",
            "ADMIN_EMAIL": ADMIN_EMAIL,
            "ADMIN_PASSWORD": ADMIN_PASSWORD,
            "DEMO_SEED": False,
            "SESSION_COOKIE_SECURE": False,
        }
    )


def csrf(client):
    response = client.get("/api/bootstrap")
    assert response.status_code == 200
    return response.json["csrf_token"]


def post_json(client, path, payload):
    return client.post(
        path, json=payload, headers={"X-CSRF-Token": csrf(client)}
    )


def db_rows(app, query, params=()):
    with sqlite3.connect(app.config["DATABASE"]) as connection:
        return connection.execute(query, params).fetchall()


def invoke_reset(app, monkeypatch, values, *, tty=True):
    monkeypatch.setattr("sys.stdin.isatty", lambda: tty)
    monkeypatch.setattr(click.testing._NamedTextIOWrapper, "isatty", lambda self: tty)
    answers = iter(values)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(answers))
    return app.test_cli_runner().invoke(args=["reset-admin-password"])


def test_login_requires_csrf_and_preserves_password_whitespace(app):
    client = app.test_client()
    assert client.post(
        "/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    ).status_code == 403
    assert post_json(
        client, "/api/auth/login", {"email": ADMIN_EMAIL, "password": " " + ADMIN_PASSWORD}
    ).status_code == 401
    assert post_json(
        client, "/api/auth/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD + " "}
    ).status_code == 401
    assert post_json(
        client, "/api/auth/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    ).status_code == 200


@pytest.mark.parametrize("password", ["", None, 12345, ADMIN_PASSWORD + "x" * 257])
def test_login_rejects_empty_wrong_type_and_overlong_password(app, password):
    response = post_json(
        app.test_client(), "/api/auth/login", {"email": ADMIN_EMAIL, "password": password}
    )
    assert response.status_code == 401


def test_registration_rejects_password_whitespace_and_invalid_password_shapes(app):
    client = app.test_client()
    for password in (" " + ADMIN_PASSWORD, ADMIN_PASSWORD + " ", "", None, 12345, "A1" + "x" * 300):
        response = post_json(
            client,
            "/api/auth/register",
            {"email": "new@example.test", "password": password},
        )
        assert response.status_code == 400
    assert db_rows(app, "SELECT email FROM users WHERE email=?", ("new@example.test",)) == []


def test_admin_routes_require_authentication_and_admin_role(app):
    guest = app.test_client()
    assert guest.get("/api/admin/dashboard").status_code == 401

    with sqlite3.connect(app.config["DATABASE"]) as connection:
        connection.execute(
            "INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,?,?)",
            (USER_EMAIL, generate_password_hash("UserPassword9"), "user", "2025-01-01"),
        )
    user = app.test_client()
    assert post_json(
        user, "/api/auth/login", {"email": USER_EMAIL, "password": "UserPassword9"}
    ).status_code == 200
    assert user.get("/api/admin/dashboard").status_code == 403


def test_invalid_and_legacy_sessions_are_not_authorized(app):
    for fields in ({"uid": 1}, {"uid": 1, "auth_version": "not-valid"}):
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(fields)
        assert client.get("/api/admin/dashboard").status_code == 401


def test_reset_cli_requires_tty_and_confirmation(monkeypatch, app):
    before = db_rows(app, "SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,))
    result = invoke_reset(app, monkeypatch, [RESET_PASSWORD, RESET_PASSWORD], tty=False)
    assert result.exit_code != 0
    assert db_rows(app, "SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,)) == before

    result = invoke_reset(app, monkeypatch, [RESET_PASSWORD, "DifferentPass9"], tty=True)
    assert result.exit_code != 0
    assert "不一致" in result.output
    assert db_rows(app, "SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,)) == before


@pytest.mark.parametrize("password", [" " + RESET_PASSWORD, RESET_PASSWORD + " ", "short", "", None])
def test_reset_cli_rejects_blank_or_weak_passwords(monkeypatch, app, password):
    before = db_rows(app, "SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,))
    result = invoke_reset(app, monkeypatch, [password, password], tty=True)
    assert result.exit_code != 0
    assert db_rows(app, "SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,)) == before


def test_reset_cli_updates_configured_admin_only_and_invalidates_session(monkeypatch, app):
    client = app.test_client()
    assert post_json(
        client, "/api/auth/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    ).status_code == 200
    before = db_rows(app, "SELECT email,role FROM users ORDER BY id")

    result = invoke_reset(app, monkeypatch, [RESET_PASSWORD, RESET_PASSWORD])
    assert result.exit_code == 0, result.output
    assert client.get("/api/admin/dashboard").status_code == 401
    assert post_json(
        client, "/api/auth/login", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    ).status_code == 401
    assert post_json(
        client, "/api/auth/login", {"email": ADMIN_EMAIL, "password": RESET_PASSWORD}
    ).status_code == 200
    after = db_rows(app, "SELECT email,role FROM users ORDER BY id")
    assert after == before
    stored = db_rows(app, "SELECT password_hash FROM users WHERE email=?", (ADMIN_EMAIL,))[0][0]
    assert check_password_hash(stored, RESET_PASSWORD)


def test_reset_cli_missing_or_regular_target_does_not_change_anything(monkeypatch, app):
    with sqlite3.connect(app.config["DATABASE"]) as connection:
        connection.execute(
            "INSERT INTO users(email,password_hash,role,created_at) VALUES(?,?,?,?)",
            (USER_EMAIL, generate_password_hash("UserPassword9"), "user", "2025-01-01"),
        )

    with app.app_context():
        app.config["ADMIN_EMAIL"] = "missing@example.test"
    before = db_rows(app, "SELECT email,password_hash,role FROM users ORDER BY id")
    result = invoke_reset(app, monkeypatch, [RESET_PASSWORD, RESET_PASSWORD])
    assert result.exit_code != 0 and "不存在" in result.output
    assert db_rows(app, "SELECT email,password_hash,role FROM users ORDER BY id") == before

    app.config["ADMIN_EMAIL"] = USER_EMAIL
    result = invoke_reset(app, monkeypatch, [RESET_PASSWORD, RESET_PASSWORD])
    assert result.exit_code != 0 and "不存在" in result.output
    assert db_rows(app, "SELECT email,password_hash,role FROM users ORDER BY id") == before


def test_reset_cli_rolls_back_transaction_on_update_failure(monkeypatch, app):
    with sqlite3.connect(app.config["DATABASE"]) as connection:
        connection.execute(
            """CREATE TRIGGER reset_abort AFTER UPDATE OF password_hash ON users
               WHEN NEW.email='admin@example.test'
               BEGIN SELECT RAISE(ABORT, 'intentional test rollback'); END"""
        )
    before = db_rows(app, "SELECT email,password_hash,role FROM users ORDER BY id")
    result = invoke_reset(app, monkeypatch, [RESET_PASSWORD, RESET_PASSWORD])
    assert result.exit_code != 0
    assert db_rows(app, "SELECT email,password_hash,role FROM users ORDER BY id") == before
