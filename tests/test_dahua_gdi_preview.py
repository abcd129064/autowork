# -*- coding: utf-8 -*-
"""GDI 软解预览器调用顺序与资源释放测试，全部离线 mock。"""
import ctypes
import types

from core.dahua_sdk import DahuaClient, DahuaSdkError, _GdiPlayer


class _FakeCbField:
    def __init__(self, fn=None):
        self.fn = fn


class _FakeInParam:
    def __init__(self):
        self.dwSize = 0
        self.nChannelID = 0
        self.hWnd = 0
        self.rType = 0
        self.emDataType = 0
        self.cbRealDataEx = _FakeCbField()


class _FakePlayLib:
    def __init__(self):
        self.events = []
        self.fail_play = False
        self.fail_open = False

    def PLAY_GetFreePort(self, port_ref):
        self.events.append("GetFreePort")
        port_ref._obj.value = 105
        return 1

    def PLAY_ReleasePort(self, port):
        self.events.append("ReleasePort")
        return 1

    def PLAY_SetStreamOpenMode(self, port, mode):
        self.events.append(("SetMode", mode))
        return 1

    def PLAY_OpenStream(self, port, buf, size, pool):
        self.events.append("OpenStream")
        return 0 if self.fail_open else 1

    def PLAY_CloseStream(self, port):
        self.events.append("CloseStream")
        return 1

    def PLAY_InputData(self, port, buf, size):
        self.events.append(("InputData", int(size)))
        return 1

    def PLAY_SetEngine(self, port, dec, render):
        self.events.append(("SetEngine", dec, render))
        return 1

    def PLAY_Play(self, port, hwnd):
        self.events.append("Play")
        return 0 if self.fail_play else 1

    def PLAY_SetDecCBStream(self, port, stream):
        self.events.append(("DecStream", stream))
        return 1

    def PLAY_SetDecCallBack(self, port, cb):
        self.events.append("SetDecCallBack")
        self.dec_cb = cb
        return 1

    def PLAY_Stop(self, port):
        self.events.append("PlayStop")
        return 1


def _make_sdk_client(monkeypatch, realplay_ret=777):
    m = types.SimpleNamespace(
        size_of=0,
        NET_IN_REALPLAY_BY_DATA_TYPE=_FakeInParam,
        NET_OUT_REALPLAY_BY_DATA_TYPE=lambda: types.SimpleNamespace(dwSize=0),
        EM_REAL_DATA_TYPE=types.SimpleNamespace(H264=4, PRIVATE=0),
        SDK_RealPlayType=types.SimpleNamespace(Realplay=0, Realplay_1=3),
    )
    m.sizeof = lambda _o: 256
    events = []
    holder = {}

    def realplay_by_dt(login_id, in_p, out_p, wait):
        events.append("RealPlayByDataType")
        holder["in_p"] = in_p
        return realplay_ret

    m.NetClient = types.SimpleNamespace(RealPlayByDataType=realplay_by_dt)

    class _Api:
        def StopRealPlayEx(self, pid):
            events.append(("StopRealPlayEx", pid))
            return 1

        def RealPlayEx(self, login_id, channel, hwnd, ptype):
            events.append(("RealPlayEx", hwnd))
            return 888

    return types.SimpleNamespace(_m=m, _sdk=_Api(), events=events, holder=holder)


def test_decoded_i420_frame_to_rgb_and_pop(monkeypatch):
    lib = _FakePlayLib()
    sdk_client = _make_sdk_client(monkeypatch)
    p = _GdiPlayer(lib=lib)
    p.start(sdk_client, 42, hwnd=1234, channel=0, sub_stream=True)
    # 播放前应先注册解码回调，且 Play 传空句柄不上屏
    assert "SetDecCallBack" in lib.events
    assert lib.events.index("SetDecCallBack") < lib.events.index("Play")

    w, h = 4, 4
    y = bytes([235] * 16) + bytes([90] * 16)[:0]  # 上半亮白底
    y_plane = bytes([235]*8 + [80]*8)
    u_plane = bytes([128]*4)
    v_plane = bytes([128]*4)
    raw = y_plane + u_plane + v_plane
    buf = ctypes.create_string_buffer(raw, len(raw))
    f = _GdiPlayer._FrameInfo(nWidth=w, nHeight=h, nStamp=0, nType=3, nFrameRate=25)
    p._on_dec(105, ctypes.addressof(buf), len(raw), ctypes.pointer(f), None, 0)
    item = p.pop_latest()
    assert item is not None
    rgb, ow, oh = item
    assert (ow, oh) == (w, h) and len(rgb) == w * h * 3
    # 上半行接近白色（Y=235 饱和度中性色），下半行暗
    assert rgb[0] > 235 and rgb[1] > 235 and rgb[2] > 235
    assert rgb[(2 * w) * 3] < 120
    # 再取一次为空（消费后不重复拿旧帧）
    assert p.pop_latest() is None
    p.stop()


def test_start_order_opens_plays_before_streaming(monkeypatch):
    lib = _FakePlayLib()
    sdk_client = _make_sdk_client(monkeypatch)
    p = _GdiPlayer(lib=lib)
    pid = p.start(sdk_client, 42, hwnd=1234, channel=0, sub_stream=True)
    assert pid == 777
    # 播放库必须先就绪，再发起拉流；SetEngine 必须在 Play 之前
    i_open = lib.events.index("OpenStream")
    i_cb = lib.events.index("SetDecCallBack")
    i_play = lib.events.index("Play")
    assert i_open < i_cb < i_play
    # 拉流参数为 H264 裸流、不传画布句柄
    in_p = sdk_client.holder["in_p"]
    assert in_p.emDataType == 4 and in_p.hWnd == 0
    assert p._expected_dt == 1004
    p.stop()


def test_on_data_filters_dt_and_stops_cleanly(monkeypatch):
    lib = _FakePlayLib()
    sdk_client = _make_sdk_client(monkeypatch)
    p = _GdiPlayer(lib=lib)
    p.start(sdk_client, 42, hwnd=1234, channel=0, sub_stream=True)
    buf = ctypes.create_string_buffer(b"\x00\x00\x00\x01abc", 7)
    p._on_data(777, 0, ctypes.addressof(buf), 7, 0, 0)       # dt=0 私有流，本模式不喂
    p._on_data(777, 1004, ctypes.addressof(buf), 7, 0, 0)    # dt=1004 裸 H264 才喂
    inputs = [e for e in lib.events if isinstance(e, tuple) and e[0] == "InputData"]
    assert len(inputs) == 1

    p.stop()
    # 停止顺序：先停拉流，再关播放，最后释放端口
    assert ("StopRealPlayEx", 777) in sdk_client.events
    assert lib.events[-3:] == ["PlayStop", "CloseStream", "ReleasePort"]
    snapshot = list(lib.events)
    p._on_data(777, 1004, ctypes.addressof(buf), 7, 0, 0)
    assert lib.events == snapshot
    p.stop()  # 幂等


def test_start_failure_releases_resources(monkeypatch):
    lib = _FakePlayLib()
    lib.fail_play = True
    sdk_client = _make_sdk_client(monkeypatch)
    p = _GdiPlayer(lib=lib)
    try:
        p.start(sdk_client, 42, hwnd=1234, channel=0, sub_stream=True)
        assert False, "Play 失败必须抛错"
    except DahuaSdkError:
        pass
    assert p.port == 0 and p.play_id == 0
    assert "ReleasePort" in lib.events
    # 拉流失败也要释放已打开的播放库
    lib2 = _FakePlayLib()
    p2 = _GdiPlayer(lib=lib2)
    try:
        p2.start(_make_sdk_client(monkeypatch, realplay_ret=0), 42, 1234, 0, True)
        assert False
    except DahuaSdkError:
        pass
    assert p2.port == 0 and "ReleasePort" in lib2.events


def test_dahuaclient_gdi_fallback(monkeypatch):
    lib = _FakePlayLib()
    monkeypatch.setattr(_GdiPlayer, "_load_lib", classmethod(lambda cls: lib))
    c = DahuaClient.__new__(DahuaClient)
    c._m = types.SimpleNamespace(SDK_RealPlayType=types.SimpleNamespace(Realplay=0, Realplay_1=3))
    sdk_client = _make_sdk_client(monkeypatch)
    c._sdk = sdk_client._sdk
    c._login_id = 9
    c._play_id = 0
    c._player = None

    monkeypatch.setattr(_GdiPlayer, "start",
                        lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("no gdi")))
    monkeypatch.setattr(c, "encode_video", lambda **k: {"compression": 7}, raising=False)
    pid = c.realplay_start(555, channel=0, sub_stream=True)
    assert pid == 888 and c._player is None and c._play_id == 888
    assert c.realplay_start(555) == 888  # 重复调用复用句柄
    c.realplay_stop()
    assert c._play_id == 0


def test_non_h264_stream_skips_gdi(monkeypatch):
    c = DahuaClient.__new__(DahuaClient)
    c._m = types.SimpleNamespace(SDK_RealPlayType=types.SimpleNamespace(Realplay=0, Realplay_1=3))
    c._sdk = _make_sdk_client(monkeypatch)._sdk
    c._login_id = 9
    c._play_id = 0
    c._player = None
    monkeypatch.setattr(c, "encode_video", lambda **k: {"compression": 8}, raising=False)
    pid = c.realplay_start(555, channel=0, sub_stream=True)
    assert pid == 888 and c._player is None
