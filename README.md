# AutoWork

基于 PySide6 + qfluentwidgets 开发的台球追踪业务工具集，用于台球追踪视频播放控制、日志管理、数据记录、运维管理、售后登记与统计及 P2P 远程文件传输；配套**售后面板 Web 端**（FastAPI 后端 + Vue 前端 v1/v2 双版本并行部署），与桌面端共用同一 MySQL 数据源。

桌面主窗口使用 FluentWindow。左侧导航包括工作台、运维管理、组件画廊、设备收款、售后、跑视频、远程、相机（可用时）、工具和工作留痕，底部为设置和关于。工作台按会话列表、设备、日志文件、日志输出分四列，列间可拖动。各业务模块使用 Pivot 二级导航，支持弹出面板。

## 文档导航

```
AGENTS.md              作业规范（硬约束：目录边界/命名/禁改清单/验证基线）
README.md              ← 你在这里：项目门面、功能、配置、快速开始
docs/README.md         文档索引 + 导读（「先读哪篇」）
docs/ARCHITECTURE.md   架构、目录结构、数据组织（分层依赖/主表与辅助表清单/双后端/配置域）
docs/DEVELOPMENT.md    开发、测试与发布流程（解释器矩阵/测试矩阵/提交前检查）
docs/DEPLOYMENT.md     构建、分发与生产部署（桌面端/Web v1+v2/自动更新/回滚）
docs/DESIGN.md         设计指南、组件与视觉规范（设计令牌/QSS/组件选型/UI 陷阱）
docs/API.md            接口契约（桌面端各层类/函数/信号 + Web API + 配置键路由）
docs/CHANGELOG.md      版本演进记录（按阶段，newest 在上）
docs/TODO.md           待办与未来计划（P0/P1/P2）
design/README.md       设计资产索引（HTML 设计稿/logo v4 定稿/生成器/入库截图）
tools/stress_test/README.md   压测套件说明
```

推荐阅读路径：新人 `docs/ARCHITECTURE.md` → `docs/DEVELOPMENT.md` → `docs/API.md`；
改界面加读 `docs/DESIGN.md`；发版加读 `docs/DEPLOYMENT.md` + `docs/CHANGELOG.md`。

## 功能特性

### 核心业务
- **视频帧控制**：支持"帧前"/"帧后"/"自定义"三种模式，精确控制视频播放起始帧
- **三端联动**：一键启动/关闭识别端 + 后端 + 前端（自动切换分辨率，关闭后恢复）
- **日志管理**：三列联动（设备 → 日志文件 → 日志内容），按日期筛选，关键词高亮
- **进程管理**：启动/终止/挂起/恢复 SnookerTracking 程序
- **detect.json 解码**：自动调用 AES 解码工具生成 detect.json

### 工具页（左侧导航「工具」，Pivot 六工作区）
- **单杆视频**（收编 single_json 项目）：选择日志文件自动识别场次信息——`session_date` 从文件名自动解析（如 `20260810_230635.log` → `20260810`），`session_code` 自动生成（`日期_21位随机串`，与球桌接口 code 同格式）；参数卡右侧带**日志预览**面板（大小·行数/悬停完整路径/256KB 截断提示/随选择联动），参数区与「运行输出」终端间可上下拖动分隔；后台 Worker 生成带计分水印的单杆视频（PIL 在比分条模板上画文字/头像按 alpha 叠帧；选手0 用原图，选手1 用镜像图且品牌图形还原防翻反）
- **上传清单**：复选框表格勾选待上传文件（表头浮全选框），打包 zip 后经 SFTP 上传到服务器，仅清理已传文件；「删除所选」带二次确认与路径越界防护
- **视频/日志批量整理**：按 Excel 署名筛选，批量归类视频/日志/配置文件（NewLog），完成后可一键打包上传
- **端口占用**：真实监听指定端口模拟服务占用（TCP `netstat -ano` 可见 LISTENING / UDP bind），用于测试端口冲突/验证服务检测逻辑
- **视频修复**：录制掉电截断（mp4 的 moov 索引没写出来）的文件，借同机同参数的正常文件补 VOL 配置头，按 GOP 边界裁剪后 ffmpeg 流拷贝无损重封装；不转码，原文件全程只读
- **画质提升**：纯 ffmpeg 滤镜链（去噪→放大→锐化→色彩→补帧→编码），五子页工作台可再单独弹出，带 ffmpeg 环境检测与 VMAF/PSNR/SSIM 客观评分

> 菜单栏「工具」及各入口已统一改为跳转工具页对应工作区；工具页/远程页另可通过 `HubPopoutWindow` 弹出为独立窗口使用。

### 运维管理页（左侧导航「运维管理」，Pivot 多工作区；原运维面板降层嵌入）
- **球桌管理**：对接 billiard listext 接口（`xqzg.newbv.cn:15082`，2026-12-21 由 wechat2-billiard 迁入），表格/搜索/分页/列筛选/右键复制/手动添加记录；接口 `code` 字段（设备编码）同步入库，界面默认隐藏，可在「筛选」菜单勾选显示
- **球房管理**：复用球桌 listext 清单按球房聚合档案，内存筛选/分页
- **安装清单**：listext 全量清单与 xqzg 实时行对照，追加/回填销售转移信息
- **设备状态**：对接 kd / xqzg 双接口，数据源可切换，按日期分区查看设备状态；总数/正常/操作列点击可查看文件清单，双击/右键预览图片（左右键翻页，支持分类迁移）
- **设备健康度管理**：基于接口 `health` 字段的健康度异常告警（每 30 分钟自动拉取，阈值 4000/5000/40 万），支持标记已处理、一键归零（逐台把服务端健康度重置为 4000），异常恢复后自动重新告警
- **图片迁移**：点击总数/正常/操作单元格右侧滑出文件列表，点击文件选择目标分类（问题/精度/使用/废弃）即可在服务器上移动图片
- **管理设置**（已收敛到底部「设置」页，不是运维管理 Pivot 子页）：配置双接口 API 账号密码、选择启用数据源、测试连接
- **小游戏**：摸鱼中心（小说阅读 / 2048 / 贪吃蛇 / 扫雷 / 俄罗斯方块）。全部接入流式工具栏与顶栏快捷键速览，窄窗口不再裁切右侧按钮；2048 支持 Z 撤销、3×3/4×4/5×5 模式与鼠标滑动，贪吃蛇支持穿墙模式、限时金果、空格暂停与连续蛇身绘制，扫雷支持问号标记与「智能一步」推理（A），小说阅读支持护眼纸色模式与实时进度百分比；新增**俄罗斯方块**（7-bag 随机、踢墙旋转、Ghost 落点投影、Hold 暂存与 Next 预览、四消金色描边，规则核心复用 MIT 项目 [injekim/PYTRIS](https://github.com/injekim/PYTRIS) 并在 `licenses/INDEX.md` §三之二登记许可证原文）；成绩与偏好本地留存于 `moyu_state.json`

### 组件画廊页（左侧导航「组件画廊」，与「运维管理」同级展示）
项目组件展示中心（实现于 `windows/component_gallery/`，由原运维管理下的「组件测试」独立升级而来，运维管理内旧入口已移除）。按名称、来源模块、用途说明与实时可交互预览三要素陈列，目录页支持关键词搜索与类别下拉过滤，右上角可弹出为独立窗口。四个分类页均按需懒构建：
- **样式与令牌**：主题与 QSS 加载链路、语义色板与扩展色（点击复制 hex）、`NEUTRAL` 11 级灰阶与 `ui_color` 角色色、字排刻度、间距标尺与 R12/R8/R4 同心圆角实物嵌套、日志高亮规则真实着色预览
- **图标库**：`FluentIcon` 全量图标墙，按名称搜索过滤，点击卡片复制 `FluentIcon.枚举名`
- **qfw 组件**：qfluentwidgets 组件库 13 类（按钮/输入/显示/反馈/容器/导航/日期时间/窗口与设置/菜单与命令/提示与弹层/对话框/翻页与布局/多媒体）共 120 项，全部可直接交互；SettingCard 演示使用内存态隔离，不读写真实配置
- **自定义控件**：项目自研控件与共享组件 7 类（输入增强、设置卡片体系、状态标签与分隔、指标与展示、表格与委托、异步反馈、工具栏与容器），含 `FittedSpinBox`、`SettingRow`、`YesNoSegment`、`LeanTableDelegate`、`install_ops_links`（可真实点击命中）、`TableSkeleton`、`TaskFeedback`、`FlowToolbarScrollArea` 等

### 设备收款页

左侧“设备收款”打开三个子页。逐桌明细按月核对支付状态，催款球房按场地汇总需要核实的未付桌台，已付仍试用列出有付款记录且仍标为试用的桌台。主窗口与弹出面板共用快照，分别保留查询条件。独立启动使用 `python -m windows.payment_panel`。

2026 年 1 至 11 月以《设备支付状态.xlsx》“支付情况”为底稿，不生成冲突核对。右键单个月份格或打开当月详情，可修改支付状态或恢复表格原值。同步后能确认归属的补缴按月改为“已付”，锁定该格并退出催款。补缴归属不清时保留人工修正，没有修正则沿用表格状态。2026 年 12 月起支付状态只读，按球桌管理最近一次完整清单统计，含退单和手动版本，排除公司测试球房。

双击“备注”列、右键桌台选择“编辑备注”或在详情底部编辑，可新增、修改或清空各账期共用的桌台备注。修改备注不会删除原来的改号记录。

“合同核对”“冲突核对”和“设备差异”共用一个核对窗口。“合同核对”可查看正式合同和试用合同各自约定的设备数、收费数、实际绑定数及账单上的两项台数。没有账单的合同也能核对。选中异常可查看原因与相关桌号，支持分级筛选、复制和导出。旧缓存缺少对应月份的合同资料时，请重新同步该月账单。

严重异常会暂停相关桌台当月的催款，逐桌明细保留支付状态。点击当月详情中的“查看合同核对”可定位到该桌。疑似试用转正只提示核实绑定，转正前仍显示“试用”。生效合同已绑定但未查到账单时提示核对出账周期，不计入欠费。

设备差异可查仅历史台账、场地缺失、场地不符和重复桌号，支持按台账行号或设备 ID 搜索、导出。仅在原表多录时，选中对应的“仅历史台账”记录，填写可选备注并“确认多录”。以后同步不再重复提醒，可在“已处理”中撤销。处理结果随收款台账共享，保留历史付款和账单归属。新装设备正常进入当前清单。

同一笔订单涉及多个月时，只更新订单明细中有明确账期、已付且金额为正的账单。预付仅影响列出的月份，其他月份保留原结果。原快照未保存跨月明细，需要同步对应订单覆盖的账期才能补齐。

同步账单时按月保留球桌管理的免赠标记。合同绑定、球房、场地和收费台数都能核实时，免赠桌显示“免赠”，只有收费桌计入已付或未付。未能落实到具体桌台的账单进入“冲突核对”。账单页只读，可复制合同号、查看绑定桌号和导出待核账单。在后台网页更正合同绑定、收费台数或设备类型后，重新同步对应账期的账单。仅更新清单不会刷新当月绑定。后台当月绑定和收费明细能唯一核实时，按核实结果统计，原人工归属保留备查。

启用项目 MySQL 后，主窗口和独立面板读取同一份共享台账。两台电脑须运行同一版本并连接同一数据库，页面显示“MySQL 共享”。另一台保存后，切回程序或等待约 20 秒即可看到更新。共享库暂时不可用时保留当前结果并提示重试。未启用 MySQL 的电脑仍使用本地快照，页面显示“仅保存在本机”。租赁账号和验证码不随台账同步。

### 跑视频页（左侧导航「跑视频」；原「跑视频面板」按钮降层嵌入）
- **会话预填**：打开面板自动带入当前球桌会话（球房/视频名/帧数/署名），未选设备也可打开（球房预填空，面板内手填），表单确认后提交
- **字段对齐在线模板**：分类（问题/未复现/精度/使用）→ 类别 → 球房 → 视频名 → 帧数 → 日期 → 描述/备注 → 复现 → 新程序 → 署名，类别候选预置模板历史取值 + 自由输入；复现/新程序为是/否开关，日期为视频日期（默认当天可翻历史）
- **填写录入**：必填进度（分类/类别/球房）+ 分类联动类别候选，提交即入库
- **记录与统计**：四分类指标卡 + 日期/分类/类别/署名/复现筛选（按天统计：全部/今天/一周/一月/自定义）+ 分页 + 编辑/删除 + 按署名统计（模板「计数」sheet 的电子版）+ 按分类分 sheet 导出 xlsx（结构与在线模板一致，仅作线下汇报用）
- **多后端存储**：与售后同一条双后端路由——MySQL 开启时读写直接落服务器，多人协作刷新可见；MySQL 不可用自动降级本地 SQLite，恢复后自动合并回 MySQL
- **设置**：默认署名配置 + 数据库设置（复用 MysqlSyncCard，同步范围为跑视频记录）

### 数据保留自动清理（防数据无限增长）
- **过期清理（每日执行）**：`xqzg_status` / `kd_status` 两表按日期分区（`file_path`=`yyyy/MM/dd`）自动删除超过 60 天的数据
- **按大小清理（每 60 天检查）**：`aftersale_records` / `ledger_records` / `submission_log` / `health_alerts` 四张流水表，表大小超过 3GB 时从最早日期开始逐日删除，直到小于 2GB；最近 30 天数据受保护不删
- **双后端生效**：MySQL 主库与本地 SQLite 兜底均执行同一套清理；参数在 `config/database.json` 的 `data_retention` 键配置（见下文）
- 清理在后台线程执行（启动后延迟 8s 首次检查 + 每 24h 一次），仅在确有删除时提示

### 售后页（左侧导航「售后」；与 Web 端售后面板同库同口径）
- **填写录入**：售后问题登记表单（字段对齐售后汇总 Excel），球房输入搜索球桌库自动带出桌号/SNK/地区，发生时间步进补录历史日期；「是否我们发起售后」「是否我方问题」两个判定开关参与筛选与统计
- **记录与统计**：按周期/类型/状态/是否我们发起/是否我方问题/关键词筛选 + 分页 + 已解决/未解决统计，支持编辑/删除/批量标记已解决/批量删除/导出 xlsx/导入 Excel（导入前预览确认）；支持自动刷新（开关/间隔在设置-面板设置）
- **售后排行**（Pivot 第三子页）：`RankPage` 展示球房/球桌售后排行，点击条目可携带筛选条件跳回「记录与统计」页定位
- **周期管理**：统计周期可配置（周二起默认/自然周/自定义起始日+天数/自然月），记录归属周期物化落库（查询走覆盖索引，10 万条记录周期筛选毫秒级），列表/统计/周期下拉/导出四处口径一致
- **统计图表**：记录页一键打开 pygwalker 自助分析窗口（默认预置图表可拖拽探索，数据源与面板筛选同口径）
- **多后端存储**：本地 SQLite / 远程 MySQL 双后端，跟随数据库设置开关切换；MySQL 模式下多人各自提交即落库，刷新可见
- **数据库设置**：MySQL 连接配置、测试连接；启用后直接读写远程库，不可用时自动降级本地 SQLite

### 远程页（左侧导航「远程」，Pivot 四个页签：会话总览 / 连接 / frps 代理 / 隧道配置）

- **会话总览**（`SessionWork`）：frps 概览卡 + 统计卡 + 隧道表（行内一键 SSH / SFTP / 断开 / 删除；SFTP 传输中删除有二次确认；断开保留注册）
- **连接**（`VisitorWork`，原「P2P 访客」，顶部 Segmented 切 `XTCP 访客` / `TCP 直连`）：
  - XTCP visitor 注册管理（基于 frp 的 P2P 内网穿透；注册只持久化不自动拉起 frpc；visitor 热重载；球桌号搜索带出 serverName；卡内维护**设备 SSH 账号/密码** `ssh_user/ssh_pass`）+ 打洞质量探测
  - TCP 直连服务器列表（`tcp_servers`），**直连主机凭据独立存 `tcp_ssh_user/tcp_ssh_pass`**，不会覆盖隧道设备凭据
- **frps 代理**（`FrpsProxiesWork`）：frps 网页面板 Proxies 页同源清单（TCP/UDP/HTTP/… 多类型页签 + 端口/连接/流量/客户端版本/状态，只读）
- **隧道配置**（`TunnelConfWork`）：frpc 服务器配置与进程控制 + frp 总开关 + 实时日志终端

**远程会话子窗口与工具弹窗（不在 Pivot 页签里）**：

- **SSH / SFTP / RDP 会话**：从会话总览或连接页的操作入口调 `RemoteSessionManager.open_session(kind, snk, table_id, ...)`（`kind ∈ {'ssh', 'sftp', 'rdp'}`）打开独立窗口：
  - SSH 终端：交互式 PTY + ANSI 彩色渲染、Tab 补全、命令历史（需 `paramiko`，未安装时提示并拦截）
  - SFTP 文件管理：双面板文件浏览器，上传/下载/删除/重命名/创建，整目录递归传输与传输队列（暂停/恢复/取消，并发上限 `sftp_max_concurrent_transfers` 默认 3）
  - RDP 远程桌面：嵌入系统 `mstsc.exe` 窗口（仅 Windows），持续看门狗自动重连
- **SSH 故障取证**：连接失败时可一键生成诊断取证包（球房设备/状态/会话与连接日志 + 诊断命令输出），可选 AI 分析定位问题
- **连接诊断**：入口位于「设置 → 工具页 → 连接诊断」行，独立弹窗（不占远程页视图）

### 售后面板 Web 端（v1/v2 并行，与桌面端同库）
浏览器访问的售后登记与统计系统，数据与桌面端售后页共库（MySQL `aftersale_records` 表，周期口径/筛选口径完全一致）。

- **后端**（`web/aftersale_api/app.py`，FastAPI + pymysql）：只读接口默认开放（记录分页+同口径统计、周期下拉、图表聚合、通用维度聚合）；写入接口（新增/编辑/删除/批量解决/批量删除）受 `WRITE_ENABLED` 环境开关控制，编辑带 `updated_at` 乐观锁（409 冲突）；认证（JWT + bcrypt）受 `AUTH_ENABLED` 控制
- **v1 前端**（`web/aftersale_front`，Vue3 + Vite 轻量版）：售后记录列表/筛选/统计图表/自定义图表
- **v2 前端**（`web/vue-pure-admin`，vue-pure-admin 7.0 全功能版）：售后列表 / 录入表单 / 统计页，demo 菜单保留、策略为「先不裁剪，只加售后页」
- **生产部署**：`http://49.235.34.253/` 入口选择页 → `/v1/` 老系统、`/v2/` 新系统并行；nginx 零改动（既有 `try_files $uri $uri/ /index.html` 直接服务子目录 SPA），前端产物根 `/opt/aftersale-web/dist`，后端 `aftersale-web.service`（uvicorn + `.env`）；部署脚本 `tools/deploy/deploy_parallel_v1v2.py`（v1/v2 并行整包）/ `tools/deploy/upload_aftersale_dist.py`（v1 产物）/ `tools/deploy/deploy_aftersale_api.py`（后端），SSH 统一走 `tools/deploy/prod_ssh.py`（密码只从 `AFT_SSH_PASS` 环境变量读取，不落盘）
- **本地预览**：桌面程序内置 `core.local_web_server`（默认 `http://localhost:8787`），托管 v1 构建产物 + 反代云端 API，与线上站点同一数据源；另可用 `web/aftersale_front/tools/serve_dist_v2.mjs` 本地仿真 v2 产物

### 界面与交互
- **Fluent Design**：基于 qfluentwidgets 的现代化 UI
- **深色/浅色/跟随系统**三种主题模式
- **亚克力磨砂效果**：打包后通过 PIL 补丁替代 numpy/scipy 实现
- **低性能模式**：设置中一键关闭亚克力/动画，低配机器更流畅（`perf_acrylic` / `perf_animation` 运行时即时生效）
- **日志高亮规则**：设置中可配置多条正则高亮规则（颜色 + 通知开关），日志区实时匹配着色，命中可弹窗提醒
- **统一提示条**：所有 InfoBar 提示统一走 `core.utils.show_info_bar()`（右下角、标题按类型自动映射），各模块不再各自直调
- **自定义快捷键**：12 个可配置快捷键
- **默认启动页面**：设置 → 应用配置「启动」组可指定打开程序时展示的界面（含设备收款，下次启动生效）
- **设备搜索**：Ctrl+F 实时过滤设备列表
- **双布局模式**：默认/经典布局一键切换
- **自动版本号**：基于 git 提交数自动计算（`core/version.py`），标题栏展示 `主.次.提交数`（非主分支附 `-分支名` 后缀；打包版读 `version.json`）

## 技术选型

| 组件 | 技术 |
|------|------|
| GUI 框架 | PySide6 (Qt6) + PySide6-Fluent-Widgets |
| HTTP/API | requests（billiard listext / xqzg / kd 三接口） |
| 本地数据库 | SQLite3（球桌/设备状态/售后/跑视频记录缓存） |
| 远程数据库 | MySQL（pymysql，MySQL 主库 + SQLite 兜底，自动降级与合并回写） |
| Excel 读写 | openpyxl（售后记录导入/导出） |
| SSH/SFTP | paramiko |
| P2P 穿透 | frp (frpc) XTCP |
| 远程桌面 | mstsc.exe + Win32 API 窗口嵌入 |
| 视频渲染 | OpenCV + Pillow（单杆视频逐帧计分水印合成，PIL 绘制比分条） |
| Web 后端 | FastAPI + uvicorn + pymysql（售后面板 Web，`web/aftersale_api`） |
| Web 前端 | v1: Vue3 + Vite + axios/echarts；v2: vue-pure-admin 7.0（pnpm + Vite + TS） |
| Web 认证/存储 | JWT（pyjwt）+ bcrypt（AUTH_ENABLED 开启后），用户文件 users.json |
| 打包 | PyInstaller（完整版 onedir + 售后面板单文件 onefile） |
| 进程管理 | QProcess + ctypes (NtSuspendProcess) |
| 显示控制 | ctypes (EnumDisplaySettings/ChangeDisplaySettings) |

## 项目结构

```
autowork/
├── main.py                    # 主程序入口（薄启动器）
├── autowork_with_table.py     # 经典工作台布局（历史 .ui 生成后已改为人手维护，仓库无 .ui；改动前先读评审文档）
├── p2p.py                     # P2P 工具（端口生成/检测）
├── config/                    # 分域配置目录（原 settings.json，2026-09-06 拆分）
│   ├── aftersale.json         #   售后：周期模式/常用句/署名记忆
│   ├── perf.json              #   性能开关（亚克力/动画/表格平滑滚动）
│   ├── database.json          #   数据库：MySQL 连接/数据保留清理（密码 DPAPI 加密）
│   ├── credentials.json       #   凭据：SSH/上传/API/AI（DPAPI 加密）
│   ├── ui.json                #   界面：主题/字体/DPI/高亮规则
│   ├── paths.json             #   路径：程序目录/视频目录等
│   ├── remote.json            #   远程：会话列表/隧道密钥
│   └── misc.json              #   兜底：web_port/快捷键等未登记键
├── settings.json.bak          # 旧单文件配置（拆分迁移后自动改名，可回滚）
├── frpc.exe                   # frp 客户端（P2P 穿透）
├── frpc_xtcp.toml             # frp XTCP 连接配置（运行时生成）
├── requirements.txt           # Python 依赖
├── AutoWork.spec              # PyInstaller 打包配置（完整版 onedir）
├── AfterSale.spec             # PyInstaller 打包配置（售后面板单文件 onefile）
├── build_exe.py               # 打包构建脚本（完整版 + 单文件售后面板）
├── release.py                 # 一键发布脚本（构建、校验、上传与线上验证）
├── video_ai_enhance.py        # 视频画质增强 CLI 脚本（另有运行时实现 core/video_enhance.py）
├── licenses/                  # 第三方依赖许可证原文与索引
├── vendor/                    # 随包预置的第三方动态库与绑定
│
├── core/                      # 基础层（路径、日志、配置、性能、工具函数）
│   ├── acrylic_patch.py       #   亚克力效果 PIL 替代补丁
│   ├── ai_providers.py        #   AI 厂商注册表（六家 OpenAI 兼容接入）
│   ├── app_paths.py           #   应用路径解析（兼容 PyInstaller）
│   ├── app_settings.py        #   配置门面（config/ 分域读写，原 settings.json）
│   ├── conn_logger.py         #   连接日志记录器 + Qt 消息处理器
│   ├── design_tokens.py       #   设计令牌（语义色/间距/字号单一来源）
│   ├── flow_widgets.py        #   流式工具栏共享组件（FlowToolbarScrollArea）
│   ├── frp_remote.py          #   frpc 管理、统一远程会话中心（RemoteSessionManager）
│   ├── frps_admin.py          #   frps 管理 API 客户端（在线感知/概览/连接质量）
│   ├── lean_table_delegate.py #   表格轻量委托（渲染性能）
│   ├── local_web_server.py    #   本地售后面板 Web 服务（静态页 + 云端 API 反代）
│   ├── log_rules.py           #   日志高亮规则引擎（原设置对话框迁入）
│   ├── ops_link_delegate.py   #   运维表格链接/操作列委托
│   ├── ssh_session.py         #   SSH 会话 I/O（后台 shell 收发队列/流控 + exec 通道捕获，纯 Python）
│   ├── perf.py                #   性能开关中心（亚克力/动画/表格平滑滚动 + 中央补丁）
│   ├── perf_settings.py       #   性能选项纯解析（B1 第一步：默认值/旧字段/面板覆盖）
│   ├── perf_diagnostics.py    #   性能诊断文本纯格式化（B1 第二步）
│   ├── perf_patch_mica.py     #   Mica 云母环境兜底补丁（B1 patch 第一片）
│   ├── perf_patch_acrylic.py  #   亚克力模糊降采样补丁（B1 patch 第二片）
│   ├── perf_patch_table_hover.py # 表格 hover 条带重绘补丁（B1 patch 第三片）
│   ├── perf_patch_switch.py   #   大屏页面切换直切补丁（B1 patch 第四片）
│   ├── perf_patch_menu.py     #   菜单弹出动画降级补丁（B1 patch 第五片）
│   ├── perf_patch_table_scroll.py # 表格滚动位块搬移补丁（B1 patch 第六片）
│   ├── perf_patch_dialog.py   #   弹窗淡入/淡出降级补丁（B1 patch 第七片）
│   ├── secrets.py             #   配置加解密（DPAPI，SSH/upload/AI 凭据）
│   ├── switch_cn_patch.py     #   SwitchButton 中文「开/关」文本补丁
│   ├── theme_qss.py           #   窗口级 QSS 应用（apply_window_qss/current_accent_hex）
│   ├── updater.py             #   程序内自动更新（检查/下载/校验/staging/移交 updater）
│   ├── utils.py               #   错误分类、自然排序、统一提示 show_info_bar
│   ├── payment_ledger.py      #   设备收款分月快照、桌台归属和催款核对
│   ├── payment_contracts.py   #   正式和试用合同、绑定与出账异常核对
│   ├── payment_roster.py      #   球桌管理清单与历史台账的逐台核对
│   ├── newlog.py              #   视频/日志批量整理主流程（Excel 驱动，可 CLI 独立运行；2026-11-30 由 windows/tools 下沉）
│   ├── single_shot_video.py   #   单杆视频渲染（比分条模板 + PIL 水印合成；2026-11-30 由 windows/tools 下沉）
│   ├── single_video_tool.py   #   单杆 json 生成（日志解析/开球局提取；2026-11-30 由 windows/tools 下沉）
│   ├── video_enhance.py       #   画质提升引擎（ffmpeg 滤镜链拼装/执行/客观评分；2026-11-30 由 windows/tools 下沉）
│   ├── video_repair.py        #   视频修复（无 moov 的 mp4 借参考文件 VOL 头无损重封装；2026-11-30 由 windows/tools 下沉）
│   └── visitor_probe.py       #   XTCP visitor 打洞质量探测
│
├── win_api/                   # Windows API 层（ctypes 声明）
│   └── windows_api.py         #   显示设置/窗口嵌入/进程挂起恢复
│
├── workers/                   # 后台线程 Worker 层
│   ├── aftersale_worker.py    #   旧路径兼容 shim（re-export DBWorker / 旧类名 / 同一保活集合）
│   ├── backup_worker.py       #   周备份 Worker（MySQL → SQLite 兜底基线刷新）
│   ├── cleanup_worker.py      #   数据保留清理 Worker（过期分区 + 按大小清理）
│   ├── collect_worker.py      #   视频/日志收集与打包上传 Worker
│   ├── db_worker.py           #   通用 DB 后台 Worker（DBWorker，售后/跑视频/运维等共用）
│   ├── frame_extract_worker.py #  多视频批量切帧 Worker（训练集：粗抽+去重，按视频名分目录）
│   ├── merge_back_worker.py   #   兜底增量合并回写 Worker（MySQL 恢复后 LWW）
│   ├── mysql_sync_worker.py   #   MySQL 连接测试 Worker
│   ├── network_workers.py     #   TCP/SFTP/SSH QThread Worker 类
│   ├── newlog_worker.py       #   NewLog 批量整理 Worker（日志逐行转发 GUI）
│   ├── kd_status_worker.py    #   kd 记录分类后台反查（B4 从主窗口迁出）
│   ├── single_video_worker.py #   单杆视频生成 Worker（日志解析 + 计分水印）
│   ├── payment_worker.py      #   设备收款只读同步和账单核对
│   ├── worklog_worker.py      #   工作留痕后台 Worker（复用通用 DB Worker，error 强制接）
│   └── table_worker.py        #   球桌/设备数据 API Worker（拉取/迁移/登录测试）
│
├── database/                  # 数据层（SQLite/MySQL 双后端）
│   ├── backend.py             #   数据库后端切换层（MySQL 替代 SQLite 路由 + 方言适配）
│   ├── payment_db.py          #   设备收款共享读写、版本校验和首次迁移
│   ├── payment_codec.py       #   台账与收款明细行之间的转换
│   ├── payment_schema.sql     #   设备收款专用 MySQL 表结构
│   ├── table_db.py            #   球桌/设备数据存取（FTS5 搜索、按日期分区）
│   ├── data_retention.py      #   数据保留自动清理（过期分区 + 按大小清理，双后端）
│   ├── aftersale_db.py        #   售后记录数据层（筛选统计、导入导出；周期计算已下沉）
│   ├── aftersale_cycle.py     #   售后周期计算纯逻辑（无配置/无 DB，A3 第一步）
│   ├── aftersale_settings.py  #   售后面板设置读写（常用句/人员/日期记忆/自动刷新）
│   ├── aftersale_query_sql.py #   售后查询 SQL 构造纯逻辑（WHERE/排序白名单）
│   ├── aftersale_queries.py   #   售后查询执行层（分页/统计/排行/周期下拉）
│   ├── aftersale_excel.py     #   售后 Excel 导出/导入（表头/图表/解析）
│   ├── ledger_db.py           #   跑视频记录数据层（分类筛选统计、署名统计、导出）
│   ├── worklog_db.py          #   工作留痕数据层（记录/成员/分类/聚合/报告/导出，全软删）
│   ├── schema.py              #   表结构单一来源（双方言 DDL + 迁移注册表）
│   ├── merge_back.py          #   兜底增量 LWW 合并回写（恢复后执行）
│   ├── fallback_backup.py     #   MySQL → SQLite 周备份（兜底基线刷新）
│   ├── sqlite_io.py           #   SQLite 只读工具（列交集/缺列补位）
│   ├── mysql_sync_card_logic.py # MysqlSyncCard 入口判定纯函数（无 GUI 依赖）
│   ├── mysql_sync.py          #   MySQL 连接测试工具（镜像推送已下线，仅保留测试连接）
│   └── tables.db              #   SQLite 数据库文件
│
├── windows/                   # 独立窗口与面板层（大面板按子包拆分 + re-export shim）
│   ├── payment_panel.py       #   设备收款独立启动入口
│   ├── payment/               #   设备收款 Hub、列表、详情、归属和双窗口会话
│   ├── management_panel.py    #   运维管理面板（re-export shim）
│   ├── management/            #   运维管理拆分包（球桌/设备/健康度/趋势/摸鱼等页面）
│   ├── aftersale_panel.py     #   售后面板（re-export shim）
│   ├── aftersale/             #   售后面板拆分包（表单/录入/记录/设置/弹窗/统计）
│   ├── ledger_panel.py        #   跑视频面板（re-export shim）
│   ├── run_video/             #   跑视频面板拆分包（表单/录入/记录/设置/窗口）
│   ├── worklog/               #   工作留痕 Hub（六页签：记录量化/时间轴/思维导图/统计汇总/成员与分类/番茄钟）
│   ├── remote_session/        #   远程会话窗口（SFTP/SSH/RDP/取证/隧道/诊断）
│   │   ├── remote_hub.py      #       远程页（四个 Pivot 页签：会话总览/连接/frps 代理/隧道配置）
│   │   └── remote_mixin.py    #       远程连接（frpc/SSH/SFTP/RDP）
│   ├── mysql_sync_card.py     #   MySQL 连接配置卡片（运维/售后/跑视频面板共用）
│   ├── single_video_dialog.py #   单杆视频参数对话框/默认值常量
│   ├── stat_charts.py         #   统计图表自助分析（pygwalker）
│   ├── pivot_page.py          #   Pivot 二级导航容器页基建（Hub 公共基类，2026-11-30 由 main_window 下沉）
│   ├── setting_cards.py       #   统一设置页卡片组件（SettingGroup/SettingRow，2026-12-28 由 main_window 下沉）
│   ├── component_gallery/     #   组件画廊包（样式令牌/图标库/qfw 组件/自定义控件目录，一级 Hub）
│   ├── hub_widgets.py         #   Hub 页面通用控件助手（语义色/终端输出区/滚动容器/分隔条）
│   └── tools/                 #   工具页（ToolHub）功能后端（运行时业务逻辑）
│       ├── port_fake.py       #   端口占用模拟器（真实监听指定端口）
│       └── video_enhance_hub.py # 画质提升工作台（五子页 UI）
│           （newlog / video_repair / video_enhance / single_shot_video / single_video_tool
│             五个纯逻辑模块 2026-11-30 已下沉 core/，此处留同名兼容壳）
│
├── main_window/               # 主窗口层（Mixin + Hub 页面）
│   ├── main_window.py         #   MainWindow 主类（组合 Mixin，注册导航 Hub）
│   ├── hub_pages.py           #   业务域容器页（ManagementHub/AftersaleHub/LedgerHub/SettingsHub/About）
│   ├── tool_hub.py            #   工具页（六工作区：单杆视频/端口占用/上传清单/批量整理/视频修复/画质提升）
│   ├── pivot_page.py          #   Pivot 二级导航容器页基建的兼容壳（实现已下沉 windows/pivot_page.py）
│   ├── hub_popout.py          #   Hub 弹出为独立窗口（HubPopoutWindow）
│   ├── setting_cards.py       #   设置卡片组件兼容壳（实现已下沉 windows/setting_cards.py）
│   ├── settings_mixin.py      #   配置读写、快捷键
│   ├── process_mixin.py       #   三端进程管理（启动/关闭/暂停/分辨率）
│   ├── shutdown.py            #   主窗口关闭清理（B4：closeEvent 资源释放）
│   ├── ui/                    #   可独立拆分的 UI 资产（关于/亚克力菜单/快捷键/批量整理/状态栏/右键菜单/菜单 Action/导航/设置对话框/QSS/主题；其中六个模块末尾各含一个子 mixin）
│   └── ui_mixin.py            #   UIMixin：六个子 mixin 的组合，另留主题判定 staticmethod 与 worker 释放
│
├── tools/                     # 开发/运维脚本（一律不参与运行时，规范见 AGENTS.md）
│   ├── inventory.py           #   只读目录盘点
│   ├── api_doc_audit.py       #   docs/API.md 与代码 AST 一致性审计
│   ├── check_refs.py          #   全仓路径引用断链检查（提交前必跑，rc=0 才算通过）
│   ├── deploy/                #   会改动生产环境：prod_ssh / deploy_* / upload_* / publish_update
│   ├── smoke/                 #   真机 / GUI / offscreen 冒烟与等价性验证
│   ├── perf/                  #   性能压测、视觉回归、渲染对比、真机截图
│   ├── probe/                 #   线上接口只读探测与字段抓取（probe_xqzg_*）
│   ├── stress_test/           #   压测套件（见 tools/stress_test/README.md）
│   ├── update_sim/            #   自动更新链路本地仿真（sim_*）
│   ├── dataset/               #   训练数据切帧工具（extract_frames.py：均匀抽帧 + 内容去重）
│   └── _scratch/              #   【gitignore】一切临时产物：探针脚本/截图/抓取物
│
├── web/                       # 售后面板 Web 端
│   ├── aftersale_api/app.py   #   FastAPI 后端（只读默认开放；写/认证受开关控制）
│   ├── aftersale_front/       #   v1 前端（Vue3 + Vite；tools/ 含部署验证脚本）
│   ├── vue-pure-admin/        #   v2 前端（vue-pure-admin 7.0，src/views/aftersale）
│   └── aftersale_chooser/     #   生产入口选择页（index.html → /v1/ /v2/）
│
├── styles/                    # QSS 主题样式
│   ├── dark.qss               #   深色主题
│   └── light.qss              #   浅色主题
│
├── docs/                      # 文档（分类索引见 docs/README.md）
│   ├── README.md              #   ★ 文档索引 + 导读（先读哪篇）
│   ├── ARCHITECTURE.md        #   ★ 架构/目录/数据组织
│   ├── DEVELOPMENT.md         #   ★ 开发/测试/提交流程
│   ├── DEPLOYMENT.md          #   ★ 构建/发布/生产部署
│   ├── DESIGN.md              #   ★ 设计指南/令牌/UI 陷阱
│   ├── API.md                 #   ★ 接口契约（桌面端各层 + Web API + 配置键路由）
│   ├── CHANGELOG.md           #   ★ 版本演进记录
│   ├── TODO.md                #   ★ 待办与未来计划（P0/P1/P2）
│   └── ...                    #   设计方案、性能调查、外部接口清单、mermaid 图表
│
├── tests/                     # pytest 离线单测（当前 192 个 test_*.py；定向/全量策略见 AGENTS.md §4 第 2 条）
├── resource/                  # 随包资源（比分条模板/字体/头像）
├── design/                    # 只读设计资产（索引见 design/README.md）
│   ├── *.html                 #   界面设计稿（售后/远程页/工具页，多版本并存）
│   ├── generator/             #   设计稿生成脚本 + 数据源 + 模板
│   ├── logo/                  #   logo 定稿 v4 + spec.md + 生成脚本（_archive/ 为落选稿）
│   └── shots/                 #   入库截图
├── AGENTS.md                  # ★ Agent / 开发者作业规范（目录边界、命名、禁改清单、验证基线）
├── LICENSE                    # GPL-3.0 全文（FSF 标准文本，逐字未改）
├── NOTICE                     # 授权声明 + 完整对应源码 Offer + 第三方许可要点
├── licenses/                  # 各第三方组件许可证原文（索引 licenses/INDEX.md）
├── videos/                    # 视频/日志文件目录
├── logs/                      # 运行日志目录
├── build/                     # 构建临时输出
└── dist/                      # 最终分发目录
```


### 依赖方向（单向，禁止循环导入）

```
core / win_api / database（基础与数据层，database 可依赖 core） ← workers ← windows ← main_window ← main.py
```

精确到包的禁止依赖矩阵以 [AGENTS.md](AGENTS.md) 与 `tests/test_layering.py`（`FORBIDDEN` 与 `KNOWN_EDGES`）为准，详见 [docs/API.md](docs/API.md#依赖方向)。

## 快速开始

### 环境要求

- Python 3.10+
- Windows 10/11（RDP 嵌入、进程挂起等功能依赖 Win32 API）

### 安装依赖

```console
python -m pip install -r requirements.txt
```

### 开发模式运行

```console
python main.py
```

### 打包为 exe

```console
python build_exe.py
```

打包完成后产出**两个相互独立的分发物**（互不关联，各自数据独立）：

1. **完整版**：分发 `dist/AutoWork/` 整个目录到目标机器运行（`autowork.exe`）。
   售后面板、运维面板均**内置**在该程序内（打开时不会调用任何外部 exe）。
2. **单文件售后面板**：分发 `dist/aftersale.exe`（单个 exe，自带全部依赖），
   无需安装环境即可运行。数据落盘在 exe 旁边的 `database/tables.db`，
   与完整版的数据相互独立。

> 构建脚本会自动复制 `config/` 分域配置目录到两个产物旁（旧版 `settings.json` 若存在则一并复制作为迁移源），并复制 `frpc.exe` 到完整版目录。
> 单文件版不包含 P2P/SSH/运维/AI 等主程序功能，仅售后面板。

### 售后面板 Web 端（本地开发）

后端依赖 `fastapi` / `uvicorn` / `pymysql` / `PyJWT` / `bcrypt` **不在根目录 `requirements.txt` 内**（根依赖只含桌面端与 pymysql），`web/aftersale_api/` 目录也没有独立 `requirements.txt`，需单独安装：

```bash
# 1) 后端（需 Python 3.10+ 与可访问的 MySQL）
python -m pip install fastapi uvicorn pymysql PyJWT bcrypt

# 准备 .env：app.py 本身不加载 dotenv，必须显式传 --env-file 或先导出环境变量
# 最小 .env 示例：MYSQL_HOST=... MYSQL_USER=... MYSQL_PASS=... MYSQL_DB=autowork
cd web/aftersale_api
uvicorn app:app --host 127.0.0.1 --port 8800 --env-file .env
```

后端本地运行边界：

- **接口文档地址 `/docs` 返回 404**：服务关闭了 OpenAPI/Swagger，接口参数、返回与错误码看 [docs/API.md](docs/API.md) 的「Web 端接口」章节。健康检查：`curl http://127.0.0.1:8800/api/health`。
- **写接口默认关闭**：本地要测新增/编辑/删除需在 `.env` 里设 `WRITE_ENABLED=true`（并确保连接账号对 `aftersale_records` 有 INSERT/UPDATE 权限；后端 import 时还会尝试建 `aftersale_audit_log`、`aftersale_user_prefs` 两张 Web 自有表并补 `deleted`/`deleted_at` 列，权限不足只打印告警不阻断启动，但相关功能会报错）。
- **本地认证建议关闭**：设 `AUTH_ENABLED=false` 时写接口和查询免 token。不要在 Windows 本地盲目开 `AUTH_ENABLED=true`——`users.json` 路径硬编码 `/opt/aftersale-web/users.json`，本地读不到会登录恒 401；且必须配置 `AUTH_SECRET`。
- **周期模式边界**：`.env` 设 `CYCLE_TYPE=custom` 时，`GET /api/cycle-options` 只回当天一个选项且无 `current` 键，写入接口计算 `cycle_start` 也回退周二起点；本地建议用 `tue`/`mon`/`month`。

```bash
# 2) v1 前端（Vue3 + Vite，默认端口 5173）
cd web/aftersale_front
npm install
npm run dev

# 3) v2 前端（vue-pure-admin 7.0，默认端口 8848）
cd web/vue-pure-admin
pnpm install
pnpm dev
```

前端 dev server 代理注意（避免「页面打开但接口 404/连不上」）：

- **v1 代理目标端口写死了 `:8080`**：`web/aftersale_front/vite.config.ts` 里 `/api` 的 `proxy.target` 是 `http://49.235.34.253:8080`，而生产公网 `8080` 外部不可达（线上靠 nginx 80 反代）。本地 `npm run dev` 前需把该 `target` 临时改为你本机后端 `http://127.0.0.1:8800`，或线上 `http://49.235.34.253`（提交代码前记得还原或单独配置）。
- **v2 只代理了部分 `/api` 前缀**：`web/vue-pure-admin/.env.development` 配了 `VITE_PORT = 8848` 和 `VITE_API_TARGET = "http://49.235.34.253"`；`vite.config.ts` 的 proxy 白名单只有 `/api/health`、`/api/cycle-options`、`/api/records`、`/api/table-columns`、`/api/stats`、`/api/auth` 六项。虽然 `/api/records` 前缀能覆盖 `/api/records/recycle`，但 **`/api/tables/search`（球房联想）、`/api/audit`（审计）、`/api/user/prefs`（用户偏好）不在白名单内**，dev 模式（8848）下会落到框架 mock 或 404。联调这几个接口时需临时在 `web/vue-pure-admin/vite.config.ts` 的 `proxy` 补上对应前缀；不建议改成浏览器直接跨域请求后端，因为后端 CORS 只允许 `GET`（`allow_methods=["GET"]`），跨域 POST/PUT 会被浏览器拦截。

生产部署（v1/v2 并行到 49.235.34.253，详见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) 与 [docs/API.md](docs/API.md)「Web 端接口」章节）：

```bash
# 前端产物（v1 产物 / v1+v2 并行布局）
AFT_SSH_PASS='...' python tools/deploy/upload_aftersale_dist.py
AFT_SSH_PASS='...' python tools/deploy/deploy_parallel_v1v2.py
# 后端 app.py 与同步模块 + 重启服务
AFT_SSH_PASS='...' python tools/deploy/deploy_aftersale_api.py
```

桌面程序运行时也会按需启动本地 Web 服务（`core.local_web_server`，默认 `http://localhost:8787`），托管 v1 构建产物并把 `/api/*` 反代到云端上游（默认 `http://49.235.34.253`）。


## 快捷键

全项目约定：业务快捷键不用 `WindowShortcut` 裸挂主窗口，统一用 `WidgetWithChildrenShortcut` 限定作用域（避免多面板同键互判歧义，`Qt` 判歧义时不触发任何一方）。

| 功能 | 默认键 | 作用域 | 说明 | 可自定义 |
|------|--------|--------|------|------|
| 刷新数据 | `F5` | 工作台子树 | 重新扫描程序和设备列表 | 是（`shortcut_flush`） |
| 播放/结束 | `Space` | 工作台子树 | 切换启动/终止程序 | 是（`shortcut_start`） |
| 打开目录 | `Ctrl+O` | 工作台子树 | 打开当前设备目录 | 是（`shortcut_open_dir`） |
| 暂停/恢复 | `P` | 工作台子树 | 挂起/恢复运行中进程 | 是（`shortcut_pause`） |
| 聚焦帧数框 | `Ctrl+G` | 工作台子树 | 聚焦并全选帧数输入框 | 是（`shortcut_focus_frame`） |
| 启动三端 | `Ctrl+T` | 工作台子树 | 启动/关闭三端程序 | 是（`shortcut_start_three`） |
| 查看 CPP 日志 | `Ctrl+L` | 工作台子树 | 打开 daily 日志文件 | 是（`shortcut_open_daily`） |
| P2P 面板 | `F9` | 工作台子树 | 切换远程面板显隐 | 是（`shortcut_p2p_panel`） |
| 跑视频页 | `Ctrl+1` | 主窗口子树 | 跳转导航「跑视频」（预填当前球桌会话） | 是（`shortcut_ledger_panel`） |
| 售后页 | `Ctrl+2` | 主窗口子树 | 跳转导航「售后」（售后记录登记与统计） | 是（`shortcut_aftersale_panel`） |
| 运维管理页 | `Ctrl+3` | 主窗口子树 | 跳转导航「运维管理」 | 是（`shortcut_table_panel`） |
| 打开配置目录 | `Ctrl+,` | 主窗口子树 | 打开 `config/` 配置目录 | 是（`shortcut_open_config`） |
| 查找/聚焦搜索框 | `Ctrl+F` | 全主窗口唯一快捷键，按焦点位置分发 | 焦点在 P2P 面板切 P2P 搜索；在工作台切对应搜索框；在其他 Hub 聚焦当前可见子页搜索框 | **否**（保留键） |

共 **12 项可自定义快捷键**（规格表见 `main_window/shortcut_policy.py` 的 `SHORTCUT_SPECS`）。`Ctrl+F` 与 `Esc` 全主窗口各只保留一个 `QShortcut`，`Ctrl+F` 在 `RESERVED_SHORTCUTS` 中：自定义绑定 `Ctrl+F` 会被校验拦下。绑空字符串可停用某项；裸 `Esc`/`Tab`/`Enter`/`Backspace`/`Delete` 和主窗口作用域的无修饰普通字母键也会被拦截。各面板表格的 `Ctrl+C` 复制与页面 `F5` 刷新复用 `core/table_shortcuts.py`（子树内作用域，不占用上面的配置项）。

## 配置说明

配置自 2026-09-06 起按域拆分到 `config/` 目录（原单文件 `settings.json` 自动迁移为 `settings.json.bak`，旧文件若重新出现会在应用首启自动分拣），读写统一经 `core/app_settings.py` 配置门面（键自动路由 + 进程缓存 + 敏感域 DPAPI 加密）。详见 [接口文档 - 配置门面](docs/API.md#配置门面-config原-settingsjson2026-09-06-拆分)。

运维管理面板相关的 API 配置存于 `config/credentials.json` 的 `api_credentials` 键（DPAPI 加密）：

```json
{
  "api_credentials": {
    "active_source": "kd",
    "api1": { "username": "...", "password": "..." },
    "api2": { "username": "...", "password": "..." }
  }
}
```

- `active_source`：设备状态页启用的数据源（`kd` / `xqzg`）
- `api1`：xqzg.newbv.cn 接口（Session 认证）
- `api2`：kd.newbv.cn:30005 接口（JWT 认证，支持图片迁移）

也可直接在「设置 → 数据库」页（数据源/双接口账号）中修改并测试连接。

低性能模式（设置 → 性能，键位于 `config/perf.json`）：

```json
{
  "perf_acrylic": true,
  "perf_animation": true,
  "perf_table_smooth": false
}
```

- `perf_acrylic`（默认 `true`）/ `perf_animation`（默认 `true`）：亚克力与动画总开关，低配机器改为 `false` 即进入低性能模式
- `perf_table_smooth`（默认 `false`）：全局表格平滑滚动；另有各面板级覆盖键（见 [docs/API.md](docs/API.md) 配置键路由表）

均为运行时即时生效，无需重启。

上传与 NewLog 批量整理配置（设置 → 面板设置「运维」组；`upload_*` 在 `config/credentials.json` 加密域，`newlog_*` 按 `KEY_DOMAIN` 在 `config/paths.json`）：

```json
{
  "upload_host": "你的上传服务器地址",
  "upload_port": 22,
  "upload_remote_dir": "/your/remote/dir",
  "upload_user": "SFTP 账号",
  "upload_pass": "...",
  "newlog_excel_dir": "C:/Users/xxx/Desktop/excel",
  "newlog_out_dir": "C:/Users/xxx/Desktop"
}
```

- `upload_*`：视频/日志批量整理后的打包上传目标（独立 SFTP 账号，不复用 SSH 凭据，密码 DPAPI 加密）
- `newlog_excel_dir` / `newlog_out_dir`：NewLog 批量整理的署名 Excel 目录与输出目录

AI 分析配置（设置 → 工具「AI 分析」组）：

```json
{
  "ai_vendor": "deepseek",
  "ai_model": "",
  "forensic_ai_analysis": true,
  "ai_api_keys": { "deepseek": "...", "qwen": "..." }
}
```

- `ai_vendor`：厂商标识，支持 deepseek / qwen / kimi / zhipu / openai / gemini 六家（均走 OpenAI 兼容接口）
- `ai_model`：模型名，留空使用所选厂商默认模型
- `forensic_ai_analysis`：SSH 故障取证报告的 AI 分析开关
- `ai_api_keys`：各厂商 API Key 字典（`credentials.json` 整域落盘 DPAPI 加密），未配置时回退厂商官方环境变量

数据库设置（售后面板/跑视频面板/运维面板 → 数据库设置，MySQL 主库 + SQLite 兜底）：

```json
{
  "mysql_sync": {
    "enabled": true,
    "host": "你的 MySQL 服务器地址",
    "port": 3306,
    "user": "数据库账号",
    "password": "...",
    "database": "autowork"
  }
}
```

- `enabled`：开启后售后/跑视频等业务表路由到 MySQL 主库；关闭走本地 SQLite
- `password`：随 `database.json` 域整体 DPAPI 加密落盘（落盘文件里看不到明文密码）
- 降级与恢复：MySQL 连接级异常（如 `2006`/`2013`）触发 `mark_degraded` 标记降级到本地 SQLite 兜底；恢复需**连续 2 次探活成功**才切回 ONLINE（防多线程抖动），切回后 `merge_back` 合并兜底增量。触发降级的当次操作异常仍会返回调用方，由后台 Worker 捕获并反馈
- 旧字段 `auto_sync` 为镜像推送机制残留，代码已不再读取

售后统计周期（售后面板 → 设置 → 统计周期设置）：

```json
{
  "aftersale_cycle": { "type": "tue", "start": "2026-08-18", "span": 7 }
}
```

- `type`：`tue`（周二起，默认）/ `mon`（自然周，周一起）/ `custom`（自定义起始日+天数 `span`）/ `month`（自然月，`span` 忽略按当月天数）
- 记录归属周期**物化存储在 `cycle_start` 列**（查询走索引，不是每次动态现算）；切换模式后重算物化列并维护 `aftersale_cycle_recalc_pending` 自愈待办标志，列表/统计/周期下拉/导出共用同一物化口径

数据保留自动清理（后台自动执行，参数可在 `data_retention` 节点调整）：

```json
{
  "data_retention": {
    "enabled": true,
    "age_days": 60,
    "check_interval_days": 60,
    "max_size_gb": 3,
    "min_size_gb": 2,
    "min_keep_days": 30
  }
}
```

- `enabled`：总开关（关闭后不执行任何清理）
- `age_days`：`xqzg_status` / `kd_status` 过期分区保留天数（默认 60）
- `check_interval_days`：其余流水表的大小检查间隔天数（默认 60）
- `max_size_gb`：触发按大小清理的表大小阈值（默认 3GB）
- `min_size_gb`：清理目标——删到低于该值停止（默认 2GB）
- `min_keep_days`：最低保留天数——最近 N 天数据永不删（默认 30，防误删光）

frp 服务器配置（设置 → 远程连接）：

```json
{
  "frpc_server": {
    "serverAddr": "49.235.34.253",
    "serverPort": 7000,
    "auth_method": "token",
    "auth_token": "你的 frps 认证 token"
  }
}
```

- `frpc_server` 位于 `config/credentials.json`（🔒 加密域）；`auth_method` 取值 `token` 或 `none`（`none` 时忽略 token 校验配置）。frps 管理页读接口另用 `frps_admin`（`base_url`/`user`/`password`）配置

日志高亮规则（设置 → 应用配置「日志高亮」组，默认「错误」红色通知 / 「警告」橙色静默，含旧版「返回」「加分」「add」关键词橙色规则）：

```json
{
  "log_highlight_rules": [
    { "name": "错误", "pattern": "错误|ERROR", "color": [255, 82, 82], "notify": true }
  ]
}
```

- 每条规则包含名称、正则 pattern、颜色（RGB 数组）、通知开关；命中 `notify: true` 规则时弹窗提醒

本地售后面板 Web 预览（位于 `config/misc.json` 的 `local_web` 键，未设该键默认启用）：

```json
{
  "local_web": { "enabled": true, "port": 8787, "api_base": "http://49.235.34.253" }
}
```

- `port` 默认 8787（注意 `misc.json` 里另有遗留键 `web_port` 当前代码不读）；`api_base` 为 `/api/*` 反代上游，缺省取 `http://49.235.34.253`

## 接口文档

完整的模块接口说明（桌面端各层公开类/函数/信号 + Web 全部 REST 与 `/api/sync` 路由 + 配置键域路由）见 [docs/API.md](docs/API.md)，通用的命名/参数/返回/异常约定见其开头的「接口约定与阅读指南」。

### 接口风格速查

| 层 | 入口位置 | 返回值风格 | 错误/异步反馈 |
|------|----------|------------|---------------|
| 配置门面 | `core.app_settings`（`get`/`set`/`remove`/`get_domain`） | `get` 对 dict/list 返回深拷贝；`set`/`remove` 返回 `bool` | 按 `KEY_DOMAIN` 自动路由到 `config/<域>.json`；写失败返回 `False` |
| 数据查询 | `database/aftersale_queries.py`、`database/aftersale_db.py`、`database/table_db.py` | 分页 `query_page` 返回 `(total, rows)` 元组；游标查询返回 dict；`table_db` 部分查询支持 `unpaged=True` | 参数/SQL 异常抛 `ValueError`/`RuntimeError`/pymysql 异常；MySQL 连接级故障触发全局 `mark_degraded` 后续走 SQLite |
| 后台 Worker | `workers/`（`QThread` 或 `QRunnable` 任务） | 不在工作线程直接回传结果 | 信号回调：`result_ready`/`done` 成功，`error`/`failed` 失败文案；**成功与失败信号都必须连接** |
| 页面切换 | `core/nav_transition.PageStackTransition`、`windows/pivot_page.PivotPage` | `switch(index)` 切页、`switchTo(widget)` 切 Pivot 子页 | 快速连点合并动画，大屏/降级模式直切 |
| Web REST | `web/aftersale_api/app.py` | 直接返回 JSON 对象，**无 `code/data` 信封** | 非 2xx 看状态码；错误体 `{"detail": "..."}` 或 422 的 `{"detail": [...]}`；写接口受 `WRITE_ENABLED`、认证受 `AUTH_ENABLED` 独立控制 |

### 常用入口速查

| 需求 | 调用入口 | 备注 |
|------|----------|------|
| 读/写分域配置 | `app_settings.get("mysql_sync", {})` / `app_settings.set("theme_color", "#00BCD4")` | 键路由表见 [docs/API.md](docs/API.md) 配置门面章节 |
| 售后分页与统计查询 | `database.aftersale_queries.query_page(page_no, page_size, ...)` / `aftersale_db.query_with_stats(...)` | `query_page` 返回 `(total, rows)`；`query_with_stats` 返回 `(total, rows, stats)`（分页与统计一次带回） |
| 售后导出 Excel | `database.aftersale_db.export_xlsx(path, keyword="", cycle_start="", ...)` | 导出全量筛选结果，不吃当前页页码 |
| 球桌/设备分页与全量 | `database.table_db.query_page(..., unpaged=False)`、`clamp_page(page_no, page_size)` | `unpaged=True` 仅导出/离线汇总用 |
| 表格复制与刷新快捷键 | `core.table_shortcuts.bind_table_copy_shortcut(table)` / `bind_refresh_shortcut(widget, slot)` | 自动用 `WidgetWithChildrenShortcut` 子树作用域 |
| 页面栈过渡 | `core.nav_transition.PageStackTransition(stack, ...)` | 统一一级 Hub 与二级 Pivot 切换过渡 |

### 调用示例

配置读取与保存（`get` 返回的是深拷贝，改返回值必须再 `set` 才落盘）：

```python
from core import app_settings

# 按 KEY_DOMAIN 自动路由到 config/perf.json；整域读用 get_domain，单键读用 get
perf_domain = app_settings.get_domain("perf")
enabled = bool(app_settings.get("perf_animation", True))

ok = app_settings.set("perf_animation", False)
assert isinstance(ok, bool)

# 修改局部字典配置时先复制再 set（就地改 get 出来的 dict 不会写盘）
retention = app_settings.get("data_retention", {}) or {}
retention["min_keep_days"] = 30
app_settings.set("data_retention", retention)
```

桌面售后分页查询与 Worker 信号接法（信号名以目标 Worker 源码为准，业务自定义信号不要起名 `finished`）：

```python
from database import aftersale_queries

# query_page 返回 (total, rows) 元组；page_no/page_size 会夹逼到 >=1 与 1..500
total, rows = aftersale_queries.query_page(
    1, 50, resolved="否", sort_key="occurred_at", sort_order="desc",
)
print(f"共 {total} 条未解决，当前页 {len(rows)} 条")

# 数据层导出全量走专用 export_xlsx，不要用当前页 rows 冒充全量
from database import aftersale_db
aftersale_db.export_xlsx("tools/_scratch/example_aftersale.xlsx", resolved="否")
```

Web 只读接口调用（Python `requests`，本机服务关闭系统代理干扰）：

```python
import requests

s = requests.Session()
s.trust_env = False  # 只请求本机/内网地址时避免环境变量 HTTP_PROXY 把请求转发走；访问公网默认保留 True 即可

r = s.get("http://127.0.0.1:8800/api/records", params={"page": 1, "page_size": 20}, timeout=10)
if r.status_code == 422:
    raise RuntimeError(f"查询参数不合法: {r.json()['detail']}")
r.raise_for_status()
data = r.json()
assert {"total", "rows", "stats", "page", "page_size"} <= set(data)
```

更多示例（JWT 登录与 12h 过期、乐观锁 409 处理、批量导入整批重试边界、`/api/sync` 游标拉取）见 [docs/API.md](docs/API.md) 的「Web 端接口」与「同步 API」小节。

## 开发约定

> **完整作业规范见 [AGENTS.md](AGENTS.md)**（目录职责边界、脚本命名与落盘规则、
> 禁改文件清单、提交前检查清单、解释器与测试基线）。以下为高频条目摘要。

- **目录边界**：`tests/` 只放能被 pytest 离线收集的 `test_*.py`；真机/GUI 冒烟放
  `tools/smoke/`，性能与视觉对比放 `tools/perf/`，接口探测放 `tools/probe/`，
  生产部署放 `tools/deploy/`；一切临时产物落 `tools/_scratch/`（已 gitignore）
- **测试**：默认跑定向单测 `pytest tests/test_<相关模块>.py -q`（判定标准为**同一解释器下无新增失败**）；全量 `pytest tests/ -q` 约 2658 条、8–10 分钟，只在公共底座改动、跨模块重构/删测试文件/移公共符号、发版前或用户要求时执行（完整触发条件与已知全量抖动项见 [AGENTS.md](AGENTS.md) §4 第 2 条和 §5.2，§5.2 表中的 `E:\ANACONDA` 744/49 数字为历史缺依赖快照，勿跨解释器套用）。offscreen 跑 Qt 测试建议前置 `QT_QPA_PLATFORM=offscreen` 与 `CODEBUDDY_SAFE_DELETE_ENABLED=0`；GUI 冒烟用 `python tools/run_with_qt.py run tools/smoke/smoke_<name>.py`（Qt 内联引导见 [docs/Qt内联引导说明.md](docs/Qt内联引导说明.md)）；真机截图 `python tools/perf/shot_fluent_mainwindow.py`
- **解释器**：用已装齐项目依赖的 Python 3.10+ 全依赖解释器并显式写路径（如 WorkBuddy venv `~/.workbuddy/binaries/python/envs/default/Scripts/python.exe` 或本机 miniconda 环境），不要默认 PATH 上的裸 `python` 依赖齐全；本机解释器矩阵与缺依赖差异见 [AGENTS.md](AGENTS.md) §5.1
- **提交前**：`python tools/check_refs.py --all` 必须 rc=0；新增文档要挂进
  `docs/README.md`；改了目录结构要同步本节「项目结构」；完整清单见 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) §4
- **Web 端验证**：`web/aftersale_front/tools/verify_*.mjs` 系列 Playwright 脚本
  （站点巡检 `verify_site.mjs`、图表 `verify_charts.mjs` / `verify_chart_click.mjs` /
  `verify_rank_charts.mjs`、批量功能 `verify_batch_features.mjs` 等；本地仿真 v2 产物
  `serve_dist_v2.mjs`；v2 专用 `web/vue-pure-admin/tools/verify_pure_admin.mjs`）
- **部署脚本密码**：一律从环境变量 `AFT_SSH_PASS` 读取，不落盘、不写命令行历史可见位置

## 已知约束

- `autowork_with_table.py` **仓库内没有对应 `.ui`**（生成链已断，人手维护中）：禁止用 pyuic 重新生成覆盖，改动前先读 `docs/售后期记录页分层改造与UI组织评审2026-10-18.md`
- P2P 功能需要 `frpc.exe` 与主程序在同一目录下
- 完整版与单文件售后面板（`aftersale.exe`）程序可独立运行（完整版内置售后窗口，不调用外部 exe）；但售后数据**是否互通取决于数据库模式**：开启 `mysql_sync.enabled` 时两端连同 Web 端共用同一 MySQL 主库（并非互不影响），关闭时各自读写本地 `database/tables.db`
- 打包排除了 numpy/scipy（避免 MKL DLL 245MB），亚克力效果由 PIL 补丁替代实现
- 单杆视频渲染**禁止调用 cv2 HighGUI**（`destroyAllWindows`/`imshow` 等）：运行环境的 opencv 无 GUI 后端，调用抛异常导致「视频已写盘却报失败」
- 主题样式文件位于 `styles/`，打包时通过 `AutoWork.spec` 的 `datas` 包含；FluentWindow 禁止窗口级 `setStyleSheet`（破坏 Mica）
- 新增模块请遵循单向依赖链，避免循环导入
- 连接日志自动落盘到 `logs/autowork_conn.log`（2MB 轮转）
- 版本号由 `core/version.py` 计算：`get_app_version()` 优先级为 ① 冻结环境（PyInstaller）读取 exe 旁 `version.json` 的 `version` 字段（`build_exe.py` 构建时写入，构建时同时复制到 `dist/AutoWork/version.json` 与 `dist/`）→ ② git 仓库实时算 `{BASE_VERSION}.{git提交数}`，非 `main`/`master` 分支再追加 `-{分支名}`（例如 `3.17.517-refactor/UI-rebuild`）→ ③ 无 git 环境提交数为 0 时得 `{BASE_VERSION}.0`。当前 `BASE_VERSION = "3.17"`（无 git 回退 `3.17.0`）。模块级 `APP_VERSION` 经 `__getattr__` 惰性计算并缓存（首次访问或 `from core.version import APP_VERSION` 时才触发一次 git 子进程）
- 敏感配置（`ssh_pass` / `upload_pass` / `ai_api_keys` 等）经 DPAPI 加密后落盘，换机器或系统用户后需重新填写
- SQLite 与 MySQL 共用表的定义在 `database/schema.py`，两侧均自动迁移补列。设备收款的 MySQL 专用表由 `database/payment_schema.sql` 单独管理，不随客户端启动建表。

## 许可证与第三方授权

本程序是自由软件，可在 **GNU GPL v3（或你选择的更新版本）** 条款下重新分发和/或修改；
全文见根目录 [LICENSE](LICENSE)，中文摘要与第三方组件清单见 [NOTICE](NOTICE)。
因为界面组件库 [PySide6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets)
本身就是 GPLv3，它与本程序作为一个整体分发，所以本项目同样按 GPLv3 授权 ——
这意味着下游可以再分发、可修改、**也可用于商业目的**，唯一条件是一并带上源码与
同等授权，且不得追加限制。

本仓库是公开仓库，即完整对应源码（含 `AutoWork.spec` / `AfterSale.spec` 与
`build_exe.py` 这套构建脚本）随时可获取，任何人可自行复现 exe 产物。

石睿轩创作，由沈喆修改第二版（原始作者已授权重写与再分发）。

依赖组件的许可证原文逐份收在 [licenses/](licenses/) 目录，对照表见
[licenses/INDEX.md](licenses/INDEX.md)。详细说明（义务触发条件、内部使用与对外
分发的区别）见 [docs/GPLv3依赖合规说明.md](docs/GPLv3依赖合规说明.md)。
