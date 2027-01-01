# -*- coding: utf-8 -*-
"""配置存储门面：settings.json 按域拆分为 config/*.json。"""
import copy
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
from datetime import datetime

from core import app_paths

# 注意：路径统一经 app_paths.get_app_dir() 模块属性调用，保证测试 monkeypatch core.app_paths.get_app_dir 能生效

# 域定义

# 域 → 文件名
DOMAIN_FILES = {
    "aftersale": "aftersale.json",
    "perf": "perf.json",
    "database": "database.json",
    "credentials": "credentials.json",
    "ui": "ui.json",
    "paths": "paths.json",
    "remote": "remote.json",
    "misc": "misc.json",
}

# DPAPI 加密域：读盘自动解密、写盘自动加密
ENCRYPTED_DOMAINS = frozenset({"credentials", "database"})

# 顶层键 → 域
KEY_DOMAIN = {
    # aftersale
    "aftersale_cycle": "aftersale",
    "aftersale_cycle_recalc_pending": "aftersale",
    "aftersale_quick_phrases": "aftersale",
    "aftersale_last_creator": "aftersale",
    "aftersale_last_resolver": "aftersale",
    # 记住上次发生日期
    "aftersale_remember_occurred": "aftersale",
    "aftersale_last_occurred": "aftersale",
    # 记录自动刷新
    "aftersale_auto_refresh": "aftersale",
    "aftersale_auto_refresh_interval": "aftersale",
    # 录入页未提交草稿
    "aftersale_entry_draft": "aftersale",
    "aftersale_hidden_columns": "aftersale",
    "aftersale_page_size": "aftersale",
    # perf
    "perf_acrylic": "perf",
    "perf_animation": "perf",
    "perf_table_smooth": "perf",
    "performance_mode": "perf",          # 旧字段迁移后移除，兼容登记
    "perf_animation_aftersale": "perf",
    "perf_animation_video": "perf",
    "perf_table_smooth_aftersale": "perf",
    "perf_table_smooth_video": "perf",
    "perf_table_smooth_management": "perf",
    "perf_table_smooth_payment": "perf",
    "perf_table_smooth_remote": "perf",
    # 以下键由 core.perf 的 _persist 持久化，必须与 get_domain("perf")的读取域一致；此前漏登记导致 set 写入 misc.json 而读 perf.json，重启后开关失效
    # 读取保持只认 perf 域，避免 misc 历史误写值污染运行时表现
    "perf_table_scroll_blit": "perf",
    "perf_table_scroll_blit_v2": "perf",
    "perf_bigscreen_mode": "perf",
    "perf_lean_delegate": "perf",
    "perf_dpi_degrade_pixels": "perf",
    "perf_dpi_degrade_adaptive": "perf",
    # database
    "mysql_sync": "database",
    "data_retention": "database",
    # credentials
    # ssh_user/ssh_pass = 隧道设备凭据，与主面板 P2P 表单同键，在远程页「连接」XTCP 卡 / 主面板 / 统一设置页三处读写；tcp_ssh_user/tcp_ssh_pass = TCP 直连主机凭据——直连主机常是 frps 服务器、设备是 newbv，共用一个键会互相覆盖，表现为「改过 TCP 那边的账号密码后隧道 SSH 报认证失败」
    "ssh_user": "credentials",
    "ssh_pass": "credentials",
    "tcp_ssh_user": "credentials",
    "tcp_ssh_pass": "credentials",
    "upload_host": "credentials",
    "upload_port": "credentials",
    "upload_remote_dir": "credentials",
    "upload_user": "credentials",
    "upload_pass": "credentials",
    "sftp_default_remote_path": "credentials",
    "frpc_server": "credentials",
    "tcp_servers": "credentials",
    "api_credentials": "credentials",
    "lease_credentials": "credentials",
    "ai_vendor": "credentials",
    "ai_model": "credentials",
    "ai_api_keys": "credentials",
    "forensic_ai_analysis": "credentials",
    "deepseek_api_key": "credentials",
    "xtcp_secret_key": "credentials",
    # frps 感知通道：base_url/user/password
    "frps_admin": "credentials",
    # ui
    "startup_default_page": "ui",
    "panel_entry_popout": "ui",
    "dark_theme": "ui",
    "classic_layout": "ui",
    "theme_mode": "ui",
    "theme_color": "ui",
    "font_family": "ui",
    "font_size": "ui",
    "dpi_scale": "ui",
    "highlight_color": "ui",
    "log_highlight_rules": "ui",
    "home_log_exclude_frp": "ui",
    # paths
    "exe_dir": "paths",
    "videos_dir": "paths",
    "cipher_tool": "paths",
    "front_exe": "paths",
    "backend_exe": "paths",
    "newlog_excel_dir": "paths",
    "newlog_out_dir": "paths",
    "last_exe": "paths",
    "single_pending_root": "paths",
    "single_videos_root": "paths",
    "newlog_target_name": "paths",
    # 工具页·画质提升：ffmpeg / ffprobe 可执行文件路径。留空则退回 shutil.which 找 PATH；填了但文件不存在时不静默兜底，否则用户改错了路径却以为生效了
    "ffmpeg_path": "paths",
    "ffprobe_path": "paths",
    # remote
    "remote_sessions": "remote",
    "restore_remote_sessions": "remote",
    # SFTP 未完成传输队列：值为 {host:port: [记录...]}，只存操作类型与路径，重启/重连后由面板提示是否恢复
    "sftp_pending_queue": "remote",
    # misc
    "web_port": "misc",
    # SFTP 并行传输闸门：历史实现按未登记键落在 misc，登记于此仅为语义显式
    "sftp_max_concurrent_transfers": "misc",
    # 自动更新：更新源 base_url
    "update_base_url": "misc",
    "update_auto_check": "misc",
    # 工具页·单杆视频行为开关
    "single_random_session_code": "misc",
    "single_auto_open_dir": "misc",
    # 跑视频面板：记住上次日期 + 记录自动刷新
    "ledger_remember_occurred": "misc",
    "ledger_last_occurred": "misc",
    "ledger_auto_refresh": "misc",
    "ledger_auto_refresh_interval": "misc",
    # 工作留痕面板：分类清单 = 内置 7 项 + 用户增改[{"name": 分类名, "active": bool}]
    # 落 config 而非 worklog_meta 表：分类是本机录入词汇，MySQL 模式下建表要人工 ALTER，且共享一份会让某人加的分类立刻出现在所有人下拉里
    "worklog_categories": "misc",
    # 工作留痕：常用模板、周工时目标、番茄钟设置与当日专注统计，都是本机偏好与计数
    "worklog_templates": "misc",
    "worklog_week_goal": "misc",
    "worklog_pomodoro_settings": "misc",
    "worklog_pomodoro_stats": "misc",
    "worklog_mindmap_links": "misc",
    # 连接质量与 frps 感知调度：interval_sec/enabled 等
    "frp_quality": "misc",
    # 开机静默预连：bool，启动后自动拉起 frpc 并预热打洞，让点 SSH/SFTP 秒连；未登记键也归 misc，登记于此使语义显式
    "frp_autostart": "misc",
    # 工具页·画质提升：参数集 / 历史 / 上次目录都归 misc，不新开域文件——它们都是单机偏好，既不同步 MySQL 也无凭据，多开一个 config/*.json 只会让「哪个文件存了什么」更难查
    "enhance_params": "misc",
    "enhance_history": "misc",
    "enhance_last_dir": "misc",
}

# 运行时状态

# 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
_lock = threading.RLock()
_cache: dict = {}          # domain -> 明文 dict
_migrated = False          # 惰性迁移只跑一次
# 域 -> 读失败原因：仅当「磁盘上确实有该域文件，但主文件与 .bak 都无法读出有效 dict」或主文件读取 OSError 时置位。用于阻止 update_domain 拿残缺 {} 合并写盘把原文件洗白
_read_errors: dict = {}
_recover_done = False      # 启动自愈兜底每次进程只做一次

# 外置配置快照根目录的环境变量覆盖键：测试与特殊部署经它隔离到指定目录，避免读写真实 %LOCALAPPDATA% 下的用户快照
BACKUP_DIR_ENV = "AUTOWORK_CONFIG_BACKUP_DIR"
_MIRROR_DIRNAME = "mirror"
_PRE_UPDATE_DIRNAME = "pre_update"
PRE_UPDATE_KEEP = 5        # 更新前时间点快照保留最近 N 份
# 根目录需随配置一起备份/恢复的小型持久文件
ROOT_CONFIG_FILES = (
    "frpc_xtcp_panel.toml", "frpc_xtcp.toml", "frpc_xtcp_meta.json",
    "settings.json.bak",
)


# 路径

def config_dir() -> str:
    """config/ 目录。"""
    return os.path.join(app_paths.get_app_dir(), "config")


def domain_path(domain: str) -> str:
    """域配置文件绝对路径。"""
    return os.path.join(config_dir(), DOMAIN_FILES.get(domain, f"{domain}.json"))


def legacy_settings_path() -> str:
    """旧 settings.json 路径。"""
    return os.path.join(app_paths.get_app_dir(), "settings.json")


# 日志与备份工具

def backup_root() -> str:
    """外置配置备份根目录。默认落 %LOCALAPPDATA%\\AutoWork\\config_backup；无 LOCALAPPDATA 时退回系统临时目录。环境变量 BACKUP_DIR_ENV 可显式指定。"""
    custom = os.environ.get(BACKUP_DIR_ENV, "").strip()
    if custom:
        return custom
    base = os.environ.get("LOCALAPPDATA", "").strip() or os.path.join(
        tempfile.gettempdir(), "AutoWork_local")
    return os.path.join(base, "AutoWork", "config_backup")


def _log(level: str, msg: str, error_type: str = "", detail: str = ""):
    """配置读写日志优先走 conn_logger 统一加锁与轮转写 autowork_conn.log，写不进去再退到外置备份目录。"""
    try:
        msg1 = str(msg).replace("\r", " ").replace("\n", " ")
        det1 = str(detail).replace("\r", " ").replace("\n", " ")[:500] if detail else ""
        from core.conn_logger import conn_logger
        if conn_logger._write(level, "CFG", msg1, error_type=error_type or None,
                              detail=det1 or None):
            return
    except Exception:
        pass
    # conn_logger 不可用（如内置 open 被替换或目录无权限）时的备用落盘
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        etype = f" | {error_type}" if error_type else ""
        msg1 = str(msg).replace("\r", " ").replace("\n", " ")
        det1 = str(detail).replace("\r", " ").replace("\n", " ")[:500] if detail else ""
        tail = f" | {det1}" if det1 else ""
        line = f"{ts} | {level} | [CFG]{etype} | {msg1}{tail}\n"
        p = os.path.join(backup_root(), "logs", "app_settings.log")
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass
    except Exception:
        pass


def _rmtree_force(path: str):
    """删除目录时容忍只读文件。"""
    def _onerr(func, p, _exc):
        # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
        try:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    try:
        shutil.rmtree(path, onexc=lambda f, p, e: _onerr(f, p, e))
    except TypeError:
        # Python <3.12 无 onexc 参数
        shutil.rmtree(path, onerror=_onerr)


def _has_any_domain_json(cdir: str) -> bool:
    """目录内是否存在至少一个域 json 文件。"""
    if not os.path.isdir(cdir):
        return False
    for fn in DOMAIN_FILES.values():
        if os.path.isfile(os.path.join(cdir, fn)):
            return True
    return False


def _load_json_file(path: str) -> dict:
    # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("config json root is not a dict")
    return data


def _write_text_atomic(path: str, text: str):
    """先写 .tmp 再 os.replace，避免写一半进程被杀留下 0 字节/半截 JSON。Windows 下目标带只读属性时 os.replace 会抛 PermissionError：去只读后重试。"""
    tmp = path + ".tmp"
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(tmp, "w", encoding="utf-8") as f:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.replace(tmp, path)
        except PermissionError:
            if os.path.isfile(path):
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _backup_existing_if_valid(path: str):
    """替换主文件前，把上一份「完整可解析」的磁盘文件原字节备份到 .bak。只有确认旧文件是合法 JSON dict 才覆盖 .bak：防止把刚产生的半截坏文件写进 .bak，把好备份也冲掉。"""
    if not os.path.isfile(path):
        return
    try:
        _load_json_file(path)
    except Exception:
        return
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    bak = path + ".bak"
    tmp_bak = bak + ".tmp"
    # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(path, "rb") as src, open(tmp_bak, "wb") as dst:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        try:
            os.replace(tmp_bak, bak)
        except PermissionError:
            if os.path.isfile(bak):
                os.chmod(bak, stat.S_IWRITE | stat.S_IREAD)
            os.replace(tmp_bak, bak)
    except OSError:
        # 备份失败不阻断主文件原子替换
        pass
    finally:
        if os.path.exists(tmp_bak):
            try:
                os.remove(tmp_bak)
            except OSError:
                pass


# 底层读写

def _try_read_backup(domain: str) -> tuple:
    """尝试读同域 .bak 并解密；成功返回 (data, True)，否则 ({}, False)。"""
    bak = domain_path(domain) + ".bak"
    if not os.path.isfile(bak):
        return {}, False
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        data = _load_json_file(bak)
        if domain in ENCRYPTED_DOMAINS:
            from core.secrets import decrypt_settings
            data = decrypt_settings(data)
        return data, True
    except Exception as e:
        _log("WARN", f"备份配置读取失败 domain={domain}", error_type=type(e).__name__,
             detail=str(e))
        return {}, False


def _read_domain_raw(domain: str) -> dict:
    """读域文件并解密；主文件损坏/读取异常时回退 .bak，并登记 _read_errors 防覆写。PermissionError 等权限错误不能静默等同「文件不存在」：否则设置页显示空白，用户或程序一保存就会把磁盘上原本完好的配置覆盖掉。"""
    path = domain_path(domain)
    if not os.path.isfile(path):
        _read_errors.pop(domain, None)
        return {}
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        data = _load_json_file(path)
        if domain in ENCRYPTED_DOMAINS:
            from core.secrets import decrypt_settings
            data = decrypt_settings(data)
    except (ValueError, UnicodeDecodeError) as e:
        # JSON 解析失败或编码损坏 → 回退 .bak；找不到备份才标 fatal 禁止写覆盖
        bak_data, ok = _try_read_backup(domain)
        if ok:
            # 连续完成业务方法调用以及日志和用户提示，每一步都在为下一句做铺垫
            _read_errors.pop(domain, None)
            _log("WARN", f"主配置损坏，已自动回退 .bak 备份 domain={domain}",
                 error_type=type(e).__name__, detail=str(e))
            return bak_data
        # 把中间变量计算和日志和用户提示放在一起做，处理完的结果直接给后面用
        _read_errors[domain] = f"corrupt: {e}"
        _log("ERROR", f"配置文件损坏且无可用 .bak 备份 domain={domain}",
             error_type=type(e).__name__, detail=str(e))
        return {}
    except OSError as e:
        # 权限不足/文件被独占：优先拿 .bak 展示，同时标 _read_errors 禁止合并覆写
        bak_data, ok = _try_read_backup(domain)
        _read_errors[domain] = f"read-error: {e}"
        if ok:
            _log("WARN", f"主配置读取失败，暂用 .bak 展示；恢复前禁止覆写 domain={domain}",
                 error_type=type(e).__name__, detail=str(e))
            return bak_data
        _log("ERROR", f"配置读取失败且无可用备份 domain={domain}", error_type=type(e).__name__,
             detail=str(e))
        return {}
    _read_errors.pop(domain, None)
    return data


def _write_domain_raw(domain: str, data: dict) -> bool:
    """整域原子落盘；写失败记日志并返回 False。"""
    from core.secrets import encrypt_settings
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    payload = encrypt_settings(data) if domain in ENCRYPTED_DOMAINS else data
    path = domain_path(domain)
    try:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    except (TypeError, ValueError) as e:
        _log("ERROR", f"配置序列化失败 domain={domain}", error_type=type(e).__name__,
             detail=str(e))
        return False
    # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
    try:
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        os.makedirs(config_dir(), exist_ok=True)
        _backup_existing_if_valid(path)
        _write_text_atomic(path, text)
        _read_errors.pop(domain, None)
        # 每次成功落盘后同步一份外置镜像：下次哪怕换目录运行或旧版 bat 更新弄丢 exe 旁 config/，下次启动都能从用户目录镜像自动找回
        _sync_mirror_snapshot()
        return True
    except OSError as e:
        _log("ERROR", f"配置写盘失败 domain={domain}", error_type=type(e).__name__,
             detail=f"{path}: {e}")
        return False


# 外置快照与启动自愈

def _sync_mirror_snapshot():
    """把当前各域 json 镜像到外置 mirror/ 目录。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        src_dir = config_dir()
        mdir = os.path.join(backup_root(), _MIRROR_DIRNAME)
        os.makedirs(mdir, exist_ok=True)
        for fn in DOMAIN_FILES.values():
            src = os.path.join(src_dir, fn)
            if not os.path.isfile(src):
                continue
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            dst = os.path.join(mdir, fn)
            tmp = dst + ".tmp"
            # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
            try:
                # 下面几步连续调用方法把这段流程走完，顺序有先后
                shutil.copyfile(src, tmp)
                os.replace(tmp, dst)
            except OSError:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
    except Exception as e:
        _log("WARN", "同步外置配置镜像失败（不影响本次配置写入）",
             error_type=type(e).__name__, detail=str(e))


def snapshot_for_update(app_dir: str) -> str:
    """更新安装前打一份带时间戳的配置外置快照。复制 config/ 与根目录 frp 持久配置到 %LOCALAPPDATA% 下独立目录；任何异常只记日志不抛出——快照是保险，不能反过来阻断正常升级。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    app_dir = os.path.normpath(app_dir)
    base = os.path.join(backup_root(), _PRE_UPDATE_DIRNAME)
    # 定长微秒时间戳：目录名字典序即时间先后顺序，裁剪最旧 N 份不会受同秒后缀干扰
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = os.path.join(base, stamp)
    idx = 1
    while os.path.exists(dest):
        # 先把数值累计准备好，再接着处理中间变量计算，几步连着做完
        idx += 1
        dest = os.path.join(base, f"{stamp}_{idx}")
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        src_cfg = os.path.join(app_dir, "config")
        if _has_any_domain_json(src_cfg):
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            os.makedirs(dest, exist_ok=True)
            shutil.copytree(src_cfg, os.path.join(dest, "config"),
                            dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("*.tmp", "*.bak"))
            for fn in ROOT_CONFIG_FILES:
                src_f = os.path.join(app_dir, fn)
                if os.path.isfile(src_f):
                    shutil.copy2(src_f, os.path.join(dest, fn))
        # 按目录名排序裁剪最旧快照
        if os.path.isdir(base):
            entries = sorted(d for d in os.listdir(base)
                             if os.path.isdir(os.path.join(base, d)))
            for old in entries[:-PRE_UPDATE_KEEP]:
                _rmtree_force(os.path.join(base, old))
        _log("INFO", f"更新前配置快照已保存: {dest}")
        return dest
    except Exception as e:
        _log("ERROR", f"更新前配置快照失败: {app_dir}",
             error_type=type(e).__name__, detail=str(e))
        return ""


def recover_missing_config_dir() -> str:
    """启动自愈：若 exe 旁 config/ 缺失或无任何域 json，从更新前备份自动恢复。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        cdir = config_dir()
        if _has_any_domain_json(cdir):
            return ""
        app_dir = os.path.normpath(app_paths.get_app_dir())
        # 非打包环境且无更新痕迹时，不用外置镜像灌入配置，防污染源码目录
        has_update_trace = (
            os.path.isdir(app_dir + "_old")
            or os.path.isfile(os.path.join(app_dir, "update_result.log"))
            or os.path.isfile(os.path.join(app_dir, ".update-pending"))
        )
        candidates = []
        old_cfg = os.path.join(app_dir + "_old", "config")
        if _has_any_domain_json(old_cfg):
            candidates.append(old_cfg)
        pre_base = os.path.join(backup_root(), _PRE_UPDATE_DIRNAME)
        if os.path.isdir(pre_base):
            snaps = sorted(d for d in os.listdir(pre_base)
                           if os.path.isdir(os.path.join(pre_base, d)))
            for name in reversed(snaps):
                sc = os.path.join(pre_base, name, "config")
                if _has_any_domain_json(sc):
                    candidates.append(sc)
                    break
        mirror = os.path.join(backup_root(), _MIRROR_DIRNAME)
        if (has_update_trace or getattr(sys, "frozen", False)) and \
                _has_any_domain_json(mirror):
            candidates.append(mirror)

        for src in candidates:
            # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
            try:
                # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
                os.makedirs(cdir, exist_ok=True)
                copied = 0
                for fn in DOMAIN_FILES.values():
                    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                    sf = os.path.join(src, fn)
                    df = os.path.join(cdir, fn)
                    if os.path.isfile(sf) and not os.path.isfile(df):
                        # 这一段连着处理业务方法调用和数值累计，前后顺序接起来看更清楚
                        shutil.copy2(sf, df)
                        copied += 1
                if copied > 0 or _has_any_domain_json(cdir):
                    # 配套恢复根目录 frp 配置：_old/config 与 pre_update/<ts>/config 的上一级就是旧安装根/快照根；mirror 无则自动跳过
                    base_dir = os.path.dirname(src)
                    for fn in ROOT_CONFIG_FILES:
                        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                        sf = os.path.join(base_dir, fn)
                        df = os.path.join(app_dir, fn)
                        if os.path.isfile(sf) and not os.path.isfile(df):
                            try:
                                shutil.copy2(sf, df)
                            except OSError:
                                pass
                    _log("WARN", f"检测到配置目录为空/缺失，已自动从备份恢复配置: {src}")
                    return src
            except OSError as e:
                _log("ERROR", f"从备份 {src} 恢复配置失败",
                     error_type=type(e).__name__, detail=str(e))
    except Exception as e:
        _log("ERROR", "配置自愈检查异常", error_type=type(e).__name__, detail=str(e))
    return ""


# 域级 API

def get_domain(domain: str) -> dict:
    """整域明文副本。"""
    _ensure_migrated()
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _lock:
        if domain not in _cache:
            _cache[domain] = _read_domain_raw(domain)
        return copy.deepcopy(_cache[domain])


def update_domain(domain: str, data: dict) -> bool:
    """合并写整域：锁内读现值 → 用 data 覆盖同键 → 落盘 → 失效缓存。若磁盘上确有该域文件但本次读取失败，拒绝在空 dict 上合并覆写，防止把原配置里未涉及的键全部冲掉。"""
    _ensure_migrated()
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _lock:
        if domain not in _cache:
            _cache[domain] = _read_domain_raw(domain)
        if domain in _read_errors:
            _log("ERROR", f"拒绝合并写配置域 {domain}：读取异常未恢复"
                 f"（{_read_errors[domain]}），防止残缺字典覆盖原配置")
            return False
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        current = get_domain(domain)
        current.update(data)
        ok = _write_domain_raw(domain, current)
        if ok:
            _cache[domain] = current
        return ok


def replace_domain(domain: str, data: dict) -> bool:
    """整域覆写。"""
    _ensure_migrated()
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _lock:
        if domain not in _cache:
            _cache[domain] = _read_domain_raw(domain)
        if domain in _read_errors and not data:
            _log("ERROR", f"拒绝空字典覆写读取异常的域 {domain}")
            return False
        ok = _write_domain_raw(domain, dict(data))
        if ok:
            _cache[domain] = copy.deepcopy(data)
        return ok


def invalidate_cache():
    """清空进程缓存与读取失败标记。"""
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _lock:
        # 统一刷新这组控件的状态，避免有的能用有的还停在旧状态
        _cache.clear()
        _read_errors.clear()


# 键级 API

def domain_of(key: str) -> str:
    """键所属域。"""
    return KEY_DOMAIN.get(key, "misc")


def get(key: str, default=None):
    """按键读配置。"""
    value = get_domain(domain_of(key)).get(key, default)
    if isinstance(value, (dict, list)):
        return copy.deepcopy(value)
    return value


def set(key: str, value) -> bool:
    """按键写配置。"""
    return update_domain(domain_of(key), {key: value})


def remove(key: str) -> bool:
    """按键删除。"""
    # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
    d = domain_of(key)
    _ensure_migrated()
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _lock:
        if d not in _cache:
            _cache[d] = _read_domain_raw(d)
        if d in _read_errors:
            _log("ERROR", f"拒绝删除键 {key}：域 {d} 读取异常未恢复，防覆写")
            return False
        current = get_domain(d)
        if key not in current:
            return True
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        current.pop(key, None)
        ok = _write_domain_raw(d, current)
        if ok:
            _cache[d] = current
        return ok


def get_merged() -> dict:
    """全域合并视图。供「读整文件后多处取键」的调用点零逻辑改动迁移；加密域贡献明文值。"""
    # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
    merged: dict = {}
    _ensure_migrated()
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _lock:
        for domain in DOMAIN_FILES:
            merged.update(get_domain(domain))
    return merged


# 旧 settings.json 迁移

def migrate_legacy() -> bool:
    """旧 settings.json → config/*.json 按域分拣 + 改名 .bak 兜底。"""
    global _migrated
    # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
    with _lock:
        # 注意 main.py 启动会先显式调 migrate_legacy()：必须在迁移前先跑自愈，否则 _recover_done 置位会让随后的 _ensure_migrated 跳过自愈
        _ensure_recovered_locked()
        if _migrated:
            return False
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        _migrated = True
        legacy = legacy_settings_path()
        if not os.path.isfile(legacy):
            return False
        try:
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with open(legacy, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict) or not data:
            return False

        # 按键分拣
        per_domain: dict = {}
        for k, v in data.items():
            per_domain.setdefault(KEY_DOMAIN.get(k, "misc"), {})[k] = v

        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        os.makedirs(config_dir(), exist_ok=True)
        all_ok = True
        for domain, section in per_domain.items():
            merged = dict(section)
            if os.path.isfile(domain_path(domain)):
                # 已有域文件→ 只补缺键
                existing = _read_domain_raw(domain)
                if existing:
                    for k, v in section.items():
                        existing.setdefault(k, v)
                    merged = existing
            if not _write_domain_raw(domain, merged):
                all_ok = False

        # 全部域写盘成功才改名旧文件；部分失败时保留 settings.json 待下次启动重试
        if not all_ok:
            # 先把日志和用户提示准备好，再接着处理控件状态，几步连着做完
            _log("ERROR", "旧 settings.json 分拣迁移部分失败，保留原文件待重试")
            _cache.clear()
            return False
        try:
            os.replace(legacy,
                       os.path.join(app_paths.get_app_dir(), "settings.json.bak"))
        except OSError:
            pass
        _cache.clear()
        return True


def _ensure_recovered_locked():
    """锁内确保启动自愈已执行一次。"""
    global _recover_done
    if not _recover_done:
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        _recover_done = True
        recover_missing_config_dir()


def _ensure_migrated():
    """惰性初始化入口：任何读写前先跑启动自愈，再做旧 settings.json 迁移。"""
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _lock:
        _ensure_recovered_locked()
        if not _migrated:
            migrate_legacy()
