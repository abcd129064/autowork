# -*- coding: utf-8 -*-
"""配置存储门面：settings.json 按域拆分为 config/*.json（2026-09-06）

背景：settings.json 单文件堆积 50+ 顶层键，46 处调用点内联 open+json.load，
读写竞态（worker 线程与主线程读-改-写）与单文件膨胀问题并存。本模块把
配置按业务域拆分到 ``config/`` 目录下的独立 JSON 文件，统一收口读写：

- aftersale.json    售后面板（周期/常用句/上次填写人/重算待办标志）
- perf.json         性能开关（亚克力/动画/表格平滑滚动 + 面板覆盖）
- database.json     数据库（mysql_sync / data_retention）
- credentials.json  凭据与连接配置（ssh/upload/ai/frpc，DPAPI 加密域）
- ui.json           主题/字体/高亮
- paths.json        各工具路径
- remote.json       远程会话列表
- misc.json         杂项（web_port 等）+ 未登记键兜底

核心 API（调用点迁移约定）：
- ``get(key, default)`` / ``set(key, value)``：**按键自动路由**到所属域，
  替代旧「读整个 settings.json → 取键」的内联模式；
- ``get_domain(domain)`` / ``update_domain(domain, data)``：整域读写
  （返回/传入的均为**明文** dict 副本）；
- ``get_merged()``：全域合并视图，语义等同旧 settings.json 整文件，
  供「读整文件后多处取键」的调用点（main.py 主题初始化等）零逻辑改动迁移。

加密下沉：credentials / database 两个域标记为 DPAPI 加密域——读盘后自动
decrypt_settings（调用方拿到的即明文），写盘前自动 encrypt_settings；
core/secrets.py 的键清单原样复用，调用点无需再手动加解密。

迁移：``migrate_legacy()``（幂等，惰性触发 + main.py 显式调用）检测到
旧 settings.json 存在 → 按键分拣合并写入各域文件（已有域文件只补缺键）
→ 旧文件原子改名为 settings.json.bak 兜底可回滚。明文敏感字段在分拣
写盘时经 encrypt_settings 自动加密（原 secrets.migrate_settings_file
职责由本迁移覆盖）。

线程安全：全局 RLock 保护「读盘-解密-缓存」与「读-改-写-落盘」复合操作，
worker 线程与主线程并发写配置不再有丢更新窗口（原 P2-1 竞态随之消除）。

防丢加固（2026-12-24）：
- 写盘先写 `.tmp` 再 `os.replace` 原子替换，写前把上一份合法主文件备份为 `.bak`；
  目标只读时去只读重试一次；写/读异常写入 `logs/autowork_conn.log`（或外置备份目录日志）。
- 主文件损坏自动回退 `.bak`；读盘权限错误或无备份损坏记入 `_read_errors`，拒绝在空
  字典上合并覆写洗白原文件。
- 每次成功写盘自动向外置 `%LOCALAPPDATA%\\AutoWork\\config_backup`（环境变量
  `AUTOWORK_CONFIG_BACKUP_DIR` 可覆盖）同步 mirror 镜像；启动首次读写前若 exe 旁
  `config/` 缺失/为空（非 frozen 无更新痕迹除外）则按 `_old` → pre_update 快照 →
  mirror 顺序自动恢复。
"""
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

# 注意：路径统一经 app_paths.get_app_dir() 模块属性调用（不做 from 导入绑定），
# 保证测试 monkeypatch core.app_paths.get_app_dir 能生效（既有隔离约定）

# ==================== 域定义 ====================

# 域 → 文件名（config/ 目录下）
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

# DPAPI 加密域：读盘自动解密、写盘自动加密（键清单复用 core/secrets.py）
ENCRYPTED_DOMAINS = frozenset({"credentials", "database"})

# 顶层键 → 域（全量登记，覆盖旧 settings.json 全部 51 键 + 代码中
# 已支持的动态键如 perf_table_smooth_management；未登记键迁移时归 misc）
KEY_DOMAIN = {
    # ---- aftersale ----
    "aftersale_cycle": "aftersale",
    "aftersale_cycle_recalc_pending": "aftersale",
    "aftersale_quick_phrases": "aftersale",
    "aftersale_last_creator": "aftersale",
    "aftersale_last_resolver": "aftersale",
    # 记住上次发生日期（2026-09-16 需求，面板设置-售后台账）
    "aftersale_remember_occurred": "aftersale",
    "aftersale_last_occurred": "aftersale",
    # 记录自动刷新（2026-09-16 需求，面板设置-售后台账）
    "aftersale_auto_refresh": "aftersale",
    "aftersale_auto_refresh_interval": "aftersale",
    # 录入页未提交草稿（切换页签/关窗后恢复，提交成功即清）
    "aftersale_entry_draft": "aftersale",
    "aftersale_hidden_columns": "aftersale",
    "aftersale_page_size": "aftersale",
    # ---- perf ----
    "perf_acrylic": "perf",
    "perf_animation": "perf",
    "perf_table_smooth": "perf",
    "performance_mode": "perf",          # 旧字段（迁移后移除，兼容登记）
    "perf_animation_aftersale": "perf",
    "perf_animation_video": "perf",
    "perf_table_smooth_aftersale": "perf",
    "perf_table_smooth_video": "perf",
    "perf_table_smooth_management": "perf",
    "perf_table_smooth_remote": "perf",
    # 以下键由 core.perf 的 _persist（app_settings.set）持久化，必须与 get_domain("perf")
    # 的读取域一致；此前漏登记导致 set 写入 misc.json 而读 perf.json，重启后开关失效。
    # 读取保持只认 perf 域（不回退 misc），避免 misc 历史误写值污染运行时表现。
    "perf_table_scroll_blit": "perf",
    "perf_table_scroll_blit_v2": "perf",
    "perf_bigscreen_mode": "perf",
    "perf_lean_delegate": "perf",
    "perf_dpi_degrade_pixels": "perf",
    "perf_dpi_degrade_adaptive": "perf",
    # ---- database ----
    "mysql_sync": "database",
    "data_retention": "database",
    # ---- credentials（DPAPI）----
    # ssh_user/ssh_pass = 隧道（XTCP visitor）设备凭据，与主面板 P2P 表单同键，
    #   在远程页「连接」XTCP 卡 / 主面板 / 统一设置页三处读写；
    # tcp_ssh_user/tcp_ssh_pass = TCP 直连主机凭据（2026-10-04 拆分）——直连
    #   主机常是 frps 服务器（root）、设备是 newbv，共用一个键会互相覆盖，
    #   表现为「改过 TCP 那边的账号密码后隧道 SSH 报认证失败」。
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
    "ai_vendor": "credentials",
    "ai_model": "credentials",
    "ai_api_keys": "credentials",
    "forensic_ai_analysis": "credentials",
    "deepseek_api_key": "credentials",
    "xtcp_secret_key": "credentials",
    # frps 感知通道（2026-09-22 二期 P0）：base_url/user/password（password 走 DPAPI）
    "frps_admin": "credentials",
    # ---- ui ----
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
    # ---- paths ----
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
    # 工具页·画质提升（2026-11-06）：ffmpeg / ffprobe 可执行文件路径。
    # 留空则退回 shutil.which 找 PATH；填了但文件不存在时**不**静默兜底，
    # 否则用户改错了路径却以为生效了（video_enhance.locate_ffmpeg）
    "ffmpeg_path": "paths",
    "ffprobe_path": "paths",
    # ---- remote ----
    "remote_sessions": "remote",
    "restore_remote_sessions": "remote",
    # SFTP 未完成传输队列（2026-10-06 P2-2 步骤 1）：值为 {host:port: [记录...]}，
    # 只存操作类型与路径，重启/重连后由面板提示是否恢复
    "sftp_pending_queue": "remote",
    # ---- misc ----
    "web_port": "misc",
    # SFTP 并行传输闸门（P2-1）：历史实现按未登记键落在 misc，登记于此仅为语义显式
    "sftp_max_concurrent_transfers": "misc",
    # 自动更新（2026-09-20 S1-S5）：更新源 base_url（nginx 静态目录，
    # 下含 latest.json / AutoWork-*.zip / files/ 增量文件）
    "update_base_url": "misc",
    "update_auto_check": "misc",
    # 工具页·单杆视频行为开关（2026-09-07 二期）
    "single_random_session_code": "misc",
    "single_auto_open_dir": "misc",
    # 跑视频面板（2026-09 重构）：记住上次日期 + 记录自动刷新（仿售后域键）
    "ledger_remember_occurred": "misc",
    "ledger_last_occurred": "misc",
    "ledger_auto_refresh": "misc",
    "ledger_auto_refresh_interval": "misc",
    # 工作留痕面板（2026-11-06）：分类清单 = 内置 7 项 + 用户增改
    # [{"name": 分类名, "active": bool}]。落 config 而非 worklog_meta 表：
    # 分类是本机录入词汇，MySQL 模式下建表要人工 ALTER（既有红线），
    # 且共享一份会让某人加的分类立刻出现在所有人下拉里
    "worklog_categories": "misc",
    # 连接质量与 frps 感知调度（2026-09-22 二期）：interval_sec/enabled 等
    "frp_quality": "misc",
    # 开机静默预连（2026-09-23）：bool，启动后自动拉起 frpc 并预热打洞，
    # 让点 SSH/SFTP 秒连；未登记键也归 misc，登记于此使语义显式
    "frp_autostart": "misc",
    # 工具页·画质提升（2026-11-06）：参数集 / 历史 / 上次目录都归 misc，
    # 不新开域文件——它们都是单机偏好，既不同步 MySQL 也无凭据，
    # 多开一个 config/*.json 只会让「哪个文件存了什么」更难查
    "enhance_params": "misc",
    "enhance_history": "misc",
    "enhance_last_dir": "misc",
}

# ==================== 运行时状态 ====================

_lock = threading.RLock()
_cache: dict = {}          # domain -> 明文 dict（读盘解密后缓存；写后失效）
_migrated = False          # 惰性迁移只跑一次（防异常反复尝试拖慢启动）
# 域 -> 读失败原因：仅当「磁盘上确实有该域文件，但主文件与 .bak 都无法读出有效 dict」
# 或主文件读取 OSError 时置位。用于阻止 update_domain 拿残缺 {} 合并写盘把原文件洗白。
_read_errors: dict = {}
_recover_done = False      # 启动自愈兜底每次进程只做一次

# 外置配置快照根目录的环境变量覆盖键：测试与特殊部署经它隔离到指定目录，
# 避免读写真实 %LOCALAPPDATA% 下的用户快照。
BACKUP_DIR_ENV = "AUTOWORK_CONFIG_BACKUP_DIR"
_MIRROR_DIRNAME = "mirror"
_PRE_UPDATE_DIRNAME = "pre_update"
PRE_UPDATE_KEEP = 5        # 更新前时间点快照保留最近 N 份
# 根目录需随配置一起备份/恢复的小型持久文件（frp 持久配置等）
ROOT_CONFIG_FILES = (
    "frpc_xtcp_panel.toml", "frpc_xtcp.toml", "frpc_xtcp_meta.json",
    "settings.json.bak",
)


# ==================== 路径 ====================

def config_dir() -> str:
    """config/ 目录（app dir 下，随 exe 分发/运行时生成）"""
    return os.path.join(app_paths.get_app_dir(), "config")


def domain_path(domain: str) -> str:
    """域配置文件绝对路径"""
    return os.path.join(config_dir(), DOMAIN_FILES.get(domain, f"{domain}.json"))


def legacy_settings_path() -> str:
    """旧 settings.json 路径（迁移源）"""
    return os.path.join(app_paths.get_app_dir(), "settings.json")


# ==================== 日志与备份工具（纯标准库，不拉 Qt） ====================

def backup_root() -> str:
    """外置配置备份根目录（在 exe 目录之外，不受整目录换位或换解压目录影响）。

    默认落 %LOCALAPPDATA%\\AutoWork\\config_backup；无 LOCALAPPDATA 时退回系统
    临时目录。环境变量 BACKUP_DIR_ENV 可显式指定（测试隔离必须走它）。
    """
    custom = os.environ.get(BACKUP_DIR_ENV, "").strip()
    if custom:
        return custom
    base = os.environ.get("LOCALAPPDATA", "").strip() or os.path.join(
        tempfile.gettempdir(), "AutoWork_local")
    return os.path.join(base, "AutoWork", "config_backup")


def _log(level: str, msg: str, error_type: str = "", detail: str = ""):
    """写配置读写日志；优先写 app_dir/logs（与 conn_logger 同文件便于一次排查），
    若安装目录 logs 无权限写入则退写到外置备份根目录的 logs/ 下。绝不抛异常。"""
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        etype = f" | {error_type}" if error_type else ""
        # 正文里的换行压平成单行：事后按行 grep 时间戳/级别才不会漏判
        msg1 = str(msg).replace("\r", " ").replace("\n", " ")
        det1 = str(detail).replace("\r", " ").replace("\n", " ")[:500] if detail else ""
        tail = f" | {det1}" if det1 else ""
        line = f"{ts} | {level} | [CFG]{etype} | {msg1}{tail}\n"
        candidates = [
            os.path.join(app_paths.get_app_dir(), "logs", "autowork_conn.log"),
            os.path.join(backup_root(), "logs", "app_settings.log"),
        ]
        for p in candidates:
            try:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "a", encoding="utf-8") as f:
                    f.write(line)
                return
            except OSError:
                continue
    except Exception:
        pass


def _rmtree_force(path: str):
    """删除目录时容忍只读文件（Robocopy 拷来的 DLL/exe 常带只读属性）。"""
    def _onerr(func, p, _exc):
        try:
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
    """目录内是否存在至少一个域 json 文件（判断是否为有效配置目录）。"""
    if not os.path.isdir(cdir):
        return False
    for fn in DOMAIN_FILES.values():
        if os.path.isfile(os.path.join(cdir, fn)):
            return True
    return False


def _load_json_file(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("config json root is not a dict")
    return data


def _write_text_atomic(path: str, text: str):
    """先写 .tmp 再 os.replace，避免写一半进程被杀留下 0 字节/半截 JSON。

    Windows 下目标带只读属性时 os.replace 会抛 PermissionError：去只读后重试。
    """
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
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
    """替换主文件前，把上一份「完整可解析」的磁盘文件原字节备份到 .bak。

    只有确认旧文件是合法 JSON dict 才覆盖 .bak：防止把刚产生的半截坏文件
    写进 .bak，把好备份也冲掉。
    """
    if not os.path.isfile(path):
        return
    try:
        _load_json_file(path)
    except Exception:
        return
    bak = path + ".bak"
    tmp_bak = bak + ".tmp"
    try:
        with open(path, "rb") as src, open(tmp_bak, "wb") as dst:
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
        # 备份失败不阻断主文件原子替换（主文件有 .tmp+rename 保护）
        pass
    finally:
        if os.path.exists(tmp_bak):
            try:
                os.remove(tmp_bak)
            except OSError:
                pass


# ==================== 底层读写（无锁，仅供本模块内部使用） ====================

def _try_read_backup(domain: str) -> tuple:
    """尝试读同域 .bak 并解密；成功返回 (data, True)，否则 ({}, False)。"""
    bak = domain_path(domain) + ".bak"
    if not os.path.isfile(bak):
        return {}, False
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
    """读域文件并解密；主文件损坏/读取异常时回退 .bak，并登记 _read_errors 防覆写。

    PermissionError 等权限错误不能静默等同「文件不存在」：否则设置页显示空白，
    用户或程序一保存就会把磁盘上原本完好的配置覆盖掉。
    """
    path = domain_path(domain)
    if not os.path.isfile(path):
        _read_errors.pop(domain, None)
        return {}
    try:
        data = _load_json_file(path)
        if domain in ENCRYPTED_DOMAINS:
            from core.secrets import decrypt_settings
            data = decrypt_settings(data)
    except (ValueError, UnicodeDecodeError) as e:
        # JSON 解析失败或编码损坏 → 回退 .bak；找不到备份才标 fatal 禁止写覆盖
        bak_data, ok = _try_read_backup(domain)
        if ok:
            _read_errors.pop(domain, None)
            _log("WARN", f"主配置损坏，已自动回退 .bak 备份 domain={domain}",
                 error_type=type(e).__name__, detail=str(e))
            return bak_data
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
    """整域原子落盘（加密域先加密，写前留 .bak）；写失败记日志并返回 False"""
    from core.secrets import encrypt_settings
    payload = encrypt_settings(data) if domain in ENCRYPTED_DOMAINS else data
    path = domain_path(domain)
    try:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    except (TypeError, ValueError) as e:
        _log("ERROR", f"配置序列化失败 domain={domain}", error_type=type(e).__name__,
             detail=str(e))
        return False
    try:
        os.makedirs(config_dir(), exist_ok=True)
        _backup_existing_if_valid(path)
        _write_text_atomic(path, text)
        _read_errors.pop(domain, None)
        # 每次成功落盘后同步一份外置镜像：下次哪怕换目录运行或旧版 bat 更新弄丢
        # exe 旁 config/，下次启动都能从用户目录镜像自动找回（DPAPI 同用户可解）。
        _sync_mirror_snapshot()
        return True
    except OSError as e:
        _log("ERROR", f"配置写盘失败 domain={domain}", error_type=type(e).__name__,
             detail=f"{path}: {e}")
        return False


# ==================== 外置快照与启动自愈 ====================

def _sync_mirror_snapshot():
    """把当前各域 json 镜像到外置 mirror/ 目录（逐文件原子替换，失败不影响主写）。"""
    try:
        src_dir = config_dir()
        mdir = os.path.join(backup_root(), _MIRROR_DIRNAME)
        os.makedirs(mdir, exist_ok=True)
        for fn in DOMAIN_FILES.values():
            src = os.path.join(src_dir, fn)
            if not os.path.isfile(src):
                continue
            dst = os.path.join(mdir, fn)
            tmp = dst + ".tmp"
            try:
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
    """更新安装前打一份带时间戳的配置外置快照（保留最近 PRE_UPDATE_KEEP 份）。

    复制 config/ 与根目录 frp 持久配置到 %LOCALAPPDATA% 下独立目录；任何异常只记
    日志不抛出——快照是保险，不能反过来阻断正常升级。
    """
    app_dir = os.path.normpath(app_dir)
    base = os.path.join(backup_root(), _PRE_UPDATE_DIRNAME)
    # 定长微秒时间戳：目录名字典序即时间先后顺序，裁剪最旧 N 份不会受同秒后缀干扰
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = os.path.join(base, stamp)
    idx = 1
    while os.path.exists(dest):
        idx += 1
        dest = os.path.join(base, f"{stamp}_{idx}")
    try:
        src_cfg = os.path.join(app_dir, "config")
        if _has_any_domain_json(src_cfg):
            os.makedirs(dest, exist_ok=True)
            shutil.copytree(src_cfg, os.path.join(dest, "config"),
                            dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("*.tmp", "*.bak"))
            for fn in ROOT_CONFIG_FILES:
                src_f = os.path.join(app_dir, fn)
                if os.path.isfile(src_f):
                    shutil.copy2(src_f, os.path.join(dest, fn))
        # 按目录名（时间戳前缀）排序裁剪最旧快照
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
    """启动自愈：若 exe 旁 config/ 缺失或无任何域 json，从更新前备份自动恢复。

    候选源按优先级：同级 `<app_dir>_old/config` → 外置最新 pre_update 快照 →
    外置 mirror 镜像。恢复成功返回来源目录路径，无需恢复或失败返回空串。
    仅在「当前没有任何域配置文件」时触发，绝不覆盖用户现有的配置文件。
    """
    try:
        cdir = config_dir()
        if _has_any_domain_json(cdir):
            return ""
        app_dir = os.path.normpath(app_paths.get_app_dir())
        # 非打包环境（开发仓库）且无更新痕迹时，不用外置镜像灌入配置，防污染源码目录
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
            try:
                os.makedirs(cdir, exist_ok=True)
                copied = 0
                for fn in DOMAIN_FILES.values():
                    sf = os.path.join(src, fn)
                    df = os.path.join(cdir, fn)
                    if os.path.isfile(sf) and not os.path.isfile(df):
                        shutil.copy2(sf, df)
                        copied += 1
                if copied > 0 or _has_any_domain_json(cdir):
                    # 配套恢复根目录 frp 配置：_old/config 与 pre_update/<ts>/config 的上一级
                    # 就是旧安装根/快照根（frp toml 所在处）；mirror 无则自动跳过。
                    base_dir = os.path.dirname(src)
                    for fn in ROOT_CONFIG_FILES:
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


# ==================== 域级 API（加锁 + 缓存） ====================

def get_domain(domain: str) -> dict:
    """整域明文副本（深拷贝，调用方修改不影响缓存）"""
    _ensure_migrated()
    with _lock:
        if domain not in _cache:
            _cache[domain] = _read_domain_raw(domain)
        return copy.deepcopy(_cache[domain])


def update_domain(domain: str, data: dict) -> bool:
    """合并写整域：锁内 读现值 → 用 data 覆盖同键 → 落盘 → 失效缓存

    若磁盘上确有该域文件但本次读取失败（权限/损坏且无备份），拒绝在空 dict 上
    合并覆写，防止把原配置里未涉及的键全部冲掉。
    """
    _ensure_migrated()
    with _lock:
        if domain not in _cache:
            _cache[domain] = _read_domain_raw(domain)
        if domain in _read_errors:
            _log("ERROR", f"拒绝合并写配置域 {domain}：读取异常未恢复"
                 f"（{_read_errors[domain]}），防止残缺字典覆盖原配置")
            return False
        current = get_domain(domain)
        current.update(data)
        ok = _write_domain_raw(domain, current)
        if ok:
            _cache[domain] = current
        return ok


def replace_domain(domain: str, data: dict) -> bool:
    """整域覆写（不与现值合并；data 应包含该域全部键）"""
    _ensure_migrated()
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
    """清空进程缓存与读取失败标记（下次访问重读盘；外部手改配置文件后的刷新入口）"""
    with _lock:
        _cache.clear()
        _read_errors.clear()


# ==================== 键级 API（按键自动路由） ====================

def domain_of(key: str) -> str:
    """键所属域（未登记键归 misc 兜底）"""
    return KEY_DOMAIN.get(key, "misc")


def get(key: str, default=None):
    """按键读配置（自动路由到所属域；容器值返回深拷贝防缓存污染）"""
    value = get_domain(domain_of(key)).get(key, default)
    if isinstance(value, (dict, list)):
        return copy.deepcopy(value)
    return value


def set(key: str, value) -> bool:
    """按键写配置（合并写，域内其他键不动）"""
    return update_domain(domain_of(key), {key: value})


def remove(key: str) -> bool:
    """按键删除（迁移清理旧字段等场景）"""
    d = domain_of(key)
    _ensure_migrated()
    with _lock:
        if d not in _cache:
            _cache[d] = _read_domain_raw(d)
        if d in _read_errors:
            _log("ERROR", f"拒绝删除键 {key}：域 {d} 读取异常未恢复，防覆写")
            return False
        current = get_domain(d)
        if key not in current:
            return True
        current.pop(key, None)
        ok = _write_domain_raw(d, current)
        if ok:
            _cache[d] = current
        return ok


def get_merged() -> dict:
    """全域合并视图（语义等同旧 settings.json 整文件，明文）

    供「读整文件后多处取键」的调用点零逻辑改动迁移；加密域贡献明文值。
    """
    merged: dict = {}
    _ensure_migrated()
    with _lock:
        for domain in DOMAIN_FILES:
            merged.update(get_domain(domain))
    return merged


# ==================== 旧 settings.json 迁移 ====================

def migrate_legacy() -> bool:
    """旧 settings.json → config/*.json 按域分拣 + 改名 .bak 兜底

    - 幂等：settings.json 不存在（已迁移/全新安装）直接跳过；
    - 已存在的域文件只补缺键（不覆盖新值），可安全重跑；
    - 明文敏感字段随分拣写盘自动 DPAPI 加密（覆盖原
      secrets.migrate_settings_file 职责）；
    - 分拣完成后旧文件原子改名 settings.json.bak（可回滚）；
    - 全程异常不抛出（配置读写各调用点本就有缺省兜底）。
    """
    global _migrated
    with _lock:
        # 注意 main.py 启动会先显式调 migrate_legacy()：必须在迁移前先跑自愈，
        # 否则 _recover_done 置位会让随后的 _ensure_migrated 跳过自愈
        _ensure_recovered_locked()
        if _migrated:
            return False
        _migrated = True
        legacy = legacy_settings_path()
        if not os.path.isfile(legacy):
            return False
        try:
            with open(legacy, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict) or not data:
            return False

        # 按键分拣（未登记键归 misc）
        per_domain: dict = {}
        for k, v in data.items():
            per_domain.setdefault(KEY_DOMAIN.get(k, "misc"), {})[k] = v

        os.makedirs(config_dir(), exist_ok=True)
        all_ok = True
        for domain, section in per_domain.items():
            merged = dict(section)
            if os.path.isfile(domain_path(domain)):
                # 已有域文件（如上次迁移中断）→ 只补缺键
                existing = _read_domain_raw(domain)
                if existing:
                    for k, v in section.items():
                        existing.setdefault(k, v)
                    merged = existing
            if not _write_domain_raw(domain, merged):
                all_ok = False

        # 全部域写盘成功才改名旧文件；部分失败时保留 settings.json 待下次启动重试
        if not all_ok:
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
    """锁内确保启动自愈已执行一次（每次进程一次）。"""
    global _recover_done
    if not _recover_done:
        _recover_done = True
        recover_missing_config_dir()


def _ensure_migrated():
    """惰性初始化入口：任何读写前先跑启动自愈（若 config 缺失），再做旧 settings.json 迁移"""
    with _lock:
        _ensure_recovered_locked()
        if not _migrated:
            migrate_legacy()
