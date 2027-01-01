"""主窗口与弹出面板共用的收款快照和后台任务。"""
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QLockFile, QObject, QStandardPaths, Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QApplication

from core.payment_ledger import CUTOVER, CollectionView, Ledger, read_history, sync_months
from database import backend, payment_db
from windows.payment.account import saved_account
from windows.payment.dialogs import PaymentDialog
from workers.payment_worker import LeaseExpiredError, PaymentTask, authenticate, captcha, fetch_bill_window, fetch_roster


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
    version: tuple | int | None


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
    assignment_finished = Signal(str)

    def __init__(self, parent, cache, source):
        super().__init__(parent)
        self.task = None
        self.message = ""
        self.lease_token = ""
        self.can_renew_lease = True
        self.ledger = Ledger()
        self.model = CollectionView(self.ledger)
        self._version = None
        # 共享账本由迁移工具初始化，客户端打开页面时只读，避免两台电脑相互覆盖清单。
        self.shared = cache is None and payment_db.enabled()
        self.auto_roster = cache is None and not self.shared
        self.saving = False
        self._assignment_message = ""
        self._conflict = ""
        self._generation = backend.mysql_settings_generation() if cache is None else None
        self._closed = False
        self._probe_error = ""
        self._probe = None
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(20_000)
        self._poll_timer.timeout.connect(self.poll_now)
        app = QApplication.instance()
        if self.shared and isinstance(app, QApplication):
            app.applicationStateChanged.connect(self._state_changed)
        self.cache = Path(cache) if cache else Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation)) / "AutoWork" / "device_payments.json"
        self.source = Path(source) if source else Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DesktopLocation)) / "设备支付状态.xlsx"

    def start(self):
        if self._closed:
            return
        if self.shared:
            if QApplication.instance():
                self._poll_timer.start()
            if self.needs_reload:
                self._load_shared()
            else:
                self.poll_now()
            return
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

    @property
    def needs_reload(self):
        return self.shared and (self._version is None or self._generation != backend.mysql_settings_generation())

    def _state_changed(self, state):
        if state == Qt.ApplicationState.ApplicationActive:
            self.poll_now()

    @staticmethod
    def _dialog_open():
        # 收款弹窗使用宿主遮罩，Qt 的 activeModalWidget 可能查不到。
        if not isinstance(QApplication.instance(), QApplication):
            return False
        return QApplication.activeModalWidget() is not None or any(
            dialog.isVisible() for window in QApplication.topLevelWidgets()
            for dialog in window.findChildren(PaymentDialog))

    def poll_now(self):
        """检查服务器版本，版本未变时保留当前页码和筛选。"""
        if not self.shared or self._closed or self.task or self._dialog_open():
            return
        if self.needs_reload:
            self._load_shared()
            return
        if self._probe:
            return
        version = self._version
        self._probe = PaymentTask(lambda *_: (version, payment_db.revision()))
        self._probe.signals.done.connect(self._checked)
        self._probe.signals.failed.connect(self._check_failed)
        QThreadPool.globalInstance().start(self._probe)

    def _checked(self, versions):
        # 检查期间可能刚写完一版，旧请求的结果不能干扰前台操作。
        self._probe = None
        before, latest = versions
        if self._closed or self.task or self._version != before or self._dialog_open():
            return
        if before != latest or self.needs_reload:
            self._load_shared()
        elif self._probe_error and self.message == self._probe_error:
            self._notify("已恢复连接，收款数据已是最新版本。")
        self._probe_error = ""

    def _check_failed(self, message):
        self._probe = None
        if not self._closed and not self.task and message != self.message:
            self._probe_error = message
            self._notify(message)

    def _load_shared(self):
        # 切换数据库后，即便两个库的版本号相同也要重新读取。
        generation = backend.mysql_settings_generation()
        if self._generation != generation:
            self._generation = generation
            self._version = None
        self.run(lambda *_: _Snapshot(*payment_db.load()), self._conflict + "正在读取共享收款数据", persist=False)

    def shutdown(self):
        self._closed = True
        self._poll_timer.stop()
        if self._probe:
            self._probe.cancel.set()
        self.cancel()

    def import_history(self, path):
        current = _Snapshot(self.ledger, self._version)

        def import_rows(*_):
            # 首次读取可能已取消或失败，先找回接口月份和人工归属再替换历史。
            base = current if self.shared or current.version or current.ledger.bindings else _read_snapshot(self.cache)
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
        """同步所选月和相邻账期，旧会话过期后整批最多重新登录一次。"""
        if self.task or not self.model.current or month < CUTOVER:
            return
        ledger = self.ledger
        cached = self.lease_token
        can_renew = self.can_renew_lease

        def sync(cancel, report):
            def fetch(access):
                batches, meta = fetch_bill_window(access, month, cancel, report)
                return ledger.synced_window(batches, meta)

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

        months = sync_months(month)
        self.run(sync, f"正在同步 {months[0]} 至 {months[-1]}")

    def _save(self, ledger, version):
        if (self._generation is not None and self._generation != backend.mysql_settings_generation()
                and payment_db.enabled()):
            raise _SnapshotError("已启用 MySQL，本次未写入本机。请重新打开设备收款。")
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
        if persist and self.needs_reload:
            self._load_shared()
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
        """本地修改立即落盘，共享模式在服务器确认后通知核对窗口。"""
        if self.task:
            self._notify("正在同步收款数据，暂时无法保存。")
            return False
        if self.needs_reload:
            self._load_shared()
            return False
        try:
            model = CollectionView(ledger)
            if self.shared:
                return self._store_shared(ledger, model, message)
            if ledger != self.ledger:
                self._version = self._save(ledger, self._version)
        except _SnapshotError as exc:
            self._notify(str(exc))
            return False
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            self._notify("收款数据保存失败，未修改原数据。")
            return False
        self.ledger, self.model = ledger, model
        self._notify(message)
        self.changed.emit(ledger, model)
        return True

    def _store_shared(self, ledger, model, message=""):
        if not model.current:
            self._failed("球桌清单为空，本次未保存。")
            return False
        # 保存只使用本次编辑起始时的版本，冲突后必须先读取新数据，不能自动重放旧账本。
        version, generation = self._version, self._generation

        def write(*_):
            if generation != backend.mysql_settings_generation():
                return "数据库设置已更改，本次未保存。"
            try:
                return ledger, model, payment_db.save(ledger, version)
            except payment_db.RevisionConflict:
                return "其他电脑已更新收款数据，本次未保存。"

        self.saving = True
        self._assignment_message = message
        self.task = PaymentTask(write)
        self.task.signals.done.connect(self._stored)
        self.task.signals.failed.connect(self._failed)
        self._notify("正在保存共享收款数据")
        QThreadPool.globalInstance().start(self.task)
        return True

    def _stored(self, result):
        if isinstance(result, str):
            self._version = None
            self._conflict = result
            self._failed(result)
            if not self._closed:
                self._load_shared()
            return
        ledger, model, version = result
        self._publish(ledger, model, version)

    def cancel(self):
        # 已交给数据库的事务可能刚好提交，不能把保存成功误报为取消。
        if self.task and not self.saving:
            self.task.cancel.set()
            self._notify("正在取消，保留上次结果。")

    def _progress(self, index, total):
        if self.task and not self.task.cancel.is_set():
            self._notify(f"正在核对月度账单　{index * 100 // max(1, total)}%")

    def _failed(self, message):
        self.task = None
        self.saving = False
        self._notify(message)
        if self._assignment_message:
            self._assignment_message = ""
            self.assignment_finished.emit(message)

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
        # 弹窗可能在版本检查之后才打开，等关闭后再刷新它所引用的行号。
        if self.shared and not self._persist and self._version is not None and self._dialog_open():
            self._failed("收款数据已更新，稍后重新读取。")
            return
        # 只在整个任务成功后接收读取到的版本，取消和失败都沿用内存中原来的快照。
        version = self._version
        if isinstance(result, _Snapshot):
            result, version = result
        try:
            model = CollectionView(result)
            if self._persist and result != self.ledger:
                if self.shared:
                    self._store_shared(result, model)
                    return
                if model.current:
                    version = self._save(result, version)
        except _SnapshotError as exc:
            self._failed(str(exc))
            return
        except (ValueError, KeyError, OSError, TypeError, AttributeError):
            self._failed("快照无法保存或校验失败，保留原数据。")
            return
        self._publish(result, model, version)

    def _publish(self, result, model, version):
        self.task = None
        self.saving = False
        self._version = version
        self.ledger, self.model = result, model
        self._notify("")
        self.changed.emit(result, model)
        if self._assignment_message:
            message, self._assignment_message = self._assignment_message, ""
            self.assignment_finished.emit(message)
        if self._conflict:
            self._notify(self._conflict + "已读取最新数据。")
            self._conflict = ""
