# -*- coding: utf-8 -*-
"""测量：SFTP 传输任务在「自建 Transport」与「共享 Transport」两种模式下的连接开销

背景
----
SFTPPanel 的传输任务现通过 `transport` provider 借用面板共享 Transport，每个任务
在自己的独立 SFTPClient/channel 上工作，绝不关闭共享 Transport；standalone 调用
（不传 transport 的 `SFTPOperationWorker`）仍保留每任务自建临时 Transport 的回退。
本脚本离线直接执行这两条真实代码路径并打印实测计数与耗时对比（不再只做反事实估算）。

两种模式
--------
默认（离线，无需网络/凭据）：把 paramiko.Transport / SFTPClient.from_transport 换成
计数假件，真实执行 `SFTPOperationWorker.run()` 分别测 standalone 与共享 provider 模式，
核对握手/认证次数、SFTP 开闭数，并验证「借用模式下共享 Transport 从未被 worker 关闭」
（`--connect-ms` 控制假 Transport 每次握手+认证的模拟耗时，默认 25ms）。

`--real host:port user`（需要真机凭据，默认只打印计划，加 --yes 才执行）：
在远端临时目录里真实上传 N 个小文件，分别测"每任务一条 Transport"与
"一条 Transport + N 条 channel"的墙钟时间，打印对比表并清理远端临时文件。
密码只从环境变量读（默认 AFT_SSH_PASS），不写日志、不进命令行。

用法
----
    python tools/probe/probe_sftp_transport_reuse.py                    # 离线结构测量
    python tools/probe/probe_sftp_transport_reuse.py --tasks 30 --connect-ms 40
    python tools/probe/probe_sftp_transport_reuse.py --real 49.235.34.253:22 root
    set AFT_SSH_PASS=xxx && python tools/probe/probe_sftp_transport_reuse.py --real ... --yes

本脚本只读代码 + 打桩，不改任何配置；真机模式只在自建临时目录里写小文件。
"""
import argparse
import os
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# ---- Qt DLL 引导（workers/network_workers.py 依赖 PySide6；同项目其它冒烟脚本） ----
import importlib.util as _iu                                        # noqa: E402
try:
    _spec = _iu.find_spec('PySide6')
    if _spec is not None:
        for _d in (list(_spec.submodule_search_locations or []) +
                   [os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                                 'System32')]):
            if _d and os.path.isdir(_d):
                try:
                    os.add_dll_directory(_d)
                except OSError:
                    pass
except Exception:
    pass

_SCRATCH = os.path.join(PROJECT_ROOT, "tools", "_scratch", "_probe_transport")


# ==================== 模式 A：离线结构测量 ====================

class _CountingTransport:
    """计数用的 Transport 替身：只统计握手/认证次数与耗时"""

    created = 0
    connected = 0
    closed = 0
    connect_ms = 25.0

    def __init__(self, addr, *args, **kwargs):
        _CountingTransport.created += 1
        self.addr = addr
        self.sock = None
        self.banner_timeout = None
        self.auth_timeout = None
        self._active = True

    def connect(self, username=None, password=None, **kwargs):
        _CountingTransport.connected += 1
        time.sleep(_CountingTransport.connect_ms / 1000.0)   # 模拟 TCP+SSH 握手 + 认证

    def open_session(self, *args, **kwargs):
        time.sleep(0.003)                                    # 模拟开一条 channel 的往返
        return None

    def is_active(self):
        return self._active

    def close(self):
        _CountingTransport.closed += 1
        self._active = False


class _CountingSFTP:
    """SFTPClient 替身：put/get 只搬运字节，stat 返回与本地一致的大小（大小校验要过）"""

    opened = 0
    puts = 0
    stats = 0

    def __init__(self, transport):
        _CountingSFTP.opened += 1
        self.transport = transport
        self._sizes = {}

    # -- 传输 --
    def put(self, local, remote, callback=None):
        _CountingSFTP.puts += 1
        size = os.path.getsize(local) if os.path.exists(local) else 0
        chunk = 4096
        sent = 0
        while sent < size:
            step = min(chunk, size - sent)
            sent += step
            if callback:
                callback(sent, size)
        self._sizes[remote] = size

    def get(self, remote, local, callback=None):
        size = self._sizes.get(remote, 0)
        if callback:
            callback(size, size)

    # -- 校验/其它 --
    def stat(self, path):
        _CountingSFTP.stats += 1

        class _Attr:
            st_size = 0
        attr = _Attr()
        attr.st_size = self._sizes.get(path, 0)
        return attr

    def remove(self, path):
        pass

    closed = 0

    def close(self):
        _CountingSFTP.closed += 1


def run_offline(tasks, concurrency, connect_ms, size_kb):
    import paramiko
    from workers import network_workers as nw

    os.makedirs(_SCRATCH, exist_ok=True)
    payload = os.path.join(_SCRATCH, "payload.bin")
    with open(payload, "wb") as f:
        f.write(b"x" * (size_kb * 1024))

    _CountingTransport.connect_ms = connect_ms
    paramiko.Transport = _CountingTransport                        # 打桩：只计数
    paramiko.SFTPClient.from_transport = staticmethod(_CountingSFTP)

    print("== 模式 A：离线结构实测（paramiko 已打桩，无网络） ==")
    print(f"参数：任务数 {tasks} · 模拟并发批次 {concurrency} · 单文件 {size_kb} KiB"
          f" · 模拟握手+认证 {connect_ms} ms")

    # A1：standalone 默认路径（不传 transport → 每任务自建临时 Transport）
    _CountingTransport.created = _CountingTransport.connected = _CountingTransport.closed = 0
    _CountingSFTP.opened = _CountingSFTP.closed = 0
    t_start = time.time()
    for i in range(tasks):
        w = nw.SFTPOperationWorker(("203.0.113.9", 22, "newbv", "pw"),
                                   "upload", payload, f"/tmp/probe/task_{i}.bin",
                                   file_size=size_kb * 1024)
        w.run()
    t_alone = time.time() - t_start
    a_created, a_auth, a_closed = (_CountingTransport.created,
                                   _CountingTransport.connected, _CountingTransport.closed)
    a_ch, a_sftp_closed = _CountingSFTP.opened, _CountingSFTP.closed

    # A2：共享 Transport 路径（传 provider，模拟面板实时借用当前连接）
    _CountingTransport.created = _CountingTransport.connected = _CountingTransport.closed = 0
    _CountingSFTP.opened = _CountingSFTP.closed = 0
    t_start = time.time()
    shared_t = paramiko.Transport(("203.0.113.9", 22))
    shared_t.connect(username="newbv", password="pw")
    for i in range(tasks):
        w = nw.SFTPOperationWorker(("203.0.113.9", 22, "newbv", "pw"),
                                   "upload", payload, f"/tmp/probe/task_{i}.bin",
                                   file_size=size_kb * 1024, transport=lambda: shared_t)
        w.run()
    t_shared = time.time() - t_start
    s_created, s_auth, s_closed = (_CountingTransport.created,
                                   _CountingTransport.connected, _CountingTransport.closed)
    s_ch, s_sftp_closed = _CountingSFTP.opened, _CountingSFTP.closed

    saved = t_alone - t_shared
    pct = (saved / t_alone * 100.0) if t_alone > 0 else 0.0
    print()
    print(f"{'指标':<26}{'自建 Transport(standalone)':>28}{'共享 Transport(面板现状)':>26}")
    print("-" * 82)
    print(f"{'Transport 创建次数':<26}{a_created:>28}{s_created:>26}")
    print(f"{'SSH 握手 + 认证次数':<26}{a_auth:>28}{s_auth:>26}")
    print(f"{'SFTP session/channel 开数':<26}{a_ch:>28}{s_ch:>26}")
    print(f"{'SFTP session 关闭次数':<26}{a_sftp_closed:>28}{s_sftp_closed:>26}")
    print(f"{'Transport close 次数':<26}{a_closed:>28}{s_closed:>26}")
    print(f"{'墙钟耗时(实测含模拟握手)':<26}{t_alone:>25.2f}s{t_shared:>23.2f}s")
    print()
    print(f"节省：{saved:.2f}s（{pct:.0f}%），全部来自少做的 {a_auth - s_auth} 次握手+认证。")

    # 结构断言：借来的 Transport 必须完好无损（close 次数只来自 standalone 阶段已清零，故此处为 0）
    ok = (s_created == 1 and s_auth == 1 and s_ch == tasks and s_sftp_closed == tasks
          and s_closed == 0 and shared_t.is_active()
          and a_created == tasks and a_closed == tasks and a_sftp_closed == tasks)
    print("资源边界核验：" + ("通过（每任务只开/关自己的 SFTP channel，共享 Transport 未被任何 worker 关闭）"
                            if ok else "失败！worker 关闭了共享 Transport 或计数不符"))
    print("真机实测：python tools/probe/probe_sftp_transport_reuse.py --real <host:port> <user> --yes")
    return 0 if ok else 1


# ==================== 模式 B：真机测量 ====================

def run_real(host, port, user, files, remote_dir, connect_ms_hint, confirm):
    import paramiko

    password = os.environ.get("AFT_SSH_PASS", "")
    if not password:
        print("缺少密码：请设置环境变量 AFT_SSH_PASS（不写命令行，避免进历史记录）")
        return 2

    os.makedirs(_SCRATCH, exist_ok=True)
    payload = os.path.join(_SCRATCH, "tiny.bin")
    with open(payload, "wb") as f:
        f.write(b"x" * 1024)

    print("== 模式 B：真机测量 ==")
    print(f"目标 {user}@{host}:{port} · 文件数 {files} · 远端目录 {remote_dir}")
    print("将执行：在远端建临时目录 → 上传 N 个小文件（两种方式）→ 删除临时目录")
    if not confirm:
        print("未加 --yes，仅打印计划，未连接。")
        return 0

    def _connect():
        t0 = time.time()
        transport = paramiko.Transport((host, port))
        transport.banner_timeout = 15
        transport.auth_timeout = 15
        transport.connect(username=user, password=password)
        return transport, time.time() - t0

    # 准备远端目录
    transport, first_cost = _connect()
    sftp = paramiko.SFTPClient.from_transport(transport)
    try:
        sftp.mkdir(remote_dir)
    except IOError:
        pass
    sftp.close()
    transport.close()

    # 方式一：每任务一条 Transport
    per_task = []
    t0 = time.time()
    for i in range(files):
        transport, cost = _connect()
        per_task.append(cost)
        sftp = paramiko.SFTPClient.from_transport(transport)
        try:
            sftp.put(payload, f"{remote_dir}/per_task_{i}.bin")
        finally:
            sftp.close()
            transport.close()
    t_per_task = time.time() - t0

    # 方式二：一条 Transport + N 条 channel
    t0 = time.time()
    transport, cost = _connect()
    connect_cost = cost
    channels = []
    try:
        for i in range(files):
            sftp = paramiko.SFTPClient.from_transport(transport)
            channels.append(sftp)
            sftp.put(payload, f"{remote_dir}/shared_{i}.bin")
    finally:
        for sftp in channels:
            try:
                sftp.close()
            except Exception:
                pass
        transport.close()
    t_shared = time.time() - t0

    # 清理
    transport, _ = _connect()
    sftp = paramiko.SFTPClient.from_transport(transport)
    try:
        for name in sftp.listdir(remote_dir):
            sftp.remove(f"{remote_dir}/{name}")
        sftp.rmdir(remote_dir)
    finally:
        sftp.close()
        transport.close()

    avg = sum(per_task) / max(1, len(per_task))
    print()
    print(f"{'指标':<30}{'每任务一条 Transport':>22}{'共享 Transport':>18}")
    print("-" * 70)
    print(f"{'总耗时':<30}{t_per_task:>21.2f}s{t_shared:>17.2f}s")
    print(f"{'Transport 创建次数':<30}{files:>22}{1:>18}")
    print(f"{'握手+认证次数':<30}{files:>22}{1:>18}")
    print(f"{'单次握手+认证(均值)':<30}{avg * 1000:>20.0f}ms{connect_cost * 1000:>16.0f}ms")
    print(f"{'可省':<30}{(t_per_task - t_shared):>21.2f}s"
          f"（{(t_per_task - t_shared) / t_per_task * 100:.0f}%）")
    print()
    print(f"外推：{files} 个文件的节省 ≈ {(avg) * (files - 1):.2f}s（线性，"
          f"与文件大小无关，纯握手/认证串行等待）")
    print("注：以上为真实墙钟，已删除远端临时目录；--connect-ms 只是离线模式用的模型值"
          f"（本次实测均值 {avg * 1000:.0f}ms，可回填到离线模式）。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="SFTP 每任务 Transport 复用测量（P0-5）")
    ap.add_argument("--tasks", type=int, default=30, help="离线模式任务数（默认 30）")
    ap.add_argument("--concurrency", type=int, default=3, help="模拟并发闸门（默认 3）")
    ap.add_argument("--connect-ms", type=float, default=25.0,
                    help="离线模式每次握手+认证的模型耗时（默认 25ms）")
    ap.add_argument("--size-kb", type=int, default=64, help="每个任务的文件大小（默认 64KiB）")
    ap.add_argument("--real", metavar="HOST:PORT", help="真机模式：目标 host:port")
    ap.add_argument("--user", default="root", help="真机模式用户名（默认 root）")
    ap.add_argument("--files", type=int, default=8, help="真机模式文件数（默认 8）")
    ap.add_argument("--dir", default=None, help="远端临时目录（默认 /tmp/aft_probe_<pid>）")
    ap.add_argument("--yes", action="store_true", help="真机模式确认执行（否则只打印计划）")
    args = ap.parse_args()

    if args.real:
        host, _, port = args.real.partition(":")
        if not host:
            print("--real 需要 host:port（端口可省，默认 22）")
            return 2
        remote_dir = args.dir or f"/tmp/aft_probe_{os.getpid()}"
        return run_real(host, int(port or 22), args.user, max(1, args.files),
                        remote_dir, args.connect_ms, args.yes)
    return run_offline(max(1, args.tasks), max(1, args.concurrency), args.connect_ms,
                       max(1, args.size_kb))


if __name__ == "__main__":
    sys.exit(main())
