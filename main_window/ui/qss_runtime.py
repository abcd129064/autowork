# -*- coding: utf-8 -*-
"""窗口 QSS 运行时原语。"""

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
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(qss_path, 'r', encoding='utf-8') as f:
            text = f.read()
    except Exception:
        return ''
    from core.theme_qss import substitute_accent
    return substitute_accent(text)


def apply_business_qss(window):
    """把业务 QSS 挂到 window.stackedWidget 上，并保证后续主题刷新也不丢样式。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    accent = current_accent_hex()
    already = bool(getattr(window, "_business_qss_applied", False))
    last_accent = getattr(window, "_business_qss_accent", accent)
    if already and last_accent == accent:
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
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
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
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
    """重建扁平的 Compose([原生源..., CustomStyleSheet])，CustomStyleSheet 恒在最后。"""
    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
    leaves = []
    _flatten_sources(source, leaves, set())
    clean_sources = [s for s in leaves if not isinstance(s, CustomStyleSheet)]
    clean_sources.append(CustomStyleSheet(widget))
    return StyleSheetCompose(clean_sources)


def _leaf_content(leaf, theme):
    """按显式 theme 取叶子源的原始 QSS 文本。"""
    t = qconfig.theme if theme == Theme.AUTO else theme
    if isinstance(leaf, CustomStyleSheet):
        return leaf.lightStyleSheet() if t == Theme.LIGHT else leaf.darkStyleSheet()
    return leaf.content(t)


def apply_stylesheet_once(theme=None):
    """单次干净下发全部已注册控件的 Fluent + 自定义 QSS，返回 (写入数, 总数)。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    manager = styleSheetManager
    t = qconfig.theme if theme is None or theme == Theme.AUTO else theme
    content_cache = {}
    render_cache = {}
    removes = []
    applied = 0
    items = list(manager.widgets)
    for widget in items:
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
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
                    # 这几行连续准备后续要用的数据，中间变量都在这里算好
                    rendered = renderQss(content)
                    render_cache[content] = rendered
                parts.append(rendered)
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            qss_text = '\n'.join(parts)
            manager.widgets[widget] = clean
            if widget.property('dirty-qss'):
                widget.setProperty('dirty-qss', False)
            if widget.styleSheet() != qss_text:
                # 连续完成样式外观以及数值累计，每一步都在为下一句做铺垫
                widget.setStyleSheet(qss_text)
                applied += 1
        except RuntimeError:
            # 控件 C++ 侧已销毁
            removes.append(widget)
    for widget in removes:
        try:
            manager.deregister(widget)
        except Exception:
            pass
    return applied, len(items)


def reset_qss_compose_trees():
    """清理 qfw 样式合并树嵌套膨胀：历史实现无条件对 manager.widgets 里每个控件调用 setStyleSheet，即使 QSS 字符串一字不差也会触发整棵子树的 unpolish/polish。"""
    apply_stylesheet_once()


def enforce_toolbar_radio_height(ui):
    """工具栏 RadioButton 固定 32px 行高。"""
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
    """工具栏 qfluentwidgets 按钮/输入控件固定 32px 行高。"""
    for name in ("write_table", "btn_write_table", "choose_exe",
                 "open_daily", "start", "pause_btn", "start_three_btn",
                 "btn_aftersale", "table_panel_btn", "p2p_btn",
                 "date", "input_frame"):
        w = getattr(ui, name, None)
        if w is None:
            continue
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            min_fn = getattr(w, "minimumHeight", None)
            max_fn = getattr(w, "maximumHeight", None)
            if (callable(min_fn) and callable(max_fn)
                    and min_fn() == 32 and max_fn() == 32):
                continue
            w.setFixedHeight(32)
        except Exception:
            pass
