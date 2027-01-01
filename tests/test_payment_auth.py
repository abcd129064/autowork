"""收款登录到期、整批同步和令牌隔离的离线回归。"""
from base64 import urlsafe_b64encode
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger


@pytest.fixture
def auth(tmp_path, monkeypatch):
    from core import app_paths
    from database import backend

    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.delenv("AUTOWORK_LEASE_TOKEN", raising=False)
    from windows.payment import session as payment
    from workers import payment_worker as worker

    # 手动运行真实任务，按测试指定的顺序交付回包。
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(payment, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    session = payment.PaymentSession(None, tmp_path / "收款.json", tmp_path / "支付.xlsx")
    row = Binding(2, "甲球房", "01", "001", "B1", "小王", "月收", "生效中", "普通",
                  {m: "未付" for m in HISTORY})
    bill = Bill("101", "B1", row.club, "", 1, "0", False, "350", "36")
    old = Ledger([row]).synced(CUTOVER, [bill])
    session.sign_in("cached-token")
    assert session.apply_local(old)
    case = SimpleNamespace(session=session, page=object(), worker=worker,
                           old=old, original=session.cache.read_bytes(), accesses=[], periods=[], logins=[],
                           failures=[], challenges=0, captcha={"code": 200, "captchaEnabled": False},
                           login={"code": 200, "token": "Bearer renewed-token"})

    # 保留请求构造、HTTP 与业务状态判断、令牌解析及账单解析，只替换网络传输。
    def response(body, status=200):
        return SimpleNamespace(status_code=status, json=lambda: body)

    def request(_session, method, url, **kwargs):
        if url.endswith("/captchaImage"):
            case.challenges += 1
            return response(case.captcha)
        if url.endswith("/login"):
            case.logins.append(kwargs["json"])
            return response(case.login)
        if url.endswith("/contractInfo/list"):
            case.accesses.append(kwargs["headers"]["Authorization"])
            year, month = kwargs["params"]["year"], kwargs["params"]["month"]
            case.periods.append(f"{year}-{month:02}")
            if case.failures:
                http, code = case.failures.pop(0)
                if code != 200 or http != 200:
                    return response({"code": code}, http)
            entry = {"id": 202 if year == 2026 else 202 + month, "year": year, "month": month,
                     "contractNo": "B1", "clubName": row.club,
                     "equipmentNum": 1, "paymentState": 1, "isTrial": False, "price": 350}
            return response({"code": 200, "rows": [entry], "total": 1})
        if url.endswith(("/contract/list", "/leaseOrder/list")):
            return response({"code": 200, "rows": [], "total": 0})
        pytest.fail("不应请求其他接口")

    monkeypatch.setattr(worker, "service_url", lambda: "https://lease.invalid")
    monkeypatch.setattr(worker.LeaseClient, "table_meta", lambda self: {})
    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.delattr(requests.Session, "send")
    return case


def _sync(case, **kwargs):
    case.session.sync_month(case.page, CUTOVER, **kwargs)
    case.session.task.run()
    assert case.session.task is None


def _unchanged(case):
    assert case.session.ledger is case.old
    assert case.session.cache.read_bytes() == case.original


def test_session_token_skips_account_and_login(auth):
    _sync(auth)
    assert auth.accesses == ["Bearer cached-token"] * 2
    assert auth.periods == [CUTOVER, "2027-01"]
    assert auth.session.lease_token == "cached-token"
    assert not auth.logins and not auth.challenges
    assert Ledger.load(auth.session.cache).snapshots[CUTOVER][0].id == "202"


def test_restart_blocks_cache_roster_import_and_sync_until_login(auth):
    client = type(auth.session)(None, auth.session.cache, auth.session.source)
    client.start()
    client.refresh_roster()
    client.import_history(client.source)
    client.sync_month(auth.page, CUTOVER, token="external")
    assert not client.apply_local(auth.old)
    assert not client.check_access() and not client.task and not client.model.current
    assert not auth.logins and not auth.challenges and not auth.accesses
    _unchanged(auth)


@pytest.mark.parametrize("expired", [(401, 200), (200, "401")])
def test_401_locks_without_silent_login_and_discards_partial_months(auth, expired):
    changed = Mock()
    auth.session.access_changed.connect(changed)
    auth.failures = [(200, 200), expired]
    _sync(auth)
    changed.assert_called_once_with(False)
    assert not auth.session.lease_token and not auth.session.model.current
    assert not auth.logins and not auth.challenges and "登录已失效" in auth.session.message
    assert auth.session.cache.read_bytes() == auth.original
    assert auth.accesses == ["Bearer cached-token"] * 2

    auth.session.sign_in("new-token")
    auth.session.start()
    auth.session.task.run()
    assert auth.session.ledger == auth.old
    _sync(auth)
    assert auth.accesses[-2:] == ["Bearer new-token"] * 2
    assert b"new-token" not in auth.session.cache.read_bytes()


@pytest.mark.parametrize("denied", [(403, 200), (200, "403")])
def test_forbidden_never_retries_with_saved_account(auth, denied):
    auth.session.sign_in("restricted-token")
    auth.failures = [denied]
    _sync(auth)
    assert auth.accesses == ["Bearer restricted-token"]
    assert "没有账单权限" in auth.session.message
    assert not auth.logins and not auth.challenges
    _unchanged(auth)


@pytest.mark.parametrize("success", [False, True])
def test_explicit_token_never_falls_back_or_replaces_session_token(auth, success):
    if not success:
        auth.failures = [(200, 401)]
    _sync(auth, token="external-token")
    assert auth.accesses == ["Bearer external-token"] * (2 if success else 1)
    assert auth.session.lease_token == "cached-token"
    assert not auth.logins and not auth.challenges
    if not success:
        assert "登录已失效" in auth.session.message
        _unchanged(auth)


def test_three_months_publish_once_and_late_failure_discards_the_batch(auth):
    changed = Mock()
    auth.session.changed.connect(changed)
    auth.failures = [(200, 200), (200, 200), (403, 403)]
    auth.session.sync_month(auth.page, "2027-01", token="example")
    auth.session.task.run()
    assert auth.periods == [CUTOVER, "2027-01", "2027-02"]
    _unchanged(auth)
    changed.assert_not_called()

    auth.session.sync_month(auth.page, "2027-01", token="example")
    auth.session.task.run()
    changed.assert_called_once()
    saved = Ledger.load(auth.session.cache)
    assert set(saved.snapshots) == set(saved.updated) == set(auth.periods)
    assert [saved.snapshots[m][0].id for m in sorted(saved.snapshots)] == ["202", "203", "204"]


@pytest.mark.parametrize("values,seconds", [
    ({}, 600), ({"expires_in": 900}, 900), ({"expiresIn": "180"}, 180),
    ({"expireTime": 1800000123000}, 123), ({"expires_at": "1800000040"}, 40),
    ({"expires_in": "invalid"}, 600), ({"expireTime": None}, 600),
])
def test_login_uses_server_expiry_or_ten_minute_fallback(auth, monkeypatch, values, seconds):
    monkeypatch.setattr(auth.worker, "time", lambda: 1800000000)
    auth.login.update(values)
    grant = auth.worker.authenticate({}, with_expiry=True)
    assert grant.token == "renewed-token" and grant.expires_at == 1800000000 + seconds
    assert "renewed-token" not in repr(grant)
    assert auth.worker.authenticate({}) == "renewed-token"


@pytest.mark.parametrize("seconds", [-1, 0, 120, 900])
def test_token_expiry_and_earlier_login_deadline(auth, monkeypatch, seconds):
    monkeypatch.setattr(auth.worker, "time", lambda: 1800000000)
    claims = json.dumps({"exp": 1800000000 + seconds}).encode()
    payload = urlsafe_b64encode(claims).decode().rstrip("=")
    auth.login.update(token=f"header.{payload}.test", expiresIn=700)
    if seconds <= 0:
        with pytest.raises(ValueError, match="失效"):
            auth.worker.authenticate({}, with_expiry=True)
    else:
        grant = auth.worker.authenticate({}, with_expiry=True)
        assert grant.expires_at == 1800000000 + min(seconds, 700)


@pytest.mark.parametrize("reply", [
    {"code": 500}, {"code": 200}, {"code": 200, "token": " "}, {"code": 200, "token": "invalid token"},
])
def test_failed_login_cannot_issue_a_grant(auth, reply):
    auth.login = reply
    with pytest.raises(ValueError):
        auth.worker.authenticate({}, with_expiry=True)
    _unchanged(auth)


@pytest.mark.parametrize("clock", ["time", "monotonic"])
def test_deadline_locks_without_another_request(auth, monkeypatch, clock):
    from windows.payment import session

    now = [1800000000]
    monkeypatch.setattr(session, clock, lambda: now[0])
    auth.session.sign_in("temporary")
    now[0] += 599
    auth.session._check_deadline()
    assert auth.session.check_access()
    now[0] += 1
    auth.session._check_deadline()
    assert not auth.session.check_access() and not auth.session.ledger.bindings
    assert not auth.logins and not auth.accesses


@pytest.mark.parametrize("delayed", [False, True])
def test_cancel_prevents_snapshot_update(auth, delayed):
    auth.session.sync_month(auth.page, CUTOVER)
    task = auth.session.task
    if delayed:
        result = task.action(task.cancel.is_set, task.signals.progress.emit)
        auth.session.cancel()
        auth.session._done(result)
    else:
        auth.session.cancel()
        task.run()
    assert auth.session.task is None and "已取消" in auth.session.message
    assert not auth.logins and not auth.challenges
    _unchanged(auth)
