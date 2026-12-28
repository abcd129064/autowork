# -*- coding: utf-8 -*-
"""大华 SDK 封装：负责加载 NetSDK、管理全局初始化和设备登录会话。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as _wintypes
import logging
import os
import sys
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 三个模块级状态：已初始化标志、初始化互斥锁、模块命名空间缓存
_NETSDK_BOOTED = False
_NETSDK_LOCK = threading.Lock()
_NETSDK_MOD = None  # import 后的 NetSDK 模块命名空间缓存

# 同一会话两次配置请求的最小间隔，一次 submit 里连着多个请求也要节流
_CFG_MIN_GAP_S = 0.25

# SDK 原文错误串 → (处置建议, 归类)。归类决定调用方怎么处理：rejected=设备拒收这组参数
_ERR_HINTS = (
    ("verify returned data",
     "设备拒绝了这组参数（回包校验失败）：该档位或该组合本机不支持",
     "rejected"),
    ("does not support current operation",
     "该固件不支持这个配置项", "unsupported"),
    ("does not support this funcntion",
     "该配置名未被固件开放", "unsupported"),
    ("user parameter is illegal",
     "入参非法：结构体必填字段（dwSize / emFormatType / emCfgType）缺失或越界",
     "illegal"),
    ("no sufficient buffer",
     "回包超出缓冲区长度", "illegal"),
    ("protocol error",
     "链路协议超时：请求太密或隧道抖动", "transport"),
    ("network timeout", "链路超时", "transport"),
    ("can not operate right now", "设备忙：稍后重试", "transport"),
    ("have no operation right", "账号权限不足，配置被拒", "rejected"),
)


def classify_error(raw: str) -> tuple:
    """SDK 原始错误串 → (处置建议, 归类)；认不出的原样返回、归类 other。"""
    low = (raw or "").lower()
    for needle, hint, kind in _ERR_HINTS:
        if needle in low:
            return hint, kind
    return (raw or "未知错误"), "other"


class DahuaSdkError(Exception):
    """统一异常类型：把 SDK 错误码翻成中文原因再抛给调用方展示。"""
    def __init__(self, message: str, kind: str = "other"):
        # 连续完成业务方法调用以及实例字段赋值，每一步都在为下一句做铺垫
        super().__init__(message)
        self.kind = kind


# 加载
def _candidate_dirs() -> list:
    """按优先级列出 NetSDK 查找路径：环境变量优先，打包后先看解包目录再看 exe 同级。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    dirs = []
    env = os.environ.get("DAHUA_NETSDK_PATH")
    if env:
        dirs.append(env)
    # frozen 时 ROOT 指向 _MEIPASS 的临时目录，重启后路径就变了
    if getattr(sys, "frozen", False):  # PyInstaller：资源解包目录
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            dirs.append(os.path.join(meipass, "dahua"))
        dirs.append(os.path.join(os.path.dirname(sys.executable), "dahua"))
    dirs.append(os.path.join(ROOT, "vendor", "dahua"))
    return dirs


def bootstrap() -> None:
    """定位 vendor/dahua/NetSDK 并完成 SDK 全局初始化。"""
    global _NETSDK_BOOTED, _NETSDK_MOD
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _NETSDK_LOCK:
        if _NETSDK_BOOTED:
            return
        # 命中第一个完整包含 NetSDK.py 的候选就停：多个副本同时存在时
        for base in _candidate_dirs():
            pkg = os.path.join(base, "NetSDK")
            if not os.path.isfile(os.path.join(pkg, "NetSDK.py")):
                continue
            if base not in sys.path:
                sys.path.insert(0, base)
            # 让系统找到 Libs/win64 下的依赖 DLLSDK 自带 libeay32/ssleay32
            libs = os.path.join(pkg, "Libs", "win64")
            if os.path.isdir(libs) and hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(libs)
                except OSError:
                    pass
            from NetSDK import NetSDK as _ns  # noqa: PLC0415

            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            _NETSDK_MOD = _ns
            sdk = _ns.NetClient()
            sdk.InitEx(None)  # 断线回调由会话层按需接管
            _NETSDK_BOOTED = True
            logger.info("Dahua NetSDK 初始化完成（%s）", base)
            return
        # 所有候选都没命中：这是安装包缺文件而不是设备问题，错误消息里要直接给出修复路径，否则现场只会看到"登录失败"
        raise DahuaSdkError(
            "未找到大华 NetSDK 包（vendor/dahua/NetSDK）。"
            "可设置环境变量 DAHUA_NETSDK_PATH 指向包含 NetSDK/ 子目录的路径。"
        )


def sdk():
    """每次返回新的 NetClient，SDK 按句柄管会话，多路预览不能共用实例。"""
    bootstrap()
    return _NETSDK_MOD.NetClient()


def module():
    """取 NetSDK 模块入口，结构体统一从这里拿，保证是同一份定义。"""
    bootstrap()
    return _NETSDK_MOD


# 预览播放器
class _GdiPlayer:
    """拉 H.264 裸流给 play.dll 纯解码，转成 RGB 帧存内存供 Qt 自绘，完全不碰窗口直渲。

    直渲窗口要么与 DirectDraw 覆盖层抢合成导致鼠标/拖动闪屏，要么像素被背景半透明混合导致
    浅色主题下发白过曝。解码到内存再交给 Qt paintEvent 画 QImage，颜色由 Qt 全权决定，不闪不偏色。
    """

    _PLAY_DLL = None
    _LIB_LOCK = threading.Lock()

    class _FrameInfo(ctypes.Structure):
        _fields_ = [("nWidth", ctypes.c_long), ("nHeight", ctypes.c_long),
                    ("nStamp", ctypes.c_long), ("nType", ctypes.c_long),
                    ("nFrameRate", ctypes.c_long)]

    # 对应 fDecCBFun：(端口, 数据指针, 字节数, FRAME_INFO 指针, 用户指针, 保留参数)
    _DEC_CB = ctypes.WINFUNCTYPE(
        None, ctypes.c_long, ctypes.c_void_p, ctypes.c_long,
        ctypes.POINTER(_FrameInfo), ctypes.c_void_p, ctypes.c_long)

    @classmethod
    def _load_lib(cls):
        if cls._PLAY_DLL is not None:
            return cls._PLAY_DLL
        with cls._LIB_LOCK:
            if cls._PLAY_DLL is not None:
                return cls._PLAY_DLL
            dll_path = ""
            for base in _candidate_dirs():
                for cand in (os.path.join(base, "NetSDK", "Libs", "win64", "play.dll"),
                             os.path.join(base, "Libs", "win64", "play.dll")):
                    if os.path.isfile(cand):
                        dll_path = cand
                        if hasattr(os, "add_dll_directory"):
                            try:
                                os.add_dll_directory(os.path.dirname(cand))
                            except OSError:
                                pass
                        break
                if dll_path:
                    break
            lib = ctypes.CDLL(dll_path or "play.dll")
            L = ctypes.c_long
            lib.PLAY_GetFreePort.argtypes = [ctypes.POINTER(L)]
            lib.PLAY_GetFreePort.restype = _wintypes.BOOL
            lib.PLAY_ReleasePort.argtypes = [L]
            lib.PLAY_ReleasePort.restype = _wintypes.BOOL
            lib.PLAY_SetStreamOpenMode.argtypes = [L, ctypes.c_ulong]
            lib.PLAY_SetStreamOpenMode.restype = _wintypes.BOOL
            lib.PLAY_OpenStream.argtypes = [L, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
            lib.PLAY_OpenStream.restype = _wintypes.BOOL
            lib.PLAY_CloseStream.argtypes = [L]
            lib.PLAY_CloseStream.restype = _wintypes.BOOL
            lib.PLAY_InputData.argtypes = [L, ctypes.c_void_p, ctypes.c_ulong]
            lib.PLAY_InputData.restype = _wintypes.BOOL
            lib.PLAY_SetDecCBStream.argtypes = [L, ctypes.c_ulong]
            lib.PLAY_SetDecCBStream.restype = _wintypes.BOOL
            lib.PLAY_SetDecCallBack.argtypes = [L, cls._DEC_CB]
            lib.PLAY_SetDecCallBack.restype = _wintypes.BOOL
            lib.PLAY_Play.argtypes = [L, _wintypes.HWND]
            lib.PLAY_Play.restype = _wintypes.BOOL
            lib.PLAY_Stop.argtypes = [L]
            lib.PLAY_Stop.restype = _wintypes.BOOL
            cls._PLAY_DLL = lib
            return lib

    def __init__(self, lib=None):
        self._dll = lib or self._load_lib()
        self.port = 0
        self.play_id = 0
        self._opened = False
        self._stopped = False
        self._expected_dt = 0
        self._lock = threading.Lock()
        self._latest = None
        self._cb = None
        self._pull_cb = None
        self._sdk_client = None

    def start(self, sdk_client, login_id: int, hwnd: int, channel: int,
              sub_stream: bool) -> int:
        lib = self._dll
        port = ctypes.c_long(-1)
        if not lib.PLAY_GetFreePort(ctypes.byref(port)) or port.value < 0:
            raise DahuaSdkError("预览初始化失败：播放库没有空闲端口")
        self.port = int(port.value)
        self._sdk_client = sdk_client
        m = sdk_client._m
        try:
            # 0 表示实时流；先开好流、指定只回调视频解码数据，再 Play(NULL) 纯解码不上屏
            lib.PLAY_SetStreamOpenMode(self.port, 0)
            if not lib.PLAY_OpenStream(self.port, None, 0, 2 * 1024 * 1024):
                raise DahuaSdkError("预览初始化失败：播放流打开失败")
            # 1 表示视频流；解码回调必须在 Play 之前注册，Play 传空句柄就不向窗口直绘
            lib.PLAY_SetDecCBStream(self.port, 1)
            self._dec_cb_obj = self._DEC_CB(self._on_dec)
            if not lib.PLAY_SetDecCallBack(self.port, self._dec_cb_obj):
                raise DahuaSdkError("预览初始化失败：解码回调注册失败")
            if not lib.PLAY_Play(self.port, None):
                raise DahuaSdkError("预览初始化失败：解码启动失败")
            self._opened = True

            # emDataType=H264 时回调数据类型 = 1000 + 4 = 1004，为标准 Annex-B H.264 裸流
            in_param = m.NET_IN_REALPLAY_BY_DATA_TYPE()
            in_param.dwSize = m.sizeof(in_param)
            in_param.nChannelID = int(channel)
            in_param.hWnd = 0
            in_param.rType = (m.SDK_RealPlayType.Realplay_1 if sub_stream
                              else m.SDK_RealPlayType.Realplay)
            in_param.emDataType = m.EM_REAL_DATA_TYPE.H264
            self._expected_dt = 1000 + int(in_param.emDataType)
            in_param.cbRealDataEx = type(in_param.cbRealDataEx)(self._on_data)
            self._cb = in_param.cbRealDataEx
            out_param = m.NET_OUT_REALPLAY_BY_DATA_TYPE()
            out_param.dwSize = m.sizeof(out_param)
            play_id = m.NetClient.RealPlayByDataType(login_id, in_param, out_param, 8000)
            if not play_id:
                raise DahuaSdkError("启动预览失败：拉取码流失败")
            self.play_id = play_id
            return play_id
        except Exception:
            self.stop()
            raise

    def _on_data(self, _handle, dw_type, p_buffer, buf_size, _param, _user):
        try:
            if dw_type != self._expected_dt or not p_buffer or not buf_size:
                return
            with self._lock:
                if self._stopped or not self._opened or not self.port:
                    return
                self._dll.PLAY_InputData(self.port, p_buffer, buf_size)
        except Exception:  # noqa: BLE001
            logger.exception("预览码流喂入异常")

    def _on_dec(self, _port, p_buf, n_size, p_info, _user, _res):
        # 只保留最新一帧，解码器吐多快都不积压队列，实时预览零延迟累积
        try:
            if self._stopped or not p_buf or not p_info:
                return
            f = p_info.contents
            w, h, ntype = int(f.nWidth), int(f.nHeight), int(f.nType)
            # nType=3 为 T_IYUV（I420 平面 YUV420P），大小恒为 w*h*1.5
            if ntype != 3 or w <= 0 or h <= 0 or w % 2 or h % 2:
                return
            if int(n_size) != w * h * 3 // 2:
                return
            raw = ctypes.string_at(p_buf, n_size)
            rgb = self._i420_to_rgb(raw, w, h)
            with self._lock:
                if not self._stopped:
                    self._latest = (rgb, w, h)
        except Exception:  # noqa: BLE001 解码帧回调异常不能漏给 C 层
            logger.exception("解码帧转换异常")

    @staticmethod
    def _i420_to_rgb(raw: bytes, w: int, h: int) -> bytes:
        import numpy as np
        size = w * h
        uv_size = size // 4
        y = np.frombuffer(raw[:size], dtype=np.uint8).reshape(h, w).astype(np.float32)
        u = np.frombuffer(raw[size:size + uv_size], dtype=np.uint8).reshape(h // 2, w // 2).astype(np.float32)
        v = np.frombuffer(raw[size + uv_size:], dtype=np.uint8).reshape(h // 2, w // 2).astype(np.float32)
        # 色度平面升采样到全分辨率（最近邻，速度最快且预览足够清晰）
        u = u.repeat(2, axis=0).repeat(2, axis=1)
        v = v.repeat(2, axis=0).repeat(2, axis=1)
        y1 = 1.164383 * (y - 16.0)
        r = y1 + 1.596027 * (v - 128.0)
        g = y1 - 0.391762 * (u - 128.0) - 0.812968 * (v - 128.0)
        b = y1 + 2.017232 * (u - 128.0)
        rgb = np.clip(np.stack((r, g, b), axis=-1), 0, 255).astype(np.uint8)
        return rgb.tobytes()

    def pop_latest(self):
        with self._lock:
            item = self._latest
            self._latest = None
            return item

    def stop(self) -> None:
        # 先停上游拉流，再加锁关播放库；Stop 后官方会自动注销解码回调
        if self.play_id and self._sdk_client is not None:
            try:
                self._sdk_client._sdk.StopRealPlayEx(self.play_id)
            except Exception:  # noqa: BLE001
                pass
        self.play_id = 0
        with self._lock:
            self._stopped = True
            if self.port:
                if self._opened:
                    self._dll.PLAY_Stop(self.port)
                    self._dll.PLAY_CloseStream(self.port)
                    self._opened = False
                self._dll.PLAY_ReleasePort(self.port)
                self.port = 0
            self._latest = None
        self._cb = None
        self._dec_cb_obj = None


# 会话
class DahuaClient:
    """一台设备的登录会话，构造即登录，close 时登出。"""
    # 配置请求节流状态；真会话在 __init__ 里各自新建锁，这里只作默认值兜底
    _last_cfg = 0.0
    _pace_lock = None

    def __init__(self, host: str, port: int, user: str, password: str):
        """登录设备并读取序列号与通道数；失败直接抛 DahuaSdkError。"""
        # 把中间变量计算和实例字段赋值放在一起做，处理完的结果直接给后面用
        m = module()
        self._m = m
        self._sdk = m.NetClient()
        self._sdk.InitEx(None)
        in_param = m.NET_IN_LOGIN_WITH_HIGHLEVEL_SECURITY()
        in_param.dwSize = m.sizeof(in_param)  # ⚠ 必填，漏了 0ms 秒败
        # 字符串字段按 SDK 约定传 bytes；emSpecCap=TCP 表示走 SDK 自己的登录握手，不是明文传输
        in_param.szIP = host.encode()
        in_param.nPort = int(port)
        in_param.szUserName = user.encode()
        in_param.szPassword = password.encode()
        in_param.emSpecCap = m.EM_LOGIN_SPAC_CAP_TYPE.TCP
        in_param.pCapParam = None
        out_param = m.NET_OUT_LOGIN_WITH_HIGHLEVEL_SECURITY()
        out_param.dwSize = m.sizeof(out_param)
        self._login_id, dev_info, err_msg = self._sdk.LoginWithHighLevelSecurity(
            in_param, out_param)
        if not self._login_id:
            raise DahuaSdkError(f"登录失败：{err_msg}（{host}:{port}）")
        # 把中间变量计算和实例字段赋值放在一起做，处理完的结果直接给后面用
        self.host, self.port = host, int(port)
        self.serial = self._decode(dev_info, ("sSerialNumber", "szSerialNumber"))
        # 通道数缺省按 1：部分固件不回 nChanNum，按 1 处理比直接报错实用
        self.chan_num = int(getattr(dev_info, "nChanNum", 1) or 1)
        self._play_id = 0
        self._player = None
        # 上一次配置请求的时刻；_pace 用它补出最小间距
        self._last_cfg = 0.0
        self._pace_lock = threading.Lock()
        logger.info("大华登录成功 %s:%s serial=%s", host, port, self.serial)

    @staticmethod
    def _decode(info, names):
        """按候选字段名取字符串，取不到给空串，兼容不同固件的序列号字段名。"""
        for n in names:
            v = getattr(info, n, None)
            if v is None:
                continue
            b = v if isinstance(v, bytes) else bytes(v)
            return b.decode(errors="replace").strip("\x00").strip()
        return ""

    # 生命周期
    def close(self) -> None:
        """停预览并登出，可重复调用；设备已离线时报错也直接吞掉。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            self.realplay_stop()
            if getattr(self, "_login_id", 0):
                self._sdk.Logout(self._login_id)
        except Exception:  # noqa: BLE001 登出失败不应阻断调用方
            logger.warning("登出异常（忽略）", exc_info=True)
        finally:
            self._login_id = 0

    @property
    def login_id(self) -> int:
        """当前登录句柄；close() 之后为 0。"""
        return self._login_id

    # 预览
    def realplay_start(self, hwnd: int, channel: int = 0, sub_stream: bool = True,
                       use_gdi: bool = True) -> int:
        """起预览渲染到画布；默认走 GDI 软解防鼠标移动/拖动闪屏，失败自动回退 SDK 直渲。"""
        if self._play_id or self._player is not None:
            return self._play_id
        if use_gdi and self._stream_is_h264(channel, sub_stream):
            player = _GdiPlayer()
            try:
                pid = player.start(self, self._login_id, hwnd, channel, sub_stream)
            except Exception as exc:  # noqa: BLE001 缺播放库等环境异常时兜底回退
                player.stop()
                logger.warning("GDI 软解预览启动失败，回退 SDK 直渲：%s", exc)
            else:
                self._player = player
                return pid
        ptype = (self._m.SDK_RealPlayType.Realplay_1 if sub_stream
                 else self._m.SDK_RealPlayType.Realplay)
        play_id = self._sdk.RealPlayEx(self._login_id, channel, int(hwnd), ptype)
        if not play_id:
            raise DahuaSdkError(f"启动预览失败：{self._sdk.GetLastErrorMessage()}")
        self._play_id = play_id
        return play_id

    def _stream_is_h264(self, channel: int, sub_stream: bool) -> bool:
        """GDI 播放器吃的是 H.264 裸流，先确认当前流编码是 H.264，其它编码留给原直渲。"""
        try:
            info = self.encode_video(stream=4 if sub_stream else 1, channel=int(channel))
            return int(info.get("compression", 0)) == 7
        except Exception as exc:  # noqa: BLE001 读不到编码就不冒黑屏风险，走原直渲
            logger.warning("读取流编码失败，预览走原直渲：%s", exc)
            return False

    def pop_preview_frame(self):
        """取最新解码出的 RGB 帧 (bytes, w, h)，没有新帧返回 None。"""
        if self._player is not None:
            return self._player.pop_latest()
        return None

    def realplay_stop(self) -> None:
        """停止预览并释放句柄；没在预览时是空操作。"""
        if self._player is not None:
            self._player.stop()
            self._player = None
        if self._play_id:
            self._sdk.StopRealPlayEx(self._play_id)
            self._play_id = 0

    # 抓图
    def snap_to_file(self, path: str, channel: int = 0) -> str:
        """抓一张 JPEG 落盘，返回路径。走经典路径 SnapPictureEx + fSnapRev 回调。"""
        import time as _time
        m = self._m
        # 回调跑在 SDK 自己的线程里，用 Event + dict 把结果交回当前线程
        done = threading.Event()
        holder: dict = {}

        def on_snap(l_login_id, p_buf, rev_len, _encode_type, _cmd_serial, _user):
            # CmdSerial 由 SDK 内部生成，按 login_id 匹配即可
            if l_login_id != self._login_id or not rev_len:
                return
            import ctypes as _ct
            # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
            holder["data"] = _ct.string_at(p_buf, rev_len)
            done.set()

        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        cb = m.fSnapRev(on_snap)
        self._sdk.SetSnapRevCallBack(cb, 0)
        self._snap_cb = cb  # 防 GC
        # Quality=5、ImageSize=0 即原图 JPEG；InterSnap=0 表示不按间隔连拍
        par = m.SNAP_PARAMS(Channel=int(channel), Quality=5, ImageSize=0,
                            mode=0, InterSnap=0)
        if not self._sdk.SnapPictureEx(self._login_id, par):
            raise DahuaSdkError(f"抓图请求失败：{self._sdk.GetLastErrorMessage()}")
        # 6 秒上限：走隧道时正常抓图 1~2 秒，超过 6 秒基本是设备没回包
        if not done.wait(6.0):
            raise DahuaSdkError("抓图超时（6s 未收到图像回调）")
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(path, "wb") as f:
            f.write(holder["data"])
        return path

    # 云台
    def ptz(self, command: str, speed: int = 4, stop: bool = False) -> None:
        """方向/变倍/聚焦/光圈；command 见 PTZ_MAP；方向类按住发 start、松开发 stop。"""
        # 先把后面要用的几个中间值算好存成局部变量
        PTZ = self._m.SDK_PTZ_ControlType
        cmd = getattr(PTZ, command)
        # 速度夹在 1~8：SDK 只接受这个区间，而 0 在部分固件上表示"用设备默认值"，按住方向键会完全不动
        l1, l2, l3 = 0, max(1, min(8, int(speed))), 0
        if command in ("POINT_MOVE_CONTROL", "POINT_SET_CONTROL", "POINT_DEL_CONTROL"):
            l1, l2 = 0, l2  # param2 = 预置点序号
        # stop=True 才是停止指令：方向类按键必须在松开时再发一次，否则镜头会一直转下去，只能靠断电恢复
        if not self._sdk.PTZControlEx2(self._login_id, 0, cmd, l1, l2, l3, bool(stop)):
            raise DahuaSdkError(f"云台命令 {command} 失败：{self._sdk.GetLastErrorMessage()}")

    def ptz_preset(self, action: str, index: int) -> None:
        """预置点：action ∈ goto/set/del。"""
        PTZ = self._m.SDK_PTZ_ControlType
        # action 到控制类型的映射写死在这里：只有三种操作，而传错枚举值时 SDK 不会报错，只会静默无效
        cmd = {"goto": PTZ.POINT_MOVE_CONTROL,
               "set": PTZ.POINT_SET_CONTROL,
               "del": PTZ.POINT_DEL_CONTROL}[action]
        if not self._sdk.PTZControlEx2(self._login_id, 0, cmd, 0, int(index), 0, False):
            raise DahuaSdkError(f"预置点 {action}#{index} 失败：{self._sdk.GetLastErrorMessage()}")

    # 预置点列表
    _PRESET_MAX = 300

    def ptz_presets(self) -> list:
        """读取相机内预置点列表，返回 [{'index': int, 'name': str}] 按 index 升序。"""
        m = self._m
        # 预置点数组在 Python 侧分配，SDK 只负责填，调用期间数组必须活着
        arr = (m.NET_PTZ_PRESET * self._PRESET_MAX)()
        lst = m.NET_PTZ_PRESET_LIST()
        lst.dwSize = m.sizeof(lst)
        lst.dwMaxPresetNum = self._PRESET_MAX
        lst.pstuPtzPorsetList = m.cast(arr, m.POINTER(m.NET_PTZ_PRESET))
        try:
            st = int(m.EM_QUERY_DEV_STATE_TYPE.PTZ_PRESET_LIST)  # 0x0057
        except AttributeError:
            st = 0x57
        if not self._sdk.QueryDevState(self._login_id, st, lst,
                                       m.sizeof(lst), 0, 2000):
            raise DahuaSdkError(
                f"读取预置点列表失败：{self._sdk.GetLastErrorMessage()}")
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        aliases = self.preset_aliases()
        out = []
        for i in range(int(lst.dwRetPresetNum)):
            it = arr[i]
            # 设备是否写过自定义名看 bSetNameEx；没写过时 szNameEx 是空的
            raw = it.szNameEx if it.bSetNameEx else it.szName
            name = bytes(raw).split(b"\x00")[0].decode("gbk",
                                                       errors="replace").strip()
            idx = int(it.nIndex)
            # 设备默认名按未命名处理，改用本地别名；这批固件没有名称写入接口，别名只能存本地
            if not name or name == f"预置点{idx}":
                name = aliases.get(str(idx)) or name or f"预置点{idx}"
            out.append({"index": idx, "name": name})
        out.sort(key=lambda p: p["index"])
        return out

    def preset_aliases(self) -> dict:
        """本地预置点别名 {str(index): name}。"""
        from core import app_settings
        return (app_settings.get("dahua_preset_alias", {}) or {}).get(
            self.serial, {})

    def set_preset_alias(self, index: int, name: str) -> None:
        """本地保存预置点别名：固件不支持改名，只能按设备序列号存在本地。"""
        from core import app_settings
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        all_map = app_settings.get("dahua_preset_alias", {}) or {}
        dev = dict(all_map.get(self.serial, {}))
        dev[str(int(index))] = name
        all_map[self.serial] = dev
        app_settings.set("dahua_preset_alias", all_map)

    def ptz_supported(self, channel: int = 0) -> bool:
        """云台能力探测。⚠ 语义是 fail-open：查询失败/缓冲不够一律按「支持云台」处理。"""
        m = self._m
        try:
            state_type = int(m.EM_QUERY_DEV_STATE_TYPE.PTZ_LOCATION)  # 0x0036
        except AttributeError:
            state_type = 0x36
        ok = False
        for size in (512, 4096, 16384):  # 官方固件对缓冲长度敏感，逐级放大
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            buf = m.create_string_buffer(size)
            ok = bool(self._sdk.QueryDevState(self._login_id, state_type, buf,
                                              size, 0, 1000))
            if ok:
                return any(buf)  # 成功：内容全零/空 = 无云台
        logger.info("PTZ_LOCATION 查询失败（按支持云台处理）：%s",
                    self._sdk.GetLastErrorMessage())
        return True

    # 配置请求通道
    def _pace(self) -> None:
        """把相邻配置请求的间距补到 _CFG_MIN_GAP_S 以上。"""
        if self._pace_lock is None:
            self._pace_lock = threading.Lock()
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._pace_lock:
            wait = _CFG_MIN_GAP_S - (time.monotonic() - self._last_cfg)
            if wait > 0:
                time.sleep(wait)
            self._last_cfg = time.monotonic()

    def _cfg(self, api: str, *args):
        """GetConfig/SetConfig/GetNewDevConfig/SetNewDevConfig 的统一出口。"""
        self._pace()
        return getattr(self._sdk, api)(*args)

    def _fail(self, op: str) -> DahuaSdkError:
        """把 SDK 末位错误翻成「发生了什么 + 该怎么办」，带上失败归类。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        raw = str(self._sdk.GetLastErrorMessage() or "").strip()
        hint, kind = classify_error(raw)
        return DahuaSdkError(f"{op}失败：{hint}（SDK: {raw}）", kind)

    # OSD
    _BLEND_MAIN = 1     # EM_A_NET_EM_OSD_BLEND_TYPE.MAIN
    _BLEND_EXTRA1 = 2   # …EXTRA1
    _BLEND_PREVIEW = 6  # …PREVIEW

    def _osd_cfg(self, cfg_id: int, channel: int, struct_obj=None, read: bool = False):
        """读写一条 OSD 配置，按 read 选择 GetConfig / SetConfig。"""
        m = self._m

        def _call():
            if read:
                # GetConfig 的输出缓冲也要先填 dwSize，全零缓冲会报未初始化
                size = m.sizeof(struct_obj)
                buf = m.create_string_buffer(size)
                m.memmove(buf, m.byref(struct_obj), size)
                if not self._cfg("GetConfig", self._login_id, cfg_id, channel,
                                 buf, size, 2000, None):
                    raise self._fail(f"读取 OSD 配置({cfg_id})")
                return struct_obj.__class__.from_buffer_copy(buf)
            # ⚠ 官方包装 SetConfig 内部已做 byref(szInBuffer)，这里必须传结构体实例
            if not self._cfg("SetConfig", self._login_id, cfg_id, channel,
                             struct_obj, m.sizeof(struct_obj), 2000, 0, None):
                raise self._fail(f"写入 OSD 配置({cfg_id})")

        return self._with_retry(_call)

    def _with_retry(self, fn, retries: int = 1, pause: float = 0.4):
        """隧道下配置请求背靠背会 "Protocol error/timeout"。执行层另有节流，这里兜底重试。"""
        last: Exception | None = None
        for _ in range(retries + 1):
            try:
                return fn()
            except DahuaSdkError as e:
                last = e
                if getattr(e, "kind", "other") != "transport":
                    raise
                time.sleep(pause)
        raise last

    def _read_osd(self, cfg_id: int, channel: int, cls):
        """读 OSD 配置的标准模板：dwSize + emOsdBlendType=MAIN 均为必填读取键。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        m = self._m
        tpl = cls()
        tpl.dwSize = m.sizeof(tpl)
        tpl.emOsdBlendType = self._BLEND_MAIN
        return self._osd_cfg(cfg_id, channel, tpl, read=True)

    @staticmethod
    def _apply_front_rgb(st, rgb: tuple) -> None:
        """前景色白字等：nRed/nGreen/nBlue + 不透明 alpha。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        r, g, b = (int(v) & 0xFF for v in rgb)
        st.stuFrontColor.nRed, st.stuFrontColor.nGreen, st.stuFrontColor.nBlue = r, g, b
        st.stuFrontColor.nAlpha = 255

    def _fill_blend(self, st, blend_on: Optional[bool], rect_xy=None,
                    blends: Optional[list] = None) -> None:
        """每码流一次 SetConfig，编码和预览两条叠加都写，参数为 None 就保留现值。"""
        st.dwSize = self._m.sizeof(st)
        for blend in (self._BLEND_MAIN, self._BLEND_EXTRA1):
            st.emOsdBlendType = blend
            if blend_on is not None:
                st.bEncodeBlend = bool(blend_on) and (
                    blends is None or blend in blends)
            if rect_xy is not None:
                # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                st.stuRect.nLeft = st.stuRect.nTop = 0
                st.stuRect.nRight = st.stuRect.nBottom = 0
                st.stuRect.nLeft, st.stuRect.nTop = rect_xy
                st.stuRect.nRight, st.stuRect.nBottom = rect_xy
            yield st

    def osd_channel_title(self, channel: int = 0, text: Optional[str] = None,
                          show: Optional[bool] = None,
                          pos: Optional[tuple] = None,
                          front_rgb: Optional[tuple] = None,
                          blends: Optional[list] = None) -> dict:
        """通道标题：开关/位置+ 名称文字⚠ 开关/位置走读-改-写：先取设备现值再只改暴露字段。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        m = self._m
        cfg_id = int(m.NET_EM_CFG_OPERATE_TYPE.CFG_CHANNELTITLE)  # 1000
        if show is not None or pos is not None or front_rgb is not None:
            st = self._read_osd(cfg_id, channel, m.NET_OSD_CHANNEL_TITLE)
            if front_rgb is not None:
                self._apply_front_rgb(st, front_rgb)
            for st_i in self._fill_blend(st, show, pos, blends):
                self._osd_cfg(cfg_id, channel, st_i)
        name_applied: Optional[bool] = None
        if text is not None:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
                self._set_channel_name(channel, text)
                name_applied = True
            except DahuaSdkError as e:
                # 4238 固件实测 SetNewDevConfig 各种载荷都写不进通道名
                logger.warning("通道名称写入被固件拒绝（保留原名称）: %s", e)
                name_applied = False
        result = self.osd_channel_title_read(channel)
        if name_applied is not None:
            result["name_applied"] = name_applied
        return result

    def osd_channel_title_read(self, channel: int = 0) -> dict:
        """读回通道标题：位置/名称 + 主码流与预览码流各自的叠加开关。"""
        m = self._m

        def _read(blend: int):
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            st = m.NET_OSD_CHANNEL_TITLE()
            st.dwSize = m.sizeof(st)
            st.emOsdBlendType = blend
            return self._osd_cfg(1000, channel, st, read=True)

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        got_main = _read(self._BLEND_MAIN)
        got_pv = _read(self._BLEND_EXTRA1)
        return {"show": bool(got_main.bEncodeBlend),
                "show_main": bool(got_main.bEncodeBlend),
                "show_preview": bool(got_pv.bEncodeBlend),
                "pos": (int(got_main.stuRect.nLeft), int(got_main.stuRect.nTop)),
                "name": self._get_channel_name(channel)}

    def osd_time_title(self, channel: int = 0, show: Optional[bool] = None,
                       show_week: Optional[bool] = None,
                       pos: Optional[tuple] = None,
                       front_rgb: Optional[tuple] = None) -> dict:
        """时间标题，读-改-写语义同 osd_channel_title。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        m = self._m
        st = self._read_osd(1001, channel, m.NET_OSD_TIME_TITLE)  # 纯读/写前取基线共用
        if show is not None or pos is not None or show_week is not None \
                or front_rgb is not None:
            if front_rgb is not None:
                self._apply_front_rgb(st, front_rgb)
            for st_i in self._fill_blend(st, show, pos):
                if show_week is not None:  # 未指定时保留设备现值，勿覆盖
                    st_i.bShowWeek = bool(show_week)
                self._osd_cfg(1001, channel, st_i)
            # 写完重读：设备会把位置取整、日期格式归一化，回显以设备为准
            st = self._read_osd(1001, channel, m.NET_OSD_TIME_TITLE)  # 写后取新值
        return {"show": bool(st.bEncodeBlend), "show_week": bool(st.bShowWeek),
                "pos": (int(st.stuRect.nLeft), int(st.stuRect.nTop))}

    def osd_custom_text(self, channel: int, text: str, show: bool,
                        pos: tuple = (100, 100)) -> None:
        """自定义文字告示。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        m = self._m
        st = m.NET_OSD_CUSTOM_TITLE()
        st.dwSize = m.sizeof(st)
        st.emOsdBlendType = self._BLEND_MAIN
        # 只用第 1 条槽位：8 条是给设备端滚动告示用的，本工具只需要一条
        st.nCustomTitleNum = 1
        item = st.stuCustomTitle[0]
        # 设备只认 GBK，字段定长 1024，超长直接截断而不是报错
        item.szText = text.encode("gbk", errors="replace")[:1024]
        item.bEncodeBlend = bool(show)
        item.stuRect.nLeft, item.stuRect.nTop = pos
        # 矩形取同一个点：该字段实际是左上角坐标，宽高由设备按字号推算
        item.stuRect.nRight, item.stuRect.nBottom = pos
        self._osd_cfg(1002, channel, st)

    # 曝光 / 背光 / 音量
    def _cfg_struct(self, cfg_id: int, cls, channel: int = 0, cfg_type: int = 2):
        """通用读：cfg_type=2(NORMAL) 供带 emCfgType 的结构体使用。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        m = self._m
        st = cls()
        st.dwSize = m.sizeof(st)
        if hasattr(st, "emCfgType"):
            st.emCfgType = cfg_type
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        buf = m.create_string_buffer(m.sizeof(st))
        m.memmove(buf, m.byref(st), m.sizeof(st))
        if not self._cfg("GetConfig", self._login_id, cfg_id, channel, buf,
                         m.sizeof(st), 2000, None):
            raise self._fail(f"读取配置 0x{cfg_id:x}")
        return cls.from_buffer_copy(buf)

    def exposure(self, channel: int = 0) -> dict:
        g = self._with_retry(
            lambda: self._cfg_struct(1306, self._m.NET_VIDEOIN_EXPOSURE_NORMAL_INFO,
                                     channel))
        return {"mode": int(g.emExposureMode), "antiflicker": int(g.nAntiFlicker),
                "compensation": int(g.nCompensation), "gain": int(g.nGain),
                "gain_min": int(g.nGainMin), "gain_max": int(g.nGainMax)}

    def _rmw_cfg(self, read_fn, cfg_id, channel: int, updates, label: str) -> None:
        """RMW 写配置：只改非 None 项，读改写整体放进重试闭包，避免拿过期基线覆盖别人。"""
        def _apply():
            g = read_fn()
            for attr, conv, val in updates:
                if val is not None:
                    setattr(g, attr, conv(val))
            m = self._m
            if not self._cfg("SetConfig", self._login_id, cfg_id, channel, g,
                             m.sizeof(g), 2000, 0, None):
                raise self._fail(label)
        self._with_retry(_apply)

    def set_exposure(self, channel: int = 0, *, mode=None, antiflicker=None,
                     compensation=None, gain=None) -> dict:
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        cls = self._m.NET_VIDEOIN_EXPOSURE_NORMAL_INFO
        self._rmw_cfg(lambda: self._cfg_struct(1306, cls, channel), 1306, channel,
                      [("emExposureMode", int, mode), ("nAntiFlicker", int, antiflicker),
                       ("nCompensation", int, compensation), ("nGain", int, gain)],
                      "写入曝光")
        return self.exposure(channel)

    def backlight(self, channel: int = 0) -> dict:
        g = self._with_retry(
            lambda: self._cfg_struct(1309, self._m.NET_VIDEOIN_BACKLIGHT_INFO,
                                     channel))
        return {"mode": int(g.emBlackMode),
                "wide_dynamic": int(g.nWideDynamicRange),
                "glare": int(g.nGlareInhibition)}

    def set_backlight(self, channel: int = 0, *, mode=None,
                      wide_dynamic=None, glare=None) -> dict:
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        cls = self._m.NET_VIDEOIN_BACKLIGHT_INFO
        self._rmw_cfg(lambda: self._cfg_struct(1309, cls, channel), 1309, channel,
                      [("emBlackMode", int, mode),
                       ("nWideDynamicRange", int, wide_dynamic),
                       ("nGlareInhibition", int, glare)], "写入背光")
        return self.backlight(channel)

    def audio_volume(self, channel: int = 0) -> dict:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        m = self._m
        a = self._with_retry(
            lambda: self._cfg_struct(1202, m.NET_AUDIOIN_VOLUME_INFO, channel))
        b = self._with_retry(
            lambda: self._cfg_struct(1203, m.NET_AUDIOOUT_VOLUME_INFO, channel))
        return {"in": int(a.nVolume), "out": int(b.nVolume)}

    def set_audio_volume(self, channel: int = 0, *, vol_in=None,
                         vol_out=None) -> dict:
        m = self._m

        def _apply():
            if vol_in is not None:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                g = self._cfg_struct(1202, m.NET_AUDIOIN_VOLUME_INFO, channel)
                g.nVolume = int(vol_in)
                if not self._cfg("SetConfig", self._login_id, 1202, channel, g,
                                 m.sizeof(g), 2000, 0, None):
                    raise self._fail("写入输入音量")
            if vol_out is not None:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                g = self._cfg_struct(1203, m.NET_AUDIOOUT_VOLUME_INFO, channel)
                g.nVolume = int(vol_out)
                if not self._cfg("SetConfig", self._login_id, 1203, channel, g,
                                 m.sizeof(g), 2000, 0, None):
                    raise self._fail("写入输出音量")

        self._with_retry(_apply)
        return self.audio_volume(channel)

    # JSON 配置
    def json_config(self, name: str, channel: int = 0) -> dict:
        """GetNewDevConfig 取 JSON 配置的 params 段。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        m = self._m
        size = 131072
        buf = m.create_string_buffer(size)
        err = m.c_int(0)
        ok = self._with_retry(lambda: self._cfg(
            "GetNewDevConfig", self._login_id, name, channel, buf, size,
            err, 2000, None))
        if not ok:
            raise self._fail(f"读取 {name}")
        import json
        raw = buf.value.decode(errors="replace")
        if raw.count("{") > raw.count("}"):
            # 尾部缺花括号=被缓冲区截断，别再往下解析半截 JSON
            raise DahuaSdkError(
                f"读取 {name} 失败：回包超出 {size} 字节缓冲区，已截断",
                "illegal")
        try:
            return json.loads(raw).get("params", {})
        except ValueError as e:
            raise DahuaSdkError(f"{name} 回包不是 JSON：{e}", "illegal") from e

    def set_json_config(self, name: str, params: dict, channel: int = 0) -> None:
        """SetNewDevConfig 写 JSON。注意部分固件“接受但不落库”，调用方须读回校验。"""
        import json
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        m = self._m
        data = json.dumps(params, ensure_ascii=False).encode()
        err = m.c_int(0)
        ok = self._with_retry(lambda: self._cfg(
            "SetNewDevConfig", self._login_id, name, channel,
            m.create_string_buffer(data), len(data), err, 0, 2000))
        if not ok:
            raise self._fail(f"写入 {name}")

    @staticmethod
    def _rows(params: dict, key: str = "table") -> list:
        """把 JSON 配置的 table 归一成行列表：有的固件回 list，有的回 dict。"""
        t = params.get(key)
        if isinstance(t, list):
            return [r for r in t if isinstance(r, dict)]
        if isinstance(t, dict):
            return [t]
        return []

    @staticmethod
    def _active_row(rows: list) -> dict:
        """取当前生效的那一行色彩时段。VideoColor 按 TimeSection 分时段，首列 1/0 才是启用位。"""
        for r in rows:
            if str(r.get("TimeSection", "")).strip().startswith("1"):
                return r
        return rows[0] if rows else {}

    def video_color(self, channel: int = 0) -> dict:
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        rows = self._rows(self.json_config("VideoColor", channel))
        row = self._active_row(rows)
        return {k: int(row.get(k, 0)) for k in
                ("Brightness", "Contrast", "Saturation", "Gamma",
                 "Hue", "ChromaSuppress")}

    def set_video_color(self, channel: int = 0, **kw) -> dict:
        """改色彩：只动生效行，写后读回。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        params = self.json_config("VideoColor", channel)
        rows = self._rows(params)
        if not rows:
            raise DahuaSdkError("写入色彩失败：设备未回 VideoColor 表", "unsupported")
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        row = self._active_row(rows)
        valid = ("Brightness", "Contrast", "Saturation", "Gamma",
                 "Hue", "ChromaSuppress")
        for field in valid:
            v = kw.get(field.lower())
            if v is not None:
                row[field] = int(v)
        self.set_json_config("VideoColor", {"table": rows}, channel)
        return self.video_color(channel)

    def video_options(self, channel: int = 0) -> dict:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        rows = self._rows(self.json_config("VideoInOptions", channel))
        t = rows[0] if rows else {}
        return {"day_night": int(t.get("DayNightColor", 0)),
                "switch_mode": int(t.get("SwitchMode", 0)),
                "daynight_sensitivity": int(t.get("DayNightSensitivity", 0)),
                "daynight_delay": int(t.get("DayNightSwitchDelay", 0)),
                "white_balance": str(t.get("WhiteBalance") or ""),
                "color_temp": int(t.get("ColorTemperatureLevel", 0)),
                "gain_red": int(t.get("GainRed", 0)),
                "gain_blue": int(t.get("GainBlue", 0)),
                "focus_mode": int(t.get("FocusMode", 0)),
                "exposure_mode": int(t.get("ExposureMode", 0))}

    def set_video_options(self, channel: int = 0, **kw) -> dict:
        """改 VideoInOptions 只写给出的字段，没给的原样回写，写完读回。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        m = {"day_night": "DayNightColor", "switch_mode": "SwitchMode",
             "daynight_sensitivity": "DayNightSensitivity",
             "daynight_delay": "DayNightSwitchDelay",
             "white_balance": "WhiteBalance",
             "color_temp": "ColorTemperatureLevel",
             "gain_red": "GainRed", "gain_blue": "GainBlue",
             "focus_mode": "FocusMode"}
        params = self.json_config("VideoInOptions", channel)
        rows = self._rows(params)
        if not rows:
            raise DahuaSdkError("写入视频输入选项失败：设备未回 table",
                                "unsupported")
        table = rows[0]
        for k, field in m.items():
            if kw.get(k) is not None:
                table[field] = kw[k]
        self.set_json_config("VideoInOptions", {"table": table}, channel)
        return self.video_options(channel)

    def lighting(self, channel: int = 0) -> dict:
        row = self._active_row(self._rows(self.json_config("Lighting", channel)))
        return {"mode": str(row.get("Mode") or ""),
                "correction": int(row.get("Correction", 0))}

    def set_lighting(self, channel: int = 0, *, mode=None,
                     correction=None) -> dict:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        params = self.json_config("Lighting", channel)
        rows = self._rows(params)
        if not rows:
            raise DahuaSdkError("写入补光失败：设备未回 Lighting 表",
                                "unsupported")
        for row in rows:
            if mode is not None:
                row["Mode"] = mode
            if correction is not None:
                row["Correction"] = int(correction)
        self.set_json_config("Lighting", {"table": rows}, channel)
        return self.lighting(channel)

    # 图像属性
    _CFG_IMAGE_CTRL = 9601

    def _image_ctrl_struct(self, channel: int):
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        m = self._m
        st = m.NET_EM_CFG_VIDEO_IMAGE_CTRL_INFO()
        st.dwSize = m.sizeof(st)
        buf = m.create_string_buffer(m.sizeof(st))
        m.memmove(buf, m.byref(st), m.sizeof(st))
        if not self._cfg("GetConfig", self._login_id, self._CFG_IMAGE_CTRL,
                         channel, buf, m.sizeof(st), 2000, None):
            raise self._fail("读取图像属性")
        return m.NET_EM_CFG_VIDEO_IMAGE_CTRL_INFO.from_buffer_copy(buf)

    def image_ctrl(self, channel: int = 0) -> dict:
        """读镜像/翻转/旋转，注意 bMirror 是能力位，开关状态在 bHorizontalFlip 等字段。"""
        g = self._with_retry(lambda: self._image_ctrl_struct(channel))
        return {"supports_mirror": bool(g.bMirror),
                "supports_flip": bool(g.bFlip),
                "mirror": bool(g.bHorizontalFlip),
                "flip": bool(g.bVerticalFlip),
                "rotate": int(g.nRotate90),
                "stable": int(g.nStable),
                "stable_sensitivity": int(g.nStableSensitivity)}

    def set_image_ctrl(self, channel: int = 0, *, mirror=None, flip=None,
                       rotate=None) -> dict:
        """RMW 写镜像/翻转/旋转并返回新读；4238 实测镜像/翻转不落库、旋转被拒，调用方须比对返回值。"""
        self._rmw_cfg(lambda: self._image_ctrl_struct(channel), self._CFG_IMAGE_CTRL,
                      channel, [("bHorizontalFlip", bool, mirror),
                                ("bVerticalFlip", bool, flip),
                                ("nRotate90", int, rotate)], "写入图像属性")
        return self.image_ctrl(channel)

    # 编码配置
    STREAM_MAIN = 1    # EM_A_NET_EM_FORMAT_TYPE.EM_FORMAT_MAIN_NORMAL
    STREAM_EXTRA1 = 4  # EM_FORMAT_EXTRA1

    def _encode_video_struct(self, stream: int, channel: int = 0):
        """GetConfig(ENCODE_VIDEO=1100) 读指定码流的完整结构体。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        m = self._m
        st = m.NET_ENCODE_VIDEO_INFO()
        st.dwSize = m.sizeof(st)
        st.emFormatType = int(stream)
        # 与 _read_osd 同款：先把填好 dwSize/emFormatType 的结构体拷进缓冲
        buf = m.create_string_buffer(m.sizeof(st))
        m.memmove(buf, m.byref(st), m.sizeof(st))
        if not self._cfg("GetConfig", self._login_id, 1100, channel, buf,
                         m.sizeof(st), 2000, None):
            raise self._fail("读取编码配置")
        return m.NET_ENCODE_VIDEO_INFO.from_buffer_copy(buf)

    def encode_video(self, stream: int = STREAM_MAIN, channel: int = 0) -> dict:
        """读码流视频参数。stream: 1=主码流, 4=辅码流 1；channel 从 0 起。"""
        # 读取也重试：隧道下背靠背 GET 同样会偶发 Protocol error
        g = self._with_retry(
            lambda: self._encode_video_struct(stream, channel))
        return {"enable": bool(g.bVideoEnable),
                "compression": int(g.emCompression),
                "width": int(g.nWidth), "height": int(g.nHeight),
                "bitrate_control": int(g.emBitRateControl),
                "bitrate": int(g.nBitRate),
                "framerate": float(g.nFrameRate),
                "iframe_interval": int(g.nIFrameInterval),
                "image_quality": int(g.emImageQuality)}

    def set_encode_video(self, stream: int = STREAM_MAIN, *,
                         enable=None, compression=None, width=None, height=None,
                         bitrate=None, bitrate_control=None, framerate=None,
                         iframe_interval=None, image_quality=None,
                         channel: int = 0) -> dict:
        """RMW 写码流参数并返回新读；设备可能拒绝部分组合，调用方须比对返回值。"""
        self._rmw_cfg(lambda: self._encode_video_struct(stream, channel), 1100, channel,
                      [("bVideoEnable", bool, enable),
                       ("emCompression", int, compression),
                       ("nWidth", int, width), ("nHeight", int, height),
                       ("nBitRate", int, bitrate),
                       ("emBitRateControl", int, bitrate_control),
                       ("nFrameRate", float, framerate),
                       ("nIFrameInterval", int, iframe_interval),
                       ("emImageQuality", int, image_quality)], "写入编码配置")
        return self.encode_video(stream, channel)

    # 通道名称文字
    # 优先用 GetConfig/SetConfig 读写通道名，NewDevConfig 只作老固件兜底
    _CFG_ENCODE_CHANNELTITLE = 1108

    def _get_channel_name(self, channel: int) -> str:
        """读通道名称：优先编码配置，失败回落 NewDevConfig 文本。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        m = self._m
        st = m.NET_ENCODE_CHANNELTITLE_INFO()
        st.dwSize = m.sizeof(st)
        buf = m.create_string_buffer(m.sizeof(st))
        m.memmove(buf, m.byref(st), m.sizeof(st))
        if self._cfg("GetConfig", self._login_id, self._CFG_ENCODE_CHANNELTITLE,
                     channel, buf, m.sizeof(st), 2000, None):
            got = m.NET_ENCODE_CHANNELTITLE_INFO.from_buffer_copy(buf)
            return bytes(got.szChannelName).split(b"\x00")[0].decode(
                "gbk", errors="replace").strip()
        # 老固件没有 1108 配置项，只能从 NewDevConfig 的文本回包里抠字段
        return self._extract_channel_name_field(self._get_channel_name_raw(channel))

    def _set_channel_name(self, channel: int, text: str) -> None:
        """写通道名称：优先 1108 配置项，被拒时回落 NewDevConfig。两条路径都失败才抛异常。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        m = self._m
        st = m.NET_ENCODE_CHANNELTITLE_INFO()
        st.dwSize = m.sizeof(st)
        st.szChannelName = text.encode("gbk", errors="replace")[:255]
        if self._cfg("SetConfig", self._login_id, self._CFG_ENCODE_CHANNELTITLE,
                     channel, st, m.sizeof(st), 2000, 0, None):
            return
        # 老固件兜底：NewDevConfig
        raw = self._get_channel_name_raw(channel)
        # 回包是 JSON 说明是新固件，table 文本则是老固件，两种载荷不能混用
        if raw.lstrip().startswith("{"):
            import json
            data = json.dumps({"table": {"Name": text}},
                              ensure_ascii=False).encode()
        else:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            payload = self._build_channel_name_payload(
                self._extract_channel_name_field(raw), text)
            data = payload.encode("gbk")
        err = m.c_int(0)
        # 官方 SetNewDevConfig 包装会对缓冲区取 pointer，必须传 ctypes 缓冲区
        ok = self._cfg("SetNewDevConfig", self._login_id, "ChannelTitle",
                       channel, m.create_string_buffer(data), len(data),
                       err, 0, 2000)
        if not ok:
            raise self._fail("设置通道名称")

    def _get_channel_name_raw(self, channel: int) -> str:
        """取 NewDevConfig("ChannelTitle") 的原始文本；失败返回空串。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        m = self._m
        buf = m.create_string_buffer(4096)
        err = m.c_int(0)
        ok = self._cfg("GetNewDevConfig", self._login_id, "ChannelTitle",
                       channel, buf, 4096, err, 2000, None)
        if not ok:
            return ""
        return buf.value.decode(errors="replace")

    @staticmethod
    def _extract_channel_name_field(raw: str) -> str:
        """通道名称提取：新固件 JSON，老固件 table 格式。"""
        s = raw.strip()
        if s.startswith("{"):
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                import json
                obj = json.loads(s)
                return str(obj.get("params", {}).get("table", {}).get("Name", "") or "")
            except ValueError:
                return ""
        for line in raw.splitlines():
            if line.strip().lower().startswith("channelname[0].name"):
                return line.split("=", 1)[1].strip() if "=" in line else ""
        return ""

    @staticmethod
    def _build_channel_name_payload(existing: str, text: str) -> str:
        """拼老固件 table 载荷：已有内容时只发单行，免得整段写入重置其它项。"""
        if existing:
            return f"ChannelName[0].Name={text}"
        return (f"ChannelTitle\r\nSectionCount=1\r\n"
                f"ChannelName[0].Name={text}\r\n")


# 便捷入口
def connect(host_port: str, user: str, password: str) -> DahuaClient:
    """把 IP 或 IP:端口解析成已登录会话，纯 IP 默认走 37777。"""
    host, _, port = host_port.rpartition(":")
    if not host:  # 无冒号
        host, port = host_port, 37777
    # 顺手剥掉 IPv6 的方括号与空白，调用方不必自己规范化
    return DahuaClient(host.strip("[] "), int(port), user, password)
