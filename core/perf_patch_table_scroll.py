# -*- coding: utf-8 -*-
"""表格滚动位块搬移补丁：补丁打在 TableBase 而不是子类上：表格控件早已散落各处，逐个改继承不现实。"""


def apply_table_scroll_blit_patch(apply_blit) -> None:
    """安装表格滚动位块搬移补丁。重复调用靠 _perf_blit_patched 挡住：包装是叠加式的，多装一次就会让每次 updateGeometries 多调一次 apply_blit，滚动性能反而倒退。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtGui import QPainter  # noqa: F401
        from PySide6.QtWidgets import QTableView
        from qfluentwidgets.components.widgets.table_view import TableBase
    except Exception:
        # 缺 qfluentwidgets 或跑在纯逻辑环境时直接放弃：加速是可选增强，不能因为它让导入 core.perf 的一方整体失败
        return
    if getattr(TableBase, "_perf_blit_patched", False):
        return

    # 从 QTableView 上取原实现，而不是从 TableBase 的属性取：
    # TableBase 是否覆写它不由我们控制，从基类拿能保证取到未包装的版本
    orig_init = TableBase.__init__
    orig_update = QTableView.updateGeometries

    def _init(self, *args, **kwargs):
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        orig_init(self, *args, **kwargs)
        apply_blit(self)

    def _update_geometries(self):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        orig_update(self)
        apply_blit(self)

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    TableBase.__init__ = _init
    TableBase.updateGeometries = _update_geometries
    TableBase._perf_blit_patched = True

    def _on_theme_changed(*_args):
        """主题切换后清缓存重标定：底色按旧主题采样，不清会沿用错色。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from PySide6.QtWidgets import QApplication, QTableView as _TV
            for w in QApplication.topLevelWidgets():
                for t in w.findChildren(_TV):
                    # 这几行连续准备后续要用的数据，中间变量都在这里算好
                    t._perf_blit_bg = None
                    t._perf_blit_bg_probe = None
                    apply_blit(t)
        except Exception:
            pass

    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from qfluentwidgets.common.config import qconfig
        qconfig.themeChangedFinished.connect(_on_theme_changed)
    except Exception:
        # 主题信号并非所有 qfluentwidgets 版本都有；连不上最多是切主题后底色旧到重启，不能让这里抛错把已经装好的补丁一起废掉
        pass
