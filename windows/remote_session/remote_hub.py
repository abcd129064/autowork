# -*- coding: utf-8 -*-
"""远程面板的四个子页和容器都在这个文件里，总览页顺带把连接质量和 RDP 说明收了进来。"""
import os
from statistics import median

from PySide6.QtCore import QProcess, Qt, QTimer, Slot
# 状态颜色都用 QColor 对象，后面直接 setForeground 或拼进样式串
from PySide6.QtGui import QColor
# Widgets 里这几个是布局和表格用的基础类，搭界面全指望它们，Qt 和 qfw 库引完以后，下面引项目里各层的模块
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                               QTableWidgetItem, QAbstractItemView, QHeaderView,
                               QListWidget, QListWidgetItem)
# 界面控件统一用 qfw 的 Fluent 风格控件，跟主程序其它面板看着，主色按钮和普通按钮分开引，构建表单时按需挑；下拉框配 frpc 鉴权方式
from qfluentwidgets import (CaptionLabel, BodyLabel, StrongBodyLabel,
                            CardWidget, LineEdit, PasswordLineEdit, PushButton,
                            PrimaryPushButton, ComboBox, TableWidget,
                            ToolButton, MessageBox, FluentIcon,
                            CheckBox, SearchLineEdit, SegmentedWidget)

# RemoteHub 继承 PivotPage 拿到上面那排横向切换页签
from windows.pivot_page import PivotPage
# 透明处理、终端框、滚动区这三个 helper 是各 Hub 共用的
from windows.hub_widgets import (_C_ACCENT, _C_DANGER, _C_MUTED, _C_SUCCESS,
                                 _transparent, _make_terminal, _make_scroll)
# 配置读写和凭据解析分开引，凭据域加密的事交给 credentials 管
from core import app_settings, credentials as cred
# frp 相关的单例入口和两个来源常量从 frp_remote 引过来，服务器默认地址和端口在 _FRPC_SERVER_DEFAULTS 里，
from core.frp_remote import (get_session_manager, SOURCE_MANUAL,
                             SOURCE_SNK, _FRPC_SERVER_DEFAULTS)
# frps 管理接口客户端也是单例，感知名单和在线状态都问它要
from core.frps_admin import get_frps_client
from core.app_paths import get_app_dir
from core.frp_p2p import stun_endpoint, stun_result
from core.visitor_probe import get_prober
# 表格操作列不自建按钮控件，走文字链接委托省子控件开销
from core.ops_link_delegate import LINKS_ROLE, install_ops_links
# 端口框用自适应宽度款，高字号下数字不会跟上下按钮打架
from core.spin_fit_patch import FittedSpinBox
# set_transparent_bg 专门处理 qfw 透明背景，直接写样式表容易跟主题轮询打架
from core.design_tokens import text_color
from core.theme_qss import bind_table_theme, set_cell_tone, set_label_tone, set_transparent_bg
# 查球桌搜索候选直接调 table_db.query_page，复用现成的分页查询
from database import table_db
# 查球桌的后台线程工具，构造传函数和参数，跑完发 result_ready
from workers.db_worker import DBWorker
# 这句只管当前界面的展示，不改后台任何数据
from windows.aftersale.common import _style_cand_list

_C_WARNING = QColor(text_color("warning", False))
_C_INFO = QColor(text_color("info", False))

# 没拿到感知数据单独给一个状态，别并进 offline 里让用户白跑现场
_FRPS_CELL = {
    # 在线用绿字带实心圆点，扫一眼就知道活的
    "online": ("● online", _C_SUCCESS),
    # 明确掉线用红字，跟其他三种状态拉开差距
    "offline": ("● offline", _C_DANGER),
    # 设备还没向 frps 注册给空心圈加黄字，提醒去查注册
    "unregistered": ("○ 未注册", _C_WARNING),
    # 键 None 对应没拿到感知结果，灰字横线最老实
    None: ("— 无感知", _C_MUTED),
}

# 延迟等级键翻成中文短字和颜色，prober 算好等级我们只管上色
_GRADE_CELL = {
    # good 和 nice 都是好状态，优用绿良用蓝区分开
    "good": ("优", _C_SUCCESS), "nice": ("良", _C_INFO),
    # 一般和差都给黄色警告，还没差到异常那步
    "fair": ("一般", _C_WARNING), "poor": ("差", _C_WARNING),
    # bad 直接红字异常，还没样本的 unknown 用灰横线
    "bad": ("异常", _C_DANGER), "unknown": ("—", _C_MUTED),
}

# 通道文案说的是咱跟 frps 管理口通不通，跟单条隧道通不通是两回事
_CHANNEL_TEXT = {
    # 通道正常时写在线，后面会补上几秒前刷新的时间
    "ok": "frps 感知通道 在线",
    # 网络打不通或者端口没开走这句提示
    "unreachable": "frps 感知通道 不可达",
    # 账号密码错了返回 401 走这句，提醒改管理通道密码
    "unauthorized": "frps 感知通道 凭据被拒",
    # HTTP 通了但返回内容不对就归到响应异常
    "error": "frps 感知通道 响应异常",
    # 没填面板地址时显示未配置，不算故障所以用灰字
    "unconfigured": "frps 感知通道 未配置",
}

# 通道颜色映射，没列在表里的异常统一落黄色
_CHANNEL_COLOR = {"ok": _C_SUCCESS, "unconfigured": _C_MUTED}

# InfoBar 提示类型跟颜色走一套判断，省得写两遍三元嵌套
_CHANNEL_BAR = {"ok": "success", "unconfigured": "warning"}

# 总览操作列写死是最后一列，回调和双击判断都用它
OPS_COL = 10

# 代理类型顺序照 frps 网页后台来，两边切换看着不别扭
_PROXY_TABS = ("tcp", "udp", "http", "https", "tcpmux", "stcp", "sudp", "xtcp")


# 下面是几个各页都要用的小工具函数

def _app_settings_merged() -> dict:
    """读合并后的配置字典，读取出错就返回空字典，别把整个面板带崩。"""
    try:
        # 走 get_merged 能把所有分域配置并成一张平铺字典
        return app_settings.get_merged()
    # 读配置真抛错了就进这里兜底，拿空字典顶上
    except Exception:
        # 顶多不回填默认值，用户照样能手填
        return {}


def _set_setting(key, value) -> bool:
    """写一个配置键，写成功返回 True，抛异常了接住报 False。"""
    try:
        # set 会按 key 自动找所属的配置域文件再落盘
        app_settings.set(key, value)
        # 改这块前看一眼旁边的判断条件，顺序别调反了，set 没抛异常就是写成了，返回 True 给上层
        return True
    except Exception:
        # 写盘失败通常是权限问题，调用方拿到 False 才知道不能报成功
        return False


def load_tcp_servers() -> list:
    """从 tcp_servers 键读服务器列表，顺手剔掉空串和脏数据。"""
    # 拿不到键时给个空列表兜底
    servers = _app_settings_merged().get("tcp_servers", [])
    # 配置被人手改成字符串的话别去迭代它
    if not isinstance(servers, list):
        # 走到这一步说明输入检查已经过关，往下正常处理
        return []
    # 列表里混进数字或纯空格就丢掉，只留干净字符串
    return [s for s in servers if isinstance(s, str) and s.strip()]


def save_tcp_server(entry: str) -> bool:
    """往 tcp_servers 里加一条地址，空串和已有条目直接拒掉。"""
    # 首尾空白先剃掉，用户从别处复制粘贴常带空格
    entry = str(entry or "").strip()
    # 剃完空白还是空串的话进下面分支拒掉
    if not entry:
        # 空地址不往下走，省得往列表里塞垃圾
        return False
    # 这几个参数对应关系改的时候留意一下别传错位
    servers = load_tcp_servers()
    # 已经存过就告诉调用方没新增
    if entry in servers:
        # 界面上的位置就靠这几行定下来，排版问题先看这里
        return False
    # 拿不准状态的时候上面统一给了默认值，不会空着
    servers.append(entry)
    # 写配置失败也报 False，免得气泡骗人说保存好了
    return _set_setting("tcp_servers", servers)


def delete_tcp_server(entry: str) -> bool:
    """从 tcp_servers 里删一条，列表里本来没有就返回 False。"""
    servers = load_tcp_servers()
    # 这块处理的是日常点击路径，异常分支在下面单独写
    if entry not in servers:
        # 列表里没这条说明早删过了，直接返回 False
        return False
    # 这键存的是整个列表，只能读出来删掉再写回整份
    servers.remove(entry)
    # 把删完的列表交回配置层写盘，返回值直接透传给调用方
    return _set_setting("tcp_servers", servers)


def local_tunnel_state(mgr, name: str) -> tuple:
    """拿代理名去本地注册表查关联状态，顺带返回那条记录。"""
    name = str(name or "").strip()
    # 这一行跟前面的步骤配套，改动时放一起看
    for rec in mgr.records():
        # 数据在这儿过一道手就进下一步了
        if str(rec.get("serverName", "")) == name:
            # 已断开的注册还留在表里，跟正常启用的得区分开
            return ("disabled" if rec.get("disabled") else "registered", rec)
    # 转了一圈没找到说明本地压根没建这条 visitor
    return ("none", {})


def _frps_cell(snk: str) -> tuple:
    """查单条隧道在 frps 上的在线状态，映射成文字和颜色。"""
    # 单例 online 返回的状态码去 _FRPS_CELL 查表，查不到给无感知那格
    return _FRPS_CELL.get(get_frps_client().online(snk), _FRPS_CELL[None])


def _fmt_traffic(nbytes: int) -> str:
    """概览卡用的短流量写法，零流量写 0 好跟暂无数据区分开。"""
    if not nbytes:
        # 没传值或者传 0 都按零流量处理，显示单个 0 最干净
        return "0"
    # 大流量换 MB 留一位小数，小流量按 KB 取整
    if nbytes >= 1048576:
        # 1048576 是 1MB 的字节数，大于等于它就按 MB 格式化
        return f"{nbytes / 1048576:.1f}MB"
    # 不到 1MB 的按 KB 除，四舍五入不带小数点
    return f"{nbytes / 1024:.0f}KB"


def _fmt_traffic_bytes(nbytes: int) -> str:
    """代理列表流量写法，几百字节的心跳包不能抹成 0KB。"""
    if not nbytes:
        # 这里只做界面上的调整，后台配置没动
        return "0 bytes"
    # 不到 1KB 的原样写多少字节，跟 frps 网页面板一个口径
    if nbytes < 1024:
        # 小于 1024 字节直接拼字节数，单位写全
        return f"{nbytes} bytes"
    # 超过 1KB 的复用上面的紧凑格式
    return _fmt_traffic(nbytes)


def _spark(vals, width: int = 12) -> str:
    """拿 Unicode 小方块画最近几次延迟走势，超时画成点。"""
    blocks = "▁▂▄▆█"
    # 结果字符先攒在 list 里，最后一次性 join，比字符串 += 利索
    out = []
    # 先把 None 挑出去再算极值，不然后面比较大小会抛 TypeError
    good = [v for v in vals if v is not None]
    # 全是超时时给个默认区间 0 到 1
    lo = min(good) if good else 0
    # 最大值给 hi，全是 None 时也保证后面相减不为负
    hi = max(good) if good else 1
    # 所有点都一样高时拿 1 兜底，防除零
    span = max(1.0, hi - lo)
    # 切末尾 width 个样本，太老的历史不画
    for v in list(vals)[-width:]:
        # 只循环最后这几个样本，控制横轴宽度不超过 12 格
        if v is None:
            # 超时这一拍用圆点占位，一眼看出断过
            out.append("·")
        # 有延迟值才走上面分支，下面是超时那一路
        else:
            # 按比例算格子编号，四舍五入一下看着平滑点
            idx = int((v - lo) / span * (len(blocks) - 1) + 0.5)
            # 地方不大但少不得，漏了界面就不更新了
            out.append(blocks[idx])
    # 拼成一个字符串直接塞表格单元格，不用自绘控件
    return "".join(out)


def _proxy_port_text(proxy: dict) -> str:
    """从代理 conf 里取出端口或域名，没有就返回横线。"""
    # conf 可能缺失或是 None，用 or 兜成空字典
    conf = proxy.get("conf") or {}
    # 正常流程走这边，出问题的话会进旁边的分支
    port = conf.get("remotePort")
    # 这两行挨得近是一起干活的，别拆开改
    if port:
        # 有 remotePort 的直接转成字符串返回，最常见的是 tcp 和 udp 代理
        return str(port)
    # 顺手把这儿的值更新掉，下回读到的就是新的
    domains = conf.get("customDomains") or []
    # http 类代理用自定义域名当地址，域名多的话只拼前两个免得撑爆列宽
    if isinstance(domains, list) and domains:
        # 拼好的域名用英文逗号连，跟网页后台多域名显示方式一致
        return ",".join(str(d) for d in domains[:2])
    # subdomain 也没有的属于 P2P 类，给个占位横线
    return str(conf.get("subdomain") or "") or "—"


def _ask(parent, title, text, ok_text) -> bool:
    """弹确认框问一句，点确认返回 True，点取消或关窗都是 False。"""
    # 父窗口传进去让弹窗居中在宿主上面，别飘到屏幕角落
    dlg = MessageBox(title, text, parent)
    # 确认按钮字按调用场景给，比如停止、删除、清除
    dlg.yesButton.setText(ok_text)
    # 右边取消按钮统一叫取消，qfw 弹窗默认就是这个布局
    dlg.cancelButton.setText("取消")
    # exec 是阻塞模态，返回码非 0 就是用户点了确认
    return bool(dlg.exec())


def _btn(lay, parent, text, icon, tip, slot, primary=False):
    """建个按钮塞进横向布局并接好点击回调，顺手设 tooltip。"""
    # 主按钮用实心样式，其余用普通描边样式
    cls = PrimaryPushButton if primary else PushButton
    # 按选定类建按钮，qfw 按钮构造签名是图标加文字加父控件
    b = cls(icon, text, parent)
    # tooltip 传空串就不调 setToolTip，省得冒个空气泡框
    if tip:
        # 有提示文字才调 setToolTip，没提示不挂空 tooltip
        b.setToolTip(tip)
    # clicked 信号会带 checked 参数，PySide 会自动丢掉多余参数
    b.clicked.connect(slot)
    # 回调接好以后把按钮加进横向布局，位置顺序就定下来了
    lay.addWidget(b)
    # 按钮引用返回出去，外面还要改文字改图标的就接住它
    return b


def _edit(parent, text="", placeholder="", width=200, password=False):
    """建输入框，把初始文字、占位提示和固定宽度一次设好。"""
    # 密码框选 PasswordLineEdit 自带小眼睛切换明文，普通框用 LineEdit
    edit = PasswordLineEdit(parent) if password else LineEdit(parent)
    # 有占位提示才设，空串设了也没显示
    if placeholder:
        # 占位提示只在输入框为空时显示成浅灰字，用户敲字就消失
        edit.setPlaceholderText(placeholder)
    # 固定宽度让网格里各列对齐，不跟着文字长短伸缩
    if width:
        # 宽度大于 0 才锁固定宽度，传 None 或 0 就留给布局自己算
        edit.setFixedWidth(width)
    # 锁完宽度再填初始文字，不会触发外面的尺寸重算
    edit.setText(text)
    # 输入框建好返回给 self 属性存起来，后面读写都靠它
    return edit


def _stat_card(parent, color):
    """建统计小卡，上面放粗体数字下面放说明，三元组返回。"""
    # 卡片底框用 CardWidget，自带圆角和悬停底色
    card = CardWidget(parent)
    # 统计卡内部用一个竖直布局把上下两个标签摞起来
    v = QVBoxLayout(card)
    # 统计卡内边距上下留 12 左右 16，数字跟卡边有点呼吸感
    v.setContentsMargins(16, 12, 16, 12)
    # 数字跟下面说明挨得近一点，间距只给 4
    v.setSpacing(4)
    # 数字标签初始先给个 0，颜色用传进来的主题色
    num = StrongBodyLabel("0", card)
    _set_num(num, "0", color)
    # 说明标签先留空，等刷新时再写比如 frpc 进程、已注册隧道
    lbl = CaptionLabel("", card)
    # 作用范围仅限当前这一页，别的子页不受影响
    v.addWidget(num)
    # 先放大数字再放小说明，顺序反了卡片头重脚轻
    v.addWidget(lbl)
    # 把卡片本身和里面两个标签一起返回，调用方拆开存成员变量
    return card, num, lbl


def _set_num(w, text, color, size=22):
    """给统计数字换文字和颜色，样式串在这儿拼省得外面重写。"""
    # 先换显示文字，再刷样式颜色
    w.setText(text)
    # 字号默认 22，概览卡那排小数字传 17 进来覆盖
    w.pixelFontSize = size
    set_label_tone(w, color)


def _hint_label(text, parent, wrap=True):
    """建半透明灰色小字，放提示说明正合适。"""
    lbl = CaptionLabel(text, parent)
    # wrap 默认 True，放底部说明自动折行，传 False 就单行不折
    lbl.setWordWrap(wrap)
    # 浅色字给 170 透明度白，深色字给黑 170，深浅底都能读
    lbl.setTextColor(QColor(0, 0, 0, 170), QColor(255, 255, 255, 170))
    # 文字颜色用半透明度灰，放在白色卡片或深色卡片上都柔和
    return lbl


def _card_layout(card):
    """给卡片建竖排布局并设好统一内边距。"""
    lay = QVBoxLayout(card)
    # 卡片内边距统一上下 14 左右 16，所有卡边距一致才不歪
    lay.setContentsMargins(16, 14, 16, 14)
    # 卡片内部控件之间隔 8，紧凑够用
    lay.setSpacing(8)
    # 写在这儿是为了切回来的时候能对上状态
    return lay


def _form_grid():
    """建表单网格，横向间距大一点，行与行紧凑些。"""
    grid = QGridLayout()
    # 左右标签跟输入框之间留 12，上下行之间留 8
    grid.setHorizontalSpacing(12)
    # 上下两行输入框隔 8，鼠标挨个点过去距离刚好
    grid.setVerticalSpacing(8)
    # 参数在这凑齐往下传，上面已经检查过合法性
    return grid


def _cell(text, color=None, tip=None):
    """建表格单元格，传了颜色或悬浮提示就顺手设上。"""
    # 统一转 str，传 int 端口进来也不会报类型错
    item = QTableWidgetItem(str(text))
    # 建完单元格先看要不要上色，不上色就用默认主题字色
    if color is not None:
        # 只改文字前景色不动背景，交替行底色还能透出来
        set_cell_tone(item, color)
    # 颜色设完再设悬浮提示，两个互不干扰
    if tip is not None:
        # 挂上悬浮提示，列窄省略的文字鼠标一放就全显示
        item.setToolTip(str(tip))
    # 看着简单一行，底下那层封装了不少事
    return item


def _links_item(links):
    """把链接列表存进格子的 LINKS_ROLE，给自绘链接委托读取。"""
    # 显示文本留空，delegate 只看 LINKS_ROLE 里有哪些动作画哪几个
    cell = QTableWidgetItem("")
    # 转成 tuple 防止外面后面 append 改了这个列表
    cell.setData(LINKS_ROLE, tuple(links))
    # 组装好链接角色数据后直接返回给 setItem 用
    return cell


def _init_table(table, headers, widths, stretch_col=0):
    """配只读表格的表头列宽和选择方式，禁掉编辑跟换行。"""
    # 列数直接跟表头列表长度走，不会多列少列
    bind_table_theme(table)
    table.setColumnCount(len(headers))
    # 表头文字按顺序一次性填进去
    table.setHorizontalHeaderLabels(headers)
    # 左侧行号对用户没用，藏起来
    table.verticalHeader().setVisible(False)
    # 开隔行变色，长表看行的时候不容易串行
    table.setAlternatingRowColors(True)
    # 禁换行保住固定行高，链接点击区域才不会飘
    table.setWordWrap(False)
    # 点一下选中一整行，双击和按钮好按行取数据
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    # 只许单选，不然删除选中会不知道该删哪条
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    # 禁双击编辑单元格，改数据走专门表单不在这里手敲
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    # 指定一列弹性拉伸把剩余宽度吃满，其他列按 widths 给固定宽度
    if stretch_col is not None:
        # elastic 列给了合法列号才开 Stretch 模式
        table.horizontalHeader().setSectionResizeMode(
            stretch_col, QHeaderView.ResizeMode.Stretch)
    # 接着按字典把每一列的像素宽度设下去
    for col, width in widths.items():
        # 列宽设完表格列宽就固定了，只有 stretch_col 那列跟着窗口伸缩
        table.setColumnWidth(col, width)


def _channel_text(state):
    """感知状态码翻成中文，不认识的码原样返回方便排查。"""
    # 字典里找不到 key 就把原状态码返回，方便发现新状态
    return _CHANNEL_TEXT.get(state, state)


# 会话总览这个类，管第一页的状态和隧道表

class SessionWork(QWidget):
    """会话总览页，把 frpc 状态、frps 概览、延迟质量和隧道明细合到一屏。"""

    def __init__(self, win, hub, parent=None):
        """搭状态行、概览卡、统计卡和明细表，数据等信号来了再填。"""
        super().__init__(parent)
        # 顶部留 12 间隔，右边两个按钮接在弹簧后面
        self.setObjectName("remoteSessionWork")
        # 背景透明才能透出底色的亚克力效果
        _transparent(self)
        # 宿主窗口引用存好，后面弹气泡和写日志都调它
        self._win = win
        # 跳转去连接页要用到 hub，留着引用
        self._hub = hub
        # 会话管理器跟探测器都是全局单例，直接用现成的
        self._mgr = get_session_manager()
        # 探测器也拿同一个全局实例，别自己 new 一个出来各测各的
        self._prober = get_prober()

        # 内容装进 body 再套滚动区，窗口矮的时候出滚动条不挤卡片
        body = QWidget(self)
        # 关掉系统自动刷底色，不然透明样式会被一块纯色背景挡住
        body.setAutoFillBackground(False)
        # 再补上透明样式设置，浅色深色切换都不会冒出黑底块
        set_transparent_bg(body)
        # 透明处理完再给 body 建竖直布局，后续控件全往 lay 里塞
        lay = QVBoxLayout(body)
        # 左右留 20 跟主窗口其他面板对齐，上边 8 离页签近一点省得空一截
        lay.setContentsMargins(20, 8, 20, 12)
        # 卡片与卡片之间隔 12，既看得出分块又不会太散
        lay.setSpacing(12)

        # 顶部一行放全局状态和四个全局按钮，单条隧道的操作都放表里
        head = QHBoxLayout()
        # 状态行用横向布局，左边两个文字标签右边四个按钮
        head.setSpacing(8)
        # 本机 frpc 状态标签，初始先写未启动，refresh 来了再改
        self.lbl_frpc = BodyLabel("frpc 未启动", body)
        # 放在状态行最左边第一个位置
        head.addWidget(self.lbl_frpc)
        # frps 感知状态用小一号字体，跟 frpc 进程状态区分开
        self.lbl_frps = CaptionLabel("", body)
        # 挨着 frpc 标签排，中间间距由 head 的 8px 统一管
        head.addWidget(self.lbl_frps)
        # 弹簧顶在右边，把按钮全推到最右端
        head.addStretch(1)

        # 启停按钮自己存成成员，运行状态变了要改它的文字和图标，默认文案先写启动 frp，紧跟着信号刷新会按真实运行态纠正
        self.btn_frp_toggle = _btn(
            head, body, "启动 frp", FluentIcon.PLAY, "一键启动/停止 frpc", self._on_frp_toggle)
        # 手动拉一次 frps 名单的按钮，不用存属性，接完回调就交给布局管了
        _btn(head, body, "立即感知", FluentIcon.SYNC, "立即拉取 frps xtcp proxy 名单",
             self._on_frps_refresh)
        # 会话窗口按钮直接调管理器置顶全局会话窗口
        _btn(head, body, "会话窗口", FluentIcon.DOCUMENT, "打开/置顶远程会话标签窗口",
             lambda: self._mgr.ensure_session_window())
        # 新建隧道跳去连接页填表，主色按钮突出一下让人一眼看到入口
        _btn(head, body, "新建隧道", FluentIcon.ADD, "切到「连接」页注册新隧道",
             lambda: self._hub.switchTo(self._hub.visitor_work), primary=True)
        # 整行加进 body 竖排布局，作为第一行内容
        lay.addLayout(head)

        # 服务端概览卡单独抽个方法搭，结构比较规整
        lay.addWidget(self._build_overview(body))

        # 七张统计卡等分一行，num 是上面的大数字、lbl 是下面的说明文字
        strip = QHBoxLayout()
        # 卡片之间的间隔跟外层间距一致，看着整齐
        strip.setSpacing(12)
        # 第一张放进程运行状态，初始色给个主题青色
        self.card_run, self.num_run, self.lbl_run = _stat_card(body, _C_ACCENT)
        # 第二张放注册隧道总数
        self.card_tunnel, self.num_tunnel, self.lbl_tunnel = _stat_card(body, _C_SUCCESS)
        # 第三张放 frps 报上来的设备在线数
        self.card_online, self.num_online, self.lbl_online = _stat_card(body, _C_SUCCESS)
        # 第四张放本地开着的会话标签数，用暖黄色提示这是动态占用
        self.card_sess, self.num_sess, self.lbl_sess = _stat_card(body, _C_WARNING)
        # 第五张放 SSH 响应中位数，蓝色系跟质量指标搭
        self.card_rtt, self.num_rtt, self.lbl_rtt = _stat_card(body, _C_INFO)
        # 后两张是原质量页挪过来的良好数和超时数
        self.card_good, self.num_good, self.lbl_good = _stat_card(body, _C_SUCCESS)
        # 这步做完界面上的字马上就跟着变了
        self.card_bad, self.num_bad, self.lbl_bad = _stat_card(body, _C_DANGER)
        # 七张卡建齐了，下面循环把它们按等分权重塞进 strip
        for c in (self.card_run, self.card_tunnel, self.card_online,
                  self.card_sess, self.card_rtt, self.card_good, self.card_bad):
            # 每张权重都给 1，窗口变宽变窄七张卡等比例一起伸缩
            strip.addWidget(c, 1)
        # 统计条加到概览卡下面，排在明细表上面
        lay.addLayout(strip)

        # 明细表外面包张卡片，表上方留一行放探测开关
        card = CardWidget(body)
        # 表格卡同样用统一卡片布局
        cl = _card_layout(card)
        # 跟上面那条是同一个来源的数据，口径一致
        thead = QHBoxLayout()
        # 跟上面刚处理完的那步连着，接着把结果摆出来
        thead.setSpacing(8)
        self.lbl_probe = CaptionLabel("探测未启动", card)
        # 探测状态小字放表头左边第一个位置
        thead.addWidget(self.lbl_probe)
        self.btn_punch = _btn(thead, card, "打洞统计", FluentIcon.HISTORY,
                              "仅统计 frpc 有明确结果的打洞，复用隧道不计入", self._toggle_punch)
        _btn(thead, card, "立即探测一轮", FluentIcon.PLAY, "等待远端 SSH 版本行",
             self._on_probe_once)
        # 开关按钮存成 self.btn_probe_toggle，后面切换时要改它的文字
        self.btn_probe_toggle = _btn(
            thead, card, "暂停质量探测", FluentIcon.CANCEL, "等待远端 SSH 版本行",
            self._on_toggle_probe)
        # 小窗口也能直接操作探测，留白放到按钮右侧。
        thead.addStretch(1)
        cl.addLayout(thead)
        self.lbl_punch = CaptionLabel("", card)
        self.lbl_punch.setWordWrap(True)
        self.lbl_punch.setToolTip(
            "本次运行最近 500 次打洞。首次、含重试和耗时只统计触发打洞的手动连接请求。")
        self.lbl_punch.hide()
        cl.addWidget(self.lbl_punch)
        self._mgr.punch_changed.connect(self._update_punch)

        self.table = TableWidget(card)
        # 第 5 列已经把均值、评级和走势塞一起了，趋势不用再单列，表头前两列是状态和 frps 在线，第三列 serverName 给弹性
        _init_table(
            self.table,
            ["状态", "frps 在线", "serverName", "关联球桌", "本地端口",
             "SSH 响应", "P95", "成功率", "今日流量", "来源", "操作"],
            {0: 92, 1: 92, 3: 90, 4: 76, 5: 165, 6: 72, 7: 76, 8: 136, 9: 80,
             # 列宽字典按列号配宽度，没列出的第 2 列走 Stretch 不在这设死值
             OPS_COL: 230},
            stretch_col=2)

        # 收窄时让外层滚动，给伸缩列留出默认宽度，避免它沿用全屏时的列宽。
        fixed_width = sum(self.table.columnWidth(i) for i in range(self.table.columnCount()) if i != 2)
        self.table.setMinimumWidth(
            fixed_width + self.table.horizontalHeader().defaultSectionSize()
            + self.table.verticalScrollBar().sizeHint().width() + 2 * self.table.frameWidth())
        self.table.setMinimumHeight(260)
        # 双击信号传行和列两个参数进来，_on_row_activated 签名刚好接得住
        self.table.cellDoubleClicked.connect(self._on_row_activated)
        # 表格塞进卡片布局里也带 stretch=1，占满卡片剩下的高度
        cl.addWidget(self.table, 1)
        # 外层给表格卡 stretch=1，竖向富余空间全给它
        lay.addWidget(card, 1)

        # 行号到记录的字典映射，自绘链接只传行号回来，得靠它找到数据
        self._row_recs: dict = {}
        # 装操作链接委托，把文字链接的绘制和点击交给现成的安装器
        install_ops_links(self.table, self._on_ops_link)

        # 表底那行浅灰说明文字，每次刷新时按有没有记录填
        self.lbl_hint = _hint_label("", body)
        # 这行把数据格式转好，后面直接用
        lay.addWidget(self.lbl_hint)

        # 根布局零边距塞滚动区，fit_content 保证内容最小高度不被压缩
        root = QVBoxLayout(self)
        # 页面外层不留白边，内边距由 body 自己的布局管
        root.setContentsMargins(0, 0, 0, 0)
        # 横向纵向滚动都交给滚动区处理，内容宽了能左右滑
        root.addWidget(_make_scroll(body, self, hscroll=True, fit_content=True))

        # frps 客户端单例在 signal 连接前拿到
        self._frps = get_frps_client()
        # 回执开关，只有手动点过立即感知才置 True，防止周期刷新弹气泡骚扰
        self._receipt_armed = False
        # 合帧标记，同一帧来了好几个信号只排一次 singleShot
        self._refresh_pending = False

        # 注册表和 frpc 进程状态变了都要刷整表
        self._mgr.visitors_changed.connect(self.refresh)
        # frpc_state_changed 会带个 bool 参数，lambda 用 _b 接住防参数不匹配
        self._mgr.frpc_state_changed.connect(lambda _b: self.refresh())
        # 感知名单和通道状态变了也刷，在线列跟状态栏都指着它们
        self._frps.proxies_changed.connect(lambda _d: self.refresh())
        # 通道状态变化也会改顶部状态文字，连到同一个 refresh 入口
        self._frps.channel_state_changed.connect(lambda _s: self.refresh())
        # serverinfo 只改概览卡，没必要动表格
        self._frps.serverinfo_changed.connect(lambda _d: self._update_overview())
        # 感知完成信号连着回执函数，手动点的时候靠它出结果
        self._frps.refresh_finished.connect(self._on_refresh_finished)
        # 探测每轮跑完发 changed，由 _on_probe_round 看可见性决定刷不刷
        self._prober.changed.connect(self._on_probe_round)
        # 建完先把探测开关的字按单例当前状态摆对
        self._update_probe_labels()

    def showEvent(self, event):
        """页面每次露出来补刷一次，保证看到的是新数据。"""
        # 先把父类 showEvent 跑掉让控件正常进入可见状态
        super().showEvent(event)
        # 走 refresh 排队刷，隐藏期间攒的信号已经在 _refresh_pending 里也不会重复
        self.refresh()

    def _on_probe_round(self):
        """探测结果回调，只在页面看得见的刷新。"""
        # 隐藏页后台每 30 秒重绘一次没人看，白白耗 CPU
        if self.isVisible():
            # isVisible 检查当前页签是不是正露在外面，隐藏时不触发整表重绘
            self.refresh()

    def _on_frps_refresh(self):
        """手动点立即感知，先挂回执再发请求，免得快回执漏接。"""
        self._receipt_armed = True
        # request_refresh 内部异步拉取，不会堵当前这行代码
        self._frps.request_refresh()
        # 马上给个受理气泡，点击立刻有反馈
        self._win._show_info_bar("已发起 frps 感知请求", "info", duration=2000)

    def _on_refresh_finished(self, state):
        """感知完成回调，只处理手动点的那次，自动周期刷新忽略。"""
        if not self._receipt_armed:
            # 只动界面上的显示，配置和后台线程都不碰
            return
        # 先收掉标记再判可见性，免得这次切走了下轮自动刷新又替它弹
        self._receipt_armed = False
        # 页面不可见就不弹气泡了，弹了别人也看不见是给谁的
        if not self.isVisible():
            # 顺着前面拿到的状态继续往下处理
            return
        # 从快照拿代理字典数一下条数，不用另外发请求
        n = len(self._frps.snapshot()["proxies"])
        # 只有拉成功才补名单条数，失败时把原因码翻成中文摆前面就够了
        extra = f"　名单 {n} 条，数据已刷新" if state == "ok" else ""
        # 提示类型按通道结果映射，未配置给 warning 其他异常给 error
        bar_kind = _CHANNEL_BAR.get(state, "error")
        # 结果气泡给 4 秒，比受理那两秒稍微长点方便看清名单数
        self._win._show_info_bar(
            _channel_text(state) + extra, bar_kind, duration=4000)

    def _toggle_punch(self):
        self.lbl_punch.setVisible(self.lbl_punch.isHidden())
        self._update_punch()

    def _update_punch(self):
        if self.lbl_punch.isHidden():
            return
        stats = self._mgr.punch_stats()
        if not stats["attempts"]:
            self.lbl_punch.setText("本次运行暂无打洞记录")
            return

        def rate(ok, total):
            return f"{ok}/{total}（{ok / total:.1%}）" if total else "—"

        def elapsed(ms):
            return f"{ms:.0f} ms" if ms is not None else "—"

        # 连接复用不触发打洞，单独列出有明确打洞结果的前台请求。
        parts = [
            "打洞成功 " + rate(stats["success"], stats["attempts"]),
            "首次成功 " + rate(stats["first"], stats["requests"]),
            "含重试成功 " + rate(stats["connected"], stats["requests"]),
            "平均耗时 " + elapsed(stats["avg_ms"]),
            "P95 " + elapsed(stats["p95_ms"]),
        ]
        self.lbl_punch.setText("　".join(parts))

    def _on_probe_once(self):
        """手动探测一轮，放守护线程里跑 run_once。"""
        # 本地 import threading 就行，不用模块顶部多挂一个依赖
        import threading
        # run_once 要对每条隧道做 TCP 连接计时，隧道多的时候得跑几秒，线程名字取成 visitor-probe-manual，在任务管理器里看
        threading.Thread(target=self._prober.run_once, daemon=True,
                         name="visitor-probe-manual").start()
        # daemon=True 保证关程序时就算还没测完也能直接退出，不会卡住进程
        self._win._show_info_bar("已发起 SSH 响应探测", "info", duration=3000)

    def _on_toggle_probe(self):
        """暂停或启动周期探测，切完把按钮字和状态字刷一遍。"""
        if self._prober.running:
            # 正在跑就停掉周期定时器
            self._prober.stop()
            # 停完探测器马上弹黄色提示，告诉用户后台周期任务已经停了
            self._win._show_info_bar("质量探测已暂停", "warning")
        # 没在跑就走启动分支，把探测器重新拉起来
        else:
            # 没在跑就启动，start 内部有幂等判断
            self._prober.start()
            if self._prober.running:
                self._win._show_info_bar("质量探测已启动", "success")
            else:
                self._win._show_info_bar("配置已禁用质量探测", "warning")
        self._update_probe_labels()

    def _update_probe_labels(self):
        """对齐探测按钮文字和表头探测状态小字。"""
        q_on = bool(self._prober.running)
        # 按钮字写点下去会发生的事，正在跑就写暂停，没在跑就写启动
        self.btn_probe_toggle.setText("暂停质量探测" if q_on else "启动质量探测")
        # 按钮字改完再去查 frpc 运行状态，下面好决定状态小字给什么颜色
        running = self._mgr.is_running()
        if not q_on:
            label = "自动探测已暂停"
        elif not running:
            label = "等待 frpc 启动"
        else:
            interval = getattr(self._prober, "interval_sec", 30)
            label = f"活跃会话每 {interval} 秒探测，关闭后保活 15 分钟"
        self.lbl_probe.setText(label)
        # frpc 没跑时就算探测线程开着也亮灰字，绿字会让人以为链路正常
        color = _C_SUCCESS if q_on and running else _C_MUTED
        # 两个主题色参数一起传，深浅主题切换后字色不会丢
        set_label_tone(self.lbl_probe, color)

    def _on_frp_toggle(self):
        """启停 frpc 总开关，停要确认，启动前先看有没有注册隧道。"""
        if self._mgr.is_running():
            ok = _ask(self, "停止 frp", "将关闭隧道会话，保留注册和直连会话。", "停止")
            if not ok:
                # 这两句是一前一后配合的，顺序别打乱
                return
            # 先关会话窗口里的标签再停 frpc，顺序反了终端会卡半死连接
            self._mgr.close_tunnel_sessions("总开关停止 frpc")
            self._mgr.stop_frpc()
            # 往主窗口日志记一笔是谁停的，后面查日志能对上
            self._win._append_log("[远程] 总开关停止 frpc")
            # 把新值写回去，后面再读就是最新的了
            return

        # 空注册表不拉空 frpc，引导去添加页
        if not self._mgr.records():
            # 只管本页这块地方，切去别的页不受影响
            self._win._show_info_bar("无已注册隧道，请先在「连接」添加隧道", "warning")
            # 提示完立刻切去连接页，用户不用自己点页签找添加入口
            self._hub.switchTo(self._hub.visitor_work)
            # 放在这儿切页回来才能拿到正确的状态
            return
        # 这里的处理只影响当前表格显示
        try:
            # apply 内部会按注册表生成配置并拉起或重载进程
            result = self._mgr.apply()
        except (OSError, RuntimeError) as e:
            # 失败原因直接带给用户，多半 TOML 配置或端口冲突能从这里看出来
            self._win._show_info_bar(f"frpc 启动失败：{e}", "error", duration=6000)
            # 启动失败的提示给 6 秒，报错信息一般比较长多留点时间读
            return
        # 顺着上面拿好的数据接着往下填
        if result == "stopped":
            # 只剩已断开隧道时 apply 返回 stopped，告诉用户点行内链接就会自动拉起
            self._win._show_info_bar(
                "全部隧道处于「已断开」状态：点该行的 SSH/SFTP 重连，"
                "frpc 会自动随首条重连隧道启动", "warning", duration=5000)
            return
        # 正常启动或热重载成功，给绿色气泡并记日志
        self._win._show_info_bar("frpc 已启动（按注册表应用配置）", "success")
        # 成功日志记上总开关启动，跟配置页重启日志区分开
        self._win._append_log("[远程] 总开关启动 frpc")

    def _update_frp_toggle(self):
        """按运行状态换总开关的文字和图标，文字图标得配套。"""
        running = self._mgr.is_running()
        # 运行中按钮变成停止 frp，没运行变成启动 frp
        self.btn_frp_toggle.setText("停止 frp" if running else "启动 frp")
        # 图标用电源键表示停、三角键表示启，别只改字忘改图标，图标跟着文字一起换，运行中是电源图标，未启动是播放三角
        self.btn_frp_toggle.setIcon(
            FluentIcon.POWER_BUTTON if running else FluentIcon.PLAY)

    def _build_overview(self, body):
        """搭 frps 概览卡，标题行加五个并排指标位。"""
        card = CardWidget(body)
        # 概览卡也设个专门的 objectName，方便视觉测试找这张卡
        card.setObjectName("frpsOverviewCard")
        v = QVBoxLayout(card)
        # 内边距上下收一点给 10，概览卡本身只有两行内容不用太厚
        v.setContentsMargins(16, 10, 16, 10)
        # 数字框跟标签挨得紧凑点，中间不留大缝
        v.setSpacing(4)
        head = QHBoxLayout()
        # 左边放粗体标题 frps 概览
        head.addWidget(StrongBodyLabel("frps 概览", card))
        # 标题后面放弹簧，右上角时间小字靠右对齐
        head.addStretch(1)
        # 右上角的更新时间戳小字
        self.ov_src = CaptionLabel("", card)
        self.ov_src.setTextColor(QColor(0, 0, 0, 150), QColor(255, 255, 255, 150))
        # 时间小字颜色调得淡一点，不跟正文数字抢视线
        head.addWidget(self.ov_src)
        v.addLayout(head)

        row = QHBoxLayout()
        # 五个指标横向排一行，用普通横排布局不加 stretch
        row.setSpacing(28)
        # ov_fields 存五个数字标签的引用，刷新时按名字改文字
        self.ov_fields = {}
        # key 记下来放进字典，刷新时按 key 找数字标签，不靠下标硬数
        for key, label in (("version", "frps 版本"),
                           ("clientCounts", "在线客户端"),
                           ("curConns", "当前连接"),
                           ("traffic", "今日流量↓/↑"),
                           ("xtcp", "xtcp 代理 在线/总")):
            # 每格上面放数字下面放小说明，列间距 0 让它俩贴紧一点
            col = QVBoxLayout()
            col.setSpacing(0)
            # 数字标签初始显示横线，表示还没拿到 serverinfo 数据
            num = StrongBodyLabel("—", card)
            num.pixelFontSize = 17
            # 数字放上面，小标签放下面，一格里上下对齐
            col.addWidget(num)
            # 说明标签不折行，免得五格宽度被某句长标签撑歪
            col.addWidget(_hint_label(label, card, wrap=False))
            row.addLayout(col)
            # 建完一列把数字标签存进 ov_fields，key 跟 serverinfo 字段名对应
            self.ov_fields[key] = num
        # 右边补弹簧，五格靠左排不拉散
        row.addStretch(1)
        v.addLayout(row)
        # 布局摆完把这张概览卡返回给外层 addWidget
        return card

    def _update_overview(self):
        """拿 serverinfo 缓存填五格数字，只读缓存不发请求。"""
        try:
            # serverinfo 方法读的是内存里的缓存快照，这里同步拿很快
            info = self._frps.serverinfo()
        except RuntimeError:
            # 客户端销毁时信号可能还在队列里，忽略就行
            return
        # 无数据时五格全写横线并变灰，别留旧数字骗人
        if not info:
            for num in self.ov_fields.values():
                # 循环五个数字标签，挨个改成灰色横线
                _set_num(num, "—", _C_MUTED, size=17)
            # 右上角的来源文字同步改成暂无数据，跟五格横线对上
            self.ov_src.setText("暂无数据")
            return

        # xtcp 总数读类型统计字典，在线数从代理快照里现数
        counts = info.get("proxyTypeCounts") or {}
        # proxyTypeCounts 里键值可能是字符串数字，转 int 保险点
        xtcp_total = int(counts.get("xtcp") or 0)
        snap = self._frps.snapshot()
        # 遍历快照里所有代理，status 等于 online 的累加起来，在线数只认 status 字段等于 online 的代理，别的状态都不算
        xtcp_online = sum(1 for it in snap["proxies"].values()
                          if it.get("status") == "online")

        _set_num(self.ov_fields["version"], info.get("version") or "—", _C_ACCENT, 17)
        # 客户端数和连接数转 str，避免 setText 收到 int 报错
        _set_num(self.ov_fields["clientCounts"], str(info.get("clientCounts") or 0), _C_SUCCESS, 17)
        _set_num(self.ov_fields["curConns"], str(info.get("curConns") or 0), _C_INFO, 17)
        # 上下行流量中间斜杠分隔，入方向放前面，下行放斜杠前上行放斜杠后，流量标签也是这么写的
        _set_num(self.ov_fields["traffic"],
                 f"{_fmt_traffic(info.get('totalTrafficIn', 0))} / "
                 f"{_fmt_traffic(info.get('totalTrafficOut', 0))}", _C_ACCENT, 17)
        _set_num(self.ov_fields["xtcp"], f"{xtcp_online} / {xtcp_total}",
                 _C_SUCCESS if xtcp_online else _C_MUTED, 17)
        # 五格填完顺手拿快照里的 age_sec，更新右上角几秒前那行字
        age = snap.get("age_sec")
        # 有 age 秒数就写几秒前更新，没有就不写这句话
        self.ov_src.setText(f"{age}s 前更新" if age is not None else "")

    def refresh(self):
        """排队刷新，已经有任务在排了就合并掉。"""
        if self._refresh_pending:
            # 已经有排队的刷新任务时直接 return，不重复往队列里塞
            return
        # 把标记立上说明已经排过一次了
        self._refresh_pending = True
        # singleShot 0 延迟到本轮事件循环末尾执行，同帧五六个信号就并成一次
        QTimer.singleShot(0, self._refresh_now)

    def _refresh_now(self):
        """同步重建表格和统计卡，进来第一件事清排队标记。"""
        self._refresh_pending = False
        # 进来先把标记复位成 False，重建过程中新来的信号还能接着排下一趟
        mgr = self._mgr
        # 局部变量 mgr 指一下会话管理器，下面少敲点 self 属性查找
        try:
            records = mgr.records()
        except RuntimeError:
            # 管理器销毁中，安静退出不刷
            return
        # 异常分支返回后才走到正常运行状态判断
        running = mgr.is_running()

        # 统计启用数时不算 disabled 的行，断开的单独列出来
        active_n = sum(1 for r in records if not r.get("disabled"))
        # 没有断开隧道时那句后缀留空，状态行看着干净点
        disabled_text = (f"　{len(records) - active_n} 条已断开"
                         if len(records) > active_n else "")
        self.lbl_frpc.setText(
            f"frpc {'运行中' if running else '未启动'}　{active_n} 条启用" + disabled_text)
        self._update_frp_toggle()
        # 文字颜色跟运行态走，运行中绿色没运行灰色
        frpc_color = _C_SUCCESS if running else _C_MUTED
        # setTextColor 传浅深两个参数都一样的颜色，切主题不用操心字色
        set_label_tone(self.lbl_frpc, frpc_color)

        # 感知状态行后面挂个几秒前的尾巴，只有 ok 才挂时间
        snap = self._frps.snapshot()
        age_text = f"　{snap['age_sec']}s 前" if snap["state"] == "ok" else ""
        # 把通道中文文案和几秒前的尾巴拼一起写到状态标签上
        self.lbl_frps.setText(_channel_text(snap["state"]) + age_text)
        # 通道颜色 ok 绿、未配置灰、其他异常黄
        scolor = _CHANNEL_COLOR.get(snap["state"], _C_WARNING)
        # 通道标签的字色按 scolor 设置，在线绿、未配置灰、故障黄
        set_label_tone(self.lbl_frps, scolor)
        self._update_overview()
        # 概览卡刷完接着刷探测小标签，两个都只占一小块不涉及表格
        self._update_probe_labels()

        # 表格和概览共用同一份样本，失效隧道不参与质量统计。
        sess_total = online_total = good_n = bad_n = 0
        responses = []
        rows = []
        for rec in records:
            sn = rec["serverName"]
            state = self._frps.online(sn)
            st = self._visible_stats(rec, running, state)
            rows.append((rec, state, st))
            sess_total += len(mgr.sessions_on_port(rec["bindPort"]))
            online_total += state == "online"
            if st["avg_ms"] is not None:
                responses.append(st["avg_ms"])
            good_n += st["grade"] in ("good", "nice")
            bad_n += st["grade"] == "bad"

        # 第一张卡放 frpc 进程状态，字写运行中或未启动，字号 20 比其他卡稍小一点塞得下，进程状态卡跑完，下面更新已注册隧道总数那张卡
        _set_num(self.num_run, "运行中" if running else "未启动",
                 _C_SUCCESS if running else _C_MUTED, size=20)
        self.lbl_run.setText("frpc 进程")
        # 第二张卡是注册表总条数，含已断开的
        self.num_tunnel.setText(str(len(records)))
        self.lbl_tunnel.setText("已注册隧道")

        # 设备在线卡对感知数据质量要求高，过期数据不给数，只给横线
        if snap["state"] == "ok" and snap["fresh"]:
            # 只有通道在线而且快照没过新鲜期，在线卡才写真实数字
            _set_num(self.num_online, str(online_total), _C_SUCCESS)
        else:
            _set_num(self.num_online, "—", _C_MUTED)
        self.lbl_online.setText("frps 在线")
        self.num_sess.setText(str(sess_total))
        self.lbl_sess.setText("隧道会话")

        # 每条隧道按成功响应均值参与一次，偶数条取中间两个值的平均数。
        middle = f"{round(median(responses), 1):g}ms" if responses else "—"
        _set_num(self.num_rtt, middle, _C_INFO if responses else _C_MUTED)
        self.lbl_rtt.setText("SSH 响应中位数")
        self.num_good.setText(str(good_n))
        self.lbl_good.setText("质量优良")
        self.num_bad.setText(str(bad_n))
        self.lbl_bad.setText("连续失败")

        self.table.setRowCount(0)
        self._row_recs.clear()
        for rec, state, st in rows:
            self._add_row(rec, running, state, st)

        if not records:
            # 一条隧道都没有就提示暂无隧道
            self.lbl_hint.setText("暂无隧道")
        else:
            self.lbl_hint.setText("当前隧道仅映射 22 端口，不支持 RDP")

    def _visible_stats(self, rec, running, state):
        if running and not rec.get("disabled") and state not in ("offline", "unregistered"):
            return self._prober.stats(rec["serverName"])
        return dict(grade="unknown", avg_ms=None, p95_ms=None, samples=0, ok=0, recent=[])

    def _add_row(self, rec, running, frps_state=None, st=None):
        """把一条注册记录填成一行，11 列按序号摆好。"""
        mgr = self._mgr
        sn = str(rec.get("serverName", ""))
        # 隧道名 sn 拿到手，后面所有查询和提示都围绕它
        port = int(rec.get("bindPort", 0) or 0)
        # 拿本地端口查当前挂着的会话列表 sessions，判断是不是会话中要用
        sessions = mgr.sessions_on_port(port)
        # 支持单独传 rec 调进来测单行，st 没给就自己查
        if st is None:
            st = self._visible_stats(rec, running, frps_state)
        # st 兜底查完以后把 self.table 取到局部变量，下面少敲点字
        table = self.table
        # 新行插在当前最后一行，行号就是现在的 rowCount
        r = table.rowCount()
        # insertRow 在 r 位置插一个空行，等下按列号往里填格子
        table.insertRow(r)

        # 服务端明确的否定结果优先于旧会话和预热记录。
        if rec.get("disabled"):
            status, color = "已断开", _C_WARNING
        elif not running:
            status, color = "未启动", _C_MUTED
        elif frps_state == "offline":
            status, color = "设备离线", _C_DANGER
        elif frps_state == "unregistered":
            status, color = "未注册", _C_WARNING
        elif st["grade"] == "bad":
            status, color = "隧道异常", _C_DANGER
        elif st.get("cold_timeout") or (st["recent"] and st["recent"][-1] is None):
            status, color = "待复测", _C_WARNING
        elif sessions:
            status, color = "会话中", _C_SUCCESS
        elif st["avg_ms"] is not None:
            status, color = "可连接", _C_SUCCESS
        elif rec.get("prewarmedAt"):
            status, color = "已预热", _C_INFO
        elif st.get("idle"):
            status, color = "按需连接", _C_MUTED
        else:
            status, color = "待探测", _C_MUTED
        tip = f"SSH 响应于 {rec['prewarmedAt']}" if status == "已预热" else None
        table.setItem(r, 0, _cell(status, color, tip))

        # 第 1 列 frps 在线四态直接查映射表，不在表里的键兜底成无感知
        frps_text, frps_color = _FRPS_CELL.get(frps_state, _FRPS_CELL[None])
        # info 这里查一次留好引用，等第 8 列画流量接着用
        info = self._frps.info(sn)
        frps_tip = None
        # info 为空时 frps_tip 保持 None，不挂悬浮提示
        if info:
            # 悬浮显示当前连接数和最近上线时间，没上线时间就给横线
            frps_tip = f"当前连接 {info['curConns']}　最近上线 {info['lastStartTime'] or '—'}"
        # 第 1 列单元格组装好放进表格第 1 列
        table.setItem(r, 1, _cell(frps_text, frps_color, frps_tip))

        # serverName 悬浮里塞最近使用时间，之前连接页注册表那列的信息挪这来了
        sn_tip = f"{sn}\n最近使用：{rec.get('lastUsed') or '—'}"
        # 第 2 列放 serverName 文本，鼠标放上去能看到最近使用时间
        table.setItem(r, 2, _cell(sn, tip=sn_tip))
        # 关联球桌号和来源先取出来，空字符串换成横线
        tid = rec.get("tableId", "") or "—"
        src = rec.get("source", "") or "—"
        # 第 3 列放球桌号，第 4 列放本地端口，第 9 列放来源
        table.setItem(r, 3, _cell(tid, tip=tid))
        # 第 4 列本地端口转成字符串填进去，port 是 int 外面 _cell 也会转
        table.setItem(r, 4, _cell(port, tip=str(port)))
        table.setItem(r, 9, _cell(src, tip=src))

        # 连续失败后保留窗口成功率，旧响应时间不再代表当前连接。
        grade, tone = _GRADE_CELL.get(st["grade"], _GRADE_CELL["unknown"])
        avg = st["avg_ms"]
        response = f"{avg:.0f}ms {grade}" if avg is not None else "—"
        if avg is not None and st["samples"] >= 4:
            response += " " + _spark(st["recent"])
        tip = f"样本 {st['samples']}，成功 {st['ok']}" if st["samples"] else None
        if st.get("cold_timeout"):
            tip = "首次未收到 SSH 响应，等待复测"
        table.setItem(r, 5, _cell(response, tone if avg is not None else _C_MUTED, tip))
        p95 = st["p95_ms"]
        table.setItem(r, 6, _cell(f"{p95:.0f}ms" if p95 is not None else "—",
                                  None if p95 is not None else _C_MUTED))

        # 第 7 列成功率，只有没满 100% 才标黄，全成功或者没样本不标黄，用百分号格式化把 ok 除以 samples 乘 100，只保留整数百分比
        rate = ("%.0f%%" % (st["ok"] / st["samples"] * 100)
                if st["samples"] else "—")
        if st["samples"] and st["ok"] < st["samples"]:
            # 不满百时把颜色变量设成警告黄
            rate_color = _C_WARNING
        else:
            rate_color = _C_MUTED if not st["samples"] else None
        table.setItem(r, 7, _cell(rate, rate_color))

        # 第 8 列今日流量，上下行紧凑放一起
        if info:
            # 有 info 就拼下行箭头和上行箭头流量，紧凑排一格
            traffic = f"↓{_fmt_traffic(info['todayTrafficIn'])} ↑{_fmt_traffic(info['todayTrafficOut'])}"
            tr_color = None
        else:
            traffic = "—"
            # 没拿到流量数据时文字给横线
            tr_color = _C_MUTED
        table.setItem(r, 8, _cell(traffic, tr_color))

        # 离线行不给连接入口，断开行不给断开入口
        confirmed_offline = frps_state == "offline"
        disabled_row = bool(rec.get("disabled"))
        # 记录存进映射表供点击回调反查
        self._row_recs[r] = rec
        # 组装操作链接三元组，每项是显示字、颜色键、动作键
        links = []
        # links 列表先建空，后面按条件往里追加不同动作
        if not confirmed_offline:
            # 在线或状态未知且没断开时，把 SSH 和 SFTP 两个主色链接放最前面
            links += [("SSH", "primary", "ssh"), ("SFTP", "primary", "sftp")]
        # 接着判断这行是不是已断开状态，决定要不要放断开链接
        if running and not disabled_row:
            # 非断开状态追加灰色断开链接，动作键叫 disconnect
            links.append(("断开", "ghost", "disconnect"))
        # 删除放最后并配 danger 红色，跟普通操作区分开
        links.append(("删除", "danger", "delete"))
        table.setItem(r, OPS_COL, _links_item(links))

    def _on_ops_link(self, row, _col, action):
        """行内链接分发回调，row 行找不到记录说明赶上重建了直接跳过。"""
        rec = self._row_recs.get(row)
        # 先从行映射里拿记录，下一行判空保护防止行重建时点到空行
        if rec is None:
            return
        # 映射里捞不到就直接 return，不往下面分发动作
        sn = str(rec.get("serverName", ""))
        # rdp 留着分支能力，后面真做了 3389 隧道不用改这里
        if action in ("ssh", "sftp", "rdp"):
            # 动作是 ssh、sftp 或 rdp 都走 _open，由管理器负责具体开窗口
            self._open(action, sn, rec)
        elif action == "disconnect":
            self._disconnect(sn)
        # 断开分支调 _disconnect，里面有确认和后台异步逻辑
        elif action == "delete":
            self._delete(sn)

    def _on_row_activated(self, row, _col):
        """双击普通列打开 SSH，双击操作列不拦给链接自己用。"""
        if _col == OPS_COL:
            return
        rec = self._row_recs.get(row)
        # 从映射找到这条记录才调 _open，找不到说明行已经被删了
        if rec is not None:
            self._open("ssh", str(rec.get("serverName", "")), rec)

    def _open(self, kind, sn, rec):
        """封装一下开会话的调用，把 tableId 和提示宿主一起传给管理器。"""
        table_id = str(rec.get("tableId", "") or "")
        # 失败弹窗由管理器调 notifier 处理，这里不重复 try 弹一遍
        self._mgr.open_session(kind, sn, table_id, notifier=self._win)
        # 记一行日志方便事后查是谁在哪条隧道上开了什么连接
        self._win._append_log(f"[远程] 经隧道 {sn} 打开 {kind.upper()} 会话")

    def _confirm_transfer(self, sn):
        """端口上有文件传输或终端在跑的话，断之前问一句用户。"""
        rec = next((r for r in self._mgr.records()
                    if r.get("serverName") == sn), None)
        # 记录找不到了说明早就没了，返回 False 不继续操作
        if rec is None:
            # 记录没了返回 False，让调用方中止后续断开或删除
            return False
        # 端口空闲直接放行，这种日常操作不该次次弹窗
        if not self._mgr.is_busy_on_port(rec.get("bindPort", 0)):
            return True
        # 有任务在跑才弹确认，按钮字写继续，弹确认框文案里写明继续会中断传输任务，让用户知道后果
        return _ask(self, "会话任务进行中",
                    f"隧道「{sn}」上有文件传输 / 终端会话任务正在进行。\n"
                    "继续将立即中断任务并关闭相关会话。确定吗？", "继续")

    def _disconnect(self, sn):
        """断开隧道但留注册，重连时点 SSH 就回来。"""
        mgr = self._mgr
        # frpc 没在跑隧道压根没建，提示一声就行
        if not mgr.is_running():
            self._info("当前 frpc 未启动，隧道未建立，无需断开", "warning")
            # 提示完直接 return，别再去走确认和异步断开流程
            return
        if not self._confirm_transfer(sn):
            return

        def _done(result: str):
            """后台断开结束回主线程按结果码弹提示。"""
            if result == "ok":
                # 文案里明确告诉用户注册还在，想连直接点链接
                self._info(f"已断开隧道 {sn}：会话已关闭、端口已释放，"
                           "注册保留，点 SSH/SFTP 可重连", "success")
            elif result == "not_running":
                self._info("当前 frpc 未启动", "warning")
            else:
                self._info(f"隧道 {sn} 断开失败", "error")
            # 不管成功失败都刷一遍表，把最新行状态摆出来
            self.refresh()

        # 断开的 apply 热重载在后台跑，不卡界面
        mgr.disconnect_visitor_async(sn, _done)
        # 先刷一次让界面别干等着后台
        self.refresh()

    def _delete(self, sn):
        """删除隧道注册，这是真删配置，确认完再交后台处理。"""
        mgr = self._mgr
        if not self._confirm_transfer(sn):
            # 端口上有活没问过去就直接返回，用户取消操作不往下走
            return
        # 删除确认文案强调会从持久化配置移除，跟断开保留注册区分开
        ok = _ask(self, "删除隧道",
                  f"确定删除隧道「{sn}」吗？\n删除后将从注册表与持久化配置中移除，"
                  "下次启动不再恢复。", "删除")
        if not ok:
            return

        def _done(result: str):
            """后台删除完成回调，失败把原因码附在消息后方便查。"""
            if result == "ok":
                            # 删除成功弹绿字已删除隧道加名字，简短明了
                self._info(f"已删除隧道 {sn}", "success")
            else:
                self._info(f"隧道 {sn} 删除失败（{result}）", "error")
            self.refresh()

        mgr.delete_visitor_async(sn, _done)

    def _info(self, msg, kind):
        """内部小封装，统一四秒自动消失的气泡时长。"""
        self._win._show_info_bar(msg, kind, duration=4000)


# 连接页放这块，管 XTCP 添加访客和 TCP 直连两套表单

class VisitorWork(QWidget):
    """连接页，负责加新隧道和 TCP 直连两件事，表单二选一切换。"""

    def __init__(self, win, hub, parent=None):
        """搭 XTCP 添加卡和 TCP 直连卡，按上次记忆的模式显示其中一张。"""
        super().__init__(parent)
        # 连接页自己的 objectName 设成 remoteVisitorWork，跟其他子页区分开
        self.setObjectName("remoteVisitorWork")
        _transparent(self)
        # 记住宿主窗口，弹提示和记日志都靠它
        self._win = win
        # 管理器是全局单例，所有子页拿到的都是同一个对象
        self._mgr = get_session_manager()
        # 凭据脏标记，用户手敲过密码就先别拿配置值覆盖输入框
        self._cred_dirty = False

        body = QWidget(self)
        # 关掉自动背景填充，配合透明样式不露色块
        body.setAutoFillBackground(False)
        # 透明背景必须调这个 helper，裸写 QSS 容易压掉 tooltip
        set_transparent_bg(body)
        # body 透明处理好后建主竖排布局 lay
        lay = QVBoxLayout(body)
        # 竖排边距跟总览保持一致，切页时内容左边线对齐不跳动
        lay.setContentsMargins(20, 8, 20, 12)
        # 卡片之间统一 12 像素间距
        lay.setSpacing(12)

        self.mode_seg = SegmentedWidget(body)
        # 左边项给 P2P 打洞模式，路由键叫 xtcp
        self.mode_seg.addItem("xtcp", "XTCP 访客（P2P 打洞）")
        # 右边项给直连模式，路由键叫 tcp
        self.mode_seg.addItem("tcp", "TCP 直连（经 frps / 局域网）")
        # 必须加完 item 再锁高，空控件 sizeHint 是 0 会把 maxHeight 也锁成 0
        self.mode_seg.setFixedHeight(self.mode_seg.sizeHint().height())
        # 切换信号里带选中的路由键字符串
        self.mode_seg.currentItemChanged.connect(self._on_conn_mode_changed)
        lay.addWidget(self.mode_seg)

        # 接下来这块是XTCP 访客表单卡
        self.add_card = CardWidget(body)
        add_card = self.add_card
        # XTCP 表单卡用统一内边距布局
        al = _card_layout(add_card)
        # 卡片顶部放标题，告诉用户这张卡是干嘛的
        al.addWidget(BodyLabel("添加访客", add_card))
        grid = _form_grid()

        # 球桌框需要 clearSignal，所以单独用 qfw 的 SearchLineEdit 建，不套 _edit
        self.edit_table_search = SearchLineEdit(add_card)
        # 占位文字写搜索球桌号，提示用户这里可以输桌号查
        self.edit_table_search.setPlaceholderText("搜索球桌号")
        self.edit_table_search.setFixedWidth(260)
        # 文字变更加进防抖流程，右边小叉清空时直接收列表
        self.edit_table_search.textChanged.connect(self._on_table_search_changed)
        # clearSignal 是 SearchLineEdit 自带的小叉信号，点叉直接收起候选列表
        self.edit_table_search.clearSignal.connect(self._hide_table_candidates)
        # 第 0 行左边标签右边搜索框
        grid.addWidget(BodyLabel("球桌搜索:", add_card), 0, 0)
        grid.addWidget(self.edit_table_search, 0, 1)

        # serverName 要跟设备端 frpc 配的隧道名对上，框里提示跟球桌端同名
        self.edit_name = _edit(add_card, placeholder="与球桌端同名", width=260)
        # 密钥框用密码样式遮一下，留空表示用默认密钥
        self.edit_key = _edit(add_card, placeholder="留空使用默认值", width=200, password=True)

        # 端口用自适应宽 SpinBox，0 显示成随机，交给底层分配空端口
        self.spin_port = FittedSpinBox(add_card)
        # 端口范围设 0 到 65535，0 留给随机端口用
        self.spin_port.setRange(0, 65535)
        # 默认给 0 也就是随机端口，用户自己填了就用填的那个
        self.spin_port.setValue(0)
        # SpecialValueText 让最小值 0 在界面上直接显示成中文
        self.spin_port.setSpecialValueText("随机")

        # 关联球桌框宽一点能放下 290-00 这种桌号
        self.edit_table_id = _edit(add_card, width=130)

        # 设备账号密码独立输入框，对应 ssh_user 和 ssh_pass
        self.xtcp_user = _edit(add_card, placeholder="设备账号", width=260)
        # 密码框排在账号框右边那一格，两个输入框宽度跟网格对齐
        self.xtcp_pass = _edit(add_card, placeholder="设备密码", width=200, password=True)
        # 只连 textEdited 信号，代码 setText 不会触发，能准确区分人手敲和自动回填
        self.xtcp_user.textEdited.connect(lambda _t: self._mark_cred_dirty(True))
        self.xtcp_pass.textEdited.connect(lambda _t: self._mark_cred_dirty(True))

        # 记住密码默认勾上，老用户习惯还是存盘方便
        self.xtcp_remember = CheckBox("记住密码", add_card)
        # 复选框建出来默认先勾上，跟之前默认记住密码的行为一致
        self.xtcp_remember.setChecked(True)
        self.xtcp_remember.setToolTip("勾选后凭据加密保存，取消则仅本次有效")
        # 手敲密码或切换勾选时重算下面的来源提示
        self.xtcp_pass.textEdited.connect(
            lambda _t: self._refresh_cred_hint(cred.KIND_DEVICE))
        self.xtcp_remember.toggled.connect(
            lambda _c: self._refresh_cred_hint(cred.KIND_DEVICE))

        # 来源提示小字放在网格下面，账号密码或勾选状态变了都会刷它
        self.xtcp_cred_hint = CaptionLabel("", add_card)
        # 来源提示初始文字为空，下面调 _load_ssh_credentials 时会填上第一句
        set_label_tone(self.xtcp_cred_hint, _C_MUTED)

        # 按行把标签和控件塞进网格，第四列之后留弹性列把输入框顶在左边
        grid.addWidget(BodyLabel("secretKey:", add_card), 0, 2)
        grid.addWidget(self.edit_key, 0, 3)
        # 第 1 行放 serverName 标签和输入框
        grid.addWidget(BodyLabel("serverName:", add_card), 1, 0)
        # serverName 输入框放第 1 行第 1 列，也就是标签右边那格
        grid.addWidget(self.edit_name, 1, 1)
        grid.addWidget(BodyLabel("本地端口:", add_card), 1, 2)
        # 端口 SpinBox 左对齐放进第 1 行第 3 列
        grid.addWidget(self.spin_port, 1, 3, Qt.AlignLeft)
        grid.addWidget(BodyLabel("关联球桌:", add_card), 2, 0)
        grid.addWidget(self.edit_table_id, 2, 1, Qt.AlignLeft)
        # 第 3 行放 SSH 账号标签，用 BodyLabel 保持跟其它标签字号一致
        grid.addWidget(BodyLabel("SSH 账号:", add_card), 3, 0)
        grid.addWidget(self.xtcp_user, 3, 1)
        # SSH 密码标签放第 3 行第 2 列，即第 3 列位置
        grid.addWidget(BodyLabel("SSH 密码:", add_card), 3, 2)
        grid.addWidget(self.xtcp_pass, 3, 3, Qt.AlignLeft)
        grid.addWidget(self.xtcp_remember, 4, 1, Qt.AlignLeft)
        # 第 4 列设 stretch=1，多余横向空间全留给最右边空白，输入框不被拉变形
        grid.setColumnStretch(4, 1)
        al.addLayout(grid)
        al.addWidget(self.xtcp_cred_hint)
        self._load_ssh_credentials()

        # 候选列表固定 132 高，默认隐藏，搜出多条才弹出来
        self._cand_list = QListWidget(add_card)
        # 候选列表高度定死 132 像素，大概露出五行文字的高度
        self._cand_list.setFixedHeight(132)
        self._cand_list.setVisible(False)
        # 点击候选行信号接到 _on_table_candidate_clicked 处理填表
        self._cand_list.itemClicked.connect(self._on_table_candidate_clicked)
        # 调售后那边的候选框样式函数，配色和边框跟主程序搜索下拉一个风格
        _style_cand_list(self._cand_list)
        al.addWidget(self._cand_list)

        # 按钮行，左注册右清密码
        btns = QHBoxLayout()
        # XTCP 按钮行建横排布局，按钮之间的间距设成 8
        btns.setSpacing(8)
        # 添加并注册用主色按钮，接 _on_add 回调
        self.btn_add = _btn(btns, add_card, "添加并注册", FluentIcon.ADD, "",
                            self._on_add, primary=True)
        self.btn_add_connect = _btn(btns, add_card, "添加并连接 SSH", FluentIcon.PLAY, "",
                                    self._on_add_connect)
        btns.addStretch(1)
        # 清除已保存凭据按钮放右边，接清除设备凭据的分支
        self.btn_xtcp_clear = _btn(btns, add_card, "清除已保存凭据", FluentIcon.DELETE,
                                   "清除已保存的设备密码，账号保留",
                                   lambda: self._clear_credentials(cred.KIND_DEVICE))
        al.addLayout(btns)
        # 两套连接方式的凭据独立保存，避免混用
        al.addWidget(_hint_label(
            "设备凭据与 TCP 直连凭据独立保存", add_card))
        lay.addWidget(self.add_card)

        # TCP 直连表单卡，管不经 frpc 的直连会话
        self.tcp_card = CardWidget(body)
        # 用统一的卡片内边距，跟上面 XTCP 卡视觉对齐
        tl = _card_layout(self.tcp_card)
        # TCP 卡标题同样用 BodyLabel，两张卡切换时标题样式一致
        tl.addWidget(BodyLabel("TCP 直连", self.tcp_card))
        # TCP 表单也走网格对齐，标签和框的位置整齐
        tcp_grid = _form_grid()

        # 直连主机框宽 220，够放域名或者内网 IP
        self.tcp_host = _edit(self.tcp_card, placeholder="IP 或域名", width=220)
        # 直连端口独立 SpinBox，默认 SSH 的 22 端口
        self.tcp_port = FittedSpinBox(self.tcp_card)
        # 直连端口必填所以不能填 0，最小给 1
        self.tcp_port.setRange(1, 65535)
        # 范围设好后默认值填 22，SSH 直连最常见端口
        self.tcp_port.setValue(22)
        self.tcp_user = _edit(self.tcp_card, width=150)
        self.tcp_pass = _edit(self.tcp_card, width=150, password=True)
        # 直连凭据从配置里读 tcp_ssh_user/tcp_ssh_pass，不读设备那份 ssh_user
        _merged = _app_settings_merged()
        # 读一份合并配置快照存 _merged，下面取直连账号和密码
        self.tcp_user.setText(str(_merged.get("tcp_ssh_user", "") or ""))
        self.tcp_pass.setText(str(_merged.get("tcp_ssh_pass", "") or ""))

        # 直连的记住密码默认也勾上，密码走 credentials 域加密
        self.tcp_remember = CheckBox("记住密码", self.tcp_card)
        # 直连记住密码默认也是勾选状态
        self.tcp_remember.setChecked(True)
        self.tcp_remember.setToolTip("勾选后凭据加密保存，取消则仅本次有效")
        # 直连这边改账号也会触发来源提示重算，因为提示文案里带解析出的用户名来源
        self.tcp_pass.textEdited.connect(
            lambda _t: self._refresh_cred_hint(cred.KIND_DIRECT))
        self.tcp_user.textEdited.connect(
            lambda _t: self._refresh_cred_hint(cred.KIND_DIRECT))
        self.tcp_remember.toggled.connect(
            lambda _c: self._refresh_cred_hint(cred.KIND_DIRECT))
        # 直连来源提示标签建出来放在网格下方
        self.tcp_cred_hint = CaptionLabel("", self.tcp_card)
        # 灰色字统一跟 XTCP 那边一致，不刺眼
        set_label_tone(self.tcp_cred_hint, _C_MUTED)

        # 第一行左主机右端口
        tcp_grid.addWidget(BodyLabel("主机:", self.tcp_card), 0, 0)
        tcp_grid.addWidget(self.tcp_host, 0, 1)
        tcp_grid.addWidget(BodyLabel("端口:", self.tcp_card), 0, 2)
        # 端口 SpinBox 左对齐，不跟着拉宽
        tcp_grid.addWidget(self.tcp_port, 0, 3, Qt.AlignLeft)
        # 第二行放用户和密码两个输入框
        tcp_grid.addWidget(BodyLabel("用户:", self.tcp_card), 1, 0)
        tcp_grid.addWidget(self.tcp_user, 1, 1)
        tcp_grid.addWidget(BodyLabel("密码:", self.tcp_card), 1, 2)
        tcp_grid.addWidget(self.tcp_pass, 1, 3, Qt.AlignLeft)
        # 记住密码复选框放第三行左边第一格下面
        tcp_grid.addWidget(self.tcp_remember, 2, 1, Qt.AlignLeft)
        # 记住密码摆好后设网格弹性列，把表单整体宽度往左收
        tcp_grid.setColumnStretch(4, 1)
        tl.addLayout(tcp_grid)
        tl.addWidget(self.tcp_cred_hint)

        # 直连按钮组，连哪台直接拿框里的 host 和 port
        tcp_btns = QHBoxLayout()
        tcp_btns.setSpacing(8)
        # SSH 用主色实心按钮，SFTP 用普通按钮，主次分明
        self.btn_tcp_ssh = _btn(tcp_btns, self.tcp_card, "连接 SSH", FluentIcon.COMMAND_PROMPT,
                                "", lambda: self._tcp_connect("ssh"), primary=True)
        self.btn_tcp_sftp = _btn(tcp_btns, self.tcp_card, "连接 SFTP", FluentIcon.FOLDER,
                                 "", lambda: self._tcp_connect("sftp"))
        # 保存服务器按钮把当前输入框的 host:port 收进下面列表，保存服务器按钮接到 _tcp_save，点一下存当前主机端口
        _btn(tcp_btns, self.tcp_card, "保存服务器", FluentIcon.ADD, "存入服务器列表",
             self._tcp_save)
        # 删除选中按钮配合表格当前选中行用
        _btn(tcp_btns, self.tcp_card, "删除选中", FluentIcon.DELETE, "",
             self._tcp_delete_selected)
        tcp_btns.addStretch(1)
        # 清除凭据放最右边，跟左边的连接操作隔开防误点
        self.btn_tcp_clear = _btn(tcp_btns, self.tcp_card, "清除已保存凭据", FluentIcon.DELETE,
                                  "清除已保存的直连密码，账号保留",
                                  lambda: self._clear_credentials(cred.KIND_DIRECT))
        tl.addLayout(tcp_btns)

        # 保存的服务器小表，跟主面板共用 tcp_servers 键
        tl.addSpacing(12)
        # 表格上方留 12 像素空隙，再写保存的服务器小标题
        tl.addWidget(BodyLabel("保存的服务器", self.tcp_card))
        self.tcp_table = TableWidget(self.tcp_card)
        # 两列小表，左边地址弹性拉宽，右边操作列固定 70
        _init_table(self.tcp_table, ["主机:端口", "操作"], {1: 70}, stretch_col=0)
        # 高度限制在 150 到 230 之间，服务器多了内部自己滚，别把表单顶高
        self.tcp_table.setMinimumHeight(150)
        # 最大高度给 230，行多的时候表格内部出竖向滚动条
        self.tcp_table.setMaximumHeight(230)
        # 点行任意位置都能把地址端口填回去，操作列那个按钮自己有回调不冲突
        self.tcp_table.cellClicked.connect(self._on_tcp_row_clicked)
        tl.addWidget(self.tcp_table)
        tl.addSpacing(8)
        # 底部补一句直连凭据跟设备凭据分开存的说明，省得用户以为填一处通用
        tl.addWidget(_hint_label(
            "直连凭据与设备凭据独立保存",
            self.tcp_card))
        # 先藏 TCP 卡，下面按保存的模式决定显隐
        self.tcp_card.setVisible(False)
        lay.addWidget(self.tcp_card)
        # 底部弹簧吃掉富余高度，分段条和卡片都不会被拉变形
        lay.addStretch(1)

        # 球桌搜索的状态字段和防抖定时器在这里一次初始化齐
        self._search_kw = ""
        # 当前搜索关键词初始为空串，等 textChanged 进来赋值
        self._cand_rows = []
        self._cand_worker = None
        # worker 引用初始为 None，第一次搜索时再建 DBWorker 实例
        self._cand_slots = []
        # 信号槽记录列表也建空，解绑旧回调时遍历它
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._do_table_search)

        # 恢复上次用的模式，setCurrentItem 会触发一次信号但此时下面已就绪
        self.mode_seg.setCurrentItem(self._saved_conn_mode())
        # 模式恢复后手动调一次显隐且 save=False，免得刚打开页面又重写一遍配置
        self._apply_conn_mode(self._saved_conn_mode(), save=False)

        # 外层根布局把滚动区塞满
        root = QVBoxLayout(self)
        # 根布局边距清零，滚动区贴满整个子页不留白框
        root.setContentsMargins(0, 0, 0, 0)
        # 把 body 装进通用滚动区，横向按需滚，高度按最小尺寸撑开
        root.addWidget(_make_scroll(body, self, hscroll=True, fit_content=True))

    def showEvent(self, event):
        """切回连接页重读一次设备凭据，别的页面改了密码这里同步更新。"""
        super().showEvent(event)
        # 没手改过的话这里会直接填最新值，手改过没保存的则尊重输入不覆盖
        self._load_ssh_credentials()

    def _saved_conn_mode(self) -> str:
        """读配置里记忆的模式，值不是 tcp 就按 xtcp 处理。"""
        return "tcp" if _app_settings_merged().get("remote_conn_mode") == "tcp" else "xtcp"

    def _on_conn_mode_changed(self, key):
        """分段条回调转给 _apply_conn_mode。"""
        # key 可能是别的类型，转 str 稳妥
        self._apply_conn_mode(str(key))

    def _apply_conn_mode(self, key: str, save: bool = True):
        """控制两张卡的显隐，并把选择存进 remote_conn_mode。"""
        tcp = (key == "tcp")
        # 两张卡只露一张，防止用户把两套账号密码填混
        self.add_card.setVisible(not tcp)
        # 上面一张藏了就亮下面一张，显隐反着来
        self.tcp_card.setVisible(tcp)
        if save and key in ("xtcp", "tcp"):
            # 写配置失败也不打断切换，下次再记住就行
            _set_setting("remote_conn_mode", key)
        if tcp:
            # 每次切到 TCP 都重读服务器列表，别处加过地址这里也能看到
            self._refresh_tcp_table()

    def _mark_cred_dirty(self, dirty: bool):
        """改脏标记，True 表示用户手改过凭据框。"""
        self._cred_dirty = bool(dirty)

    def _settings_snapshot(self) -> dict:
        """拿一份当前设置字典，主窗口方法不可用时读 app_settings。"""
        try:
            # 后面加个 or 空字典是怕宿主返回 None，直接转字典会报错
            return dict(self._win._load_settings() or {})
        except Exception:
            # 测试桩没写 _load_settings 时抛错，退回配置门面一样能读到值
            return _app_settings_merged()

    def _load_ssh_credentials(self, force: bool = False):
        """把保存的设备凭据填进输入框，用户手改过又没强刷就跳过。"""
        if self._cred_dirty and not force:
            # dirty 为 True 且没强刷就拦住，输入框内容保持不动
            return
        s = self._settings_snapshot()
        # 键名从 credentials 模块拿，保证写的是 ssh_user/ssh_pass
        user_key, pass_key = cred.credential_keys(cred.KIND_DEVICE)
        # 拿键名去设置快照里查值，查不到用空串兜底再转 str
        self.xtcp_user.setText(str(s.get(user_key, "") or ""))
        # 密码框同样从配置快照回填，跟账号一起更新
        self.xtcp_pass.setText(str(s.get(pass_key, "") or ""))
        # 回填完了把脏标记清掉，下次切页又能正常同步
        self._cred_dirty = False
        self._refresh_cred_hint(cred.KIND_DEVICE)

    def _persist_settings(self, data: dict) -> bool:
        """写一组设置键，主窗口有 _save_settings 就先走它。"""
        if not data:
            # 空字典没必要落盘，直接返回 False 省一次 IO
            return False
        try:
            # getattr 找宿主有没有 _save_settings 方法，找不到给 None
            saver = getattr(self._win, "_save_settings", None)
            # callable 判断一下确保拿到的是能调的方法
            if callable(saver):
                # 主窗口的保存方法会同步它内存里的 settings 字典，别处马上能读到新值
                saver(data)
                return True
            # 没有宿主保存方法时逐键写 app_settings，中间失败就报 False
            for k, v in data.items():
                # 循环字典逐键写配置，中间有一键写失败就返回 False
                if not _set_setting(k, v):
                    return False
            return True
        except Exception:
            # 任何写盘异常都在这里接住，不让按钮回调抛红字
            return False

    def _save_ssh_credentials(self) -> bool:
        """保存设备凭据到 ssh_user 和 ssh_pass，没勾记住就只放内存。"""
        user = self.xtcp_user.text().strip()
        password = self.xtcp_pass.text()
        # 密码不去首尾空格，空格可能是密码本身的一部分
        remember = self.xtcp_remember.isChecked()
        if password and not remember:
            # 写进 session_store 后本次程序运行内 resolve_credentials 能取到
            cred.get_session_store().set(cred.KIND_DEVICE, user, password)
            self._win._append_log(
                "[远程] 设备 SSH 凭据仅用于本次会话（未勾选记住密码，未写入 ssh_pass）")
        # credential_patch 会根据 remember 决定要不要把密码放进落盘字典
        data = cred.credential_patch(cred.KIND_DEVICE, user, password,
                                    remember=remember)
        if not data:
            # 空补丁说明啥也不用写，直接返回 False
            return False
        # 跟配置里现有值比一比，没变就不打更新日志
        changed = any(str(self._settings_snapshot().get(k, "")) != str(v)
                      for k, v in data.items())
        # 对比完如果有值变了就落盘，落盘失败不进后面的成功日志
        if not self._persist_settings(data):
            return False
        self._cred_dirty = False
        if changed:
            self._win._append_log("[远程] 设备 SSH 凭据已更新（ssh_user/ssh_pass）")
        self._refresh_cred_hint(cred.KIND_DEVICE)
        # 全部处理完返回 True，告诉按钮回调这次保存成了
        return True

    def _refresh_cred_hint(self, kind: str):
        """重算凭据来源提示文字，告诉用户当前用的是哪份密码、会不会存盘。"""
        # 按 kind 找对应的标签控件，还没建出来就先不刷
        hint = (getattr(self, "xtcp_cred_hint", None) if kind == cred.KIND_DEVICE
                else getattr(self, "tcp_cred_hint", None))
        if hint is None:
            return
        if kind == cred.KIND_DEVICE:
            user, pwd = self.xtcp_user.text(), self.xtcp_pass.text()
            remember = self.xtcp_remember.isChecked()
        else:
            user, pwd = self.tcp_user.text(), self.tcp_pass.text()
            remember = self.tcp_remember.isChecked()

        settings = self._settings_snapshot()
        # 配置快照拿好，接着按 kind 找这组凭据对应的两个配置键名
        user_key, pass_key = cred.credential_keys(kind)
        # 框里的字跟配置里一样时传空，让解析器从已存配置或内存会话表里拿
        form_user = user if user != str(settings.get(user_key, "") or "") else ""
        form_pwd = pwd if pwd != str(settings.get(pass_key, "") or "") else ""
        creds = cred.resolve_credentials(
            kind, form_username=form_user, form_password=form_pwd,
            settings=settings, session=cred.get_session_store())
        # source_hint 返回的话说明密码是来自本次输入、配置文件还是内存表
        text = cred.source_hint(kind, creds)
        # source_hint 把解析出来的来源写成一句人话说明
        if creds.has_password and not remember:
            # 有密码但没勾记住时，后面再补一句提醒不会存盘
            text += "　已取消「记住密码」"
        # 补完提示后缀写进标签控件，用户在界面上就能看到
        hint.setText(text)

    def _clear_credentials(self, kind: str):
        """确认后把保存的密码清空，账号留着不动。"""
        if not self._confirm_clear_credentials(kind):
            return
        user_key, pass_key = cred.credential_keys(kind)
        # clear_patch 只把密码键置空，账号键不包含在里面
        ok = self._persist_settings(cred.clear_patch(kind))
        # 会话内存表那份也清掉，不然本次打开的面板还能拿到旧密码
        cred.get_session_store().clear(kind)
        if kind == cred.KIND_DEVICE:
            # 设备密码框清空并复位脏标记，下次刷新好重读
            self.xtcp_pass.setText("")
            self._cred_dirty = False
        else:
            self.tcp_pass.setText("")
        if ok:
            # 写日志把哪个键被置空写明白，方便排查配置问题
            self._win._append_log(
                f"[远程] 已清除保存的{cred.kind_label(kind)}凭据（{pass_key} 已置空，"
                f"{user_key} 保留）")
            self._win._show_info_bar(
                f"已清除保存的{cred.kind_label(kind)}密码，下次连接需重新输入", "success")
        else:
            self._win._show_info_bar("清除失败：无法写入配置文件", "error")
        # 凭据状态可能变了，来源提示跟着刷一下
        self._refresh_cred_hint(kind)

    def _confirm_clear_credentials(self, kind: str) -> bool:
        """清密码确认框，文案里写明账号会保留。"""
        user_key, _pass_key = cred.credential_keys(kind)
        # 确认按钮字传清除，跟提示里的动词对上
        return _ask(self, "确认清除凭据",
                    f"将清空配置文件里保存的{cred.kind_label(kind)} SSH 密码，"
                    f"账号（{user_key}）保留。\n清除后下次连接需要重新输入密码，是否继续？",
                    "清除")

    def _refresh_tcp_table(self):
        """重画保存的服务器表，每行塞一个删除小按钮。"""
        self.tcp_table.setRowCount(0)
        # 先清行数归零，下面按最新列表一条条加
        for entry in load_tcp_servers():
            r = self.tcp_table.rowCount()
            # 在末尾插入新行，行号 r 就是当前行数
            self.tcp_table.insertRow(r)
            # 第 0 列文字就是 host:port，提示用户点了能填回上面表单
            self.tcp_table.setItem(r, 0, _cell(entry, tip="点击行填入上方表单"))

            # 这张表最多几十行，操作格放个小 ToolButton 简单直观
            wrap = QWidget(self.tcp_table)
            # 给按钮外面包一层 QWidget 方便做居中布局
            set_transparent_bg(wrap)
            # 布局边距清零，让垃圾桶图标在格子里居中
            h = QHBoxLayout(wrap)
            # wrapper 的布局边距全设 0，不让默认边距把按钮挤偏
            h.setContentsMargins(0, 0, 0, 0)
            btn = ToolButton(FluentIcon.DELETE, wrap)
            # 删除按钮固定 28x24，比输入框小一圈看着精致
            btn.setFixedSize(28, 24)
            btn.setToolTip(f"删除 {entry}")
            # entry 用默认参数绑住，防止闭包到最后只剩列表最后一项
            btn.clicked.connect(lambda _=False, e=entry: self._tcp_delete_entry(e))
            # 按钮居中放进横向布局，第 0 个参数 0 表示不设拉伸
            h.addWidget(btn, 0, Qt.AlignCenter)
            # 把包装好的 widget 塞进第 1 列当单元格子控件
            self.tcp_table.setCellWidget(r, 1, wrap)

    def _on_tcp_row_clicked(self, row, _col):
        """点列表某行把 host 和 port 拆回表单。"""
        servers = load_tcp_servers()
        # 行号越界直接返回，防刷新间隙点击越界
        if not (0 <= row < len(servers)):
            return
        entry = servers[row]
        # 从右边拆冒号，兼容 IPv6 里一堆冒号的情况
        host, _, port_str = entry.rpartition(":")
        # rpartition 从右边找最后一个冒号，返回冒号前、冒号、冒号后三段
        if not host:
            # 没带冒号说明只存了个主机名，默认给 22 端口
            host, port = entry, 22
        else:
            try:
                # 端口部分转 int，转不成数字进下面的 ValueError 分支
                port = int(port_str)
            except ValueError:
                # 端口写坏了就整串当地址，端口给默认 22
                host, port = entry, 22
        self.tcp_host.setText(host)
        # host 填文本框后把解析出的端口填进 SpinBox
        self.tcp_port.setValue(port)

    def _tcp_save(self):
        """把当前地址端口拼起来存进 tcp_servers。"""
        host = self.tcp_host.text().strip()
        if not host:
            self._win._show_info_bar("请先填写主机地址", "warning")
            return
        # 端口从 SpinBox 取整数值拼在后面
        entry = f"{host}:{self.tcp_port.value()}"
        # 调 save_tcp_server 存这个地址，返回 True 就是新加进去了
        if save_tcp_server(entry):
            # 新加成功给绿色提示，带上刚存的地址
            self._win._show_info_bar(f"已保存服务器 {entry}", "success")
            self._win._append_log(f"[远程] 已保存服务器: {entry}")
        else:
            # 已存在是常见情况，用普通 info 提示不用红字报错
            self._win._show_info_bar(f"{entry} 已在服务器列表", "info", duration=3000)
        # 重读 tcp_servers 刷一遍服务器小表
        self._refresh_tcp_table()

    def _tcp_delete_selected(self):
        """顶部删除选中按钮的处理，拿当前行号去删。"""
        servers = load_tcp_servers()
        # currentRow 没选中时返回 -1，下面判断会拦住
        row = self.tcp_table.currentRow()
        if 0 <= row < len(servers):
            # 行号在范围内就按 servers 里那条字符串删掉
            self._tcp_delete_entry(servers[row])

    def _tcp_delete_entry(self, entry: str):
        """按具体字符串删一条服务器，删成了再弹气泡。"""
        if not delete_tcp_server(entry):
            return
        self._win._show_info_bar(f"已删除服务器 {entry}", "success")
        self._win._append_log(f"[远程] 已删除服务器: {entry}")
        # 把配置里的服务器列表重读一遍摆进小表
        self._refresh_tcp_table()

    def _tcp_connect(self, kind: str):
        """发起直连会话，kind 是 ssh 或 sftp。"""
        host = self.tcp_host.text().strip()
        if not host:
            # 地址空着把光标送回地址框，用户直接敲就行
            self._win._show_info_bar("请输入主机地址", "warning")
            # 除了弹提示顺手调 setFocus 把输入光标放进地址框
            self.tcp_host.setFocus()
            return
        remember = self.tcp_remember.isChecked()
        password = self.tcp_pass.text()
        # 有密码且没勾记住密码时走内存保存分支
        if password and not remember:
            # 不落盘的密码放会话内存表，本轮程序内有效
            cred.get_session_store().set(cred.KIND_DIRECT, self.tcp_user.text(), password)
            self._win._append_log(
                "[远程] 直连凭据仅用于本次会话（未勾选记住密码，未写入 tcp_ssh_pass）")
        # 直连凭据写 tcp_ssh_* 键，credential_patch 保证不会把 ssh_user 带进去
        self._persist_settings(cred.credential_patch(
            cred.KIND_DIRECT, self.tcp_user.text(), password, remember=remember))
        # 直连凭据持久化完刷新来源提示，显示现在存没存盘
        self._refresh_cred_hint(cred.KIND_DIRECT)

        # 把表单里还没存的新值和已存值合起来算出最终账号密码，把 settings 快照和会话内存表传进去，优先级交给凭据模块排
        creds = cred.resolve_credentials(
            cred.KIND_DIRECT, form_username=self.tcp_user.text(),
            form_password=password, settings=self._settings_snapshot(),
            session=cred.get_session_store())
        # 直连日志把目标地址端口和类型都写上，跟隧道日志区分开
        self._win._append_log(
            f"[远程] TCP 直连 {kind.upper()} {host}:{self.tcp_port.value()}")
        # 名字传 host，开出来的会话标签上就显示这个地址好认，最终解析出的用户名密码显式传给 open_direct_session，不走默认回退
        self._mgr.open_direct_session(
            kind, host, self.tcp_port.value(), name=host, notifier=self._win,
            username=creds.username, password=creds.password)

    def _on_table_search_changed(self, text=""):
        """搜索文字变了重启防抖计时器，清空了就直接收起列表。"""
        # 搜索词存下来并去空白，后面防抖回调直接读这个成员变量
        self._search_kw = str(text or "").strip()
        # 收到 textChanged 文字先把关键词更新到成员变量
        if not self._search_kw:
            # 空关键词不查库，计时器也停掉别白跑一次
            self._hide_table_candidates()
            self._search_timer.stop()
            # 清空分支收尾直接 return，不去重启防抖计时器
            return
        # start 会重置间隔重新计时，实现连续敲字只查最后一次
        self._search_timer.start()

    def _do_table_search(self):
        """真正起 worker 查数据库，先把没跑完的旧查询停掉解绑。"""
        kw = self._search_kw
        # 定时器触发进来先拿当前关键词，空词说明用户早删光了
        if not kw:
            return
        # 旧 worker 还在跑就请求中断并解绑回调，免得晚回的旧结果盖掉新结果
        if self._cand_worker is not None and self._cand_worker.isRunning():
            # 旧 worker 非空且线程还在跑才需要打断，没在跑的直接覆盖引用
            self._cand_worker.requestInterruption()
            # 遍历记下来的信号槽对逐个去 disconnect
            for sig, slot in self._cand_slots:
                try:
                    # sig.disconnect 把旧 worker 的回调摘掉，防止信号重入
                    sig.disconnect(slot)
                except (TypeError, RuntimeError):
                    # 信号本来就没连上或者 worker 销毁了就忽略
                    pass
        # 查库过滤掉测试、手动和退单记录，只留正式球桌，一页最多拿 20 条够选了，传给 DBWorker 三个 include 全 False，过滤掉非正
        self._cand_worker = DBWorker(
            table_db.query_page, 1, 20, kw,
            include_test=False, include_manual=False, include_tuidan=False)
        # 把当时的 kw 绑在 lambda 默认参数里，回来好核对是不是最新一次搜索
        on_result = lambda result, k=kw: self._on_table_candidates(k, result)
        # 查库失败就把候选框收起来，错误详情已经在别处记了
        on_error = lambda _m: self._hide_table_candidates()
        # 结果信号接 on_result，出错信号接 on_error，两个都必须接上
        self._cand_worker.result_ready.connect(on_result)
        self._cand_worker.error.connect(on_error)
        # 存下这组信号槽，下次再搜时照着这个列表解绑
        self._cand_slots = [(self._cand_worker.result_ready, on_result),
                            (self._cand_worker.error, on_error)]
        # connect 全做完再 start，先跑后接会漏掉快结果
        self._cand_worker.start()

    def _on_table_candidates(self, kw, result):
        """查库结果回来，过期结果扔掉，单条直接填，多条给候选。"""
        # 回来的 kw 跟当前搜索框里的不一样，说明用户又敲新字了，旧结果没用
        if kw != self._search_kw:
            return
        # result 第 0 个是总数第 1 个是行列表，我们只要行列表
        rows = (result or ([], []))[1] or []
        # 唯一命中省去用户再点一下，直接填表并收列表
        if len(rows) == 1:
            # 只有一行结果时直接取第 0 条填进表单
            self._apply_table(rows[0])
            # 候选框藏起来，下次搜到新结果再亮
            self._hide_table_candidates()
            return

        self._cand_list.clear()
        if not rows:
            # 找不到就显示一行不可点的说明，让用户直接手敲 serverName
            item = QListWidgetItem(f"未找到「{kw}」的球桌，可直接手填 serverName")
            # NoItemFlags 把可选中可点击全关掉，点了也不会进 _on_table_candidate_clicked
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            # NoItemFlags 设好后把这行提示加进列表控件
            self._cand_list.addItem(item)
            self._cand_list.setVisible(True)
            return

        # 把行字典存起来，后面点击按行号反查
        self._cand_rows = rows
        # 多条候选的行字典列表存进成员变量，供点击时取下标
        for r in rows:
            # 遍历每条候选字典，依次取桌号、球房名和 snk_code
            name = str(r.get("name") or "")
            room = str(r.get("roomName") or "")
            snk = str(r.get("snk_code") or "")
            # 列表文字显示桌号和球房名，详细 snk 放悬浮提示里
            item = QListWidgetItem(f"{name}　{room}")
            # 建列表项时把详细信息塞进 tooltip，鼠标停上去能看 snk
            item.setToolTip(f"桌号 {name}\n球房 {room}\nSNK {snk or '未登记'}")
            self._cand_list.addItem(item)
        self._cand_list.setVisible(True)

    def _on_table_candidate_clicked(self, item):
        """候选被点中后把对应字典填进表单。"""
        row_idx = self._cand_list.row(item)
        # row_idx 在有效范围内才去 _cand_rows 取字典
        if 0 <= row_idx < len(self._cand_rows):
            self._apply_table(self._cand_rows[row_idx])
        # 把候选小列表收起来，省得挡着下面的输入框
        self._hide_table_candidates()

    def _apply_table(self, row):
        """把桌号填关联球桌，snk_code 填 serverName。"""
        name = str(row.get("name") or "").strip()
        # 先取桌号再取 snk_code，两个都 strip 一下防数据库里存了空格
        snk = str(row.get("snk_code") or "").strip()
        if name:
            self.edit_table_id.setText(name)
        # snk_code 空说明这条球桌资料没补全，提醒去球桌管理补一下
        if snk:
            # snk 非空才填 serverName 框，空的留给用户自己决定
            self.edit_name.setText(snk)
        else:
            self._win._show_info_bar(
                f"球桌 {name} 未登记 snk 标识，请在球桌管理补录或手填 serverName",
                "warning", duration=4000)

    def _hide_table_candidates(self):
        """收起候选小列表。"""
        self._cand_list.setVisible(False)

    def _register(self):
        """把表单里的 visitor 参数交给管理器注册并落盘，成功返回名字。"""
        sn = self.edit_name.text().strip()
        # 注册第一步先拿 serverName 去首尾空格，空了直接报错返回
        if not sn:
            self._win._show_info_bar("请输入 serverName（snk 标识）", "warning")
            self.edit_name.setFocus()
            # 失败统一返回空串，调用方用 if not sn 就能拦住
            return ""
        try:
            # 端口 0 传 None 表示随机挑，密钥空传 None 用全局默认密钥，调管理器的 register_visitor 传名字和各可选参数
            self._mgr.register_visitor(
                sn,
                bind_port=self.spin_port.value() or None,
                secret_key=self.edit_key.text().strip() or None,
                source=SOURCE_MANUAL,
                table_id=self.edit_table_id.text().strip())
            # register_visitor 只改内存表，persist 才把 TOML 写进配置文件
            self._mgr.persist()
            # frpc 运行中必须热重载一下，新端口才会开始监听
            if self._mgr.is_running():
                # frpc 正在运行就调 apply 热重载，让新 visitor 端口马上监听
                self._mgr.apply()
        except (OSError, RuntimeError, ValueError) as e:
            # 端口冲突会在这里抛 RuntimeError，把消息直接给用户看
            self._win._show_info_bar(f"注册失败：{e}", "error", duration=5000)
            # 出错就返回空字符串，外面判断非空才继续走
            return ""

        # 成功后清掉输入框，方便连续注册下一台
        self.edit_name.clear()
        self.edit_key.clear()
        # serverName、密钥、关联球桌三个框依次清空
        self.edit_table_id.clear()
        self.edit_table_search.clear()
        self.spin_port.setValue(0)
        # 总览表订阅了 visitors_changed，那边会自动刷，这里不用管
        return sn

    def _on_add(self):
        """添加并注册按钮，先存凭据再注册，注册成功弹个成功提示。"""
        # 先存凭据再注册，用户紧接着点连接就能用上刚填的密码
        self._save_ssh_credentials()
        sn = self._register()
        if sn:
            self._win._show_info_bar(f"已注册访客 {sn}", "success")
            # 添加成功也往主窗口日志写一行，方便追溯
            self._win._append_log(f"[远程] 注册 visitor {sn}")

    def _on_add_connect(self):
        """添加并连接按钮，注册成了立刻按新隧道开 SSH。"""
        self._save_ssh_credentials()
        sn = self._register()
        # 注册返回空串说明失败或被取消，直接 return 不开会话
        if not sn:
            return
        # 表单刚被 _register 清空，关联球桌号从注册记录里反查回来
        rec = next((r for r in self._mgr.records()
                    if r.get("serverName") == sn), {})
        # open_session 第三个参数传关联球桌号，notifier 传宿主弹气泡
        self._mgr.open_session("ssh", sn, str(rec.get("tableId", "") or ""),
                               notifier=self._win)
        self._win._append_log(f"[远程] 注册并连接 visitor {sn}（SSH）")


# frps 代理清单页从这里开始

class FrpsProxiesWork(QWidget):
    """frps 服务端代理清单，直接对 frps 网页后台的代理列表，未注册的也能在这看到。"""

    # xtcp 页签的本地关联列颜色文字表
    _LOCAL_CELL = {
        "registered": ("● 已注册", _C_SUCCESS),
        # 已注册用绿色实心点，已断开用黄色空心圈
        "disabled": ("○ 已断开", _C_WARNING),
        "none": ("— 未注册", _C_MUTED),
    }

    def __init__(self, win, hub, parent=None):
        """搭搜索行、类型条和九列清单表。"""
        super().__init__(parent)
        # 代理清单页自己的 objectName 设好，方便样式和测试定位
        self.setObjectName("remoteFrpsProxiesWork")
        _transparent(self)
        # 后面要往宿主上弹气泡和写日志，先存个引用
        self._win = win
        self._frps = get_frps_client()
        # 会话管理器全局就一个实例，这里直接取来用
        self._mgr = get_session_manager()
        # 默认选中 tcp 类型
        self._tab = "tcp"

        body = QWidget(self)
        # 关掉 QWidget 默认底色，免得盖住下面的卡片圆角
        body.setAutoFillBackground(False)
        # 透明交给公共 helper 设，自己写样式表会把提示气泡样式带歪
        set_transparent_bg(body)
        # 透明背景弄好后建代理页的竖排布局
        lay = QVBoxLayout(body)
        # 左右边距跟别的子页用一样的 20，切过来左边线不移位
        lay.setContentsMargins(20, 8, 20, 12)
        # 卡片上下间隔 12，看着有呼吸感不挤
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(8)
        # 状态标题标签放最左边，refresh 时会改成当前类型和条数
        self.lbl_state = BodyLabel("frps 代理清单", body)
        head.addWidget(self.lbl_state)
        # 标题后面加弹簧，把搜索框和刷新按钮顶到最右边
        head.addStretch(1)

        # 搜索框防抖 300ms 再触发 refresh，输入一长串名字不会卡
        self.edit_kw = SearchLineEdit(body)
        self.edit_kw.setPlaceholderText("搜索代理名")
        # 搜索框宽度给 200，放一排够用也不占地
        self.edit_kw.setFixedWidth(200)
        self._search_timer = QTimer(self)
        # 防抖定时器设单次触发，响一次就停，下次输入再重启
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        # 计时器 timeout 信号直接连 refresh，300ms 后自动重绘表格
        self._search_timer.timeout.connect(self.refresh)
        self.edit_kw.textChanged.connect(lambda _t: self._search_timer.start())
        head.addWidget(self.edit_kw)

        # 手动刷新拉的是全类型代理，后台线程去请求 frps
        _btn(head, body, "刷新感知", FluentIcon.SYNC, "重新拉取 frps 全类型代理清单（后台线程）",
             lambda: self._frps.request_refresh())
        lay.addLayout(head)

        self.tabs = SegmentedWidget(body)
        # 类型分段条建出来，下面按 _PROXY_TABS 循环加八个类型项
        for t in _PROXY_TABS:
            self.tabs.addItem(t, t.upper())
        # 加完八项把当前项设成初始的 tcp
        self.tabs.setCurrentItem(self._tab)
        self.tabs.currentItemChanged.connect(self._on_tab_changed)
        lay.addWidget(self.tabs)

        # 表格卡给 stretch=1，下面它会把富余高度全吃掉
        card = CardWidget(body)
        # 表格卡的内边距也走统一模板，四张卡看起来整齐
        cl = _card_layout(card)
        self.table = TableWidget(card)
        # 九列英文表头里后两列换成中文本地和操作，跟网页列对齐；第 0 列 Name 设成弹性拉伸列，宽度随窗口伸缩
        _init_table(
            self.table,
            ["Name", "Port / 域名", "Connections", "Traffic In",
             "Traffic Out", "ClientVersion", "Status", "本地", "操作"],
            {1: 110, 2: 90, 3: 96, 4: 96, 5: 100, 6: 80, 7: 92, 8: 220},
            stretch_col=0)
        # 表格最小 260 高，窗口再矮也不压成一小条
        self.table.setMinimumHeight(260)
        # 表格放进卡片布局给拉伸权重 1，把卡片剩余空间吃满
        cl.addWidget(self.table, 1)
        lay.addWidget(card, 1)

        self._row_recs = {}
        # 装行内链接委托，回调传 _on_proxy_ops_link 处理点击
        install_ops_links(self.table, self._on_proxy_ops_link)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(body)

        # 一轮感知可能连发名单和状态信号，等当前事件处理完再取最新快照。
        self._rendered = []
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self.refresh)
        self._frps.all_proxies_changed.connect(self._queue_refresh)
        self._frps.proxies_changed.connect(self._queue_refresh)
        self._frps.channel_state_changed.connect(self._queue_refresh)

    @Slot()
    def _queue_refresh(self):
        if self.isVisible() and not self._search_timer.isActive():
            self._refresh_timer.start()

    def _on_tab_changed(self, key):
        """类型分段条切换回调。"""
        if key in _PROXY_TABS:
            # 记下选中的类型键再刷表，refresh 里靠 self._tab 取数据
            self._tab = key
            # 类型键存好后调 refresh 重画当前类型表格
            self.refresh()

    def showEvent(self, event):
        """露出页面时重绘一次，把切走期间的感知变化补上。"""
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event):
        # 切回时 showEvent 会读取最新名单和搜索词。
        self._search_timer.stop()
        self._refresh_timer.stop()
        super().hideEvent(event)

    def refresh(self):
        """按当前类型和关键词同步有变化的单元格。"""
        self._search_timer.stop()
        self._refresh_timer.stop()
        if not self.isVisible():
            return

        # 先过滤名单，搜索结果为空时无需再查本地配置。
        snap_state = self._frps.snapshot().get("state")
        rows = self._frps.all_proxies().get(self._tab, [])
        kw = self.edit_kw.text().strip().lower()
        if kw:
            rows = [r for r in rows if kw in r.get("name", "").lower()]

        # records() 每次都会复制全部注册记录。按名称索引后，状态列和操作列共用一份结果。
        local_states = {}
        address = ""
        servers = set()
        if rows and self._tab == "xtcp":
            for local in self._mgr.records():
                local_states.setdefault(str(local.get("serverName", "")),
                                        "disabled" if local.get("disabled") else "registered")
        elif rows and self._tab == "tcp":
            address = self._mgr.frps_server_addr()
            servers = set(load_tcp_servers())

        # 点击操作取最新记录。表格只比对显示内容，后台替换记录时仍能复用未变的格子。
        self._row_recs = dict(enumerate(rows))
        self.table.setRowCount(len(rows))
        rendered = []
        for r, rec in enumerate(rows):
            status = rec.get("status", "")
            state = "none"
            if self._tab == "xtcp":
                state = local_states.get(str(rec.get("name") or "").strip(), "none")
                loc_text, loc_color = self._LOCAL_CELL[state]
            else:
                loc_text, loc_color = "—", _C_MUTED

            # 常见变化只有连接数和流量，跳过其余列可保留当前滚动位置。
            values = (rec.get("name", ""), _proxy_port_text(rec),
                      str(rec.get("curConns", 0)),
                      _fmt_traffic_bytes(rec.get("todayTrafficIn", 0)),
                      _fmt_traffic_bytes(rec.get("todayTrafficOut", 0)),
                      self._frps.client_version(rec.get("clientID", "")) or "—",
                      status, loc_text)
            links = self._action_links(rec, state, address, servers)
            rendered.append((values, links))
            old, old_links = self._rendered[r] if r < len(self._rendered) else (None, [])
            if old != values:
                for col, text in enumerate(values):
                    if old and old[col] == text:
                        continue
                    color = None
                    if col == 6:
                        color = _C_SUCCESS if status == "online" else _C_DANGER
                    elif col == 7:
                        color = loc_color
                    self.table.setItem(r, col, _cell(text, color, text))

            # 同一行切到无操作的代理时要移除原链接，避免用新记录触发旧操作。
            if old_links != links:
                if links:
                    self.table.setItem(r, 8, _links_item(links))
                else:
                    self.table.takeItem(r, 8)
        self._rendered = rendered

        # 顶部统计行加上感知异常说明，数据旧了用户能看出来
        extra = "" if snap_state == "ok" else f"　{_channel_text(snap_state)}"
        self.lbl_state.setText(f"{self._tab.upper()} 代理　{len(rows)} 条" + extra)

    def _action_links(self, rec, state, address, servers):
        """根据当前页签类型和注册状态拼这一行能点的操作。"""
        links = []
        if self._tab == "xtcp":
            if state == "registered":
                links += [("SSH", "primary", "ssh"), ("SFTP", "primary", "sftp")]
            elif state == "disabled":
                # 重连传的 action 也是 ssh，点 ssh 就会走管理器重连逻辑
                links += [("重连", "primary", "ssh"), ("删注册", "danger", "del_local")]
            else:
                # 本地没注册时给一键补注册的入口
                links += [("＋ 注册并连", "primary", "reg_connect")]
        elif self._tab == "tcp":
            port = (rec.get("conf") or {}).get("remotePort")
            if port:
                links += [("SSH", "primary", "ssh"), ("SFTP", "primary", "sftp")]
                if f"{address}:{port}" not in servers:
                    links.append(("存服务器", "ghost", "save"))
        return links

    def _on_proxy_ops_link(self, row, _col, action):
        """代理表链接回调，先捞记录再分动作。"""
        rec = self._row_recs.get(row)
        # 链接点击回调先按行号从映射里拿代理记录
        if rec is None:
            return
        name = str(rec.get("name", ""))
        # 删本地注册单独走确认流程
        if action == "del_local":
            # del_local 动作调 _delete_local 弹确认删本地注册
            self._delete_local(name)
            return
        # 处理完 del_local 会 return，没中的往下接着判 reg_connect
        if action == "reg_connect":
            self._register_and_connect(name)
            return
        if action == "save":
            # save 动作从代理 conf 里取 remotePort 拼地址
            port = (rec.get("conf") or {}).get("remotePort")
            if port:
                # 地址端口齐了就调 _save_server 存进 tcp_servers
                self._save_server(f"{self._mgr.frps_server_addr()}:{port}")
            return

        # 剩下的是 ssh 或 sftp，分 xtcp 隧道链和 tcp 直连链两条路
        if self._tab == "xtcp":
            # 顺带从本地记录里把关联球桌号带出来，会话窗口标签能显示球桌名
            _state, local = local_tunnel_state(self._mgr, name)
            # xtcp 分支把查到的本地 tableId 传给 _connect_xtcp
            self._connect_xtcp(name, action, str(local.get("tableId", "") or ""))
        else:
            # tcp 直连分支从 conf 拿 remotePort，有端口才发起直连
            port = (rec.get("conf") or {}).get("remotePort")
            if port:
                self._direct_connect(action, self._mgr.frps_server_addr(), port, name)

    def _connect_xtcp(self, name: str, kind: str, table_id: str = ""):
        """xtcp 代理连接走管理器标准链路，自带打洞和预检。"""
        self._win._append_log(f"[frps 代理] {kind.upper()} 连接 {name}")
        self._mgr.open_session(kind, name, table_id, notifier=self._win)

    def _register_and_connect(self, name: str):
        """对没注册的 xtcp 代理补默认参数注册，然后直接开 SSH。"""
        try:
            # 端口密钥传 None 用默认，现场端只按代理名匹配 visitor，register_visitor 参数全走默认，source 标成 SO
            self._mgr.register_visitor(name, bind_port=None, secret_key=None,
                                       source=SOURCE_SNK, table_id="")
            self._mgr.persist()
            # 持久化成功后看 frpc 是否在跑，在跑就顺手热重载
            if self._mgr.is_running():
                # 本地 frpc 跑着就热重载把新端口挂上去
                self._mgr.apply()
        except (OSError, RuntimeError, ValueError) as e:
            # 注册出异常弹红色提示带原因，duration 给 5 秒看清报错
            self._win._show_info_bar(f"注册失败：{e}", "error", duration=5000)
            return
        self.refresh()
        # 注册成功了先刷一遍本表让这一行变成已注册状态再连
        self._win._append_log(f"[frps 代理] 已注册 visitor {name}，发起 SSH 连接")
        self._mgr.open_session("ssh", name, "", notifier=self._win)

    def _delete_local(self, name: str):
        """确认后删本地注册，不动远端 frps 上的代理。"""
        ok = _ask(self._win, "删除本地注册",
                  f"将从本地注册表与持久化配置中彻底移除 {name}？\n"
                  "frps 上的代理由现场设备管理，不受影响；"
                  "如需重连可随时「注册并连」。", "删除")
        if not ok:
            return
        try:
            # 确认框点了删除才走到这里调 delete_visitor
            self._mgr.delete_visitor(name)
        except (OSError, RuntimeError, ValueError) as e:
            self._win._show_info_bar(f"删除失败：{e}", "error", duration=5000)
            return
        self._win._show_info_bar(f"已删除本地注册 {name}", "success")
        self._win._append_log(f"[frps 代理] 删除本地注册 {name}")
        self.refresh()

    def _direct_connect(self, kind: str, addr: str, port, name: str):
        """对 addr:port 直接开 SSH 或 SFTP，不经过本地隧道。"""
        self._win._append_log(f"[frps 代理] TCP 直连 {addr}:{port}（{name}）")
        self._mgr.open_direct_session(kind, addr, int(port), name=name, notifier=self._win)

    def _save_server(self, entry: str):
        """把地址端口存进 tcp_servers，存完刷新一下把存服务器链接去掉。"""
        if save_tcp_server(entry):
            # save_tcp_server 返回 True 弹绿色保存成功，顺手再记一行日志
            self._win._show_info_bar(f"已保存服务器 {entry}", "success")
            self._win._append_log(f"[frps 代理] 已保存服务器 {entry}")
        else:
            self._win._show_info_bar(f"{entry} 已在服务器列表", "info", duration=3000)
        self.refresh()


# 隧道配置页管 frpc 参数和管理通道凭据

class TunnelConfWork(QWidget):
    """隧道配置页，管 frpc 服务器地址鉴权、frps 后台账号和本机 frpc 日志。"""

    def __init__(self, win, hub, parent=None):
        """摆三张卡，接入点卡、管理通道卡和日志卡。"""
        super().__init__(parent)
        # 隧道配置页设自己的 objectName 方便定位
        self.setObjectName("remoteTunnelConfWork")
        _transparent(self)
        # 连接页的气泡提示也走这个宿主引用发出去
        self._win = win
        # 直接拿管理器单例，隧道注册表存在它那边
        self._mgr = get_session_manager()

        body = QWidget(self)
        # 把自动填背景关掉，透明才透得出来
        body.setAutoFillBackground(False)
        # 用这个现成的透明函数处理背景，省得样式表互相覆盖
        set_transparent_bg(body)
        lay = QVBoxLayout(body)
        # 内边距上下 8 和 12，跟其他页签保持一样的留白
        lay.setContentsMargins(20, 8, 20, 12)
        # 竖向间距给 12，卡片之间分得开
        lay.setSpacing(12)

        # 接下来这块是frpc 接入点卡
        card = CardWidget(body)
        # 用现成的卡片布局函数建好内边距
        cl = _card_layout(card)
        head = QHBoxLayout()
        # 卡片第一行左边写 frpc 服务器标题，紧挨着放接入点说明
        head.addWidget(BodyLabel("frpc 服务器", card))
        head.addStretch(1)
        self.lbl_state = CaptionLabel("", card)
        head.addWidget(self.lbl_state)
        cl.addLayout(head)

        # 读 frpc_server 嵌套字典，跟设置页那份配置是同一份
        frpc = dict(self._win._load_settings().get("frpc_server", {}) or {})
        # 从宿主 _load_settings 拿 frpc_server 字典转一份可变副本
        grid = _form_grid()
        self.edit_addr = _edit(card, text=str(frpc.get("serverAddr", _FRPC_SERVER_DEFAULTS["serverAddr"])), width=200)
        self.spin_port = FittedSpinBox(card)
        # 端口范围给合法端口 1 到 65535，不能给 0
        self.spin_port.setRange(1, 65535)
        self.spin_port.setValue(int(frpc.get("serverPort", _FRPC_SERVER_DEFAULTS["serverPort"])))

        self.combo_auth = ComboBox(card)
        self.combo_auth.addItems(["token", "none"])
        # 鉴权方式按配置里的 auth_method 选中，空值默认 token
        self.combo_auth.setCurrentText(str(frpc.get("auth_method", "token") or "token"))
        self.combo_auth.setFixedWidth(120)

        self.edit_token = _edit(
            card, text=str(frpc.get("auth_token", "") or ""),
            placeholder="认证 Token", width=200, password=True)

        grid.addWidget(BodyLabel("serverAddr:", card), 0, 0)
        # serverAddr 标签在第 0 行第 0 列，输入框放它右边
        grid.addWidget(self.edit_addr, 0, 1)
        # serverPort 标签放第 0 行第 2 列，挨着地址输入框
        grid.addWidget(BodyLabel("serverPort:", card), 0, 2)
        grid.addWidget(self.spin_port, 0, 3, Qt.AlignLeft)
        # 第 1 行放 auth.method 下拉框，宽度 120 足够显示 token
        grid.addWidget(BodyLabel("auth.method:", card), 1, 0)
        grid.addWidget(self.combo_auth, 1, 1, Qt.AlignLeft)
        grid.addWidget(BodyLabel("auth.token:", card), 1, 2)
        grid.addWidget(self.edit_token, 1, 3)

        self.edit_stun = _edit(card, text=str(frpc.get("natHoleStunServer") or ""),
                               placeholder="留空使用 frpc 默认地址", width=None)
        self.edit_stun.setToolTip("主机名或 IP 加端口，例如 stun.example.org:3478")
        grid.addWidget(BodyLabel("STUN 地址", card), 2, 0)
        grid.addWidget(self.edit_stun, 2, 1, 1, 2)
        self.btn_stun = PushButton(FluentIcon.SYNC, "检测 STUN", card)
        self.btn_stun.clicked.connect(self._test_stun)
        grid.addWidget(self.btn_stun, 2, 3, Qt.AlignLeft)
        self._stun_process = None
        self._stun_timer = QTimer(self)
        self._stun_timer.setSingleShot(True)
        self._stun_timer.timeout.connect(self._stun_timeout)
        # token 输入框摆好以后把第 4 列设为弹性列，表单不拉伸
        grid.setColumnStretch(4, 1)
        cl.addLayout(grid)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        # 保存并重连按钮用主色样式放在最左，文字写清保存后动作，主按钮回调接 _on_save，存配置和重启逻辑都在里面
        self.btn_save = _btn(btns, card, "保存并重连", FluentIcon.SAVE,
                             "写回 settings.frpc_server；frpc 运行中则按新配置重启",
                             self._on_save, primary=True)
        self.btn_restart = _btn(btns, card, "重启 frpc", FluentIcon.SYNC,
                                "按当前配置重启 frpc", self._on_restart)
        self.btn_stop = _btn(btns, card, "优雅停止 frpc", FluentIcon.POWER_BUTTON,
                             "等待 frpc 自行退出，必要时强制结束", self._on_stop)
        btns.addStretch(1)

        # 静默预连勾选框，存 frp_autostart，默认是开的
        self.chk_autostart = CheckBox("开启时静默预连", card)
        self.chk_autostart.setChecked(app_settings.get("frp_autostart", True) is not False)
        self.chk_autostart.setToolTip("启动时恢复隧道，后台常驻 frpc 进程")
        self.chk_autostart.clicked.connect(self._on_autostart_toggled)
        btns.addWidget(self.chk_autostart)
        cl.addLayout(btns)
        lay.addWidget(card)

        # 管理通道卡放 frps webServer 的登录账号密码，跟上面的 frpc token 两码事
        mcard = CardWidget(body)
        ml = _card_layout(mcard)
        mhead = QHBoxLayout()
        # 标题写管理通道，跟左边 frpc 服务器卡区分清楚
        mhead.addWidget(BodyLabel("管理通道", mcard))
        mhead.addStretch(1)
        self.lbl_channel = CaptionLabel("", mcard)
        # 状态字放右上角，一眼看到感知在线不
        mhead.addWidget(self.lbl_channel)
        # 标题栏布局塞进管理通道卡最上面
        ml.addLayout(mhead)

        # frps_admin 配置在 credentials 域里，口令读出时已自动解密
        fcfg = app_settings.get("frps_admin") or {}
        # 管理通道表单网格建出来，跟上面服务器卡共用网格间距
        mgrid = _form_grid()
        # 面板地址框给宽一点 280，http 加域名加端口放得下，占位提示写 http 加端口示例，用户照着格式填就行
        self.edit_base = _edit(mcard, text=str(fcfg.get("base_url") or ""),
                               placeholder="http://frps-host:7500", width=280)
        # 用户输入框填已存用户名，没有值就是空串
        self.edit_user = _edit(mcard, text=str(fcfg.get("user") or ""),
                               placeholder="webServer.user", width=160)
        self.edit_pwd = _edit(mcard, text=str(fcfg.get("password") or ""),
                              placeholder="webServer.password", width=200, password=True)

        # URL 放第一行左边占最宽的位置，用户名挨着它放右边
        mgrid.addWidget(BodyLabel("frps 面板 URL:", mcard), 0, 0)
        # 地址输入框放第 0 行第 1 列，占住最宽那格
        mgrid.addWidget(self.edit_base, 0, 1)
        # 用户标签放第 0 行第 2 列，跟地址输入框并排
        mgrid.addWidget(BodyLabel("用户:", mcard), 0, 2)
        mgrid.addWidget(self.edit_user, 0, 3, Qt.AlignLeft)
        # 口令单独放第二行，避免第一行三样东西太挤
        mgrid.addWidget(BodyLabel("口令:", mcard), 1, 0)
        mgrid.addWidget(self.edit_pwd, 1, 1)
        # 第 4 列给弹性权重，管理通道表单输入框也不跟着拉伸
        mgrid.setColumnStretch(4, 1)
        # 摆好网格加入管理通道卡竖排布局
        ml.addLayout(mgrid)

        # 管理通道按钮组横排三个主操作
        mbtns = QHBoxLayout()
        # 按钮之间隔 8 像素，跟上面 frpc 卡按钮行保持一致
        mbtns.setSpacing(8)
        # 保存感知配置是主按钮，保存完自动感知一轮
        self.btn_ch_save = _btn(mbtns, mcard, "保存感知配置", FluentIcon.SAVE,
                                "写入 credentials 域（口令 DPAPI 加密）并立即感知一次",
                                self._on_channel_save, primary=True)
        # 测试连接只验通不通不改配置
        self.btn_ch_test = _btn(mbtns, mcard, "测试连接", FluentIcon.SYNC,
                                "验证面板地址与账号是否可用", self._on_channel_test)
        # frpc 自检查的是本机管理端口，跟上面连 frps 面板是两回事
        self.btn_frpc_health = _btn(mbtns, mcard, "frpc 通道自检", FluentIcon.INFO,
                                    "检查本机 frpc 管理通道是否正常", self._on_frpc_health)
        mbtns.addStretch(1)
        # 三个管理按钮加进横排后把整行放进卡片布局
        ml.addLayout(mbtns)
        # 管理感知依赖 frps 面板及访问账号
        ml.addWidget(_hint_label(
            "需启用 frps 面板并配置访问账号",
            mcard, wrap=False))
        # 管理通道卡三张卡排第二，塞进外层布局
        lay.addWidget(mcard)

        # 日志卡放最底下看 frpc 输出
        out_card = CardWidget(body)
        # 日志卡用统一卡片内边距建竖排布局
        ol = _card_layout(out_card)
        # 日志卡顶部标题行横排放标题和清空小按钮
        head2 = QHBoxLayout()
        head2.addWidget(CaptionLabel("frpc 运行日志:", out_card))
        # 标题后面放弹簧，把右边垃圾桶按钮推到最右
        head2.addStretch(1)
        # 清空按钮用纯图标 ToolButton，省横向空间
        btn_clear = ToolButton(FluentIcon.DELETE, out_card)
        btn_clear.setToolTip("清空日志显示")
        # 只清界面显示不动日志文件，lambda 里调 log_view.clear
        btn_clear.clicked.connect(lambda: self.log_view.clear())
        # 清空按钮放进标题行最右边
        head2.addWidget(btn_clear)
        # 日志标题行排好加进日志卡布局，终端控件排在它下面
        ol.addLayout(head2)

        # 终端控件高度传 None 表示不设死高度，让它跟着卡片弹性伸缩
        self.log_view = _make_terminal(out_card, None)
        # 给 stretch=1 让日志区吃掉这张卡里的剩余空间
        ol.addWidget(self.log_view, 1)
        # 外层日志卡也给 stretch=1，三张卡里最底下这张优先变高
        lay.addWidget(out_card, 1)

        # 根布局套滚动区，小窗口三张卡加起来六百多像素也能上下滚
        root = QVBoxLayout(self)
        # 根布局零边距让滚动区占满配置页
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(_make_scroll(body, self, hscroll=True, fit_content=True))

        self._frps = get_frps_client()
        # 测试回执开关，手动点了测试连接才弹完成提示
        self._test_armed = False
        # 管理器发的每条日志都接到这个终端里
        self._mgr.log_message.connect(self._append_log)
        # frpc 启停状态变了刷新状态字和启停按钮可用性
        self._mgr.frpc_state_changed.connect(lambda _b: self._update_state())
        # 管理通道状态变了同步刷新右上角的通道文案
        self._frps.channel_state_changed.connect(lambda _s: self._update_state())
        self._frps.refresh_finished.connect(self._on_channel_finished)
        # 构造最后刷一次状态，让按钮初始可用性正确
        self._update_state()

    def showEvent(self, event):
        """露出时重算一遍运行状态。"""
        super().showEvent(event)
        # 把运行状态、按钮可用性和通道字一起刷一遍
        self._update_state()

    def _update_state(self):
        """刷状态字、启停按钮可用态和通道信息文字。"""
        # 先查本机 frpc 进程当前是不是在跑，下面颜色和按钮全靠它
        running = self._mgr.is_running()
        # 状态字按运行态写运行中或未启动，前面带圆点符号
        self.lbl_state.setText("● frpc 运行中" if running else "○ frpc 未启动")
        # 运行中配绿色字色，没运行配灰色字色
        state_color = _C_SUCCESS if running else _C_MUTED
        # 实心圆点配绿字，空心圆点配灰字，老远也看得出来
        set_label_tone(self.lbl_state, state_color)

        # 停止按钮只在运行时能点
        self.btn_stop.setEnabled(running)
        # 重启在运行中或者还有启用隧道时可点
        has_active = any(not r.get("disabled") for r in self._mgr.records())
        self.btn_restart.setEnabled(running or has_active)

        snap = self._frps.snapshot()
        # 通道文案先取中文基础句，后面再往上拼时间和端口
        ch_text = _channel_text(snap["state"])
        # 通道正常且能拿到 age_sec 才拼上多少秒前刷新的信息
        if snap["state"] == "ok" and snap["age_sec"] is not None:
            ch_text += f"　{snap['age_sec']}s 前刷新"
        # 顺带把本机 frpc 管理端口号显示出来，排障时不用去翻配置文件
        ch_text += f"　frpc 管理端口 {self._mgr.admin_port}"
        self.lbl_channel.setText(ch_text)
        # 通道字色用字典映射拿，查不到的异常态给黄色提醒
        ch_color = _CHANNEL_COLOR.get(snap["state"], _C_WARNING)
        # 把字色应用到通道标签上，深主题浅主题都设同一个色
        set_label_tone(self.lbl_channel, ch_color)

    def _append_log(self, msg):
        """把一行日志塞进终端框，右边空白先剃掉。"""
        # 不管传进来的是字符串还是别的对象都先转 str，非文本不会把控件弄崩
        self.log_view.append(str(msg).rstrip())

    def _test_stun(self):
        """用本机 frpc 单独检测 STUN，未保存的地址也可以测试。"""
        if self._stun_process is not None:
            return
        try:
            endpoint = stun_endpoint(self.edit_stun.text())
        except ValueError as exc:
            self._win._show_info_bar(str(exc), "warning")
            return

        args = ["nathole", "discover"]
        if endpoint:
            args.extend(["--nat_hole_stun_server", endpoint])
        proc = self._stun_process = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.finished.connect(self._stun_finished)
        proc.errorOccurred.connect(self._stun_error)
        self.btn_stun.setEnabled(False)
        self.btn_stun.setText("检测中")
        self._stun_timer.start(12000)
        proc.start(os.path.join(get_app_dir(), "frpc.exe"), args)

    def _stun_error(self, error):
        if self.sender() is self._stun_process and error == QProcess.ProcessError.FailedToStart:
            self._end_stun(False, "无法启动本机 frpc")

    def _stun_finished(self, code, status):
        proc = self._stun_process
        if proc is None or self.sender() is not proc:
            return
        output = proc.readAllStandardOutput().data().decode("utf-8", errors="replace")
        if code or status != QProcess.ExitStatus.NormalExit:
            self._end_stun(False, "本机 STUN 检测进程异常退出")
        else:
            self._end_stun(*stun_result(output))

    def _stun_timeout(self):
        proc = self._stun_process
        if proc is not None:
            proc.kill()
            self._end_stun(False, "本机 STUN 检测超时")

    def _end_stun(self, ok, text):
        proc = self._stun_process
        if proc is None:
            return
        self._stun_process = None
        self._stun_timer.stop()
        proc.deleteLater()
        self.btn_stun.setEnabled(True)
        self.btn_stun.setText("检测 STUN")
        self._win._show_info_bar(text, "success" if ok else "warning", duration=6000)

    def _collect_frpc(self):
        """保留未在表单展示的 frpc 配置。"""
        # 保留字典里其它没在界面上的键，比如日志文件设置
        merged = dict(self._win._load_settings().get("frpc_server", {}) or {})
        # update 只覆盖这四个键，原来的其他键不动
        merged.update({
            # 地址框文字去首尾空格放进 serverAddr 键，避免配置里带多余空格
            "serverAddr": self.edit_addr.text().strip(),
            # SpinBox 拿出来直接是 int，端口不用 str
            "serverPort": int(self.spin_port.value()),
            # 鉴权下拉当前选中的是 token 还是 none 直接读 currentText
            "auth_method": self.combo_auth.currentText(),
            # token 不 strip，密码类字符串首尾空格有可能是故意设的
            "auth_token": self.edit_token.text(),
            "natHoleStunServer": stun_endpoint(self.edit_stun.text()),
        })
        # 合并好的 frpc_server 字典返回给保存逻辑写回配置
        return merged

    def _on_save(self):
        """保存并重连按钮，存配置后按运行状态决定要不要重启。"""
        if not self.edit_addr.text().strip():
            # 地址为空弹黄色警告提醒必填，不让保存空接入点
            self._win._show_info_bar("serverAddr 不能为空", "warning")
            return
        # 包一层 frpc_server 键写回宿主配置，跟设置页读写格式保持一致
        try:
            settings = self._collect_frpc()
        except ValueError as exc:
            self._win._show_info_bar(str(exc), "warning")
            return
        self._win._save_settings({"frpc_server": settings})
        # 保存成功往日志写一行配置已保存，后面重启也有迹可循
        self._win._append_log("[远程] frpc 服务器配置已保存")
        # 重启条件两个都满足，frpc 在跑并且注册表里还有隧道
        if self._mgr.is_running() and self._mgr.records():
            # 运行中又有隧道才立刻重启，让新地址马上生效
            self._apply_frpc("配置已保存，frpc 按新参数重启")
        else:
            self._win._show_info_bar("配置已保存（frpc 未运行，下次连接生效）", "success")

    def _on_restart(self):
        """重启按钮入口，没注册隧道就不拉空进程。"""
        if not self._mgr.records():
            # 注册表空的提示无已注册隧道无需启动，用黄字提醒
            self._win._show_info_bar("无已注册隧道，无需启动 frpc", "warning")
            return
        # 有隧道就调 _apply_frpc 走热重载或重启流程
        self._apply_frpc("frpc 已按注册表重启")

    def _apply_frpc(self, ok_msg):
        """套一层 try 去调 apply，异常转成错误气泡。"""
        try:
            # try 里调管理器 apply，正常返回往下走成功提示
            self._mgr.apply()
        except (OSError, RuntimeError) as e:
            # 捕获常见的文件和进程错误，弹 6 秒长一点让人看清原因
            self._win._show_info_bar(f"frpc 启动失败：{e}", "error", duration=6000)
            return
        # apply 没抛异常就把传进来的成功文案弹成绿色气泡
        self._win._show_info_bar(ok_msg, "success")

    def _on_stop(self):
        """配置页的优雅停止按钮，先确认再断会话停进程。"""
        # 第二行说明先调 /api/stop 让 frpc 自己收尾端口；最后问句加确认按钮字停止一起传给 _ask
        ok = _ask(self, "优雅停止 frpc", "将关闭隧道会话，保留注册和直连会话。", "停止")
        if not ok:
            return
        # 确认后先关会话管理器里所有远程会话标签
        self._mgr.close_tunnel_sessions("手动停止 frpc")
        self._mgr.stop_frpc()
        # 停完立刻刷按钮状态，不等 frpc_state_changed 信号绕一圈
        self._update_state()
        # stop_frpc 走两段式优雅停止，先让进程自己退
        self._win._show_info_bar("frpc 已停止（注册表保留）", "success")
        # 停止完顺手刷一次界面状态，停按钮马上置灰
        self._win._append_log("[远程] 手动优雅停止 frpc")

    def _on_autostart_toggled(self):
        # 弹绿色提示告诉用户注册表还在，下次能恢复
        """静默预连开关切了写配置，刚勾上就当场跑一次预连。"""
        # 操作日志写手动优雅停止，方便跟总开关停止区分
        checked = self.chk_autostart.isChecked()
        # 开关勾选状态读进来存成布尔值
        app_settings.set("frp_autostart", bool(checked))
        # 把新勾选状态写进 frp_autostart 配置键
        self._win._append_log(f"[远程] 开机静默预连已{'开启' if checked else '关闭'}")
        # 取消勾选不动当前运行中的 frpc
        if not checked:
            self._win._show_info_bar("已关闭：下次启动不再自动预连", "info")
            return

        # 当场调一次管理器的 autostart，返回的状态码有好几种
        result = self._mgr.autostart()
        if result in ("started", "restarted", "reloaded"):
            # 端口就绪后再预热打洞，比死等固定秒数靠谱
            self._mgr.prewarm_when_ready()
            self._win._show_info_bar("已启动预连，正在等待 SSH 响应", "success")
        elif result == "skipped_running":
            self._win._show_info_bar("已开启；frpc 正在运行，无需重复启动", "info")
        else:
            msg = ("已开启；当前无启用隧道可预连（已断开的隧道不自动复活，点 SSH/SFTP 即重连）"
                   if result == "skipped_no_tunnel"
                   else "已开启；本次预连未成功（详见 frpc 日志）")
            self._win._show_info_bar(msg, "warning")
        # 改完这里把通道状态字和启停按钮一起刷一下
        self._update_state()

    def _on_channel_save(self):
        """保存 frps 管理通道配置，清空地址代表关感知。"""
        base = self.edit_base.text().strip()
        # URL 填了就必须带 http 头，不然 frps_admin 拼请求路径会出问题
        if base and not base.startswith(("http://", "https://")):
            self._win._show_info_bar("frps 面板 URL 需以 http:// 开头", "warning")
            return
        # 整个 frps_admin 字典交给 app_settings.set，它会存进 credentials 域
        ok = app_settings.set("frps_admin", {
            "base_url": base,
            "user": self.edit_user.text().strip(),
            "password": self.edit_pwd.text(),
        })
        if not ok:
            self._win._show_info_bar("感知配置保存失败", "error")
            return
        # 重启定时器让它按新地址新账号重新感知，清空的地址也会把旧定时器停掉
        self._frps.restart_timer()
        # 收个尾把当前界面状态重新刷一遍
        self._update_state()
        self._win._show_info_bar(
            "感知配置已保存，正在后台感知…" if base else "已清空（感知关闭）", "success")

    def _on_channel_test(self):
        """测试连接按钮，发请求前把回执标记立起来。"""
        self._test_armed = True
        self._frps.request_refresh()
        self._win._show_info_bar("正在测试感知通道…", "info", duration=2000)

    def _on_channel_finished(self, state):
        """感知结束回调，只回应当次手动测试。"""
        if not self._test_armed:
            return
        self._test_armed = False
        # 页面切走了就不弹测试结果气泡了
        if not self.isVisible():
            return
        snap = self._frps.snapshot()
        msg = _channel_text(state)
        if state == "ok":
            # 成功时把 xtcp proxy 名单条数拼后面，跟管理面板对数方便
            msg += f"　名单 {len(snap['proxies'])} 条 xtcp proxy"
        self._win._show_info_bar(
            msg, _CHANNEL_BAR.get(state, "error"), duration=5000)
        # 调一次状态刷新，按钮可不可点马上对齐
        self._update_state()

    def _on_frpc_health(self):
        """自检本机 frpc 管理端口，两次请求放后台跑不卡界面。"""
        if not self._mgr.is_running():
            self._win._show_info_bar("frpc 未运行，无本机管理通道", "warning")
            return
        self._win._show_info_bar("正在检测 frpc 管理通道…", "info", duration=2000)
        # 管理端口号先存到局部变量，闭包里直接用，防后面属性被改
        admin_port = self._mgr.admin_port

        def _job():
            """后台顺序请求 healthz 和 status，第一个不通就不打第二个了。"""
            code, _body = self._mgr.ping_admin("/healthz")
            if code != 200:
                return ("fail", code)
            code2, body2 = self._mgr.ping_admin("/api/status")
            return ("ok", code2, body2)

        def _done(result):
            """结果回主线程弹气泡，正常时截一段返回内容给用户看。"""
            if result[0] == "fail":
                self._win._show_info_bar(
                    f"frpc 管理通道不可达（HTTP {result[1] or 'unreachable'}，"
                    f"端口 {admin_port}）", "error", duration=5000)
                return
            _tag, code2, body2 = result
            # status 接口没返回 200 也算异常，但 healthz 通了就把两个码都摆出来
            detail = "OK" if code2 == 200 else f"HTTP {code2 or 'unreachable'}"
            extra = f" {body2[:60]}" if code2 == 200 and body2 else ""
            self._win._show_info_bar(
                f"frpc 通道正常 :{admin_port}　/api/status {detail}{extra}",
                "success", duration=5000)

        # 用管理器自带的 _run_bg 跑后台任务并回主线程
        self._mgr._run_bg(_job, on_done=_done)


# 最后这个是 RemoteHub 容器，把四个子页串起来

class RemoteHub(PivotPage):
    """远程面板容器，负责四个子页的切换和启动后台感知探测单例。"""

    def __init__(self, parent=None):
        """建好四个子页塞进 Pivot 栈，切页只切显隐。"""
        super().__init__(parent)
        self.setObjectName("remoteHub")
        self._win = parent

        # 四个子页只建这一次，来回切页不重建，输入框里没提交的内容才不会丢
        self.session_work = SessionWork(self._win, self, self)
        self.visitor_work = VisitorWork(self._win, self, self)
        self.frps_proxies_work = FrpsProxiesWork(self._win, self, self)
        self.tunnel_conf_work = TunnelConfWork(self._win, self, self)

        # 页签文字得跟 main_window.py 里 remoteHub 的 nav_icons 键对得上
        self.addPage(self.session_work, "会话总览")
        # 弹窗左侧导航按文字匹配图标，改这里文字要同步改那张字典
        self.addPage(self.visitor_work, "连接")
        self.addPage(self.frps_proxies_work, "frps 代理")
        self.addPage(self.tunnel_conf_work, "隧道配置")
        # 锁定顶部切换条宽度，免得切页时标签左右跳动
        self.lock_pivot_width()
        # 默认停在会话总览页
        self.switchTo(self.session_work)

        # 单例 start 有幂等保护，反复进出远程页也只起一份后台任务
        get_frps_client().start()

    def _apply_table_smooth_all(self):
        """跟随设置页平滑滚动开关，把本页三张表一起刷新。"""
        # 下面是项目内部的模块导入，按 core 和 windows 的顺序排好
        from core.perf import apply_table_smooth_mode
        for t in (self.session_work.table, self.visitor_work.tcp_table,
                  self.frps_proxies_work.table):
            apply_table_smooth_mode(t, panel="remote")
