# docs/ 文档索引

> 新增文档请在**同一次提交内**补进本索引（分类 + 一句话摘要 + 状态）。
> 文档内引用仓库文件时，一律写从仓库根开始的正斜杠相对路径，
> 这样 `python tools/check_refs.py --all` 才能校验断链。
> 作业规范见根目录 [AGENTS.md](../AGENTS.md)。

状态图例：**规范** = 长期有效、必须遵守 ｜ **设计·已落地** = 方案已进代码，文档为权威说明
｜ **调研快照** = 某时点的调查结论，可能已过期，只作背景参考

---

## 0. 文档树（先读哪篇？）

```
docs/
├── README.md          ← 你在这里：索引 + 导读
│
│  ── 主干（长期维护，★）──
├── ARCHITECTURE.md    ★ 架构/目录/数据组织 —— 想懂项目怎么搭的，先读这篇
├── DEVELOPMENT.md     ★ 开发/测试/提交流程 —— 动手改代码前读
├── DEPLOYMENT.md      ★ 构建/发布/生产部署 —— 发版与上线操作手册
├── DESIGN.md          ★ 设计指南/令牌/UI 陷阱 —— 写界面前读
├── API.md             ★ 接口契约（类/函数/信号签名，api_doc_audit.py 审计）
├── CHANGELOG.md       ★ 版本演进记录（按阶段，newest 在上）
├── TODO.md            ★ 待办与未来计划（P0/P1/P2）
│
│  ── 专题（历史沉淀，按需查阅）──
├── 规范类             Qt内联引导说明.md / frp-065-api-reference.md /
│                      GPLv3依赖合规说明.md
├── 设计方案类         MySQL兜底降级设计.md / auto_update_research.md /
│                      架构评审与SQL代码优化方案.md / 售后面板UI改进方案.md /
│                      球桌管理与售后查询审查与修复2026-12-21.md /
│                      frp-source-integration.md / settings_panel_redesign/
├── 性能调查类         PERF_REVIEW.md / perf_scroll_investigation.md /
│                      售后面板性能调查报告2026-09-06.md / QSS使用审计与弃用评估.md /
│                      远程面板性能调查报告2026-09-24.md /
│                      管理面板性能调查报告2026-09-25.md /
│                      表格滚动延迟调查报告2026-09-25.md /
│                      大屏与超高DPI渲染性能调查报告2026-09-25.md /
│                      硬件加速方案调研报告2026-09-28.md /
│                      表格滚动位块搬移修复2026-10-06.md /
│                      自适应降级阈值与弹窗快照淡入2026-10-07.md /
│                      启动性能优化与数据层骨架屏2026-12-21.md
├── 外部接口类         xqzg接口清单.md / newbv_inventory_fields.md
├── 技术栈调研         WinUI3重构可行性调研2026-09-30.md
└── 图表              class-diagram.mermaid / sequence-diagram.mermaid
```

新人路径：`ARCHITECTURE.md` → `DEVELOPMENT.md` → `API.md`；
改界面前加读 `DESIGN.md`；发版前加读 `DEPLOYMENT.md` + `CHANGELOG.md`；
找「接下来做什么」看 `TODO.md`，找「之前做了什么」看 `CHANGELOG.md`。

---

## 一、主干文档（★ 长期维护）

| 文档 | 摘要 | 状态 |
| --- | --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | 分层依赖、目录职责、12 张表数据组织、配置域路由、双后端机制、Web/frp/打包架构 | 规范 |
| [DEVELOPMENT.md](DEVELOPMENT.md) | 解释器矩阵、日常开发、测试矩阵（单测/冒烟/真机/压测/E2E）、提交前检查、发版流程 | 规范 |
| [DEPLOYMENT.md](DEPLOYMENT.md) | 生产环境一览、桌面端分发、Web v1/v2 并行部署、自动更新发布、回滚 | 规范 |
| [DESIGN.md](DESIGN.md) | Fluent 设计语言、设计令牌、主题/QSS 规则、组件选型、布局模式、UI 陷阱清单 | 规范 |
| [API.md](API.md) | 全项目公开接口契约，含设备收款双窗口、分月归属和快照保护、售后面板 Web API 与配置键路由 | 规范（用 `tools/api_doc_audit.py` 审计一致性） |
| [CHANGELOG.md](CHANGELOG.md) | 按阶段记录项目演进（3.9 → 3.13），条目注明落点文件/文档 | 长期追加 |
| [TODO.md](TODO.md) | P0/P1/P2 待办：桌面端、Web 端、文档治理、跨项目备忘 | 长期更新 |

## 二、规范与契约（改动代码前必读）

| 文档 | 摘要 | 状态 |
| --- | --- | --- |
| [Qt内联引导说明.md](Qt内联引导说明.md) | conda base 激活态下为什么必须在 `import PySide6` 前执行内联引导、标准写法、哪些入口已内置 | 规范 |
| [frp-065-api-reference.md](frp-065-api-reference.md) | frp 0.65 管理 API 完整参考手册：frps 六端点 + frpc 六端点 + 鉴权 + 版本墙（0.67/0.68/0.70）+ autowork 端点使用矩阵 | 规范（对照 v0.65.0 tag 源码核验；autowork 远程线改 API 用法前必读） |
| [GPLv3依赖合规说明.md](GPLv3依赖合规说明.md) | qfluentwidgets 带来的 GPL 传染怎么处置：义务由 conveying 而非商用触发、三个分发面逐一判定、已落地的声明清单（`LICENSE`/`NOTICE`/`licenses/`）与后续改动的硬约束 | 规范（改 `requirements.txt` 或新增随包资产前必读） |

## 三、架构与设计方案

| 文档 | 摘要 | 状态 |
| --- | --- | --- |
| [MySQL兜底降级设计.md](MySQL兜底降级设计.md) | MySQL 为唯一主库，不可用时自动透明回退本地 SQLite，恢复后按 LWW 自动合并增量 | 设计·已落地（`database/backend.py`、`fallback_backup.py`、`merge_back.py`） |
| [auto_update_research.md](auto_update_research.md) | 程序内「检查更新 → 下载 → 替换重启」全链路调研，选定方案 A（整包 zip + 独立 updater 脚本 + nginx 静态分发）；§8 附「更新后路径/数据库/接口账号密码丢失」根因核查与 P0 防丢加固落地记录 | 设计·已落地（`core/updater.py`、`tools/deploy/publish_update.py`、`tools/update_sim/`）；§8 P0 防丢加固已实施并验证 |
| [架构评审与SQL代码优化方案.md](架构评审与SQL代码优化方案.md) | 代码拆分/合并需求评审 + SQL 代码专项优化（双后端方言、镜像推送下线等） | 设计·已落地（T01-T05 全过 QA，见文档第 10 节） |
| [球桌管理与售后查询审查与修复2026-12-21.md](球桌管理与售后查询审查与修复2026-12-21.md) | 球桌管理/售后搜索查询链路专项审查（条件/分页排序/性能/边界/错误处理/可维护性）+ P1 三项与 P2 九项修复记录：安装清单 O(N²)→预聚合 JOIN（101→1.2ms）、Web 统计口径对齐、搜索掩盖合并、分页 clamp + unpaged 导出通道、LIKE 字面量、pymysql % 转义等；含回归证据与生产挂账 | 审查快照 + P1/P2 已落地（2026-12-21，回归见 `tests/test_query_hardening_p2.py`、`tests/test_web_records_stats.py`） |
| [启动性能优化与数据层骨架屏2026-12-21.md](启动性能优化与数据层骨架屏2026-12-21.md) | 启动慢专项：到窗口可见 6.9→4.9s、首反馈 ~1.0s→0.075s（paramiko/version 懒加载 + 9 Hub 懒构建 + 闪屏提前 + 日历预热延迟）；数据层骨架屏 `windows/table_skeleton.py`（查询在途灰行、延迟 150ms、零 cellWidget、不盖旧数据）接入球桌/设备/售后记录三页；含 offscreen 打点证据与全量回归归因 | 已落地（2026-12-21，回归见 `tests/test_startup_lazy.py`、`tests/test_table_skeleton.py`；真机复测待做） |
| [售后期记录页分层改造与UI组织评审2026-10-18.md](售后期记录页分层改造与UI组织评审2026-10-18.md) | 回应「为什么没有 .ui」：核查生成链已断、qfw 下 .ui 不适用；并记录 records 页 P0 补测试 + P1 拆四层（query_state/table_adapter/controller/page）+ P2-1 跨页排序下沉与行 id 锚 + P2-2 纯逻辑 32 例的试点、行为保持清单、验证证据与遗留项 | 设计·已落地（P0/P1/P2-1/P2-2，2026-10-18） |
| [架构重构清单2026-10-18.md](架构重构清单2026-10-18.md) | 后续重构的执行清单：已完成项、P0/P1/P2 顺序、UIMixin 子 mixin 的边界与验收门禁；含审计修正、死代码清单与 qfw 测试环境说明 | 执行中（2026-11-30：重排为 1–5，第 1–4 项代码已改、全量待跑，第 5 项待定） |
| [架构重构清单复评2026-11-28.md](架构重构清单复评2026-11-28.md) | 对 10-18 重构清单的复评：按当前仓库数据逐项复核前提，补三类缺口（反向依赖、兜底库不迁移缺陷、基线与测试环境固化），给出调整后的顺序 | 已采纳（2026-11-30 重排为 1–5） |
| [售后面板UI改进方案.md](售后面板UI改进方案.md) | 售后面板 UI 分层改进方案，前置依赖 `core/design_tokens.py`、`core/theme_qss.py` | 设计·大部落地（09 月拆包重构随附；剩余 P2 视觉微调见文档头部核对块） |
| [frp-source-integration.md](frp-source-integration.md) | frp Go 源码接入调研 + 落地记录（附录 E~G：二期 P0/P1、frps 概览卡、开机静默预连与预热打洞） | 调研快照 + 设计·已落地（附录） |
| [settings_panel_redesign/统一设置面板重构设计.md](settings_panel_redesign/统一设置面板重构设计.md) | 统一设置面板重构设计，配图在 `settings_panel_redesign/assets/` | 设计·已落地（实际形态为 SegmentedWidget 7 段，见文档头部核对块；字段映射仍权威） |
| [终端全屏应用渲染修复.md](终端全屏应用渲染修复.md) | SSH 终端里 nano/vim/less/top 全屏界面错乱的根因（CSI 行定位序列被丢弃、`\E(B` 漏字、无固定网格）与修复设计：`core/vt_screen.py` 屏幕模型分层、网格↔PTY 尺寸契约、宽字符、输入侧模式；含"序列→行为"对照表与已知边界 | 设计·已落地（2026-10-05，回归见 `tests/test_vt_screen.py`、`tests/test_ansi_terminal_render.py`、`tools/smoke/smoke_ansi_terminal_tui.py`） |
| [ssh_xshell_experience/SSH面板对标Xshell手感优化2026-12-27.md](ssh_xshell_experience/SSH面板对标Xshell手感优化2026-12-27.md) | 借鉴 Conduit/SSLTool/xshell-like（MIT，许可证已入库）把 SSH 面板做到 Xshell 手感：ShortcutOverride 防主窗口 Space/P/Ctrl+L 抢键、Overlay 光标、Ctrl+F 回滚搜索、URL 点击、词/行选择、缩放与 4 套配色、编码切换与 GBK 解码、快捷命令与广播、断线自动重连、F11 沉浸全屏；附打字 0.5–1s 延迟根因（空管 recv 阻塞 0.5s 饿死键盘上行，p50 320ms→24.6ms）与增量渲染残影/错位/重入 bug、`0xC0000409` 相机 `_SerialCaller` 泄漏崩溃根因修复、实测性能与真机验收清单，配图在 `ssh_xshell_experience/assets/` | 设计·已落地（2026-12-27，回归见 `tests/test_ssh_session_io.py`、`tests/test_ssh_xshell_features.py`、`tests/test_ansi_terminal_render.py`、`tests/test_dahua_camera_ui.py`、基准 `tools/perf/perf_ssh_typing_latency.py`） |
| [远程会话凭据与传输可靠性.md](远程会话凭据与传输可靠性.md) | 远程会话（SFTP/SSH）三项加固：凭据**来源**显式化与「仅本次运行」策略（`core/credentials.py`）、未完成传输队列落盘 + 两侧大小校验（`core/transfer_queue.py` / `core/transfer_verify.py`）、终端 OSC 7 远端工作目录与 SFTP↔终端互跳；含共享 Transport 测量与后续落地口径（30 任务共享复用收敛为 1 次认证） | 设计·已落地（2026-10-06；共享 Transport 于 2026-12-26 落地，回归见 `tests/test_credentials.py`、`tests/test_transfer_queue.py`、`tests/test_transfer_verify.py`、`tools/smoke/smoke_remote_ssh_creds.py`） |
| [大华相机工具集成调研2026-10-06.md](大华相机工具集成调研2026-10-06.md) | Desktop/Bin 大华 Demo 工具包能力盘点 + autowork 集成方式调研：推荐官方 Python NetSDK wheel 内嵌 + 工具页第 5 子页；登录/取流通路已实测（隧道 4236/4238），P0=搜索/初始化/抓图 | 调研快照（待实施） |
| [相机编码设置真机接口实测2026-11-06.md](相机编码设置真机接口实测2026-11-06.md) | DH-IPC-HAC9488XY-HY @4238 逐字段实测能力矩阵：1100/1306/1309 可写、VideoColor·VideoInOptions·Lighting·音量"接受但不落库"、辅码流分辨率与 9601 旋转被拒(err 21)、1312 不支持；据此修好 core 层节流下沉、错误归类、JSON 载荷字节长度、通道参数、生效行取色与页面写后校验 | 调研报告 + 已落地（编码设置页字段口径唯一依据） |
| [MySQL访问frp隧道实施方案2026-11-06.md](MySQL访问frp隧道实施方案2026-11-06.md) | 解决「服务器端 IP 白名单导致换网络无法连 MySQL」：客户端常驻 stcp visitor（127.0.0.1:33007）经 frps 中转访问生产 MySQL，3306 彻底退出公网；含 frps 加固、客户端 5 处代码 scope、三批执行与回滚 | 设计·待实施（混合路线批 A/B/C） |
| [MySQL同步API化立项2026-11-06.md](MySQL同步API化立项2026-11-06.md) | MySQL 同步 API 化终态路线：六步三里程碑（契约→试点→收口），9 条语义契约清单（UpsertKd 铁律、LWW、sync_meta 水位、清库入口等必须逐条保留），过渡期由 frp 隧道先行 | 立项·待启动 |
| [跑视频面板重构前置分析2026-12-28.md](跑视频面板重构前置分析2026-12-28.md) | 跑视频面板重构动手前盘点：全功能/依赖/接口/状态流转、死代码与复制残留分级、10 个实测 Bug（软删计入指标卡、主窗口提交后列表不刷新、窄屏裁切、候选 worker 销毁后回调等）、与售后重复率、四态/动效/token/拆分方案、公开接口兼容清单与 Q1–Q13 待确认项（第 9 节附用户视觉拍板记录） | 调研快照·视觉方案已拍板（2026-12-28） |
| [跑视频面板重构改动说明2026-12-28.md](跑视频面板重构改动说明2026-12-28.md) | 跑视频面板四步重构交付说明：改了什么/为什么、三条红线核对与已确认外部变更清单、10 个 Bug 修复与 3 个顺带发现的售后隐患（未越红线改）、动效与系统减少动态效果守卫、代码量 AST 精确拆解、风险与非破坏回滚脚本、验收清单与回归证据 | 已实施·待用户复核验收口径（2026-12-28） |
| [AutoWork新界面视觉风格提案2026-12-28.md](AutoWork新界面视觉风格提案2026-12-28.md) | 整体界面视觉风格提案「清川视觉方案」：中性灰表面配青蓝品牌点睛的色板与对比度核验、与 `UI_V2`/`NEUTRAL` 契约兼容性、双主题参数与导航/工作台/批量条交互修正、多阶段勘误统一口径；配套 HTML 样机在 `design/autowork_qingchuan_style_v1.html` | 设计提案·待用户拍板（未改业务代码/QSS） |

## 四、性能调查

| 文档 | 摘要 | 状态 |
| --- | --- | --- |
| [PERF_REVIEW.md](PERF_REVIEW.md) | `database/` `workers/` `windows/` 热点路径审查；问题集中在 MySQL 模式「每次调用都付出固定开销」 | 调研快照 |
| [perf_scroll_investigation.md](perf_scroll_investigation.md) | 全项目表格与滚动列表的系统性调研，结论全部基于实测，可用 `tools/perf/scroll_profile.py` 复跑 | 调研快照（2026-09-07） |
| [售后面板性能调查报告2026-09-06.md](售后面板性能调查报告2026-09-06.md) | 售后面板（记录页/统计弹窗/pygwalker）性能专项，只调研不改业务代码 | 调研快照（S1/S3/S4 已落地，见 `tests/test_aftersale_perf_opt.py`） |
| [QSS使用审计与弃用评估.md](QSS使用审计与弃用评估.md) | QSS 使用面审计与弃用评估（环境基线 PySide6 6.11.2 + qfluentwidgets 1.11.3） | 调研快照（2026-09-07；结论已吸收进 [DESIGN.md](DESIGN.md) §3） |
| [远程面板性能调查报告2026-09-24.md](远程面板性能调查报告2026-09-24.md) | 远程面板（四视图表格滚动 / 按钮反馈链路 / open_session 全链路）性能专项；harness 可复跑（`tools/perf/perf_remote_*.py`，已同步优化后口径） | 调研快照 + P0/P1/P2 已落地（2026-09-24，见报告头部核对块） |
| [管理面板性能调查报告2026-09-25.md](管理面板性能调查报告2026-09-25.md) | 运维管理面板（构造/懒构建/填充/查询/定时刷新）专项 + 售后面板落地收益复测；harness 可复跑（`tools/perf/perf_management_panel.py`、`tools/perf/perf_aftersale_residual.py`）；增量方案 N1~N4 已实施（见报告 §七） | 调研快照 + N1~N4 已落地（2026-09-25） |
| [表格滚动延迟调查报告2026-09-25.md](表格滚动延迟调查报告2026-09-25.md) | 售后「记录与统计」与球桌管理表滚动 150~300ms 延迟根因（性能全关 = 回退 2× 慢的 qfw 默认委托 × CJK 字体 × DPI 光栅放大）；文本层绘制缓存实测地板 -84%；harness `tools/perf/perf_scroll_latency.py` 支持 `--scale` 模拟真机 DPI；二·补充节：可见列数扫描（`--cols`）复现「列多更卡」 | 调研快照 + S2 文本层缓存已落地（2026-09-25）；**S5 整格缓存已落地**（2026-09-26，`core/lean_table_delegate.py`，35 例像素等价回归 + 全列实测 -44~-59%，勾选格 ±1 预乘微差已证明并容差化，见报告 §三 S5） |
| [大屏与超高DPI渲染性能调查报告2026-09-25.md](大屏与超高DPI渲染性能调查报告2026-09-25.md) | 三台真机（27寸/14寸/55寸外接）卡顿与「未响应」根因：四条逐帧整窗渲染路径（弹窗 opacity/页面切换/菜单 setMask/亚克力模糊）成本 ≈ 线性于物理像素数，场景 C 为事件泵饥饿非死锁；harness `tools/perf/perf_popup_dpi.py`（新增）+ `perf_scroll_latency.py --win`；P0 三项（阈值自动降级）+ P1 四项（卡片级弹窗淡入 / dpi 叠加告警 / 菜单 FADE_IN 映射 / 大屏性能模式开关）已实施，P2-2 取消、P2-1 缓期（见 §五） | 调研快照 + P0/P1 已落地（2026-09-25，`tests/test_perf_dpi_degrade.py` 17 例 + `test_perf_dpi_p1.py` 10 例；阈值与弹窗降级路径已由 [自适应降级阈值与弹窗快照淡入2026-10-07.md](自适应降级阈值与弹窗快照淡入2026-10-07.md) 接管） |
| [硬件加速方案调研报告2026-09-28.md](硬件加速方案调研报告2026-09-28.md) | 是否引入 GPU 硬件加速的决策依据：现状为 Qt Widgets raster（全仓零 GL 设置）；Qt 6 已移除 ANGLE，QWidget 系只剩 OpenGL proper 一条路；Intel/NVIDIA/AMD 驱动矩阵 + RDP 与 Mica  backdrop 两大风险场景；结论是表格热点（delegate 逐格绘制 × CJK 字体光栅化）在 GL 视口下仍在 CPU，收益有限 | 调研快照 + 勘误补充（2026-09-29，修订 dist 实测/GL 机制/引用出处等五处，见报告 §七；未改代码；P0 维持 raster，P1 试点条件与 P2 兜底观测见 §四） |

| [表格滚动位块搬移修复2026-10-06.md](表格滚动位块搬移修复2026-10-06.md) | 表格滚动为什么每步都整视口重绘：qfw 给表格挂 QSS 使 `WA_OpaquePaintEvent` 被置 False（阻断 A）+ 库自绘悬浮滚动条作为表格子控件压住 viewport（阻断 B），两条各自都足以让 Qt 放弃 `QWidget::scroll()` 位块搬移；****第二轮已按「viewport 真正不透明」形态落地**：先取「表格背后的实底颜色」（**抓屏幕真实像素**：四边各 1×1，至少两点一致才采信；渲染父级只能拿到 palette 色，真机上暗色主题会填成纯黑、浅色填成灰白），每次绘制前填满暴露区域，取不到颜色则不开启；实测绘制面积 1,173,120 → 1,547 px²/步（1/758）、每步 10.0 → 1.03 ms；`tools/perf/perf_scroll_latency.py --truth [--blit on\|off]` 可 A/B | 设计·已落地（2026-10-06 第二轮；两轮真机反馈各自补齐一处：第一版只设 `WA_OpaquePaintEvent` 不画底 → 整片叠影；第二轮画底但取色源错（渲染父级）→ 底色变纯黑/灰白；现为「屏幕取色 + 画满 viewport + 失败安全 + 主题重标定」；验收改为**像素等价**，`tests/test_table_blit_patch.py` 10 例含反证与取色可信度；开关 perf 域 `perf_table_scroll_blit_v2` 原默认开（2026-12-26 起已改为默认关闭，见 [多列表格滚动性能定位与修复2026-12-26.md](多列表格滚动性能定位与修复2026-12-26.md)），UI 可即时开关） |

| [多列表格滚动性能定位与修复2026-12-26.md](多列表格滚动性能定位与修复2026-12-26.md) | 表格列多上下滚动延迟/低帧率专项：审查既有优化（位块搬移 blit 默认关、只读委托绕过轻量委托与全局开关顶掉只读保护隐患、缓存键含行号冗余等）；最大根因为 qfw `LINEAR` 平滑每次滚轮重启 `smoothMoveTimer` 导致高频输入定时器饿死（手势期 0 位移，松手后冲上万像素）与非售后平滑未接时间驱动控制器；修复后含 i5-8700 / i3-8100 单核吞吐争用模拟（49.5% / 33.7%）三档 A/B、harness `tools/perf/perf_multicol_scroll.py` | 已落地（2026-12-26，`tests/test_multicol_scroll_perf.py` 14 例 + 相关套件 102 例全过；全量 2139 passed，2 个压测 RSS 护栏顺序依赖项单独跑通过） |

| [SSH会话与终端性能优化重构2026-12-26.md](SSH会话与终端性能优化重构2026-12-26.md) | paramiko session 组件精简与 SSH 界面性能/结构重构：VT 分块解析 + 每行独立 QTextBlock 增量渲染（满回滚滚动帧中位 63.0→12.3ms、TUI 局部编辑 ~0.08ms、64KB 解析 47→8ms）、`SSHShellSession` 后台队列收发/单飞合并/流控、`SessionLogRecorder` 后台写盘、SFTP 共享 Transport+独立 channel（30 任务 30→1 次认证）、修复 Transport socket 超时篡改与保活死逻辑、消除双会话窗口并统一双向跳转；含同进程 A/B、模糊差分与全量回归归因 | 设计·已落地（2026-12-26，新增 `tests/test_ssh_session_io.py`、`tests/test_ssh_terminal_refactor.py` 共 31 例；基准 `tools/perf/perf_ssh_terminal.py`） |

| [导航与子页切换过渡优化2026-12-24.md](导航与子页切换过渡优化2026-12-24.md) | 一级导航与二级 Pivot 共用 `core/nav_transition.py`（150ms/18px、快切 140ms 合并直切、零位置残留、单持久动画）；懒 Hub 改「立即切骨架 + 60ms 合并构建 + 划走跳过」+ 后台纯模块预热；跨模块跳子页原子内页先落位；含 qfw CalendarView 7.3 万 item 预热热点披露、legacy 前后对比冒烟与全量 A/B 零新增破坏证据 | 设计·已落地（2026-12-24，`tests/test_nav_transition.py` 15 例 + `tools/smoke/smoke_nav_transition.py`） |
| [工作留痕重构与功能扩展2027-01-01.md](工作留痕重构与功能扩展2027-01-01.md) | 工作留痕模块重构与四项功能扩展、思维导图画布交互升级：番茄钟（状态机 + 六页签注册 + 自动写入留痕）、记录回收站（恢复/彻底删除/清空）、常用模板与复制为新记录、周目标与进度条；同步修复默认状态/项目、停用候选过滤、保存失败与跨线程回调、定位清筛选、跨页数据刷新、导图折叠键、分类删除、重名拦截、快捷键、深色主题弹窗等 16 项界面与交互问题；附许可合规记录（原创实现，概念参考 Super Productivity MIT）、177 项离屏冒烟与性能基线 | 已落地（2027-01-01，`tests/test_worklog_features.py`、`tools/smoke/smoke_worklog_hub.py`、`tools/perf/perf_worklog_bench.py`） |
| [思维导图画布交互调研与开源许可记录2027-01-01.md](思维导图画布交互调研与开源许可记录2027-01-01.md) | 思维导图画布交互调研：核对 mind-elixir / simple-mind-map / jsMind / Freeplane / FreeMind / XMind / MindForge / NodeNote / actiondraw 的交互与许可证事实（MIT/BSD-3/GPL-2.0/专有/MPL-2.0），记录未复制第三方源码的合规结论与本次画布能力/性能基线 | 调研记录（2027-01-01） |

| [自适应降级阈值与弹窗快照淡入2026-10-07.md](自适应降级阈值与弹窗快照淡入2026-10-07.md) | 2026-09-25 DPI 报告的收尾四项：**降级阈值不再写死 600 万**（改按本机半透明合成速率标定，`limit = clamp(600万 × clamp(0.298/rate, 0.25, 4.0), 120万, 2400万)`，基准机仍 600 万零回归；显式配置 > 自适应 > 静态默认）、**超阈值弹窗由「直显」改为「快照淡入」**（构建期隐遮罩显卡片、只带 `DrawChildren`、中心 alpha<250 即拒绝；`_SnapshotOverlay` 用 painter opacity 自绘、**自身不挂任何 QGraphicsEffect**；实测 overlay 每帧 0.08/0.91/0.24ms@1.0/1.5/2.0，像素平均通道差 ≤0.35；失败一律回退直显）、`TableBase` 包装重复赋值清理、位块搬移**可观测性**（applied/no_bg/hidden/off 四态 + 只在转移时写日志 + `table_blit_status_text()`，两个 UI 入口）；含「对话框自身带 effect 时 render/grab 丢全部子控件」与「`QRegion` 属 QtGui 不属 QtCore（导错会被 except 吞掉 → 快照静默失效）」两条踩坑记录 | 设计·已落地（2026-10-07，`tests/test_perf_auto_degrade.py` 14 例 + `tests/test_perf_dialog_snapshot.py` 17 例 + `test_table_blit_patch.py` 扩到 15 例 + `test_perf_dpi_degrade.py` 改写超阈值用例；同时回改 2026-09-25 报告 §4.1/P0-1/P1-1/P2-1 口径） |

## 五、外部系统接口与字段

| 文档 | 摘要 | 状态 |
| --- | --- | --- |
| [xqzg接口清单.md](xqzg接口清单.md) | `xqzg.newbv.cn` API 清单，来源为 OpenAPI schema + 前端 JS 提取 + 逐端点验证；探测脚本在 `tools/probe/` | 调研快照（2026-09-20） |
| [newbv_inventory_fields.md](newbv_inventory_fields.md) | newbv 运营后台「仓库管理 → 库存查询」字段抓取记录（Struts2 + ExtJS 3 老架构） | 调研快照 |
| [售后群消息归档可行性评估2026-10-05.md](售后群消息归档可行性评估2026-10-05.md) | 微信/企业微信售后群消息自动归档需求评估：企微会话存档（5 天窗口、edition≥2、公钥前置）为唯一合规主干，个人微信自动化路线否决（2025-04 Hook 实测封号数据），A 主干 + C 人工导出兜底 + D 机器人通知出口；含分层设计、风险登记与待拍板决策点 | 调研快照（2026-10-05） |
| [企微RPA采集工具调研2026-10-06.md](企微RPA采集工具调研2026-10-06.md) | 上面归档需求里"没有超管权限"那条缺口的候选填法：GitHub 开源（实为闭源二进制）RPA 工具 `rpa_wxcom_chat` 的可行性判定 —— 仓库**零源码**、PyInstaller+pywinauto+OCR(PP-OCRv4) 客户端自动化、**确实不需要管理员权限**，但授权绑机器且需联网、采集数据 EC1 加密明文导出要 Pro（归档可读性锁在作者授权服务器）、被企微官方公告点名"机器人流程自动化"属外挂、独占桌面；结论：只可作一次性补历史适配器（`source="rpa"`），不可作长期归档主干 | 调研快照（2026-10-06；未运行该程序、未联网激活） |
| [企微售后群消息归档-剪贴板采集器设计与落地2026-10-06.md](企微售后群消息归档-剪贴板采集器设计与落地2026-10-06.md) | 上面那份可行性评估里「没有超管权限 ⇒ 自动化消息入口为 0」的实际填法：**纯输入事件 + 剪贴板**的客户端采集器（拖选 → 按住左键 + PageUp + 微移鼠标 → Ctrl+C，**不用 OCR**、不注入进程、不读企微数据库），真机采全售后群历史 **35 条**（2026-08-10 ~ 2026-10-05，8 批次无漏采）；含 `win_api/wecom_clip_driver.py`（输入驱动）+ `core/wecom_clip.py`（解析器与入库管线）+ `database/chat_archive_{messages,tags,cursor}` 三张归档表 + 真机冒烟 CLI `tools/smoke/smoke_wecom_clip_collect.py`；88 项测试通过；含局限（图片/文件只有占位符）、两条既有缺陷（MySQL 模式下 SQLite 兜底库永不建表 / merge_back 不含归档表）与合规边界（内部自用可行、对外分发即「提供外挂服务」） | 设计·已落地（2026-10-06；真实入库 35 条待拍板，见文档 §九） |

## 五之二、技术栈调研

| 文档 | 摘要 | 状态 |
| --- | --- | --- |
| [WinUI3重构可行性调研2026-09-30.md](WinUI3重构可行性调研2026-09-30.md) | 「项目用 WinUI 3 重构的可能性与技术架构」专项：实测 115 文件/5.45 万行规模、44 个测试文件、已作废的渲染层性能资产清单；WinUI 3 生态查证（SDK 2.4 stable 2026-08、DataGrid 无第一方且 WCT 已归档、商业控件厂商撤退、unpackaged 限制）；逐层映射难度表、路线对比（维持/WPF/WinUI 3/Avalonia）、成本 3~6 个月与 P0~P2 风险登记、五阶段路径（阶段 0 UI 解耦为无悔投入）；含本机工具链阻塞实测（只有 .NET 8 运行时无 SDK） | 调研快照（2026-09-30；建议 6 个月后复核生态部分再据以决策） |

## 五之三、测试治理

| 文档 | 摘要 | 状态 |
| --- | --- | --- |
| [测试用例整理与精简方案2027-01-01.md](测试用例整理与精简方案2027-01-01.md) | 全仓 194 文件/3023 用例的审计与精简清单：16 个功能域归类、89 组合并（461→104）、2 个整文件删除（10 例）、485 例待确认（设备收款并行改动+规范守卫）；含保留原则、风险项与分 5 批执行/验证方案；逐用例清单见同名 CSV | 调研快照（2027-01-01；已执行批次 1–4：删 2 文件/合并 89 组，收集 3025→2658，详见文末 §10 执行记录） |

## 六、图表

| 文件 | 摘要 |
| --- | --- |
| [class-diagram.mermaid](class-diagram.mermaid) | 数据层 + Worker 层类关系图（Mermaid 源码；`<<module>>` 标注实为模块级函数集合） |
| [sequence-diagram.mermaid](sequence-diagram.mermaid) | 双后端数据流时序图：拉取保存 / 降级兜底 / LWW 合并 / 周备份 / 保留清理 / 直读旁路 |

> 两图已于 2026-09-23 对齐当前代码（镜像推送下线、`schema.py` 单一来源、
> `sqlite_io` 实际引用、周备份与清理触发时序）。改动数据层结构后请同步刷新，
> 接口级细节仍以 [ARCHITECTURE.md](ARCHITECTURE.md) 与 [API.md](API.md) 为准。

---

## 已归档 / 已删除

- `overview.md`（**仓库根目录**，2026-09-06「界面修复五项」总览 + 当晚二轮反馈）——
  内容整体过期（指向已不存在的 smoke 脚本，AGENTS.md §7 债务表 + check_refs
  `KNOWN_STALE` 均已登记）。该文件**已入库**，按 AGENTS.md §3.2 不由 agent 删除；
  本次整理已把其历史性结论承接进 [CHANGELOG.md](CHANGELOG.md) 3.12 节，
  **建议 `git mv` 归档后从根目录移除**（待用户拍板，见 [TODO.md](TODO.md) §3）。
- `项目文件整理清单.md`（2026-09-21 只读盘点稿，已从本目录删除）— 2026-09-22
  四目录整合落地后失效，结论已并入根目录 `AGENTS.md` 与 `README.md`「项目结构」。
- 历史上被 `.gitignore` 误命中的文档（`MySQL双后端边界分析.md`、`测试规划.md`、
  `代码审查标准与流程.md`、`售后面板Web化部署.md` 等）已从工作区移除，
  对应的僵尸 ignore 规则也已清理；其中测试/部署主题已由
  [DEVELOPMENT.md](DEVELOPMENT.md) 与 [DEPLOYMENT.md](DEPLOYMENT.md) 重新覆盖。
