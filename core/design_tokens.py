"""AutoWork 设计令牌（Design Tokens）— 单一事实来源 (single source of truth)

目标
----
消除 `windows/*.py` 与 `styles/*.qss` 中散落的硬编码颜色 / 间距 / 字号，
统一「主题色、语义色、灰阶、间距、圆角、排版刻度」。

本模块为纯常量，**不依赖 qfluentwidgets**，可被任意窗口安全 import。
运行时主题色（accent）仍由 `qconfig.themeColor` 提供；本模块仅保留
回退默认值与语义色定义。

迁移指南 (P0)
------------
1. 所有硬编码 `#00BCD4` / `#009faa` → 替换为 `ACCENT_FALLBACK`，
   或直接读取 `qconfig.themeColor`（aftersale 的 `_accent_hex()` 已是好范例）。
2. 绿/红/橙语义色 → 替换为 `SEMANTIC["success"] / ["danger"] / ["warning"]`。
3. `#202020` / `#2C2C2C` / `#383838` 灰阶 → 替换为 `GRAY_DARK` 对应键。
4. 散落的 `8pt` / `9pt` / `10pt` / `13px` → 替换为 `TYPE_SCALE_PX` 对应键。
5. 组件间距 → 使用 `SPACE` / `DEFAULT_GAP` / `DEFAULT_PADDING`。

参考 `LEGACY_MAP` 获取「旧值 → 令牌」的逐条对照，便于正则批量替换。
"""

from __future__ import annotations

# ----------------------------------------------------------------------------
# 主题色（强调色）回退值
# 运行时优先使用 qconfig.themeColor；此处仅作未初始化时的兜底
# ----------------------------------------------------------------------------
ACCENT_FALLBACK = "#00BCD4"
# 仅用于暗色主题中需要更低亮度对比的极少数场景；默认不应使用
ACCENT_FALLBACK_DARK = "#009faa"

# ----------------------------------------------------------------------------
# 语义色（跨窗口统一，修订旧四处漂移值）
#   绿: #52c41a / #1a9e6c / #10903e  → success
#   红: #ff5252 / #e5393f / #e81123 / #cf4452 → danger
#   橙: #fa8c16 / #f5a623 / #c98a2d / #f0a020 → warning
#
# 选值标准：白字按钮对比度 ≥ 3:1，且作为指示器/文字在深浅底上均清晰可读，
# 取值沿用运维面板已验证的「低饱和」配色。
# ----------------------------------------------------------------------------
SEMANTIC = {
    "success": "#1a9e6c",   # 已解决 / 正常 / 在线 / 使用（翡翠绿）
    "warning": "#c98a2d",   # 警告 / 校准 / 精度（琥珀金）
    "danger":  "#cf4452",   # 错误 / 问题 / 离线告警（玫瑰红）
    "info":    "#0078d4",   # 信息 / 空闲 / 链接（标准蓝，非主色）
    "neutral": "#5c6675",   # 次要 / 禁用 / 废弃（石板灰）
}


# ----------------------------------------------------------------------------
# 语义色扩展板 —— 五档语义色不够分类着色时用（工作留痕分类标签）
#   SEMANTIC 只有 绿/红/橙/蓝/灰，需要区分「文档」「沟通」这类既不是成功
#   也不是警告的类别时，从这里取，禁止在业务代码里直接写 hex。
# ----------------------------------------------------------------------------
SEMANTIC_EXT = {
    "violet": "#7c3aed",   # 文档 / 写作类
    "lime":   "#65a30d",   # 沟通 / 协作类（比 success 更偏黄绿，两者可同屏区分）
}


def with_alpha(hex_color: str, alpha: float) -> str:
    """令牌色 → ``rgba(r,g,b,a)`` 串，供 QSS 的半透明底（标签软背景）使用。

    QSS 不认 8 位 #RRGGBBAA，只能写 rgba()；alpha 传 0~1 小数与设计稿口径一致。
    """
    r, g, b = _hex_to_rgb(hex_color)
    return f"rgba({r},{g},{b},{alpha:g})"


def _hex_to_rgb(hex_color: str):
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _rgb_to_hex(rgb):
    return "#" + "".join(f"{max(0, min(255, int(round(c)))):02x}" for c in rgb)


def lighten(hex_color: str, pct: float) -> str:
    """按百分比提亮（向白混合）。hover 态一般 +10~15%。"""
    r, g, b = _hex_to_rgb(hex_color)
    return _rgb_to_hex(tuple(c + (255 - c) * pct for c in (r, g, b)))


def darken(hex_color: str, pct: float) -> str:
    """按百分比压暗（向黑混合）。pressed 态一般 -15~20%。"""
    r, g, b = _hex_to_rgb(hex_color)
    return _rgb_to_hex(tuple(c * (1 - pct) for c in (r, g, b)))

# ----------------------------------------------------------------------------
# 灰阶 —— 深色主题（对齐 dark.qss 现有基调）
# ----------------------------------------------------------------------------
GRAY_DARK = {
    "bg":            "#202020",
    "surface":       "#2C2C2C",
    "border":        "#383838",
    "text_primary":  "#C8D0DC",
    "text_secondary": "#8892a2",
    "text_disabled":  "#555f6b",
}

# ----------------------------------------------------------------------------
# 灰阶 —— 浅色主题（补充 light.qss 缺失的基底定义）
# ----------------------------------------------------------------------------
GRAY_LIGHT = {
    "bg":            "#F5F6F8",
    "surface":       "#FFFFFF",
    "border":        "#E0E0E0",
    "text_primary":  "#20242B",
    "text_secondary": "#6B7280",
    "text_disabled":  "#9CA3AF",
}

# ----------------------------------------------------------------------------
# 中性轨道色 —— 迷你进度条底槽 / 环图底环 / ProgressRing 背景（稿 #eceff3）
# 刻意不并入 GRAY_LIGHT/GRAY_DARK：那两个字典被 QSS 生成逐键消费，多塞一个
# 键会顺着样式表扩散到全局；这里的用途只有「自绘控件的底槽」这一种。
# ----------------------------------------------------------------------------
NEUTRAL_TRACK = {"light": "#eceff3", "dark": "#3a3f47"}

# ----------------------------------------------------------------------------
# 思维导图画布专属色（稿 worklog_hub_v1.html 193-195 与 466-505）
# grid = 18px 点阵的圆点色；link = 根→二级节点的贝塞尔连线；
# leaf_sub = 叶子节点第二行（工时·进度）的弱化文字。
# 三个色都只在浅色稿里给了值，深色按「同亮度关系」另配一份：点阵与连线
# 取比 surface 亮一档的中性色，文字取深色主题的次级灰。
# ----------------------------------------------------------------------------
MINDMAP_TOKENS = {
    "light": {"grid": "#dfe5ee", "link": "#cbd5e1", "leaf_sub": "#94a3b8"},
    "dark":  {"grid": "#3a3f47", "link": "#4a5260", "leaf_sub": "#8892a2"},
}

# ----------------------------------------------------------------------------
# 间距标尺（4px 基准）
# ----------------------------------------------------------------------------
SPACE = {
    1: 4, 2: 8, 3: 12, 4: 16, 5: 20, 6: 24,
    8: 32, 10: 40, 12: 48, 16: 64,
}
DEFAULT_GAP = SPACE[3]        # 组件间默认间距 12px
DEFAULT_PADDING = SPACE[3]    # 容器内默认内边距 12px

# ----------------------------------------------------------------------------
# 圆角
# ----------------------------------------------------------------------------
RADIUS = {"sm": 4, "md": 6, "lg": 8, "pill": 999}

# ----------------------------------------------------------------------------
# 排版刻度（px，单一来源；替代散落的 8pt/9pt/10pt/13px）
#   注意：QSS 中不写 font-family（保留用户自选字体），仅统一字号
# ----------------------------------------------------------------------------
TYPE_SCALE_PX = {
    "xs": 11, "sm": 12, "base": 13, "md": 14,
    "lg": 16, "xl": 18, "2xl": 20, "3xl": 24, "4xl": 30,
}
FONT_WEIGHTS = {"regular": 400, "medium": 500, "semibold": 600, "bold": 700}


def pt_to_px(pt_size, min_px: int = 12) -> int:
    """pt → px 换算（单一来源，替代 main.py / ui_mixin.py 的重复逻辑）

    历史约定：1pt ≈ 4/3 px，最小 12px。settings.json 的 font_size 为 pt。
    """
    try:
        return max(min_px, int(int(pt_size) * 4 / 3))
    except (TypeError, ValueError):
        return min_px

# ----------------------------------------------------------------------------
# 控件尺寸
# ----------------------------------------------------------------------------
CONTROL = {
    "btn_height": 33,
    "input_height": 33,
    "icon_size": 16,
    "min_touch": 44,          # 无障碍触控目标最小尺寸
}

# ----------------------------------------------------------------------------
# 对话框尺寸档位（替代散落的 420×356 ~ 1920×1080 无标准尺寸）
#   按内容复杂度分档，新增对话框从中取值，不随手写死。
#   S=紧凑表单  M=常规表格/列表  L=复杂多栏/预览
# ----------------------------------------------------------------------------
DIALOG_SIZE = {
    "S": (480, 380),          # 紧凑表单：新增记录、单条编辑
    "M": (900, 560),          # 常规列表/表格：球桌管理、连接诊断
    "L": (1180, 680),         # 复杂多栏/大预览：导入预览、图片查看
}

# ----------------------------------------------------------------------------
# 旧值 → 令牌 映射（迁移参考，便于全局正则替换）
# 令牌取值与旧值相同的条目（#1a9e6c/#c98a2d/#cf4452/#5c6675）已省略，
# 它们无需替换即自动对齐。
# ----------------------------------------------------------------------------
LEGACY_MAP = {
    "#009faa": ACCENT_FALLBACK,
    "#2b2b2b": GRAY_DARK["surface"],
    "#484848": GRAY_DARK["border"],
    "#e8eaed": GRAY_DARK["text_primary"],
    "#3a3a3a": GRAY_DARK["border"],
    "#52c41a": SEMANTIC["success"],
    "#10903e": SEMANTIC["success"],
    "#ff5252": SEMANTIC["danger"],
    "#e5393f": SEMANTIC["danger"],
    "#e81123": SEMANTIC["danger"],
    "#fa8c16": SEMANTIC["warning"],
    "#f0a020": SEMANTIC["warning"],
}


# ----------------------------------------------------------------------------
# V2 视觉对齐令牌（2026-11-18，售后面板先行）
#   刻意与上方 SPACE / RADIUS / CONTROL 并存：旧值被 worklog、tools 等模块
#   直接消费，改旧值会静默改动别人的界面。新增命名空间让迁移按模块推进，
#   全仓迁移完再合并，避免一次性大爆炸式的视觉回归。
# ----------------------------------------------------------------------------

# 纯中性灰，R=G=B 无色彩偏向；亮暗主题共用这一套，只做角色反相
NEUTRAL = {
    50: "#FAFAFA", 100: "#F5F5F5", 200: "#EDEDED", 300: "#E0E0E0",
    400: "#C4C4C4", 500: "#9E9E9E", 600: "#737373", 700: "#575757",
    800: "#3F3F3F", 900: "#272727", 950: "#171717",
}

# 业务窗口统一最小尺寸（Qt 逻辑像素）。1000x600 在 1280x720（1080p@150%）与
# 1366x768 桌面都能连同任务栏完整放下；主窗口折叠导航后 Hub 可用宽约 950，
# 足够录入三列字段与健康度工具行直接排开，超宽内容再由各页滚动容器横向承接。
WINDOW_MIN_W = 1000
WINDOW_MIN_H = 600

UI_V2 = {
    "base": 4,
    "space": {
        "2xs": 4, "xs": 8, "sm": 12, "md": 16,
        "lg": 24, "xl": 32, "2xl": 48, "3xl": 64,
    },
    "type": {
        "title":   {"size": 16, "line": 24, "weight": 500},
        "body":    {"size": 14, "line": 20, "weight": 400},
        "caption": {"size": 12, "line": 16, "weight": 400},
        "number":  {"size": 28, "line": 32, "weight": 600},
    },
    "size": {
        "control": 32, "chip": 24, "table_row": 40, "table_head": 20,
        "overview_card": 96, "button_min_w": 88, "icon": 32,
        "textarea": 64, "dialog_min_w": 560,
        "field_wide": 320, "field_mid": 160, "field_narrow": 140,
        # ZhDatePicker 在 show 时会把最小宽度强制到 240（中文年月日完整显示），
        # 构造期设更小的值会被库覆盖，令牌因此登记实际生效值
        "date": 240, "step_btn": 32, "cand_list": 132,
        "progress": 72, "resolver": 220, "quick_list": 220,
        "window_min_w": WINDOW_MIN_W, "window_min_h": WINDOW_MIN_H,
    },
    "radius": {"dialog": 12, "card": 8, "control": 4, "pill": 9999},
    "shadow": {
        "e1": "0 1px 2px rgba(23,23,23,0.06)",
        "e2": "0 4px 12px rgba(23,23,23,0.10)",
        "e3": "0 12px 32px rgba(23,23,23,0.16)",
    },
    "line": {"width": 1},
    # 位移 token 保留给 Web / WinUI3 复用。Qt 布局管理器会在下一次 resize
    # 时重置 move()，桌面端因此用等价的边框与底色状态表达上浮，见
    # windows/aftersale/common.py 的 hover 样式工厂。
    "motion": {"duration_ms": 250, "easing": "cubic-bezier(0, 0, 0.2, 1)",
               "hover_lift_px": -2},
}

_UI_ROLE_LIGHT = {
    "page": NEUTRAL[50], "card": NEUTRAL[100], "control": "#FFFFFF",
    "hover": NEUTRAL[200], "line": NEUTRAL[300],
    "disabled": NEUTRAL[400], "caption": NEUTRAL[500],
    "secondary": NEUTRAL[600], "body": NEUTRAL[700],
    "title": NEUTRAL[800], "number": NEUTRAL[900], "strong": NEUTRAL[950],
}
_UI_ROLE_DARK = {
    "page": NEUTRAL[950], "card": NEUTRAL[900], "control": NEUTRAL[800],
    "hover": NEUTRAL[700], "line": NEUTRAL[700],
    "disabled": NEUTRAL[600], "caption": NEUTRAL[500],
    "secondary": NEUTRAL[400], "body": NEUTRAL[300],
    "title": NEUTRAL[200], "number": NEUTRAL[100], "strong": NEUTRAL[50],
}


def ui_color(role: str, dark: bool = False) -> str:
    """按语义角色取中性灰；暗色主题用同一色板反相，不维护第二套色值。"""
    table = _UI_ROLE_DARK if dark else _UI_ROLE_LIGHT
    return table.get(role, table["body"])


def ui_hover_colors(dark: bool = False) -> dict:
    """统一 hover 状态色：所有可 hover 控件共用，禁止逐个微调。"""
    return {"line": ui_color("disabled", dark),
            "bg": ui_color("hover", dark),
            "text": ui_color("title", dark)}


def ui_qss(kind: str) -> str:
    """生成字号与字重 QSS，颜色交给调用方按主题注入。

    Qt 样式表不解析 line-height，写进去只会得到一条被静默忽略的规则；
    行高改由 UI_V2["type"][*]["line"] 在布局层约束。这里也不写 color，
    让 qfluentwidgets 的主题色继续生效，避免切换主题后残留旧色。
    """
    t = UI_V2["type"]["caption" if kind in ("label", "caption", "error")
                      else "title" if kind == "title" else "body"]
    return "font-size: %dpx; font-weight: %d;" % (t["size"], t["weight"])


def ui_self_check() -> list:
    """V2 契约自检：返回违规项列表，空列表表示令牌自洽。"""
    errs = []
    base = UI_V2["base"]
    for key, val in UI_V2["space"].items():
        if val % base:
            errs.append("space.%s=%s not multiple of %s" % (key, val, base))
    for key, val in UI_V2["size"].items():
        if val % base:
            errs.append("size.%s=%s not multiple of %s" % (key, val, base))
    for key, t in UI_V2["type"].items():
        if t["line"] % base:
            errs.append("type.%s line-height off grid" % key)
        if t["weight"] not in (400, 500, 600):
            errs.append("type.%s weight out of range" % key)
    r = UI_V2["radius"]
    if r["dialog"] - base != r["card"] or r["card"] - base != r["control"]:
        errs.append("concentric radius broken")
    for key, val in r.items():
        if key != "pill" and val % base:
            errs.append("radius.%s off grid" % key)
    if len(NEUTRAL) != 11:
        errs.append("NEUTRAL not 11 levels")
    for level, hx in NEUTRAL.items():
        rgb = hx[1:]
        if not (rgb[0:2] == rgb[2:4] == rgb[4:6]):
            errs.append("Gray-%s not neutral" % level)
    if len(UI_V2["shadow"]) != 3 or UI_V2["motion"]["duration_ms"] != 250:
        errs.append("shadow levels or motion duration off contract")
    if UI_V2["line"]["width"] != 1:
        errs.append("divider width not 1px")
    return errs
