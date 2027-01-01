# -*- coding: utf-8 -*-
"""pytest 全局隔离约定：禁止单测读写真实用户目录下的配置快照与镜像。

core.app_settings 在每次成功写配置后会向外置 %LOCALAPPDATA%\\AutoWork\\config_backup
同步一份镜像，并在检测到 exe 旁 config/ 缺失时从该目录自愈恢复。若不做全局隔离，
单测写入的临时配置会污染真实用户快照，真实运行时的快照也可能被测试误读。
"""
import gc

import pytest

_ORIG_GC_COLLECT = gc.collect


def _staged_gc_collect(*args, **kwargs):
    """把全量 GC（generation=2）拆成先收 0、1 代再收 2 代背靠背执行，不插外部钩子。

    全量 ``gc.collect()`` 会把 0/1 代年轻对象与 2 代 shiboken 包装器合并进同一条 GC
    链表，按内存地址顺序交错 ``tp_clear`` 时对已销毁 C++ 对象二次释放，触发
    ``0xC0000374``（退出码 -1073740940，用例本身全过）。在两次 collect 之间只隔
    纯 C 函数调用，不让其它 unconfigure 钩子在中间插入新分配。
    """
    gen = args[0] if args else kwargs.get("generation", 2)
    if isinstance(gen, int) and gen >= 2:
        _ORIG_GC_COLLECT(0)
        _ORIG_GC_COLLECT(1)
        return _ORIG_GC_COLLECT(2)
    return _ORIG_GC_COLLECT(*args, **kwargs)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    """测试跑完进入收尾前把 gc.collect 换成分代分阶段版并保持到进程退出。

    本实现与全量 gc.collect() 收集的对象集合完全等价（都是收 0/1/2 代全部对象），
    只是分成三趟背靠背完成，因此无需恢复原函数；可覆盖随后 pytest_unconfigure
    以及解释器退出阶段的所有全量 GC。
    """
    del session, exitstatus
    gc.collect = _staged_gc_collect


@pytest.fixture
def formal_meta():
    """为需要可催款数据的测试提供已起租的正式合同档案。"""
    from core.payment_ledger import Bill

    def build(*records, **fields):
        # 同一合同可能覆盖多桌，只生成一份合同档案。
        contracts = {}
        for row in records:
            code = row.contract if isinstance(row, Bill) else row.code
            if code:
                contracts[code] = dict(contractNo=code, clubName=row.club, contractState="EFFECTIVE",
                                       startTime="2026-01-01")
        return {"contracts": contracts, **fields}

    return build


@pytest.fixture(autouse=True)
def _isolate_ext_config_backup(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOWORK_CONFIG_BACKUP_DIR",
                       str(tmp_path / "_autowork_ext_cfg_backup"))


@pytest.fixture(autouse=True)
def _stop_leaked_camera_serial_threads():
    """每测后停掉未显式 _teardown 的相机页常驻串行线程，防止退出阶段 0xC0000409。

    DahuaCameraWork 创建即启动常驻 _SerialCaller（阻塞在 queue.get 等哨兵）；部分
    测试只建页不显式 _teardown，其子按钮 C++ 信号槽闭包捕获 self 使页面常驻，在
    进程收尾时才析构仍在运行的子 QThread → Qt qFatal 触发 __fastfail（退出码
    -1073740791）。用公开 API QApplication.allWidgets() 查活页统一幂等 _teardown，
    不依赖 gc.get_objects()，也不会误碰其它测试对象。
    """
    yield
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            return
        for w in list(app.allWidgets()):
            try:
                if w.objectName() == "dahuaCameraWork" and hasattr(w, "_teardown"):
                    w._teardown()
            except Exception:
                pass
    except Exception:
        pass
