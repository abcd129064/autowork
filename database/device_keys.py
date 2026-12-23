# -*- coding: utf-8 -*-
"""设备业务码规范化与占位码识别（KD 局部 upsert 唯一性口径）。"""

# 这些值在上游代表“退单/无有效设备码”，同一日期会挂在大量不同 table_id 上。
NON_UNIQUE_DEVICE_CODES = frozenset({"TUIDANSHEBEI", "退单"})


def normalize_device_code(value) -> str:
    """去首尾空白；上游普通设备码中间不含空格，内部内容不擅自改写。"""
    return str(value or "").strip()


def is_unique_device_code(value) -> bool:
    code = normalize_device_code(value)
    return bool(code) and code.upper() not in {
        c.upper() for c in NON_UNIQUE_DEVICE_CODES}


def device_uid_for(value):
    """真实设备返回归一码；占位/空码返回 None，让唯一索引允许多行 NULL。"""
    code = normalize_device_code(value)
    return code if is_unique_device_code(code) else None
