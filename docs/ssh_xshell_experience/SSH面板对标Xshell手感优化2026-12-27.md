# SSH 面板对标 Xshell 手感优化与开源终端借鉴报告（2026-12-27）

> 前置基线：`702ea65 refactor(terminal): 渲染引擎迁移到QTextBlock增量编辑`（2026-12-26 会话重构已提交版）。
> 本轮在其之上做交互手感与体验增强，不改变 `SSHTerminalPanel` / `ANSITerminalWidget` 核心接口与默认深色外观，
> 不新增任何第三方依赖，不改动并行会话在 `database/`、`windows/management/`、`tests/test_table_sort.py` 等处的未提交改动。

---

## 一、结论摘要

保留自有零 Qt 屏幕模型 `core/vt_screen.py`（`VTScreen`）+ 每行一个 `QTextBlock` 的增量块渲染底座，直接从三个
**MIT 许可**的 paramiko 终端开源项目中移植交互机制并合规登记版权，将 SSH 面板补齐到对标 Xshell 的手感：

- **快捷键真正归终端**：拦截 Qt `ShortcutOverride` 认领按键，实测 Qt6 真实 `QWindow → QWidgetWindow → QShortcutMap`
  分发链路下，终端聚焦时主窗口注册的 `Space`（开始/停止采集）、`P`（暂停）、`Ctrl+L`（查看日志）、`F5`（刷新）
  **一个都不触发**，按键全部直达 shell（`Ctrl+Tab` 留给会话窗口切标签）。
- **光标不再混进文本**：改为 `paintEvent` 在视口叠加绘制 Overlay 光标（聚焦实心反色字形 + 530ms 闪烁、闪烁暗相位与
  失焦空心框），复制内容不再夹光标伪字符，宽字符方块精确两格，纯光标移动不再重写文档块。
- **查找 / 选区 / 链接 / 缩放 / 配色**：
  - `Ctrl+F` 浮动搜索条：覆盖回滚 + 屏幕、大小写切换（`Aa`）、`Enter`/`Shift+Enter` 上下一条、`% n` 循环回绕、
    当前命中亮黄与其它命中暗金分色，打日志刷屏时节流重算，打开搜索条不改变视口高度（不触发 PTY resize）。
  - `Ctrl+左键` 打开 `http(s)` URL（自动剔除末尾 `.,;:!?。，；：！？` 标点），悬停 Ctrl 切换手型光标，右键菜单有「打开链接」。
  - 双击按终端词边界选中（额外含 `_-./~:@`，IP:端口、`/usr/local/bin/app` 一次选中），三击选整行（不含换行）。
  - 复制自动把 `\u2029` 还原为 `\n`、`\xa0`（HTML `&nbsp;`）还原为普通空格；`Ctrl+C` 有选中复制并清选区（下一次
    恢复发 `SIGINT`），无选中发 `\x03`；`Ctrl+Shift+C/V/A` 复制/粘贴/全选，中键粘贴，可选右键粘贴与选中即复制。
  - `Ctrl+滚轮` / `Ctrl+加号` / `Ctrl+减号` / `Ctrl+0` 缩放字体（6–32pt，500ms 内合并写盘去抖为 300ms 一次），
    右键菜单切换 4 套配色（`深色经典`、`亮色经典`、`Solarized Dark`、`Solarized Light`）与字体族；切配色把当前屏
    和回滚里已有的 16 色 hex 同步重映射到新色板。
  - 备用屏幕（less/man/vim/htop 未开鼠标上报时）滚轮转 3 次方向键；补齐 `Ctrl+Space`→`\x00`、
    `Alt+Backspace`→`\x1b\x7f`（readline 退词删除）、`Ctrl+\`→`\x1c`（SIGQUIT）、`Alt+Return`→`\x1b\r` 等编码。
- **会话效率**：底部新增紧凑快捷命令栏（`回车`执行、`Shift+Enter` 仅上屏、`↑/↓` 翻 50 条历史、回车不双发、
  「多会话广播」同步发到其它在线会话且对端 `shutdown` 后自动剔除、字符编码下拉 UTF-8/GBK/GB2312/Big5/Shift-JIS/
  EUC-KR/Latin-1 上下行同步生效并持久化）；右键可开「断线自动重连」（默认关，3/6/12/24/30s 退避最多 8 次）。
- **全屏沉浸**：`F11` 或右键「全屏显示」进入（在 `RemoteSessionWindow` 内联动隐藏标题栏、标签栏并 `showFullScreen`，
  退出恢复原最大化/普通窗口形态），`Esc` 退出；`Ctrl+Tab` / `Ctrl+Shift+Tab` 循环切会话标签。

---

## 二、GitHub 开源 paramiko 终端调研与借鉴边界

调研源码只读下载在 `tools/_scratch/_ext_ref/`（整目录 gitignore，不入库；用户可随时清空）。先核查许可证再决定能否复制代码：

| 项目 | 技术栈 | 许可证核查结果 | 处理方式 |
| --- | --- | --- | --- |
| **Conduit**（Paul Wenzlaff，`https://github.com/paulwenzlaff/conduit`） | PySide6 + paramiko + pyte，纯 `QPainter` 自绘 | **MIT**（`Copyright (c) 2026 Paul Wenzlaff`） | 借鉴按键归属、Overlay 光标/闪烁/失焦空心、词字符集、中键粘贴、备用屏滚轮转方向键、键编码、`LIGHT_PALETTE` 色板；MIT 原文逐字节入库 |
| **SSLTool**（Urtaome，`https://github.com/Urtaome0211/SSLTool`） | PyQt5 + paramiko + pyte | **MIT**（`Copyright (c) 2026 Urtaome`） | 借鉴搜索 `% n` 回绕、当前/其它命中分色、URL 正则与尾部标点剔除；MIT 原文逐字节入库 |
| **xshell-like**（weixin_53700778，`https://pypi.org/project/xshell-like/` / `https://gitcode.com/weixin_53700778/xshell`） | PySide6 + paramiko + pyte | **MIT**（`Copyright (c) 2026 weixin_53700778`，wheel `dist-info/licenses/LICENSE`） | 借鉴缩放范围与 `event()` 层防 Qt `fontZoom` 叠加、复制空白规范化、`codecs` 增量解码器编码切换；MIT 原文逐字节入库 |
| mydesk（`https://github.com/Rocky-TH/Python-Mydesk`） | PyQt5/PySide6 + paramiko | 无 LICENSE，README 声明团队内部使用 | **不复制任何代码**；仅浏览方法名确认「快捷命令栏」这一功能概念 |
| pyqterminal（`https://github.com/korimas/PyQTerminal`） | PyQt + paramiko + pyte | 无 LICENSE | 不复制代码，未采用 |
| NebulaShell（Gitee） | PySide6 + paramiko | 下载失败且许可证未确认 | 不复制代码；仅从 README 功能清单参考「自动重连退避、光标闪烁开关、选中即复制开关」概念 |

### 为什么不直接换用 pyte / qtermwidget / xshell-like 渲染层

1. **未安装且不装包**：本机 `pyte`、`qtermwidget` 均未安装；AGENTS §3.2 禁止擅自 pip install，`requirements.txt` 不变。
2. **许可与架构约束**：`pyte` 是 LGPL-3.0；`xshell-like` 自身文档明确 UI 未提供完整回滚浏览，主流实现仍是整屏
   `setHtml`（`xshell-like`）或 `QPainter` 自绘整屏（Conduit/SSLTool），没有我们已提交的 `VTScreen` 零 Qt 状态机 +
   `QTextBlock` 增量编辑 + 2000 行回滚块增量删除成熟。
3. **性能实测不退反进**：自有底座增量帧 20 帧均值 **10.99 ms**（约 90 fps，`tools/perf/perf_ssh_terminal.py` 实测），
   叠加 Overlay 光标后纯移动光标只需局部 `viewport().update(rect)` 重绘，不重排文本；因此只**移植交互代码机制**，不换渲染引擎。

### MIT 合规清单

- 许可证原文从上游仓库 / wheel **逐字节复制**（SHA-256 与源文件一致），分别存于：
  - `licenses/conduit/conduit.LICENSE`
  - `licenses/ssltool/ssltool.LICENSE`
  - `licenses/xshell_like/xshell-like.LICENSE`
- `licenses/INDEX.md` 新增「三之二、代码片段借鉴来源（MIT，非包依赖）」小节，注明未安装为包、上游地址、版权与借鉴落点。
- 根目录 `NOTICE` 追加三项版权归属与本地许可证路径说明；`core/ssh_session.py` 与 `windows/remote_session/ansi_terminal.py`
  文件头/相关注释注明借鉴来源（保留 MIT 版权归属声明的合理标识）。

---

## 三、本轮修掉的深层隐患（比手感更重要的稳定性收获）

本轮测试与差分模糊测试顺带抓出并修复了 `702ea65` 基线里的 **4 个真实潜伏 bug** 和 **1 个测试崩溃根因**：

1. **一帧滚过多屏时增量块错位**：`sb_appended` 只在文档末尾补空块、只重写屏幕段，假设「新滚入回滚的行在旧文档里已单独占块」。
   当一帧输出跨越多个屏幕（如小窗口 `cat` 大文件），很多行直接从屏幕行覆盖经过，从未单独成为文档块，结果回滚前段残留旧块文本，
   块号与内容错位。修复：删 `trimmed`、末尾补 `appended` 后，无条件重写文档区间 `[max(0, sb - appended), total)`。
2. **清屏后残留旧字符（`_cached_html` 过期短路）**：全量分支用 `if html != self._cached_html or ...` 决定是否 `setHtml`，
   但增量路径只改 `QTextDocument` 不同步 `_cached_html`。一旦用户操作使屏幕回到全空（`2J`），新 `html` 恰好等于初始缓存且块数相等，
   `setHtml` 被跳过，清屏后旧字符仍留在屏幕上。修复：全量分支**无条件**执行 `setHtml`。
3. **`endEditBlock()` 布局结算重入撕裂块号**：增量事务结束 `endEditBlock()` 同步触发 Qt 滚动条布局结算，发出控件 `resizeEvent`
   → 立即 `_sync_grid()` 在 `_render` 中途改了 `VTScreen` 行列数并递增 `structure_revision`，随后 `_render` 末尾又把新
   `structure_revision` 记成「已渲染」。修复：`_in_render` 期间 `resizeEvent` 只记 `_grid_sync_pending` 延后到帧尾同步，
   且只记录帧首捕获的 `structure_revision`（不一致则标脏下帧全量对齐）。
4. **Ctrl+F 在 16ms 渲染帧前搜索拿旧文档偏移**：刚收到输出还没渲染完就按搜索，文档块还是旧的。修复：`_recompute_search`
   开头检查 `revision`/`structure_revision`/`blockCount` 是否落后，落后则先同步 `_render()` 再算 UTF-16 坐标。
5. **主窗口快捷键抢键实证**：`main_window/settings_mixin.py` 的 `QShortcut`（`WindowShortcut`）对 `_on_space_pressed` /
   `_on_pause_shortcut` 的豁免只判 `focusWidget() is input_frame` / `isinstance(..., QLineEdit)`，对 `QTextEdit` 子类完全失效。
   靠终端控件自身 `event()` 处理 `ShortcutOverride` 在框架层拦截，无需改动主窗口全局快捷键设置。
6. **pytest 收尾 `0xC0000374` 堆损坏（Git Bash 下显示 RC=127）**：两层原因叠加：
   - 多处测试对 **QObject/QWidget 实例**做 `monkeypatch.setattr`（monkeypatch 还原时的实例 `delattr` 会破坏 shiboken 实例字典），
     除 `test_ssh_terminal_refactor.py` 的 `_update_conn_health`、`mgr._stop_frpc` 外，还排查修掉了
     `test_aftersale_scroll_fixes.py`、`test_frps_phase2.py`、`test_management_decouple.py`、`test_remote_cred_split.py`、
     `test_remote_hub_linkage.py` 中的同类写法，统一改为 patch **类方法**并按实例过滤。
   - 残余的混合代际 GC 析构问题：全量 `gc.collect()`（2 代）把会话末新生的 0/1 代对象与 2 代 shiboken 包装器合并进同一条
     GC 链表按地址顺序 `tp_clear`，触发 `0xC0000374`（真实退出码 `-1073740940`）。在 `tests/conftest.py` 的
     `pytest_sessionfinish(trylast=True)` 把收尾阶段的 `gc.collect` 替换为背靠背依次收 0→1→2 代的实现（对象集合完全等价，
     中间不插外部钩子分配），彻底消除该堆损坏。
7. **pytest 全量收尾 `0xC0000409`（`-1073740791`，即用户第一轮报告的退出码）与相机常驻线程泄漏修复**：
   - 用 `qInstallMessageHandler` 抓到唯一的 `QtFatalMsg`：`QThread: Destroyed while thread '' is still running`，随后 Qt
     `qFatal` 走 `__fastfail` 使进程返回 `-1073740791`（`0xC0000409`）。`atexit` 前快照显示全量跑完时仍有 **25 个**
     `windows.camera.camera_page._SerialCaller` 线程在运行（`running=True`），其余类型活跃 QThread 为 0。
   - 代码根因（`windows/camera/camera_page.py`）：`DahuaCameraWork` 在 `__init__` 里创建 `_SerialCaller(self)` 并无条件 `start()`
     常驻循环（阻塞在 `queue.get()` 直到收到 `None` 哨兵）；但只在 `QApplication.aboutToQuit` 上直接 `connect(self._teardown)`：
     全局 `QApplication` 强引用持有 bound method 把页面**永久钉活**（页面永远无法被回收、重复重建就不断累积线程），而在
     pytest/offscreen 或不开 `exec()` 退出循环的路径下 `aboutToQuit` 根本不发射，最终进程清理时成批析构仍在运行的子 `QThread`。
   - 生产级修复（保留原功能与 `_teardown` 契约）：`_SerialCaller.stop()` 幂等化并禁止自线程 `wait`（`submit` 在停止后拒绝入队）；
     `_teardown` 幂等并在清理后主动断开 `aboutToQuit` 槽；`aboutToQuit` 改用 **`weakref` 闭包**连接不再钉住页面；同时把 `_teardown`
     挂到控件 `destroyed` 信号（Qt `~QObject` 先发 `destroyed` 再删子对象 `_serial` 的时机保证先停线程再释放子对象）。另在
     `tests/conftest.py` 加每测后 autouse 兜底：用公开 API `QApplication.allWidgets()` 找到未显式清理的相机页调用其幂等 `_teardown`。
   - 诚实说明：用户最初「SFTP 下载视频后静置 2 分钟」的真实现场无抓栈，不能 100% 断定当时就是相机 `_SerialCaller`；但已证明
     「运行中的 `QThread` 在进程/GC 析构」是一条确定产生 `-1073740791 (0xC0000409)` 的真实代码路径，且该生命周期泄漏本身值得修复。
8. **切全屏瞬态小尺寸收窄 PTY**：进入 `showFullScreen` 的过渡帧 Qt 给出过极小尺寸，按 `20×4` 下限重排会把已输出的行硬断行且
   无法恢复。修复：控件宽 `<120` 或高 `<80` 的瞬态帧保持当前网格不下发 resize。

---

## 四、改动范围

### 本轮修改/新增的运行时代码

| 文件 | 改动要点 |
| --- | --- |
| `windows/remote_session/ansi_terminal.py` | 手感重构：Overlay 光标绘制与闪烁定时器（`_cursor_overlay_rect`/`_draw_cursor_overlay`）、`event()` ShortcutOverride 与 Ctrl+滚轮、键编码补全、双击/三击选择、URL 定位与点击、搜索条与 `ExtraSelection` 视口内高亮、缩放与 4 套配色、`context_menu_populate` 等信号、`paste_text`/`copy` 规范化；增量块区间修复 + 无条件 `setHtml` + `_in_render` 重入保护 + 瞬态尺寸保护；顶层不引入 qfluentwidgets |
| `windows/remote_session/ssh_terminal.py` | 快捷命令栏（输入框 eventFilter 防双发 + ↑↓历史 + 发送按钮 + 多会话广播 CheckBox + 编码下拉 + 发送按钮）置于原按钮行**上方**独立容器 `_bottom_bar_widget`，原按钮一个未动；`_LIVE_SSH_PANELS` 弱引用集合；`_on_shell_opened` 传 `encoding`；断线/连接失败自动重连调度与 `shutdown` 收口；右键扩展与全屏联动；misc 域偏好恢复与持久化（字体缩放 300ms 去抖、编码下拉屏蔽悬停滚轮误切） |
| `windows/remote_session/remote_session_window.py` | 新增 `set_terminal_immersive(enabled)`（隐藏/恢复标题栏与标签栏、布局边距与最大化态），`Ctrl+Tab` / `Ctrl+Shift+Tab` 切标签，`closeEvent` 退出沉浸态再关全部会话 |
| `core/ssh_session.py` | `SSHShellSession` 新增 `encoding` 参数（默认 `'utf-8'`）、`encoding` 属性、`set_encoding()`（锁内重建增量解码器）；`send` 按当前编码编码上行；`_run` 解码加锁与切编码互斥 |
| `core/vt_screen.py` | `VTScreen.__init__` 新增 `palette=None`，基色改用实例 `self._colors`；新增 `set_palette(colors=None)` 同步重映射当前屏与回滚（直接改回滚冻结 runs 区间颜色，不 thaw/freeze） |
| `windows/camera/camera_page.py` | 生命周期安全修复（见第三节第 7 条）：`_SerialCaller` 幂等停止、防自线程 wait；`DahuaCameraWork._teardown` 幂等并断开 `aboutToQuit`；`aboutToQuit` 改 weakref 连接不再全局钉活页面；新增 `destroyed` 触发前置停线程，杜绝运行中 `QThread` 被析构产生 `0xC0000409` |

### 许可证、测试、文档与冒烟

- 许可证/声明：`licenses/conduit/conduit.LICENSE`、`licenses/ssltool/ssltool.LICENSE`、`licenses/xshell_like/xshell-like.LICENSE`、
  `licenses/INDEX.md`、`NOTICE`。
- 测试与冒烟：
  - `tests/test_ssh_xshell_features.py`（新增 22 个终端/会话/面板手感用例）；
  - `tests/test_ansi_terminal_render.py`（更新 2 处光标断言 + 新增清屏残影回归用例）；
  - `tests/test_ssh_terminal_refactor.py`（更新光标断言、修复 QObject 实例 monkeypatch、测试收尾显式断开假宿主循环引用）；
  - `tests/test_dahua_camera_ui.py`（新增 2 个 `_SerialCaller`/`aboutToQuit` 生命周期单测）；
  - `tests/conftest.py`（每测后相机页兜底停线程 + 收尾 `gc.collect` 分代分阶段执行，只用公开 API）；
  - 实例 monkeypatch 改类方法：`tests/test_aftersale_scroll_fixes.py`、`tests/test_frps_phase2.py`、`tests/test_management_decouple.py`、
    `tests/test_remote_cred_split.py`、`tests/test_remote_hub_linkage.py`；
  - `tools/smoke/smoke_ansi_terminal_tui.py`（光标断言改 Overlay）、`tools/smoke/smoke_ssh_xshell_visual.py`（新增真实字体视觉/布局冒烟）。
- 文档：`docs/API.md`（仅定向更新 `core.ssh_session`、`core.vt_screen`、`ssh_terminal`、`ansi_terminal`、`remote_session_window`
  小节，保留工作区并行改动）、本报告及配图（`docs/ssh_xshell_experience/assets/`）并挂入 `docs/README.md`。
- **未触碰**的并行会话改动：工作期间外部并行会话自行提交了 `7e214ec feat(table): 添加桌号自然排序及表头三态循环`，并在工作区
  继续保留其未提交改动（如 `windows/hub_widgets.py`、`windows/remote_session/remote_mixin.py`、`windows/aftersale/dialogs.py`、
  `windows/run_video/records/dialogs.py` 等）——这些文件均未由本轮修改或回退；`docs/API.md` 仅用定向 `Edit` 更新终端小节以保留并行内容。
  本轮未执行 `git commit` / `git push`，全部成果保持未提交状态交由用户审阅。
- **数据安全**：跑测试前后对比，`config/` 全部文件与 `database/*.db` 的 size + SHA-256 改动数为 **0**。

### 新增 misc 域配置键（未登记自动落 `misc.json`，未改 `KEY_DOMAIN`）

`ssh_terminal_encoding`、`ssh_terminal_font_family`、`ssh_terminal_font_size`、`ssh_terminal_palette`、`ssh_copy_on_select`、
`ssh_right_click_paste`、`ssh_cursor_blink`、`ssh_quick_bar_visible`、`ssh_quick_cmd_history`、`ssh_auto_reconnect`。
所有新开关（广播、自动重连、选中即复制、右键粘贴）默认关闭，配色与字体默认与旧版完全一致。

---

## 五、验证结果

### 自动化单测与模糊测试

- 全量门禁 `pytest tests/ -q`（2026-12-27 晚最终实测 284.41s，Python `subprocess` 直取 `GetExitCodeProcess`）：进程以真实退出码
  **`rc=1` 干净退出**（无 `0xC0000374`、无 `0xC0000409`、无 `QThread` 自毁，stderr 为空），共
  **`2204 passed, 1 skipped, 2 failed`**（含 `test_ssh_session_io.py` 新增的 2 个打字延迟回归用例）；仅有的 2 个失败为
  `tests/test_stress_smoke.py::test_stress_aftersale_smoke` 与 `test_stress_ops_smoke`——单进程 RSS 累计约 1.5GB 触发压测
  RSS 护栏中止的既有环境问题（该文件**单独在干净进程里运行实测 `4 passed, rc=0`**，且 HEAD 基线同样存在这两项 RSS 护栏失败）。
  本轮涉及的新功能与回归测试 **0 失败**。
- 子套件聚焦验证：`test_dahua_camera_ui.py`（含新增 2 个生命周期用例）+ `test_ssh_xshell_features.py` +
  `test_ssh_terminal_refactor.py` + `test_ansi_terminal_render.py` 连跑 **96 passed，精确退出码 RC=0**；相机全部 mock 测试
  （`test_dahua_camera_ui.py` + `test_dahua_sdk_encode.py`）63 用例行为断言全过。
- 随机差分模糊测试（60 trials × 25 帧 = **1500 帧**：随机文本/中文/宽字符、CUP、SGR、SU/SD、局部 DECSTBM 滚动区 RI、
  IL/DL、切备用屏、`2J` 清屏、光标显隐交错流）：增量块渲染文档与独立全量重放模型 **0 不一致**（修复前 1000 帧复现 7 次不一致）。
- 其中 `test_real_qshortcut_does_not_hijack_terminal_keys` 采用真实 `QShortcut` + `windowHandle()` 分发链路做对照实验：
  普通 `QWidget` 聚焦时 `Space/P/Ctrl+L/F5` 四个窗口快捷键全部触发；切到终端聚焦后 0 个触发，终端依次收到 `' '`、`'p'`、`'\x0c'`、`'\x1b[15~'`。

### 性能基准（`tools/perf/perf_ssh_terminal.py`，offscreen）

| 指标 | 本轮实测 | 对比 2026-12-26 基线 |
| --- | --- | --- |
| `VTScreen.feed` 纯文本 71.3KB | 9.42 ms（7.39 MB/s） | 与 7.96 ms 同量级（offscreen 环境波动） |
| `VTScreen.feed` 3000 行突发 | 23.78 ms | 正常 |
| 满 2000 回滚 20 帧增量 `_render` | **avg 10.99 ms / max 11.37 ms** | 优于此前 12.34 ms，帧率约 90 fps |
| 增量 vs 全量等价自检 | **PASS** | PASS |

### 离屏真实字体验收（`tools/smoke/smoke_ssh_xshell_visual.py`）

脚本注册 `simsun.ttc`（NSimSun/SimSun）与 `msyh.ttc`（Microsoft YaHei）消除 offscreen 豆腐块，18 项断言全过，`RC=0`。
既有冒烟 `tools/smoke/smoke_ansi_terminal_tui.py`（`rc=0`）与 `tools/smoke/smoke_ssh_cwd_chip.py`（`18 通过 / 0 失败`）均通过。

**1. 默认深色经典配色 + Overlay 光标 + 底部快捷命令栏（原工具栏完整保留）**

![默认深色界面](assets/01_default_dark.png)

**2. Ctrl+F 搜索（当前亮黄/其它暗金、计数 `1/5`、浮动不挤压视口）**

![搜索高亮](assets/02_search_bar.png)

**3. 亮色经典配色（含已有 SGR 16 色即时重映射）**

![亮色经典](assets/03_light_palette.png)

**4. 沉浸全屏（隐藏标题栏、标签栏与底部工具栏，Esc 恢复）**

![沉浸全屏](assets/05_immersive_fullscreen.png)

### 仓库门禁

- `python tools/check_refs.py --all`：`rc=0`，无新增断链。
- `python -m compileall -q tools design tests`：`rc=0`（调研下载到 `tools/_scratch/_ext_ref` 的上游 `pyqterminal` 源码自带
  语法错误曾导致该检查报错，已把参考源码移出仓库到系统临时目录）。
- `python tools/api_doc_audit.py`：`rc=0`（`missing_modules` 均为既有未登记模块，未新增缺失）。
- `ui_self_check()`（`core/design_tokens.py`）：返回 0 个问题。

---

## 六、必要真机验证要点（建议手动过一遍）

离屏环境验证不了真实键盘连发、窗口管理器全屏动画与真实远端 PTY 重排，建议连接一台 Linux 主机和一台 GBK 编码网络设备各验一遍：

1. **防抢键（最重要）**：先在主窗口开启采集（让主窗口处于运行态），再点开 SSH 标签并聚焦终端，依次敲：
   - 空格 → bash 命令行出现空格，主窗口**不**触发停止/开始；
   - 字母 `p` → 输入 `p`，主窗口**不**触发暂停；
   - `Ctrl+L` → bash 清屏且光标回顶，主窗口**不**弹出 CPP 日志；
   - `F5` → bash 收到 F5 序列，主窗口列表**不**刷新；切回主窗口非终端区域，原快捷键恢复正常。
2. **vim / nano / less / htop**：
   - `vim` 内 `i`、中文、方向键、`Ctrl+方向键`、`Alt+Backspace` 删除单词、`Tab` 补全正常；滚轮在 `less`（未开鼠标模式）上下滚动正常。
   - 拖选一段文本后等远端继续输出（如 `ping`），选区不被打断，`Ctrl+C` 复制成功且选区清除，紧接着再按一次 `Ctrl+C` 发送中断。
3. **Ctrl+F 搜索**：在 `cat` 大日志产生几百行回滚后按 `Ctrl+F`，输入关键词，`Enter`/`Shift+Enter` 循环跳转、`Aa` 切换大小写，`Esc` 关闭后光标焦点回到终端。
4. **URL 与选区**：敲 `echo "https://www.example.com/a?b=1。"` 回显后按住 `Ctrl` 点链接用默认浏览器打开（末尾逗号/句号不带入 URL）；双击 `192.168.1.100:22` 一次选中整体。
5. **缩放与配色**：`Ctrl+滚轮` 放大缩小，远端 `vim` 的边框随 PTY resize 自适应不错位；右键切到亮色经典再切回深色经典，默认色板完全还原，重启软件后记住所选配色和字号。
6. **GBK 编码**：连接 GBK 中文环境设备（或把 shell 临时 `export LANG=zh_CN.GBK`），先把下拉框切到 `GBK` 再敲 `ls`，中文文件名不乱码，快捷命令栏输入中文命令也能正确按 GBK 执行；切回 `UTF-8` 恢复正常。
7. **快捷命令与广播**：开两个到同一台机器的不同 SSH 标签，勾上第二个标签的「多会话广播」，在输入框敲 `hostname` 按回车：两边都执行；输入框按 `Shift+Enter` 只在目标 shell 上屏不执行；对端标签关闭后广播不再报错也不发送。
8. **断线自动重连**：右键开启「断线自动重连」，在远端执行 `kill -9 $$` 或直接拔网线/停 sshd 模拟断连，观察顶部重连条倒计时按 3/6/12/24s 退避；重连成功后倒计时停止；`shutdown`/关标签后不再发起重连。
9. **全屏沉浸与标签切换**：按 `F11` 隐藏标题栏和标签栏进入全屏，按 `Esc` 恢复窗口形态；多标签时用 `Ctrl+Tab` / `Ctrl+Shift+Tab` 切换不被 shell 吃掉。

---

## 七、临时文件与清理说明

- 调研下载的第三方源码只读副本原本在 `tools/_scratch/_ext_ref/`，因其中上游 `pyqterminal` 自带 Python 语法错误会让
  `compileall tools` 扫到而报错，本轮已**整体移动（非删除）**到系统临时目录：
  `C:\Users\shen_zhe\AppData\Local\Temp\autowork_ext_ref`（不在仓库内，不影响入库与任何门禁；用户可直接删除该目录）。
- 按 AGENTS §3.5 探针集中要求，本轮定位 GC/崩溃问题写的临时探针脚本已全部集中到 `tools/_scratch/_probes/` 下（本进程共生成
  十余个子目录/脚本，加上仓库此前遗留的同目录历史探针，`_probes` 下共 138 个 `.py` 探针文件；`_probes` 整目录 gitignore）。
- 验证日志、截图与 pytest `basetemp` 位于 `tools/_scratch/verify_r3/`（其中验收截图已精选 4 张复制入
  `docs/ssh_xshell_experience/assets/` 作为长期留档）。
- 按 AGENTS §3.2 不使用 shell 命令批量删除文件，上述 `tools/_scratch/` 内临时产物留待用户自行清空即可；运行时代码与测试
  不引用其中任何文件。

---

## 八、追加：SSH 打字 0.5–1s 延迟定位与修复（2026-12-27 晚）

### 1. 现象与实测结论

用户反馈：「ssh 中打字有延迟，如打 ll，连续按 2 下，延迟大概在 0.5–1（秒）」。

用真实 `paramiko.Transport` 客户端/服务端经 `socket.socketpair()` 建立零外网回环（RSA 临时密钥），挂接真实
`SSHTerminalPanel` + `SSHShellSession` + `ANSITerminalWidget`，用 `QTest.keyClick` 连敲 20 个 `l`（间隔 60ms）打时间戳：

- 键盘 UI 路径完全无阻塞：每次 `keyPressEvent` → `key_input` → `_on_key_input` → `session.send()` 都在 **0.1ms 内**完成；
- 第 1 个键在 **0.2ms** 即 `_flush_tx` 发出；第 2~8 个键全部卡在 `SSHShellSession._tx` 队列里 **525ms 未发出**，随后被攒成一批
  `b'llllllll'` 一次写出；20 个键最终只触发了 **5 次 `channel.send`**（攒成约 5 批）；
- 服务端本机收到字节耗时仅 0.1ms——**瓶颈不在网络 RTT，而在客户端后台 I/O 线程自身被收包调用卡住**。

### 2. 根因（`core/ssh_session.py` 的 `_run` 收包循环）

原实现：
```python
if rx_space and self._safe_recv_ready():
    for _ in range(4):
        ...
        data = self._channel.recv(self._recv_chunk)
```
`recv_ready()` **只在进入 `for` 前检查了一次**。paramiko 的 `BufferedPipe.read(nbytes, timeout)` 语义是「缓冲区非空立即返回；
为空时 `cv.wait(timeout)` 直到有数据或超时」，而 `_run` 在入口 `channel.settimeout(0.5)`：
1. 第 1 轮 `recv` 取走 1 字节回显（例如 `'l'`）立即返回；
2. 第 2 轮循环未复查 `recv_ready()`，对**已读空的管道**调 `recv(65536)` → 在 `BufferedPipe._cv` 里阻塞等满 **0.5s**；
3. `session.send()` 的 `_cond.notify_all()` 操作的是 `SSHShellSession._cond`，**叫不醒 `BufferedPipe._cv`**，因此这 0.5s 内键盘
   `_tx` 队列完全发不出去；若期间再有零星远端输出续命，最多 4 轮各阻塞 0.5s，累计可达 **1–2s**。

既有单测没抓到的原因：`tests/test_ssh_session_io.py` 的 `_FakeShellChannel.recv` 在缓冲为空时**立即**抛 `socket.timeout()`，
没有模拟 `BufferedPipe` 的真实等待行为，恰好掩盖了空管阻塞。

### 3. 修复内容

| 文件 | 改动 |
| --- | --- |
| `core/ssh_session.py` | `_run` 的收包 `for _ in range(4)` 循环内**每次 `recv` 前都复查 `self._safe_recv_ready()`**（且检查停止标志），管道一空立即 `break` 回到循环顶部优先 `_flush_tx` 发送键盘输入；同步修正 docstring 中「recv 只在 recv_ready 为真时调用」的不准确描述，明确写出空管阻塞 0.5s 会饿死键盘的原因。`idle_wait_s` 默认保持 0.01s（实测改 3ms 对本机回环下行耗时无改善，故不增加无意义轮询频率） |
| `windows/remote_session/ansi_terminal.py` | 渲染合并窗口从 16ms 收窄到 **8ms**（约 120fps 上限）：实测 `drain → GUI._render` 中位耗时由 17.4ms 降到 9.1ms，而 2000 行满回滚 20 帧增量渲染均值仍稳定在 11.34ms（性能无损） |
| `tests/test_ssh_session_io.py` | 新增 `_BlockingPipeChannel`（严格模拟空管 `cv.wait(timeout)` 阻塞语义）与 `TestSSHInteractiveTypingLatency` 两个用例：连敲 `'l'` 每次回显延迟 `<150ms`（中位 `<50ms`）；远端每 120ms 零星吐字节时键盘发送 `<150ms` 送达 |
| `tools/perf/perf_ssh_typing_latency.py` | 新增可重复运行的正式延迟基准脚本（本机 `socketpair` + 真实 paramiko Echo 服务器 + 真实面板控件，RSA 临时密钥自动清理，零外网；内置 p95 上行 `<150ms` 护栏） |

**测试反向自证**：仅在独立进程内存中把 `_run` 换回旧写法（去掉循环内 `recv_ready` 复查）跑新增两个测试，结果为 **2 failed**，
精确抓到「连续敲键中位回显延迟 0.48s」与「远端零星输出拖住键盘发送 0.36s」；恢复修复后同一文件 **19 passed**（`test_ssh_session_io.py` 全文件）。
今晚修复后相关五文件联跑（`test_ssh_session_io`、`test_ssh_terminal_refactor`、`test_ansi_terminal_render`、
`test_ssh_xshell_features`、`test_vt_screen`）共 **122 passed，精确 `rc=0`**；`check_refs.py --all`、`compileall`、`api_doc_audit.py`
全部 `rc=0`；全量 `pytest tests/ -q` 跑前跑后 `config/` 与 `database/*.db` 的 mtime_ns+SHA-256 **零变化**。

### 4. 同一基准脚本修复前 / 后对比

命令：`QT_QPA_PLATFORM=offscreen <python> tools/perf/perf_ssh_typing_latency.py`（默认连敲 20 个 `l`，间隔 60ms）

| 指标（本机 `socketpair` 回环，无公网/隧道 RTT） | 修复前 | 修复后 |
| --- | --- | --- |
| 20 次敲击 `channel.send` 实际发送批数 | **4 批（攒批）** | **20 批（即按即发）** |
| `keyClick → channel.send` p50 / p95 / max | 294.79ms / **514.60ms** / 514.60ms | **0.43ms / 0.89ms / 0.89ms** |
| `channel.send → 服务端收到` p50 | 0.11ms | 0.07ms |
| `服务端回显写出 → client.recv` p50 | 15.10ms | 14.41ms（Windows `socketpair` 栈自身开销） |
| `client.recv → GUI._render 开始` p50 | 10.01ms | 9.92ms |
| **端到端 `keyClick → GUI._render` p50 / p95** | **319.93ms / 540.86ms** | **24.63ms / 26.96ms** |
| 基准脚本内置护栏退出码 | 1（未通过） | 0（通过） |

> 说明：修复后表内本机回路约 25ms 里有一大半是 Windows `socketpair` + paramiko 封包的固定收发开销；真机局域网或 frp 隧道的物理 RTT
> 会叠加在此之上。若真机仍偶发感到慢，可在同一台机器执行 `tools/perf/perf_ssh_typing_latency.py` 先测纯客户端回路，再对比
> 外网链路：本机脚本若 p95 `<2ms` 即说明客户端上行与渲染链路已经无阻塞。

---

## 九、追加：真机运行四类报错的根因修复与 InfoBar 策略（2026-12-27 深夜）

### 1. 用户真机运行反馈的 4 类报错拆解

用户在 `miniconda3\python.exe main.py` 下运行后贴出控制台报错，并询问「能否直接 try catch 出来然后弹 InfoBar」。结论：**不能一刀切 try/except 弹 InfoBar**——4 类报错成因和归属完全不同：

| # | 报错现象 | 真实根因 | 为什么不能用 try/except+InfoBar 糊过去 |
| --- | --- | --- | --- |
| 1 | `QTextEdit::contextMenuEvent` → `AttributeError: 'PySide6.QtCore.QPoint' object has no attribute 'toPoint'` | 本轮新增右键菜单里 `_block_and_index_at` 调了 `pos.toPoint()`，但右键 `QContextMenuEvent.pos()` 返回 `QPoint`（鼠标 `position()` 才返回 `QPointF`）——我们自己的 bug | 这是功能坏了（右击直接弹不出菜单），修代码即可恢复右键菜单；每次右击都弹错误 InfoBar 是骚扰 |
| 2 | `libshiboken: Internal C++ object (_HealthCheckWorker) already deleted` | `_health_worker` 经 `release_qthread` 在 finished 时 `deleteLater()`，原注释声称「finished 回调会置空引用」但实际没有任何地方清空 `self._health_worker`；C++ 对象销毁后 Python 属性仍指死包装器，下次切到 SFTP 页 `showEvent` → `_check_connection_health` 调 `.isRunning()` 即炸 | 生命周期竞态是代码 bug；切标签/关标签时异常还会嵌套进 Qt 事件分发器，触发后续那一长串几十层重复的 `Error calling Python override of QObject::eventFilter`（不是几十个独立 bug，是同一异常在嵌套事件循环里的层层重包装） |
| 3 | `Exception (client): Error reading SSH protocol banner [WinError 10038]` / `EOFError` 大段 traceback | 两处叠加：① `_BaseConnectWorker.abort()` 直接 `sock.close()` 裸关底层 socket，paramiko 读线程正在 `recv` 读 banner，Windows 下抛 WinError 10038；② 连不到目标时 `RETRYABLE_KEYWORDS` 含 `Error reading SSH protocol banner` 会最多重试 5 次（间隔 2s），每次 paramiko 内部线程都把 banner 失败按 ERROR 拆行打 traceback。这些异常在 paramiko 内部线程已被 `except` 捕获并经 `logging` 输出 | **我们的 try/except 根本接不住**（异常不逃出 paramiko 线程，是 logging 日志）；而且真正的连接失败 worker 已经发出 `error` 信号，外层再弹就是重复报错 |
| 4 | 几十层重复的 `Error calling Python override of QObject::eventFilter` | 第 2 项的 `_HealthCheckWorker` 异常在关标签 `removeTab` → 切标签 `showEvent` → qfluentwidgets 事件过滤器链里抛出，shiboken 在每一层嵌套 Python override 上各加一层包装打印 | 修好第 2 项源头，这一整串自动消失，无需也无处单独 try |

### 2. 修复与 InfoBar 策略（按用户诉求分层落地）

- **真 bug 直接根治**：
  - `windows/remote_session/ansi_terminal.py`：`_block_and_index_at` 兼容 `QPoint` 与 `QPointF`，右键菜单（含 URL「打开链接」子项）恢复正常。
  - `windows/remote_session/sftp_window.py`：`_health_worker` 在 `finished` 信号里用 `_clear_health_worker` 真正清空引用（先于保活回调注册）；`_check_connection_health`、`shutdown` 及 `_list_worker`/`_connect_worker`/`_transfer_workers`/`busy_state` 全部走 `qthread_running()`/`qobject_alive()` 安全判断与清理。
  - `windows/remote_session/ssh_terminal.py`：`_cleanup_connect_worker`/`_cleanup_shell_worker`/`_forensic_worker` 同样接入安全判断并补 `AttributeError` 断信号保护。
- **后台线程存活安全工具（`core/utils.py`）**：新增 `qobject_alive(obj)`（基于 `shiboken6.isValid`，纯 Python 测试替身返回 True）与 `qthread_running(w)`（C++ 已销毁返回 False 不抛 RuntimeError），纯鸭子类型、顶层零 Qt 导入。
- **paramiko banner 噪声治理（`workers/network_workers.py` + `core/utils.py`）**：
  - `abort()` 改为先 `transport.close()`（先停 packetizer 再关 socket，读线程走干净 EOF 分支不再报 WinError 10038），异常时才回退 `sock.close()`；已移交所有权（`_succeeded`）的连接保持不动。
  - 新增 `install_paramiko_console_filter()` 给 `paramiko.transport` logger 挂安静 Handler（纯 stdlib logging 实现，不触发 paramiko 导入，幂等）：只抑制「banner 读中断」异常行及其紧随的堆栈行，其余 paramiko 日志照常输出到 stderr；真实连接失败继续由 worker 的 `conn_logger`（含 host/port）记录完整信息。用户关标签主动取消时也不再刷失败 traceback。
- **InfoBar 按用户要求加上，但只加在用户需要感知的失败上、且防刷屏**：
  - **SSH 连接失败**（`ssh_terminal._on_connect_error`）和 **SFTP 连接失败**（`sftp_window._on_sftp_connect_error`）原先只在终端/状态栏写字不出弹窗，现补上 `show_info_bar(..., 'error', title='SSH 连接失败'/'SFTP 连接失败', duration=5000, key='ssh_conn_err_<id>'/'sftp_conn_err_<id>')`——借助 `core.utils.show_info_bar` 的 key 原地更新机制，同一面板反复失败也只更新右下角同一条，绝不叠一屏。
  - **后台健康采样不弹 InfoBar**：周期采样失败只把状态灯转红（tooltip「连接状态: 连接异常」），避免每几秒弹一次窗。内部编程异常不以 InfoBar 作为补丁掩盖，由测试和日志兜底。

### 3. 验证结果

- 新增 `tests/test_remote_lifecycle_guards.py`（11 个离线用例）：覆盖 `QContextMenuEvent(QPoint)` 右键弹菜单与 URL 子项、真实 `deleteLater` 后的死 C++ 包装器防护、`SFTP` 健康 worker 死引用恢复并自动清空、`SSH`/`SFTP` 各类 worker 清理存活保护、连接失败 InfoBar key 去重与真实 `show_info_bar` 同实例复用、健康失败不弹窗、paramiko banner Handler 压堆栈但保留其它日志、Handler 幂等、`abort` 优先 `transport.close` 与回退分支及已移交保护。
- 相关 8 个测试文件联跑：**128 passed，精确 `rc=0`**；新测试单跑 11 passed（1.12s）且 `config/`、`.db` 前后 mtime+SHA-256 **零变化**。
- 全量 `pytest tests/ -q`：**`2224 passed, 1 skipped, 2 failed`，精确 `rc=1` 干净退出，stderr 为空**；仅有的 2 个失败仍是已知 RSS 护栏（全量单进程高内存触发，单独运行 4/4 通过）。全量期间的 `config/misc.json` mtime 变化经进程核查为用户本机同时开着的真实 `main.py` 自己写入（`app_settings` 写前自动备份 `.bak`），非测试写入。

> 注意：用户在测试时正在运行的 `main.py` 进程是较早启动的，**不加载本节的代码改动**，需关闭并重新启动 `main.py` 后才能看到右键修复、无 `_HealthCheckWorker` 报错和连接失败 InfoBar 的效果。
> 本节改动已单独提交为 **`8173270 fix(remote): 修复终端右键异常、SFTP 健康线程死引用与连接失败提示`**（未 push）。


---

## 十、追加：SFTP 自动重连 5 次后断开、手动重连补齐（2026-12-27 深夜）

### 1. 现象与根因

用户反馈：「sftp 只能自动重连 5 次后断开，没有 ssh 中的手动重连」。

SFTP 代码里其实已有一个顶部重连条（`_reconnect_bar` 和「重新连接」按钮，样式与 SSH 相同），但实际存在三个体验缺口导致用户看不到或没法用手动重连：

1. **中途掉线只把指示灯涂红，不弹重连条**：`_check_connection_health` 每 5s 发现 `_transport` 失效时只调 `_set_health_indicator('red', ...)` 就 return，不更新状态文字、不弹 `_reconnect_bar`；`_on_health_check_result` 收到探测失败（`latency_ms < 0`）同理只涂红点。底部按钮栏原本只有「上传/下载/删除/新建目录/终端/Xftp」，没有任何重连按钮——用户不手动点目录触发 `_list_remote`，永远看不到手动重连按钮。
2. **手动点重连也会傻等内部 5 次退避**：`SFTPConnectWorker` 继承 `_BaseConnectWorker`，写死走 `RETRY_MAX=5`（`RETRY_DELAY=2s`，加上每次 10~15s 连接/banner 超时，手动点一下最坏等一分多钟才报错），且顶部重连条按钮点击后禁用为「重连中...」，期间用户无法打断。
3. 列目录遇到断线失败时只在底部状态栏写「列表失败」，不亮出重连条。

### 2. 修复内容（改动仅 2 个运行文件 + 1 个测试文件）

| 文件 | 改动 |
| --- | --- |
| `workers/network_workers.py` | `_BaseConnectWorker` 与 `SFTPConnectWorker` 新增可选 `max_retries=None`（默认 `None` 仍取全局 `RETRY_MAX`，原默认行为与报错文案完全不变）；显式传 `1` 时单次尝试立即返回结果、零退避等待 |
| `windows/remote_session/sftp_window.py` | ① 底部按钮行在 `Xftp` 后新增常驻 **`手动重连`** 按钮（`_btn_reconnect`，原有按钮位置不动，始终可点、可在后台自动重试期间随时打断重发）；② `_manual_reconnect()` 作为顶部「重新连接」和底部「手动重连」的统一入口：清理旧 transport 后走 `_connect_and_list(single_attempt=True)`（`max_retries=1`）；③ 健康轮询发现 transport 失效（且当前无连接 worker 在跑）自动显示顶部重连条并更新状态为「连接已断开」，探测失败（`latency_ms<0`）显示「连接异常，可手动重连」条（不弹 InfoBar）；④ 列目录因 transport 断线失败时也亮出重连条；⑤ 加 `_ever_connect_started` 防止开标签前 100ms 自动连接尚未发起时被 `showEvent` 误判掉线闪出重连条，建连进行中健康轮询不覆盖「重连中...」按钮状态 |
| `tests/test_remote_lifecycle_guards.py` | 新增 `TestSFTPManualReconnect` 5 个离线用例：单次 `max_retries=1` 不重试 / 默认仍按 `RETRY_MAX` 重试并带原文案；断线自动亮条且首次连接前不误弹、重连中不被健康轮询抢按钮；探测失败亮条不弹 InfoBar；底部按钮常亮可点与单次参数传递；按钮布局无重叠 |

### 3. 验证与界面效果

- 相关 7 个测试文件（`test_remote_lifecycle_guards`、`test_ssh_session_io`、`test_ssh_terminal_refactor`、`test_session_lifecycle`、`test_remote_cred_split`、`test_ansi_terminal_render`、`test_ssh_xshell_features`）联跑：**120 passed，精确 `rc=0`**（更早一次 5 文件联跑 81 passed 亦为 `rc=0`）。
- 全量 `pytest tests/ -q`：`2234 passed, 1 skipped, 3 failed`，真实退出码 **`rc=1` 干净退出，stderr 为空**；3 个失败中 2 个为既有 RSS 护栏，另 1 个 `test_nav_transition::test_main_inner_pivot_table_to_install_and_rapid` 单独跑实测 **PASS**（全量执行期间并行会话正在编辑 `table_page.py`/`main_window.py` 等文件导致的并发干扰，与本节改动无关）。
- 全仓 `check_refs.py --all` 报出的 2 处断链全部位于并行会话新放入的未跟踪文件 `docs` 目录下的重复副本 `overview.md`（该重复副本已于 2026-12-29 删除），本节新增图片与文档引用零断链；`api_doc_audit.py` 与 AGENTS 范围 `compileall -q tools design tests` 均 `rc=0`。
- 离屏真实字体截图验证（1100px 与 860px 两种宽度）：顶部重连条与底部「手动重连」按钮位置清晰，与右侧健康圆点、状态文字互不重叠（断言 `btn.right < health.left` 通过）。

![SFTP 断线手动重连界面](assets/06_sftp_manual_reconnect.png)

> 本节 SFTP 手动重连改动截至记录时**尚未 commit**（未 push），交由用户重开 `main.py` 真机验证后再决定提交。
