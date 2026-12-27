# -*- coding: utf-8 -*-
"""隧道 / 远程会话窗口合并包：window.py : TunnelPanelWindow 当前隧道列表窗口。"""

_EXPORTS = {
    # window
    "TunnelPanelWindow": "windows.remote_session.window",
    # remote_session_window
    "RemoteSessionWindow": "windows.remote_session.remote_session_window",
    # sftp_window
    "GLOBAL_SIGNALS": "windows.remote_session.sftp_window",
    "SFTPPanel": "windows.remote_session.sftp_window",
    "SFTPWindow": "windows.remote_session.sftp_window",
    # ssh_terminal
    "DEFAULT_SSH_COMMANDS": "windows.remote_session.ssh_terminal",
    "get_session_log_dir": "windows.remote_session.ssh_terminal",
    "SSHTerminalPanel": "windows.remote_session.ssh_terminal",
    "SshCommandEditDialog": "windows.remote_session.ssh_terminal",
    "SSHTerminalWindow": "windows.remote_session.ssh_terminal",
    # ansi_terminal
    "ANSITerminalWidget": "windows.remote_session.ansi_terminal",
    # rdp_window
    "RDPPanel": "windows.remote_session.rdp_window",
    "RDPWindow": "windows.remote_session.rdp_window",
    # conn_diag_panel
    "LOG_NAME": "windows.remote_session.conn_diag_panel",
    "parse_log_text": "windows.remote_session.conn_diag_panel",
    "load_all_records": "windows.remote_session.conn_diag_panel",
    "is_success_record": "windows.remote_session.conn_diag_panel",
    "is_conn_fail_record": "windows.remote_session.conn_diag_panel",
    "aggregate_stats": "windows.remote_session.conn_diag_panel",
    "ConnDiagPanel": "windows.remote_session.conn_diag_panel",
    "ConnDiagWidget": "windows.remote_session.conn_diag_panel",
    # forensic_report
    "FORENSIC_COMMANDS": "windows.remote_session.forensic_report",
    "CRASH_FORENSIC_COMMANDS": "windows.remote_session.forensic_report",
    "get_forensic_dir": "windows.remote_session.forensic_report",
    "build_forensic_report": "windows.remote_session.forensic_report",
    "build_crash_forensic_report": "windows.remote_session.forensic_report",
    "analyze_crash_evidence": "windows.remote_session.forensic_report",
    "ForensicWorker": "windows.remote_session.forensic_report",
}

__all__ = [
    # window
    "TunnelPanelWindow",
    # remote_session_window
    "RemoteSessionWindow",
    # sftp_window
    "GLOBAL_SIGNALS", "SFTPPanel", "SFTPWindow",
    # ssh_terminal
    "DEFAULT_SSH_COMMANDS", "get_session_log_dir",
    "SSHTerminalPanel", "SshCommandEditDialog", "SSHTerminalWindow",
    # ansi_terminal
    "ANSITerminalWidget",
    # rdp_window
    "RDPPanel", "RDPWindow",
    # conn_diag_panel
    "LOG_NAME", "parse_log_text", "load_all_records",
    "is_success_record", "is_conn_fail_record", "aggregate_stats",
    "ConnDiagPanel", "ConnDiagWidget",
    # forensic_report
    "FORENSIC_COMMANDS", "CRASH_FORENSIC_COMMANDS", "get_forensic_dir",
    "build_forensic_report", "build_crash_forensic_report",
    "analyze_crash_evidence", "ForensicWorker",
]


def __getattr__(name):
    """PEP 562：按需导入子模块。"""
    module_path = _EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    value = getattr(importlib.import_module(module_path), name)
    globals()[name] = value          # 缓存，后续取用直接命中
    return value


def __dir__():
    return sorted(set(globals()) | set(_EXPORTS))
