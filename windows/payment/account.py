"""收款账号与运维接口分开保存，仅向配置门面传递密文。"""
import json

from core import app_settings, secrets


_KEY = "lease_credentials"


def saved_account():
    """凭据缺失或当前用户无法解密时，需要重新登录。"""
    payload = app_settings.get(_KEY)
    if not isinstance(payload, str) or not payload.startswith(secrets.ENC_PREFIX):
        return None
    try:
        data = json.loads(secrets.decrypt_secret(payload))
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    fields = ("username", "password")
    if all(isinstance(data.get(k), str) and data[k].strip() for k in fields):
        return {k: data[k] for k in fields}
    return None


def remember_account(credentials):
    """只保存验证通过的账号密码，验证码和登录令牌不进配置。"""
    account = {k: credentials[k] for k in ("username", "password")}
    raw = json.dumps(account, ensure_ascii=False)
    # encrypt_secret 在 DPAPI 不可用时返回原文。先验证密文，避免明文进入配置及其备份。
    encrypted = secrets.encrypt_secret(raw)
    if not encrypted.startswith(secrets.ENC_PREFIX) or secrets.decrypt_secret(encrypted) != raw:
        return False
    return app_settings.set(_KEY, encrypted)


def forget_account():
    return app_settings.remove(_KEY)
