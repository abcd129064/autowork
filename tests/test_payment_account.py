"""验证收款账号只在加密成功后落盘，运维设置可以独立保存。"""
import json

import pytest

from core import app_paths, app_settings, secrets
from windows.payment.account import forget_account, remember_account, saved_account


@pytest.fixture
def storage(tmp_path, monkeypatch):
    from database import backend, table_db

    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "tables.db"))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(app_settings, "_cache", {})
    monkeypatch.setattr(app_settings, "_read_errors", {})
    monkeypatch.setattr(app_settings, "_migrated", True)
    monkeypatch.setattr(app_settings, "_recover_done", True)
    return tmp_path / "config" / "credentials.json"


def test_saved_account_survives_other_api_settings_and_restart(storage, monkeypatch):
    # 用替身核对落盘字段，避免依赖运行测试的 Windows 身份。
    monkeypatch.setattr(secrets, "_dpapi_encrypt", lambda data: data[::-1])
    monkeypatch.setattr(secrets, "_dpapi_decrypt", lambda data: data[::-1])
    data = {"username": "demo-lease", "password": "enc:demo-secret"}
    assert saved_account() is None
    assert remember_account({**data, "code": "mock-captcha", "uuid": "mock-uuid", "token": "mock-token"})
    assert app_settings.set("api_credentials", {"active_source": "kd"})
    raw = storage.read_text(encoding="utf-8")
    assert "demo-" not in raw and "mock-" not in raw
    value = json.loads(raw)["lease_credentials"]
    assert value.startswith(secrets.ENC_PREFIX)
    assert json.loads(secrets.decrypt_secret(value)) == data
    app_settings.invalidate_cache()
    assert saved_account() == data
    assert forget_account()
    app_settings.invalidate_cache()
    assert saved_account() is None
    assert app_settings.get("api_credentials") == {"active_source": "kd"}


def test_encryption_unavailable_never_saves_plaintext(storage, monkeypatch):
    monkeypatch.setattr(secrets, "_dpapi_encrypt", lambda data: None)
    assert not remember_account({"username": "user", "password": "pass"})
    assert not storage.exists()


@pytest.mark.parametrize("bad", ["plaintext", "enc:broken", None, {"username": "wrong"}])
def test_corrupt_or_plaintext_account_is_ignored(storage, monkeypatch, bad):
    monkeypatch.setattr(app_settings, "get", lambda key: bad)
    assert saved_account() is None
