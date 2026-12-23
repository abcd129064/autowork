# -*- coding: utf-8 -*-
"""窗口 QSS 运行时原语（无 UIMixin 依赖）。

从 main_window.ui_mixin 下沉；调用方传入显式 widget，模块本身不持有窗口状态。
业务 QSS 必须挂到 stackedWidget（不要挂窗口）以保住 DWM 云母，原因见
apply_business_qss 的 docstring；apply_stylesheet_once 负责在主题/强调色切换时
一次性下发干净的样式合并源，reset_qss_compose_trees 复用同一干净化逻辑兜底。
"""

import os

from qfluentwidgets import (FluentStyleSheet, Theme, qconfig,
                            setCustomStyleSheet)
from qfluentwidgets.common.style_sheet import (
    styleSheetManager, StyleSheetCompose, CustomStyleSheet, StyleSheetFile,
    getStyleSheet, renderQss,
)

from core.app_paths import get_resource_dir
from core.theme_qss import current_accent_hex


def load_qss(theme_name):
    """从 styles/ 目录加载 QSS；找不到返回空串，并把青色锚点替换为强调色。"""
    qss_path = os.path.join(get_resource_dir(), 'styles', f'{theme_name}.qss')
    try:
        with open(qss_path, 'r', encoding='utf-8') as f:
            text = f.read()
    except Exception:
        return ''
    from core.theme_qss import substitute_accent
    return substitute_accent(text)


def apply_business_qss(window):
    """把业务 QSS 挂到 window.stackedWidget（云母修复，2026-09-07）。

    真机洋红壁纸对照实证：任何窗口级 setStyleSheet 都会永久改变原生窗口
    表面的合成格式、杀死 DWM 云母渲染（不可逆：清空/DWM 重设/hide+show/
    setWindowFlags 重建均无法恢复）。所有业务页面均位于 stackedWidget
    之下，故业务 QSS 挂到 stackedWidget，子控件样式效果与原先一致。

    必须走 qfw 的 CustomStyleSheet 机制：setCustomStyleSheet 把业务 qss 写入
    widget 的 light/darkCustomQss 动态属性，渲染结果 = FLUENT_WINDOW qss +
    业务 qss 合并。此后 qfw 主题切换/updateStyleSheet/dirty-qss 重设的全部
    路径都渲染合并表，业务 qss 永不被覆盖。

    幂等守卫写在 window._business_qss_applied，同时记录已用的强调色：强调色
    没变时不重复 setCustomStyleSheet（避免 DynamicPropertyChange 反复触发），
    强调色变了或自定义 QSS 动态属性被外部清空时重新挂载，保证 QSS 内 `#00BCD4`
    锚点替换出的新强调色及时生效。
    """
    accent = current_accent_hex()
    already = bool(getattr(window, "_business_qss_applied", False))
    last_accent = getattr(window, "_business_qss_accent", accent)
    if already and last_accent == accent:
        sw = window.stackedWidget
        prop = getattr(sw, "property", None)
        if not callable(prop):
            return False
        try:
            has_custom = bool(prop(CustomStyleSheet.LIGHT_QSS_KEY)
                              or prop(CustomStyleSheet.DARK_QSS_KEY))
        except RuntimeError:
            return False
        if has_custom:
            return False
    setCustomStyleSheet(window.stackedWidget,
                        load_qss('light'), load_qss('dark'))
    window._business_qss_applied = True
    window._business_qss_accent = accent
    return True


def _flatten_sources(source, out, seen):
    """把嵌套的 StyleSheetCompose 展平为有序叶子源列表并去重。"""
    if isinstance(source, StyleSheetCompose):
        sid = id(source)
        if sid in seen:
            return
        seen.add(sid)
        for child in source.sources:
            _flatten_sources(child, out, seen)
        return
    if source is None:
        return
    for exist in out:
        if exist is source or exist == source:
            return
    out.append(source)


def _build_clean_compose(widget, source):
    """重建扁平的 Compose([原生源..., CustomStyleSheet])，CustomStyleSheet 恒在最后。

    旧树是 Compose([上一轮 Compose, CustomStyleSheet]) 的层层套娃：套娃不仅让
    QSS 文本随切换次数线性膨胀，还会让 updateStyleSheet 把上一轮整棵旧树再包一层。
    这里直接取全部非 Compose 叶子源并去重，末尾统一放一个动态读取自定义属性的
    CustomStyleSheet，保证树深恒为 1 且 setCustomStyleSheet 写的业务/行内 QSS 都在。
    """
    leaves = []
    _flatten_sources(source, leaves, set())
    clean_sources = [s for s in leaves if not isinstance(s, CustomStyleSheet)]
    clean_sources.append(CustomStyleSheet(widget))
    return StyleSheetCompose(clean_sources)


def _leaf_content(leaf, theme):
    """按显式 theme 取叶子源的原始 QSS 文本（不把 Theme.AUTO 透传给不确定分支）。"""
    t = qconfig.theme if theme == Theme.AUTO else theme
    if isinstance(leaf, CustomStyleSheet):
        return leaf.lightStyleSheet() if t == Theme.LIGHT else leaf.darkStyleSheet()
    return leaf.content(t)


def apply_stylesheet_once(theme=None):
    """单次干净下发全部已注册控件的 Fluent + 自定义 QSS，返回 (写入数, 总数)。

    相对 qfw 原生 setTheme/setThemeColor + updateStyleSheet(lazy=True) 的区别：
    1. 不做 lazy 跳过：不可见控件也当场拿到目标主题 QSS，不靠 Paint 时的
       DirtyStyleSheetWatcher 补写（补写发生在 paintEvent 前，会闪旧主题色）。
    2. 清理并清零 dirty-qss 标记，杜绝后续 Paint 再触发一次 setStyleSheet。
    3. qrc QSS 文件内容与 renderQss 结果只在本次调用内按内容缓存：原实现每个
       控件都要重新 QFile 打开 qrc 并对整串 QSS 做模板正则替换（几百次 HSV 转换）。
    4. 只有 widget.styleSheet() 与目标文本不同才调用 setStyleSheet（每次
       setStyleSheet 在 Qt 内部都会触发解析 + unpolish/polish 子树，是切换耗时大头）。
    5. 顺手把 manager.widgets[widget] 重置为扁平 Compose，不再需要事后
       再用 _reset_qss_compose_trees 全量重刷一遍。
    """
    manager = styleSheetManager
    t = qconfig.theme if theme is None or theme == Theme.AUTO else theme
    content_cache = {}
    render_cache = {}
    removes = []
    applied = 0
    items = list(manager.widgets)
    for widget in items:
        try:
            source = manager.source(widget)
            clean = _build_clean_compose(widget, source)
            parts = []
            for leaf in clean.sources:
                if isinstance(leaf, FluentStyleSheet):
                    key = ('fluent', leaf)
                elif isinstance(leaf, StyleSheetFile):
                    key = ('file', leaf.filePath)
                elif isinstance(leaf, CustomStyleSheet):
                    key = None
                else:
                    key = ('obj', id(leaf))
                if key is not None and key in content_cache:
                    content = content_cache[key]
                else:
                    content = _leaf_content(leaf, t)
                    if key is not None:
                        content_cache[key] = content
                rendered = render_cache.get(content)
                if rendered is None:
                    rendered = renderQss(content)
                    render_cache[content] = rendered
                parts.append(rendered)
            qss_text = '\n'.join(parts)
            manager.widgets[widget] = clean
            if widget.property('dirty-qss'):
                widget.setProperty('dirty-qss', False)
            if widget.styleSheet() != qss_text:
                widget.setStyleSheet(qss_text)
                applied += 1
        except RuntimeError:
            # 控件 C++ 侧已销毁（WeakKeyDictionary 尚未回收 Python 包装）
            removes.append(widget)
    for widget in removes:
        try:
            manager.deregister(widget)
        except Exception:
            pass
    return applied, len(items)


def reset_qss_compose_trees():
    """清理 qfw 样式合并树嵌套膨胀（保留旧入口名，内部走幂等的单次干净下发）。

    历史实现无条件对 manager.widgets 里每个控件调用 setStyleSheet，即使 QSS
    字符串一字不差也会触发整棵子树的 unpolish/polish。现在只在文本变化时写入。
    """
    apply_stylesheet_once()


def enforce_toolbar_radio_height(ui):
    """工具栏 RadioButton 固定 32px 行高（与按钮中线对齐）。

    使用 setCustomStyleSheet 注册到主题管理器，setTheme 后自动重应用，
    不会被库内部 QSS (min/max-height: 24px) 覆盖。已写入相同自定义 QSS 时跳过。
    """
    qss = "QRadioButton { min-height: 32px; max-height: 32px; }"
    for rb in (ui.input_frame_before, ui.input_frame_set, ui.input_frame_custom):
        prop = getattr(rb, "property", None)
        if callable(prop):
            try:
                if (prop(CustomStyleSheet.LIGHT_QSS_KEY) == qss
                        and prop(CustomStyleSheet.DARK_QSS_KEY) == qss):
                    continue
            except RuntimeError:
                continue
        setCustomStyleSheet(rb, qss, qss)


def enforce_toolbar_button_height(ui):
    """工具栏 qfluentwidgets 按钮/输入控件固定 32px 行高。

    qfw 全局按钮 QSS 的 min-height 会在 polish 时把 minimumHeight 覆盖为 35，
    而 setupUi 里 setFixedHeight(32) 只设了 maximumHeight=32，形成
    min(35)>max(32) 矛盾，sizeHint=35 被 FlowLayout 按 sizeHint 拉伸，
    按钮底部 1-2px 露出背景色。setTheme/polish 完成后重新 setFixedHeight(32)，
    min=max=32、geometry 被 clamp 到 32，与同行的 32px 控件完全平齐。
    已是 min=max=32 的控件跳过，避免无意义地触发布局失效。
    """
    for name in ("write_table", "btn_write_table", "choose_exe",
                 "open_daily", "start", "pause_btn", "start_three_btn",
                 "btn_aftersale", "table_panel_btn", "p2p_btn",
                 "date", "input_frame"):
        w = getattr(ui, name, None)
        if w is None:
            continue
        try:
            min_fn = getattr(w, "minimumHeight", None)
            max_fn = getattr(w, "maximumHeight", None)
            if (callable(min_fn) and callable(max_fn)
                    and min_fn() == 32 and max_fn() == 32):
                continue
            w.setFixedHeight(32)
        except Exception:
            pass
