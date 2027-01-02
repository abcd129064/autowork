"""租赁账单登录与验证码。"""
from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QHeaderView, QLabel, QTableWidget, QVBoxLayout, QWidget
from qfluentwidgets import (CaptionLabel, CheckBox, ComboBox, FluentIcon, LineEdit, PasswordLineEdit,
                            PrimaryPushButton, PushButton)

from windows.payment.account import forget_account, remember_account, saved_account
from windows.payment.common import SIZE, SPACE
from windows.payment.dialogs import PaymentDialog
from windows.table_skeleton import TableSkeleton
from workers.payment_worker import PaymentTask, authenticate, captcha, service_url


class PaymentPlaceholder(QWidget):
    """独立空表只画骨架，登录前不复用业务表的行、表头和选择状态。"""

    def __init__(self, parent):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE["md"], SPACE["sm"], SPACE["md"], SPACE["sm"])
        layout.setSpacing(SPACE["sm"])
        self.retry = PrimaryPushButton(FluentIcon.PEOPLE, "登录收款后台", self)
        layout.addWidget(self.retry, 0, Qt.AlignmentFlag.AlignRight)
        table = QTableWidget(0, 8, self)
        table.setFrameShape(QFrame.Shape.NoFrame)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        table.viewport().setAutoFillBackground(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setDefaultSectionSize(SIZE["table_row"])
        table.horizontalHeader().hide()
        table.verticalHeader().hide()
        layout.addWidget(table, 1)
        self.skeleton = TableSkeleton(table, delay_ms=0)
        self.skeleton.begin()


class LeaseLogin(PaymentDialog):
    """登录成功后按用户选择记住账号，验证码每次由后台决定。"""

    def __init__(self, parent, *, manage=False, challenge=None, error=""):
        super().__init__(parent, "收款后台登录", "登录" if manage else "同步账单", cancel="取消")
        self.session = parent.session
        self.saved = saved_account()
        self.token = ""
        self.save_failed = False
        self.task = None
        self.uuid = None
        self._submitting = False
        self._cancelled = False
        self._login_error = error

        root = self.viewLayout
        root.addWidget(CaptionLabel(service_url(), self))
        self.method = ComboBox(self)
        self.method.addItem("更换账号" if self.saved else "账号登录", userData="account")
        if not manage:
            self.method.addItem("已有令牌", userData="token")
        if self.saved:
            self.method.addItem("已保存账号", userData="saved")
            if manage or not error:
                self.method.setCurrentIndex(self.method.count() - 1)
        root.addWidget(self.method)
        self.username = LineEdit(self)
        self.username.setPlaceholderText("后台账号")
        if self.saved:
            self.username.setText(self.saved["username"])
        self.secret = PasswordLineEdit(self)
        root.addWidget(self.username)
        root.addWidget(self.secret)

        self.code = LineEdit(self)
        self.code.setPlaceholderText("验证码")
        self.image = QLabel(self)
        self.reload = PushButton("获取验证码", self)
        self.reload.clicked.connect(lambda: self._request_code())
        code_row = QHBoxLayout()
        for control in (self.code, self.image, self.reload):
            code_row.addWidget(control)
        root.addLayout(code_row)

        self.remember = CheckBox("记住账号和密码", self)
        self.remember.setChecked(True)
        root.addWidget(self.remember)
        self.message = CaptionLabel(self)
        self.message.setWordWrap(True)
        root.addWidget(self.message)
        self.forget = PushButton("忘记账号", self.buttonGroup)
        self.forget.setVisible(bool(self.saved))
        self.forget.clicked.connect(self._forget)
        self.buttonLayout.insertWidget(0, self.forget)

        self.code.returnPressed.connect(self.yesButton.click)
        self.secret.returnPressed.connect(self.yesButton.click)
        self.method.currentIndexChanged.connect(self._method_changed)
        self._method_changed()
        if challenge:
            self._code_ready(challenge)
        if error:
            self.message.setText(error)

    def _method_changed(self):
        # 已保存密码只在认证时使用，不填入可显示明文的输入框。
        stored = self.method.currentData() == "saved"
        token = self.method.currentData() == "token"
        self.secret.clear()
        self.code.clear()
        self.username.setReadOnly(stored)
        if stored:
            self.username.setText(self.saved["username"])
        self.secret.setPlaceholderText("后台令牌" if token else "后台密码")
        self.username.setVisible(not token)
        self.secret.setVisible(not stored)
        self.remember.setVisible(not token and not stored)
        self.code.setVisible(not token and self.uuid != "")
        self.image.setVisible(not token)
        self.reload.setVisible(not token)
        self.message.setText("令牌仅用于本次同步。" if token else
                             "账号已保存在本机。" if stored else "记住的账号和密码在本机加密保存。")
        (self.secret if token else self.code if stored else self.username).setFocus()

    def _forget(self):
        if not forget_account():
            self.message.setText("收款账号清除失败，请检查配置权限。")
            return
        self.session.lock("已清除本机收款账号。")
        self.saved = None
        self.method.setCurrentIndex(0)
        self.method.removeItem(self.method.count() - 1)
        self.method.setItemText(0, "账号登录")
        self.username.clear()
        self.secret.clear()
        self.forget.hide()
        self.message.setText("已清除本机收款账号。")

    def _start(self, action, callback, message):
        # 留下取消按钮，防止等待网络时重复提交或把返回的令牌记到另一账号。
        self.task = PaymentTask(action)
        self._busy(True)
        self.message.setText(message)
        self.task.signals.done.connect(callback)
        self.task.signals.failed.connect(self._failed)
        QThreadPool.globalInstance().start(self.task)

    def _busy(self, busy):
        for control in (self.method, self.username, self.secret, self.code, self.reload,
                        self.remember, self.forget, self.yesButton):
            control.setEnabled(not busy)

    def reject(self):
        self._cancelled = True
        if self.task:
            self.task.cancel.set()
            self.task = None
        super().reject()

    def _failed(self, message):
        if self._cancelled:
            return
        self.task = None
        # 只有带验证码提交的登录失败才换图。取图前清空 uuid，取图失败时不会循环请求。
        if self.uuid:
            self._login_error = message
            self._request_code()
            return
        self._busy(False)
        self._login_error = ""
        self.uuid = None
        self.image.clear()
        self.code.clear()
        self.message.setText(message)

    def _request_code(self, *, submit=False):
        self._submitting = submit
        self.code.clear()
        self.uuid = None
        self.image.clear()
        self._start(lambda *_: captcha(), self._code_ready, "正在获取验证码")

    def _code_ready(self, result):
        if self._cancelled:
            return
        self.task = None
        self._busy(False)
        uuid, image = result
        if uuid:
            pixmap = QPixmap()
            if not pixmap.loadFromData(image):
                self._failed("无法显示验证码，请重新获取。")
                return
            self.image.setPixmap(pixmap.scaledToHeight(SIZE["table_row"], Qt.TransformationMode.SmoothTransformation))
        self.uuid = uuid
        self.code.setVisible(bool(uuid))
        self.reload.setText("换一张")
        self.message.setText(self._login_error or ("请填写验证码。" if uuid else "本次登录无需验证码。"))
        self._login_error = ""
        if uuid:
            (self.code if self.username.text() else self.username).setFocus()
        elif self._submitting:
            self.validate()

    def validate(self):
        if self.task or self._cancelled:
            return False
        auth = self.credentials()
        if isinstance(auth, str):
            if auth.strip():
                return True
            self.message.setText("请填写后台令牌。")
        elif not auth["password"].strip():
            self.message.setText("请填写后台密码。")
        elif not auth["username"]:
            self.message.setText("请填写后台账号。")
        elif self.uuid is None:
            self._request_code(submit=True)
        elif self.uuid and not auth["code"]:
            self.message.setText("请填写验证码。")
        else:
            self._start(lambda *_: authenticate(auth, with_expiry=True), self._signed_in, "正在登录收款后台")
        return False

    def _signed_in(self, grant):
        if self._cancelled:
            return
        self.task = None
        unlocking = not self.session.check_access()
        if not self.session.sign_in(grant.token, grant.expires_at):
            self._failed("登录已失效，请重新登录。")
            return
        if self.method.currentData() != "saved" and self.remember.isChecked():
            self.save_failed = not remember_account(self.credentials())
        self.token = grant.token
        self.accept()
        if unlocking:
            self.session.start()

    def credentials(self):
        if self.method.currentData() == "token":
            return self.secret.text()
        account = self.saved if self.method.currentData() == "saved" else {
            "username": self.username.text().strip(), "password": self.secret.text()}
        return {**account, "code": self.code.text().strip(), "uuid": self.uuid}
