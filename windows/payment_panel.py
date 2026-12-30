"""用 python -m windows.payment_panel 独立启动设备收款。"""
from windows.payment import PaymentHub, PaymentWindow
from windows.payment.window import main

__all__ = ["PaymentHub", "PaymentWindow", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
