"""主窗口与弹出面板共用的收款快照和后台任务。"""
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QLockFile, QObject, QStandardPaths, QThreadPool, Signal

from core.payment_ledger import CUTOVER, CollectionView, Ledger, read_history
from windows.payment.account import saved_account
from workers.payment_worker import LeaseExpiredError, PaymentTask, authenticate, captcha, fetch_bills, fetch_roster


@dataclass(repr=False)
class _Synced:
    ledger: Ledger
    token: str


@dataclass
class _LoginRequest:
    page: object
    month: str
    challenge: tuple | None = None
    message: str = ""


class _Snapshot(NamedTuple):
    ledger: Ledger
    version: tuple | None


class _SnapshotError(ValueError):
    """快照不可读、已被替换或正在写入。"""


def _cache_version(path):
    # 原子替换可能写出相同大小的文件，文件编号能区分两次写入。
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    if not stat.st_size:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _read_snapshot(path):
    try:
        version = _cache_version(path)
        ledger = Ledger.load(path) if version else Ledger()
        if version == _cache_version(path):
            return _Snapshot(ledger, version)
    except (ValueError, KeyError, OSError, TypeError, AttributeError) as exc:
        raise _SnapshotError("本地快照无法读取，原文件已保留。请检查文件后重新打开程序。") from exc
    raise _SnapshotError("读取期间快照已更新，请重新打开程序。")


class PaymentSession(QObject):
    """主窗口和弹出面板共用一份快照，同一时间只允许一次预填或同步。"""

    changed = Signal(object, object)
    status = Signal(str)
    login_required = Signal(object)

    def __init__(self, parent, cache, source):
        super().__init__(parent)
        self.task = None
        self.message = ""
        self.lease_token = ""
        self.can_renew_lease = True
        self.ledger = Ledger()
        self.model = CollectionView(self.ledger)
        self._version = None
        self.auto_roster = cache is None
        self.cache = Path(cache) if cache else Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation)) / "AutoWork" / "device_payments.json"
        self.source = Path(source) if source else Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DesktopLocation)) / "设备支付状态.xlsx"

    def start(self):
        try:
            existing = _cache_version(self.cache)
        except OSError:
            self._notify("本地快照无法读取，请检查文件权限。")
            return
        if existing:
            self.run(lambda *_: _read_snapshot(self.cache), "正在读取本地快照", persist=False)
        elif self.source.is_file():
            self.import_history(self.source)
        else:
            self._notify("未找到设备支付状态表，请选择预填历史。")

    def import_history(self, path):
        current = _Snapshot(self.ledger, self._version)

        def import_rows(*_):
            # 首次读取可能已取消或失败，先找回接口月份和人工归属再替换历史。
            base = current if current.version or current.ledger.bindings else _read_snapshot(self.cache)
            return _Snapshot(base.ledger.imported(read_history(path)), base.version)

        self.run(import_rows, "正在预填 2026 年 1 至 11 月")

    def refresh_roster(self):
        """更新球桌管理清单，不发起收款登录或重新拉取账单。"""
        if self.task:
            return
        self.auto_roster = False
        ledger = self.ledger
        self.run(lambda cancel, _: ledger.with_roster(fetch_roster(cancel)), "正在更新球桌清单")

    def sync_month(self, page, month, *, token="", fresh=False):
        """优先用指定令牌或会话令牌，旧会话过期后最多重新登录一次。"""
        if self.task or not self.model.current or month < CUTOVER:
            return
        ledger = self.ledger
        cached = self.lease_token
        can_renew = self.can_renew_lease

        def sync(cancel, report):
            def fetch(access):
                bills, meta = fetch_bills(access, month, cancel, report, with_meta=True)
                return ledger.synced(month, bills, meta)

            # 环境令牌和手填令牌只用于本次请求，失败时不能自动换成另一个账号。
            if token:
                return fetch(token)
            if cached:
                try:
                    return fetch(cached)
                except LeaseExpiredError as exc:
                    if fresh or not can_renew:
                        return _LoginRequest(page, month, message=str(exc))

            # 只有重新登录才取验证码。需要人工输入时把这一次的图片和 uuid 交回原窗口。
            if cancel():
                raise InterruptedError
            account = saved_account() if can_renew else None
            if not account:
                return _LoginRequest(page, month)
            challenge = captcha()
            if cancel():
                raise InterruptedError
            if challenge[0]:
                return _LoginRequest(page, month, challenge)
            try:
                access = authenticate({**account, "uuid": "", "code": ""})
            except ValueError as exc:
                return _LoginRequest(page, month, message=str(exc))
            try:
                return _Synced(fetch(access), access)
            except LeaseExpiredError as exc:
                return _LoginRequest(page, month, message=str(exc))

        self.run(sync, f"正在同步 {month}")

    def _save(self, ledger, version):
        # 独立程序也可能在写同一快照，校验版本和替换文件必须持有同一把锁。
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(f"{self.cache}.lock")
        if not lock.tryLock(0):
            if lock.error() == QLockFile.LockError.PermissionError:
                raise _SnapshotError("本地快照没有写入权限。")
            raise _SnapshotError("本地快照正在写入，请稍后重试。")
        try:
            if version != _cache_version(self.cache):
                raise _SnapshotError("本地快照已变化，本次未保存。请重新打开程序。")
            ledger.save(self.cache)
            return _cache_version(self.cache)
        finally:
            lock.unlock()

    def run(self, action, message, *, persist=True):
        if self.task:
            return
        self._persist = persist
        self.task = PaymentTask(action)
        self.task.signals.failed.connect(self._failed)
        self.task.signals.done.connect(self._done)
        self.task.signals.progress.connect(self._progress)
        self._notify(message)
        QThreadPool.globalInstance().start(self.task)

    def _notify(self, message):
        self.message = message
        self.status.emit(message)

    def apply_local(self, ledger, message="已更新"):
        """本地映射修改立即生效并落盘，不占用后台同步任务。"""
        if self.task:
            self._notify("正在同步账单，请完成后再修改归属。")
            return False
        try:
            model = CollectionView(ledger)
            if ledger != self.ledger:
                self._version = self._save(ledger, self._version)
        except _SnapshotError as exc:
            self._notify(str(exc))
            return False
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            self._notify("归属保存失败，未修改原数据。")
            return False
        self.ledger, self.model = ledger, model
        self._notify(message)
        self.changed.emit(ledger, model)
        return True

    def cancel(self):
        if self.task:
            self.task.cancel.set()
            self._notify("正在取消，保留上次结果。")

    def _progress(self, index, total):
        if self.task and not self.task.cancel.is_set():
            self._notify(f"正在核对月度账单　{index} / {total}")

    def _failed(self, message):
        self.task = None
        self._notify(message)

    def _done(self, result):
        if self.task and self.task.cancel.is_set():
            self._failed("已取消，保留原数据。")
            return
        # 验证码交给发起同步的页面处理，其他页只恢复操作，不改动现有快照。
        if isinstance(result, _LoginRequest):
            self.lease_token = ""
            self.task = None
            self._notify(result.message or "等待收款后台登录。")
            self.login_required.emit(result)
            return
        if isinstance(result, _Synced):
            result, self.lease_token = result.ledger, result.token
        # 只在整个任务成功后接收读取到的版本，取消和失败都沿用内存中原来的快照。
        version = self._version
        if isinstance(result, _Snapshot):
            result, version = result
        try:
            model = CollectionView(result)
            if self._persist and model.current and result != self.ledger:
                version = self._save(result, version)
        except _SnapshotError as exc:
            self._failed(str(exc))
            return
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            self._failed("快照无法保存或校验失败，保留原数据。")
            return
        self.task = None
        self._version = version
        self.ledger, self.model = result, model
        self._notify("")
        self.changed.emit(result, model)
