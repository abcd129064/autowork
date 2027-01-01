"""设备收款复用登录态、令牌续登和验证码回到发起页的离线回归。"""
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
    from windows.payment.page import PaymentPage
    from workers import payment_worker as worker

    # 手动运行真实 PaymentTask，两个页面共用会话，登录弹窗只记录请求。
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(payment, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    session = payment.PaymentSession(None, tmp_path / "收款.json", tmp_path / "支付.xlsx")
    row = Binding(2, "甲球房", "01", "001", "B1", "小王", "月收", "生效中", "普通",
                  {m: "未付" for m in HISTORY})
    bill = Bill("101", "B1", row.club, "", 1, "0", False, "350", "36")
    old = Ledger([row]).synced(CUTOVER, [bill])
    assert session.apply_local(old)

    class Page:
        _resume_sync = PaymentPage._resume_sync

        def __init__(self):
            self._login = Mock()
            session.login_required.connect(self._resume_sync)

    account = Mock(return_value={"username": "offline-user", "password": "offline-secret"})
    monkeypatch.setattr(payment, "saved_account", account)
    case = SimpleNamespace(session=session, page=Page(), other=Page(), account=account,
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
        pytest.fail("续登不应请求其他接口")

    monkeypatch.setattr(worker, "service_url", lambda: "https://lease.invalid")
    monkeypatch.setattr(worker.LeaseClient, "table_meta", lambda self: {})
    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.delattr(requests.Session, "send")
    return case


def _sync(case, **kwargs):
    case.session.sync_month(case.page, CUTOVER, **kwargs)
    case.session.task.run()
    assert case.session.task is None
    case.other._login.assert_not_called()


def _unchanged(case):
    assert case.session.ledger is case.old
    assert case.session.cache.read_bytes() == case.original


def test_session_token_skips_account_and_login(auth):
    auth.session.lease_token = "cached-token"
    _sync(auth)
    assert auth.accesses == ["Bearer cached-token"] * 2
    assert auth.periods == [CUTOVER, "2027-01"]
    assert auth.session.lease_token == "cached-token"
    assert not auth.logins and not auth.challenges
    auth.account.assert_not_called()
    auth.page._login.assert_not_called()
    assert Ledger.load(auth.session.cache).snapshots[CUTOVER][0].id == "202"


def test_saved_account_without_captcha_signs_in_after_restart(auth):
    _sync(auth)
    assert auth.challenges == len(auth.logins) == 1
    assert auth.session.lease_token == "renewed-token"
    assert auth.accesses == ["Bearer renewed-token"] * 2
    auth.page._login.assert_not_called()


def test_first_login_without_saved_account_waits_for_user(auth):
    auth.account.return_value = None
    _sync(auth)
    auth.page._login.assert_called_once()
    assert not auth.accesses and not auth.challenges and not auth.logins
    _unchanged(auth)


@pytest.mark.parametrize("expired", [(401, 200), (200, "401")])
def test_expired_token_renews_once_then_other_window_reuses_login(auth, expired):
    auth.session.lease_token = "expired-token"
    auth.failures = [expired]
    _sync(auth)
    assert auth.session.lease_token == "renewed-token"
    assert auth.accesses == ["Bearer expired-token", "Bearer renewed-token", "Bearer renewed-token"]
    assert auth.challenges == 1
    assert auth.logins == [{**auth.account.return_value, "code": "", "uuid": ""}]
    auth.page._login.assert_not_called()

    # 弹出面板再同步时不重复登录，本地账单也不包含任何认证字段。
    auth.session.sync_month(auth.other, CUTOVER)
    auth.session.task.run()
    assert auth.accesses[-2:] == ["Bearer renewed-token"] * 2 and len(auth.accesses) == 5
    assert len(auth.logins) == auth.challenges == 1
    auth.account.assert_called_once_with()
    saved = auth.session.cache.read_bytes()
    assert b"renewed-token" not in saved and b"offline-secret" not in saved and b"offline-user" not in saved


@pytest.mark.parametrize("denied", [(403, 200), (200, "403")])
def test_forbidden_never_retries_with_saved_account(auth, denied):
    auth.session.lease_token = "restricted-token"
    auth.failures = [denied]
    _sync(auth)
    assert auth.accesses == ["Bearer restricted-token"]
    assert "没有账单权限" in auth.session.message
    assert not auth.logins and not auth.challenges
    auth.account.assert_not_called()
    auth.page._login.assert_not_called()
    _unchanged(auth)


@pytest.mark.parametrize("success", [False, True])
def test_explicit_token_never_falls_back_or_replaces_session_token(auth, success):
    auth.session.lease_token = "cached-token"
    if not success:
        auth.failures = [(200, 401)]
    _sync(auth, token="external-token")
    assert auth.accesses == ["Bearer external-token"] * (2 if success else 1)
    assert auth.session.lease_token == "cached-token"
    assert not auth.logins and not auth.challenges
    auth.account.assert_not_called()
    auth.page._login.assert_not_called()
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


def test_temporary_login_never_reverts_to_previous_saved_account(auth):
    auth.session.lease_token = "temporary-token"
    auth.session.can_renew_lease = False
    auth.failures = [(401, 200)]
    _sync(auth)
    assert auth.accesses == ["Bearer temporary-token"]
    assert not auth.logins and not auth.challenges
    auth.account.assert_not_called()
    auth.page._login.assert_called_once()
    _unchanged(auth)


def test_captcha_goes_only_to_requesting_page_with_original_month(auth):
    auth.session.lease_token = "expired-token"
    auth.failures = [(401, 200)]
    auth.captcha = {"code": 200, "uuid": "offline-challenge", "img": "aGk="}
    _sync(auth)
    auth.page._login.assert_called_once()
    request, = auth.page._login.call_args.args
    assert request.page is auth.page and request.month == CUTOVER
    assert request.challenge == ("offline-challenge", b"hi")
    assert auth.challenges == 1 and not auth.logins and not auth.session.lease_token
    _unchanged(auth)


@pytest.mark.parametrize("fresh", [False, True])
def test_expired_again_returns_to_login_instead_of_looping(auth, fresh):
    auth.session.lease_token = "expired-token"
    auth.failures = [(401, 200), (200, 401)]
    _sync(auth, fresh=fresh)
    assert len(auth.logins) == auth.challenges == (0 if fresh else 1)
    assert len(auth.accesses) == (1 if fresh else 2)
    assert not auth.session.lease_token and "登录已失效" in auth.session.message
    auth.page._login.assert_called_once()
    _unchanged(auth)


@pytest.mark.parametrize("reply", [
    {"code": 500}, {"code": 200}, {"code": 200, "token": " "}, {"code": 200, "token": "invalid token"},
])
def test_failed_reauthentication_keeps_snapshot_and_requests_login(auth, reply):
    auth.session.lease_token = "expired-token"
    auth.failures = [(200, 401)]
    auth.login = reply
    _sync(auth)
    assert auth.accesses == ["Bearer expired-token"] and len(auth.logins) == 1
    auth.page._login.assert_called_once()
    assert auth.page._login.call_args.args[0].message and not auth.session.lease_token
    _unchanged(auth)


@pytest.mark.parametrize("delayed", [False, True])
def test_cancel_prevents_login_prompt_and_snapshot_update(auth, delayed):
    auth.captcha = {"code": 200, "uuid": "offline-challenge", "img": "aGk="}
    auth.session.sync_month(auth.page, CUTOVER)
    task = auth.session.task
    if delayed:
        # 验证码已返回，完成信号尚未送到界面，此时取消仍应阻止弹窗。
        result = task.action(task.cancel.is_set, task.signals.progress.emit)
        auth.session.cancel()
        auth.session._done(result)
    else:
        auth.session.cancel()
        task.run()
    assert auth.session.task is None and "已取消" in auth.session.message
    assert auth.challenges == int(delayed) and not auth.logins and not auth.accesses
    auth.page._login.assert_not_called()
    auth.other._login.assert_not_called()
    _unchanged(auth)
