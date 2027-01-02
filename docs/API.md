# AutoWork 接口文档

本文档描述 AutoWork 项目各模块的公开接口（类、函数、信号），供开发维护参考。

---

## 目录

- [接口约定与阅读指南](#接口约定与阅读指南)
- [core/ 基础层](#core-基础层)
- [workers/ 后台线程层](#workers-后台线程层)
- [database/ 数据层](#database-数据层)
- [windows/ 独立窗口层](#windows-独立窗口层)
- [main_window/ 主窗口层](#main_window-主窗口层)
- [main_window/ Hub 页面（二级界面）](#main_window-hub-页面二级界面2026-09)
- [win_api/ Windows API 层](#win_api-windows-api-层)
- [windows/tools/ 工具页功能后端](#windowstools-工具页功能后端)
- [p2p.py P2P 工具模块](#p2ppy-p2p-工具模块)
- [Web 端接口（售后面板 Web）](#web-端接口售后面板-web)
- [配置门面 config/（原 settings.json）](#配置门面-config原-settingsjson2026-09-06-拆分)
- [依赖方向](#依赖方向)

---

## 接口约定与阅读指南

> 本节统一全文档的命名、参数、返回、异常与边界表述口径。**约定用于阅读和新增代码对齐，不改变既有函数签名与运行行为**；若正文个别历史接口的字段名与本节通用风格不同（如 Web 的 `columns`/`roomName`/`rid`），以该接口条目和代码为准，不为对齐文档而改线上契约。

### 命名与兼容约定

| 项 | 约定 |
| --- | --- |
| Python 命名 | 模块/函数/方法/参数用 `snake_case`；类与 Qt 控件用 `PascalCase`；常量用 `UPPER_SNAKE_CASE`。私有内部函数/类以下划线 `_` 开头，不属于公开契约，重构可不保兼容 |
| 信号命名 | 沿用各 Worker/页面既有信号名（`result_ready`/`done` 成功、`error`/`failed` 失败、`progress`/`line` 进度、`finished_ok` 完成）。**业务信号禁止命名为 `finished`**：会遮蔽 `QThread.finished` 原生信号导致崩溃（见 `workers/video_enhance_worker.py` 注释与单测约束） |
| 兼容壳（shim） | 大模块下沉/拆子包后保留旧路径同名 re-export 文件（如 `workers/aftersale_worker.py`、`windows/aftersale_panel.py`、`main_window/pivot_page.py`）。旧导入路径为兼容保留，新代码一律从权威实现模块导入，不在 shim 上新增逻辑 |
| Web 字段命名 | 请求/响应 JSON 键保持后端现有命名。已知历史不一致：路径参数写 `{rid}`（URL 形态 `/api/records/{id}` 等价）；`/api/tables/search` 查询参数是 `room` 而返回行键是 `roomName`；`POST /api/stats/query` 结果列表键是 `columns` 而不是 `rows`；`login` 返回的 `user` 是用户名字符串 |

### 参数约定

| 类别 | 约定与边界 |
| --- | --- |
| 桌面分页 | `page_no`/`page` 与 `page_size` 在查询入口经 `database.table_db.clamp_page` 夹逼：页码 ≥1、每页 1~500。注意 `clamp_page` 内部直接 `int()` 转换，非数字字符串会抛 `ValueError`，`None` 抛 `TypeError` |
| `unpaged` 全量查询 | `database/table_db.py` 的部分查询（如 `table_db.query_page`）支持关键字参数 `unpaged=True`，绕过 LIMIT/OFFSET 返回全量 `rows`（返回元组首项为 `len(rows)`）。**仅导出/专用场景使用**，列表页禁止 `unpaged`；售后导出用 `database.aftersale_db.export_xlsx` / `aftersale_excel.export_xlsx` 专用接口 |
| Web 分页 | `GET /api/records` 由 FastAPI `Query` 校验 `page≥1`、`1≤page_size≤200`（默认 `page=1, page_size=50`），越界或类型非整数返回 **422**（不夹逼）；`/api/audit`、`/api/records/recycle` 的 `page_size` 上限为 **100**（默认 20）；`/api/stats/rank` 的 `limit` 为 1~200（默认 10）；`/api/sync/{table}/query` 走 `sync_core.clamp_page_size` **夹逼 1~500（默认 200），非法值回默认 200 不报错** |
| 是/否与布尔 | `resolved` / `is_initiative` / `is_our_problem` 在 MySQL 与接口里都是中文字符串 `"是"` / `"否"`（`""` 空串在写入接口会被当未传跳过；查询筛选传空串表示不筛），**不要传 `0/1` 或 JSON `true/false`**。`is_important` 是 int `0/1`。Python GUI 配置开关一般是 `bool` |
| 日期与周期 | 时间戳字符串 `YYYY-MM-DD HH:MM:SS`；日期 `YYYY-MM-DD`；Web `cycle_start` 参数与周期下拉值为 `yyyy/MM/dd`（带斜杠）。非当前 `CYCLE_TYPE` 合法起点（如 `tue` 模式传周一日期）在查询里命中 **0 条**（`WHERE 1=0` 等价），不是报错 |
| SQL 安全 | 值一律 `%s` 参数化；表名/列名/排序字段必须过白名单（如 `_SORTABLE`、`_DIM`、`TABLE_SPECS`）。模糊搜索关键词在桌面 SQL 侧用 `escape_like_keyword` 转义 `%`/`_`（配 `ESCAPE '!'`）。pymysql 带参执行会做 `query % args` 格式化，SQL 模板中的字面量 `%`（含 `LIKE` 通配符、`DATE_FORMAT` 格式符）须写成 `%%` |

### 返回与信号约定

- **无统一信封**：本项目 Python 接口和 Web JSON **都不包 `{code, msg, data}` 外层**。Web 成功直接返回业务 JSON 对象（dict）；HTTP 状态码非 2xx 即失败。
- **桌面返回形态按入口区分**（不要把某一种当全项目统一返回）：
  - `database/aftersale_queries.query_page`、`database/aftersale_db.query_page`、`table_db.query_page`：返回 **`(total, rows)` 二元组**，`rows` 为行字典列表；
  - 游标分页（`query_page_cursor` / `page_dict_from_cursor`）：返回 **dict**（含 `rows`、游标与页大小等键，具体键名见对应小节）；
  - 写入/更新：按模块返回受影响行数 `int`、自增 `id` 或状态 `bool`（表格「说明」列已逐条注明）。
- **Worker 线程约定**：耗时 IO/DB/ffmpeg 放 `QThread` 或 `QThreadPool`，结果经 Qt 信号回 GUI 线程；`moveToThread`/`QThread` 子类不在工作线程直接操作 QWidget。调用方**必须同时连接成功信号（`done`/`result_ready`）与失败信号（`error`/`failed`）**，否则后台异常静默无提示。取消通常用 `cancel()` / `should_stop()` 协作式标志，取消不当业务错误弹窗（如 `EnhanceCancelled` / `RepairCancelled` 单独分类）。
- **配置读取约定**：`app_settings.get(key, default)` 对 `dict`/`list` 返回 `copy.deepcopy` 副本——改返回值不会写回配置，必须显式调 `app_settings.set(key, value)`（返回 `bool` 表示是否写入成功）落盘。

### 错误与异常约定

**Web 端**错误体分两种：

1. 业务主动抛出的 `HTTPException`：`{"detail": "错误说明字符串"}`（如 `{"detail": "write not enabled"}`）；
2. FastAPI 请求参数校验失败（422）：`{"detail": [{"type": "...", "loc": ["query", "page_size"], "msg": "...", "input": ...}]}`，`detail` 是**数组**不是字符串。客户端解析错误信息时应先判断 `isinstance(detail, list)`。

常见状态码及本项目触发条件：

| 状态码 | 含义与触发场景（售后 Web / 同步 API） | 调用方处理建议 |
| --- | --- | --- |
| 400 | 业务参数不合法：`ids required` / `rows required` / `no writable fields` / `no fields` / `bad dimension` / `bad measure` / `bad chart` / `bad level` / `bad sort` / `bad date` / `prefs too large` 等 | 修正请求体后重发；不要盲目重试 |
| 401 | `invalid credentials`（登录账号/密码错）、`missing token` / `invalid token`（JWT 缺失/过期/签名错）、同步 API 统一 `authentication failed`（设备号/口令/scope 不符） | 重新登录或检查设备凭据；JWT 12h 过期 |
| 403 | 同步写未开放 `sync write disabled`（`SYNC_WRITE_ENABLED` 非 `true`）；上游租赁接口 403 按无权限处理（**不触发重登**） | 检查服务端开关或账号权限 |
| 404 | 接口路径不存在，或 `/api/sync/{table}/...` 表不在 `SUPPORTED_TABLES` 白名单（`unsupported table`） | 核对 URL 与表名 |
| 409 | 乐观锁/状态冲突 `conflict: record changed by another client`；同步表生产未建表 `table not provisioned on server`（未进 `SYNC_AVAILABLE_TABLES`） | 前者重新读取最新行再合并；后者等运维在 `.env` 开通并建表 |
| 422 | FastAPI `Query`/`Body` 约束不满足（如 `page_size=0` 或 `page_size=999`、路径 `rid` 非整数） | 按接口表的范围改参数 |
| 500 | 未捕获服务端异常（如缺 `AUTH_SECRET` 环境变量导致 JWT 签发/解码抛 `KeyError`、生产库字段权限不足、依赖 `pyjwt`/`bcrypt` 缺失抛 `pyjwt missing`/`bcrypt missing`） | 查后端日志；生产环境不要把 500 当业务冲突吞掉 |
| 503 | 开关未开：`WRITE_ENABLED` 非 `true` 时的写接口报 `write not enabled`；`AUTH_ENABLED` 非 `true` 时调 `POST /api/auth/login` 报 `auth not enabled` | 注意这两个开关互相独立，见 Web 接口章节的开关矩阵 |

**桌面端异常与降级**：

- 参数/状态非法抛 `ValueError` / `RuntimeError`（如 `Ledger` 归属超出台数、同步窗口无配置抛 `RuntimeError("MySQL 配置缺失，请先在管理设置中配置")`）。外部资源不可用时，部分底层工具按契约吞异常返回 `False`/`None`（已在条目注明，如 `p2p.is_port_in_use` 返回 `False`、`video_enhance.resolve_output_path` 遇 `skip` 返回 `None`），不要默认所有失败都抛异常。
- MySQL 不可用时：`database/backend.py` 对连接级异常（`OperationalError`/`InterfaceError`，码 `2006`/`2013`）调用 `mark_degraded()` 置全局状态 `DEGRADED`，后续查询路由到本地 SQLite 兜底库；**触发降级的那一次当前 SQL 操作仍会把异常抛给调用方**，由上层 worker 捕获后经 `error` 信号反馈或重试。恢复采用迟滞：连续 `_ONLINE_CONFIRM_N=2` 次探活成功才 `mark_online` 切回，防多线程并发翻转抖动，切回后由 `merge_back` 把本地兜底增量合并回 MySQL。

### 软删除、同步身份、并发与重试边界

- **软删除隔离**：`aftersale_records` 常规查询统一带 `WHERE deleted = 0`；`DELETE /api/records/{rid}` 与批量删除只是把 `deleted` 置 1（软删），返回里的 `"soft": true` 就是这个意思。恢复走 `/api/records/restore`，物理硬删只有 `/api/records/purge`。桌面 `schema.py` 标注软删的表同理用 `deleted=1` 过滤。
- **`record_uuid` 同步身份**：Web `POST /api/records` 与 `batch-import` 由服务端用 `uuid4().hex` 生成 32 位身份，客户端即使在请求体传了 `record_uuid` 也不会进 `_WRITABLE`（被忽略）。回填存量身份用 `database.record_identity.backfill_record_uuids`（幂等，重复旧业务键在写任何行前 fail fast）。
- **乐观锁与 `rowcount` 陷阱**：pymysql 默认连接标志**未开 `CLIENT_FOUND_ROWS`**，`cursor.rowcount` 是「实际改变行数」而非「匹配行数」。因此 `PUT /api/records/{rid}` 出现 `rowcount == 0` → 409 的情况有 3 种：① `id` 不存在；② 带了 `updated_at` 且与库内不一致（真并发冲突）；③ **没带 `updated_at` 且新值与原值完全相同（空更新）**。调用方遇 409 先重查比对，不要直接覆盖。
- **批量写原子性**：`batch-resolve` / `batch-delete` / `restore` / `purge` 按每 500 个 ID 分块、整体包在一个显式事务里（虽 `autocommit=True`，批量函数显式 `begin/commit/rollback`），失败整批回滚。`batch-import` 整批一个事务（单次 ≤500 行），失败不会留下半截批次，**可按整批安全重试**；但 `batch-import` 每次成功都会生成新 `record_uuid`。
- **非幂等写接口的重试风险**：`POST /api/records` 与 `POST /api/records/batch-import` 每次执行都新造 `record_uuid`，**没有业务防重键**。网络超时但服务端已提交时，直接重发 `POST /api/records` 会产生重复售后记录；调用方必须先按 `(room_name, table_no, occurred_at, problem)` 查询确认未落库后再决定是否重发。同样，`PUT /api/user/prefs` 是浅合并（`dict.update`）非整对象覆盖，删键需显式处理。

### 覆盖范围与审计工具

- **本文覆盖**：跨层公共契约模块（`core`/`database`/`workers`/`win_api` 与共享 UI 组件）、`main_window` 的 Hub/壳模块、Web 后端全部 REST 与 `/api/sync` 路由、配置键域路由。各业务面板子包内部仅服务于本包 `page.py`/`hub.py` 拆分的界面子模块（如 `*/view_parts.py`、`*/view.py`、`*/controller.py` 的内部辅助类等）不逐类展开，以所属 Hub 小节说明与源码为准。
- **审计命令**（改公开符号或本节表格后执行）：
  - `python tools/api_doc_audit.py --strict`：**提交前门禁**，`deleted`（文档声明了代码已不存在的函数/类）与 `no_source`（登记模块找不到源文件）必须为空、退出码 `rc=0`；
  - 不带 `--strict` 时输出的 `undocumented`（代码有公开类/函数但本模块条目未提及）与 `missing_modules`（含上文说明不逐类展开的界面内部子模块）是**提示性清单**，不计入门禁退出码；
  - `python tools/check_refs.py --all`：检查文档内 `tools/...` 等仓库相对路径引用，必须 `rc=0`。

---
## core/ 基础层

### core.payment_ledger

设备收款的账期分界是 2026-12。表格原件只读，原始付款方式映射为收费模式，账单类型另列。

| 入口 | 约定 |
| --- | --- |
| `text(value)` / `status(raw)` | 去除两端空格，空值显示“未填”。收款备注保留在原值中，列表归为“已付”。 |
| `channel_label(raw)` | 把 `WX_PAY`、`MANUAL`、`ALI_PAY` 等渠道码（含 `+` 分隔的多渠道）映射为中文标签，空值显示“—”。 |
| `is_test_text(*values)` / `is_test_bill(bill)` | 测试球房判定：合同号或球房名含「测试」、`(test)`/`（test）`、独立 test 词（`(?<![a-z])test(?![a-z])`，避开 Protest 等英文单词）或「多批数据」（如 `1212多批数据` 及其第一批/第二批合同）。 |
| `month_key(year, month)` / `period_of(record)` | 按合法年月生成 YYYY-MM。账单缺年月时从 startTime 取值，无法判定时拒绝覆盖快照。 |
| `Binding(row, club, venue, no, code, owner, mode, state, kind, history)` | 原表行号、球房与桌号等绑定信息，history 存放按月原值。 |
| `Bill(id, contract, club, no, count, state, trial, payable, order, refund=False, pay_count=None, issue="", channel="", order_no="", order_original="", order_price="", rent="", total_rent="", bill_price="", discount_amount="", bill_payable="")` | 单笔租赁账单。退款、设备数和收费设备数参与归属核对；`issue` 非空记录跨订单返回值冲突原因；`channel` 存接口支付渠道原值，`channel_text` 转中文；`order_no` 为业务订单编号 `orderNo`（区别于系统主键 `order`），`order_original`/`order_price` 为订单级减免前原价与实付口径金额，`rent`/`total_rent` 为账单级单台单价与本期总额（不取订单详情 `totalRent`）。新字段均有默认值，兼容旧快照 JSON。 |
| `money_text(value)` | 金额转「350 元」「0.01 元」格式，空值/非法值返回「—」。 |
| `table_share(bill)` | 本期应付参考金额按收费设备数均摊。`payNum` 缺失才按设备数均摊，无法计算返回「—」。均摊值不能视作单桌到账凭证。 |
| `table_rent(bill)` | 返回 `(本桌金额文本, 口径说明)`：优先接口 `rent` 单价；缺失时按减免后金额或 `totalRent` 均摊折算并在说明中注明「折算」。 |
| `read_history(path)` | 从“支付情况”按表头读取 2026-01 至 11 月。展开实际纵向合并，排除测试销售、测试球房名称和空桌号。每条绑定保留来源行号，重复桌号不合并。忽略表内 12 月及以后的支付值。 |
| `confirmed_contracts(meta, period, groups, *, trial=False)` | 按合同号和桌号集合核实合同档案、设备数和租赁绑定，逐份返回合同号、ID、档案与按桌号索引的租赁记录。`trial=True` 查试用档案，设备上的合同号与 ID 须来自同一组字段。 |
| `Ledger(bindings, snapshots, updated, manual_links, table_meta, bridge_by_month, related_bills, billing_starts)` | 各参数均可省略。`imported(rows)` 替换历史表和绑定，按球房、场地号、桌号、台账编号在新旧表中唯一对应时迁移人工归属。整笔无法迁移时保留空行号列表与旧设备信息备查。`synced(period, bills, table_meta)` 替换所选月的完整快照，保留该月合同到桌号的映射 `bridge_by_month`。同一订单的其他月份存入 `related_bills`。桌台附加字段取最新 `table_meta`。旧快照没有分月映射时，按原设备资料初始化历史月份。兼容旧记录的 `with_manual_link(bill_id, rows)` 返回新实例，空行号列表表示主动清除。无效行、同月重复占用或超出可归属台数会抛 `ValueError`。 |
| `Ledger.with_billing_start(club, venue, contract, month, devices)` | 按合同号保存已核实的起收月，`devices` 为球桌管理设备 ID 到桌号的映射。重新预填、刷新清单和同步保留约定。仅球房、场地号、设备 ID 和桌号全部一致时生效，新增或换机不会继承。旧快照默认为空。 |
| `CollectionView.billing_start(row)` | 返回已核实的起收月，其他桌台返回空串。此前各月显示“/”，不计算未付、催款、首次付款和已付仍试用，也不能手动归属。原始账单和 Excel 原值保留，异常实付和退款仍可核对。起收月起按当月账单判断，完整的合同绑定和设备清单逐台一致且设备数等于收费数时允许按严格匹配核对催款。 |
| `Ledger.with_roster(devices)` | 只替换球桌管理清单和退单信息，保留各月账单与历史表。清单存放在 `table_meta["roster"]`。已有清单时，更新清单或重新预填按设备 ID、球房、场地号、桌号迁移人工归属。任一桌无法唯一迁移时整笔保留待核。 |
| `CollectionView(ledger)` | `rows_for(month)` 按月选择统计范围，`device(row)` 返回对应设备资料，`differences` 仅保留需核对的设备差异。测试单和缺合同号、缺球房名的孤立账单不参与核对。`groups(..., pay_state="", channel="", bill_state="")` 支持按账期支付状态、付款渠道中文名、台账状态筛选。匹配次序和异常处理见下文。 |
| `export_xlsx(path, header, rows, sheet_title=...)` | 用 openpyxl 导出 xlsx，返回写入行数。按“支付情况”设置深蓝表头、浅蓝边框、球房分组底色、85% 缩放和全表筛选。冻结首行和前三列，催款球房冻结首行和前两列。每行保留球房和场地号，单元格强制按文本写入，保留编号原文。 |

**跨月补缴与预付**

`Ledger.bills_for(month)` 按账期和系统账单 ID 合并整月快照和跨月明细，同一条明细反复同步只算一次。完整同步某月后改用该月主表。收到同一订单的明确未付、退款或删除信息时撤回对应补缴。若完整月快照仍将该订单标为已付，退款时显示“退款待核”，其他付款记录变更列入待核，避免沿用已失效的付款状态。没有对应明细的其他月份保持原结果。仅凭订单总额、下单时间或覆盖月数字段不能认定某期已付。

2026 年 1 至 11 月以人工表格为底稿。跨月明细已付、金额为正、无退款和字段冲突且归属明确时，该月显示“已付”，退出未付统计和催款。详情与导出保留 Excel 原值、补缴来源、订单号和账单金额。补缴按历史合同和球房核实，合同未命中时要求订单明细有唯一桌号及对应球房。当前设备清单、同球房空闲台数均不能替代旧账期的归属依据。

历史补缴有疑义时保留人工修正，没有修正则沿用表格状态，不产生待核账单或候选桌台。原工作簿、`Binding.history` 和快照中的跨月明细仍可追溯。后续同步或重新预填后重新判断归属。`CollectionView.supplements` 在历史月只包含已确认的补缴，供显示来源、筛选付款渠道和导出使用。接口月保留全部跨月明细。例如补缴 2026 年 9 至 12 月，四个月的账单都能核实时，四个月均显示“已付”。只有订单总额时不推算已付月份。

`CollectionView.can_edit_history(row, month)` 仅允许修改 2026 年 1 至 11 月可唯一识别的台账记录，排除已确认接口补缴和已指定起收月之前的月份。`with_history_edit(row, month, value)` 返回新台账，传 `None` 恢复表格原值。修正按球房、场地、原桌号和台账编号存入 `table_meta.history_edits`，不修改接口月份的判定依据。`history_edit(row, month)` 读取保留的修正，`history_source(row, month)` 标识当前来源。统计、催款、详情和导出按 `payment(row, month)` 的最终结果计算，已核实的接口补缴优先。

`CollectionView.remark(row)` 返回各账期共用的桌台备注，`with_remark(row, value)` 返回修改后的台账。手写内容随清单设备或唯一历史绑定存入 `table_meta.desk_remarks`。空字符串清空显示，保留 `Binding.remark` 和原桌号供重新预填与改号核对。两种修改共用原有的本地保存和共享版本校验。

2027 年 1 月一次结清上年 9 月到当年 1 月，五条已付明细按各自账期生效。1 月预付至 6 月，仅更新这六个月。只有跨月明细、尚无整月快照的接口月标为“跨月订单（部分账单）”，其余桌台仍按未同步处理。预付月份首次核对时沿用同步时的设备绑定，已存的分月映射保留到该月完整同步。

**合同核对**

`Ledger.contract_sources()` 按账期取正式合同、试用合同、租赁设备及球桌清单。完整同步时将同批资料合并存入 `table_meta["contract_sources"]`。刷新清单不会改写之前的核对依据。旧缓存仅有一个完整账期时可沿用原资料，多月旧缓存缺少同期依据的月份要重新同步。仅有跨月付款明细的月份和 2026-11 及以前的历史月份不生成合同核对。

`core/payment_contracts.py` 的 `audit_contracts(model, month, meta)` 按球房、合同号汇总 `ContractIssue`。合同设备数、合同收费数、实际绑定数、账单设备数、账单收费数分别显示，未知数量留空。正式和试用合同分别与在用设备比较，转正前后共用的设备不重复累计。检查生效未绑、绑定未出账、同桌重复或跨合同绑定、台数不符及安装或退单月份与收费矛盾。已核实的免赠、退单、多店统一结算和分段续签分别处理。未来账期不提示漏出账。

合同核对按当期快照处理以下情况。

- 同一份试用档案可能同时出现在正式和试用合同中。仅当合同 ID、球房、合同号、起止日期、设备数和其余档案字段一致，双方收费数都为空且当期无账单时，按一份试用合同核对。2099 年到期本身不影响核对。同一列表重号、档案冲突或已有账单时保留重号告警。
- 绑定数多于合同设备数时，若合同设备数、合同收费数、账单收费数和实际非免赠数一致，且同一笔账单核实了全部绑定与每张免赠桌，允许合同设备数只列收费桌。核对窗口仍显示原始数量。
- 当期球桌清单中能唯一确认的买断桌（`feeStatus=60`）不触发“未出账”。同合同其他收费桌仍逐桌核实，已有账单、设备数量、退单和跨球房绑定等检查照常执行。
- 正式合同覆盖当期、实际绑定为零，且合同和账单的设备数、收费数均为 1 台时，若唯一一笔已付账单有正数实付、已匹配同场地唯一在用桌台且无其他异常，漏绑降为“需核对”。微信与手动支付规则相同。仍绑试用合同、只有候选桌或账单存在争议时保留原级别。核对结果不改写账单归属和设备绑定。
- 仅球房名称不同的合同保留原核对原因，级别降为“需核对”。要求生效合同的编号、ID、设备数与租赁绑定一致，原表同合同的全部桌号与绑定集合一致，且逐桌对应同一场地的在用清单。正式合同还须有一笔台数和桌号均吻合的账单，试用合同须未出账。原表缺合同号、桌号重复或另有异常时保留原级别。`ContractIssue.name_only` 标记这类降级，已有的催款拦截和账单归属不变。

读取球桌清单时用 `database/device_keys.py` 排除空码及退单占位码。在用桌共用设备编码时仅保留重复组的首个清单 ID `duplicate_group`，收款快照不存原始设备编码。只在同一账期已有多台在用设备时提示编码重复。正式合同标记为已删除时不再作为催款依据，仍有对应未付账单时提示核对。

`CollectionView.contract_issues[month]` 存放当期异常，`contract_alerts[row_number, month]` 供逐桌详情定位。级别分为严重、需核对、提醒。严重异常及明确争用同一桌的待核账单通过 `reminder_blocks` 暂停该桌当月催款，月度、年度及催款文案共用 `eligible()`。合同核对不自动分配账单，已确认支付和试用状态照常保留。已到起租日的正式合同已绑收费桌但缺账单时显示“未出账”，只提醒核实出账周期。

**接口月按以下顺序核对。**

1. 优先核对当月合同与设备绑定。合同只对应一笔账单，桌号在各合同与设备清单中唯一，球房、场地、设备 ID、收费标记和台数均能核实，且与账单指定桌号一致时，采用后台绑定。改绑、移除多绑或明确免赠后可替代旧台账及人工归属。未经核实的跨场绑定或多笔账单争用同一桌时保留待核。
2. 缺少完整核实依据时，沿用有效的旧人工归属。账单已有接口冲突，或人工指定的桌号、球房与账单明确给出的信息冲突时，保留人工记录并转入待核。重叠、失效或超额的旧记录也回到待核清单。`manual_records[month]` 供查阅原记录，`manual_matched` 只标记当月实际沿用的人工归属。计算过程不改写 `manual_links` 和 `invalid_manual`。其余按台账编号匹配合同号。常规账单要求候选桌数与 `equipmentNum` 和当月 `payNum` 一致。`payNum` 缺失时只校验设备数，零或非法值不能当缺失处理。合同号、球房、台数一致且有场地号才记入 `strict_matched`。
3. 台账合同号未命中时仍可按设备绑定核对。接口绑定归属记入 `bridge_matched`，显示“合同设备匹配”。后台完整核实并更正旧归属后，收费桌按原有催款条件判断。仅靠接口补齐原表缺行，不扩大催款范围。没有充分证据解释的桌号冲突或台数不符仍整笔待核。
4. 设备资料不足时，仅在球房清单无增减或换场时按同球房、同场地且空闲桌数等于设备数兜底，记入 `club_matched`。账单明确提供桌号时，所有自动匹配都须符合该桌号。
   若合同所列历史桌号已全部移出、当月账单未指定桌号且没有设备绑定，同球房同场地仅剩一台在用桌，默认只提示“待核对”。仅当球桌管理、租赁清单均只有这一桌，唯一生效合同与当月唯一账单的设备和收费数均为一台，且设备和合同未晚于该账期时，才允许按球房展示付款状态，仍不自动催款。历史补缴仍按旧账期核对。
5. 台数不一致、同桌同月多单争用、桌号复用、返回字段冲突等按整笔待核，保存在 `unmatched` 和 `reasons[bill_id]`。`conflicts[(行号, 账期)]` 记录候选账单。相关桌台显示“待核对”，该笔不计入已付、未付、催款或首次付款。无匹配且无歧义时，优先检查已生效的退单日期。符合生效合同已绑未出账条件的桌台显示“未出账”。新装设备按下文的绑定规则判断。已关联设备延续历史的“买断”“退单”“免赠”，其余已同步月显示“无合同”，未同步月显示“待同步”。

**多店共用一份合同**

租赁设备统一登记在签约球房名下时，球桌管理可保留不同场地号。至少一个场地与签约球房同名，其余场地须同名或为“签约球房名（某某店）”，兼容半角括号。同一场地的球房名称须一致。逐台核对租赁设备的 `contractId`、`contractNo`、球房和桌号。合同在该月已开始且生效，合同设备数、账单设备数、实际绑定数一致，合同及账单的收费设备数均等于非免赠桌数时，按绑定桌台核对。仅凭同一台账编号不能跨场分配付款。

各店保留原场地和桌号，共用同一份合同。免赠桌单列，其余桌按账单记录已付或未付，归属记入 `bridge_matched`。接口月搜索编号时，除台账编号外也匹配设备当前合同编号及当月已核实的账单合同号，包含免赠桌。统一结算的未付账单只计入逐桌未付，暂不按场地生成催款。旧版只有一个完整账期且清单正常时，可从该期保存的资料核验。多期旧数据需要分别同步相应账期。

**免赠核对**

`CollectionView.is_gift(row, month)` 读取同步该月时球桌管理 `listext` 的 `feeStatus=50`。不按数量差额或旧表收费模式指定免赠桌。合同、设备 ID、球房、场地、桌号和全部绑定可核实，且非免赠桌数等于正数 `payNum` 时，允许 `equipmentNum` 为全部绑定数或仅收费桌数。免赠桌放入 `gifts`，显示“免赠”，不分摊金额、不计入已付、未付或催款，也不能新增人工归属。其余桌台按账单支付状态判断。免赠与收费台数冲突仍需核对。刷新清单或同步其他月不改变已保存的分月标记。

“选月未付”在 2026-11 及以前按补缴核对后的状态统计，2026-12 起按接口账单核对，仍处于试用合同期的设备不计未付。“催款球房”按场地号汇总，要求球房和场地号齐全，排除桌号重复。所有账期都须核实唯一的正式合同，核对球房和合同状态，账期不得早于起租月，且系统日期已到实际起租日。历史月用原台账编号核对，限场地唯一、生效中的月收、季收、年收。接口月用当期账单合同号核对，要求账单未付、明确非试用、应付金额为正、无退款标记。旧缓存缺合同档案、合同号重复、只有试用合同、起租日期缺失或无效时均不催款，逐桌明细保留原支付状态。球桌管理已退单的设备保留在逐桌明细中，不计入催款。自动催款要求场地唯一且属于 `strict_matched`，接口有 `payNum` 时须与实际收费桌数一致，缺失时沿用旧规则。沿用的旧人工归属仍受收费设备数上限约束。复制文案不会发送消息。

**设备拆除与合同失效**

部分设备拆除后，账单的 `equipmentNum` 可能仍含退单桌。仅当生效合同的设备数、合同和账单的收费数、当月实际绑定数及非免赠桌数全部一致，且同场地原台账多出的每一桌均能唯一核实时，才按剩余绑定桌收费。多出的桌台须已解除租赁绑定，球桌管理为 `status=2`，退单日期在合同开始后且不晚于账期末。退单桌保留在明细中，不参与分摊和催款。比如账单列 3 台、收费 2 台，合同和绑定也均为 2 台，若第 3 台满足退单条件，则只有 2 台继承账单的付款状态。原账单设备数保留为 3。

退单依据随整月同步保存。旧快照须有该月的收费和绑定记录，且最新合同与当月绑定桌号一致才能补核。仅刷新清单不重算已保存的退单依据。退单日期缺失、仍有绑定或台数差额不能完全解释时，整笔继续待核。

合同为 `EXPIRED` 时，所选月已付账单保留，未付账单跳过。账单本身标记 `delFlag=2` 时从当月有效账单中排除。球桌清单确认退单日期后，`CollectionView.cancellation_date(row, month)` 按设备 ID 查 `table_meta.cancellation_periods`。自退单当月起，无账单和已有未付账单的接口月份都显示“退单”，不计入未付和催款，范围包括本次同步以外的远期缓存。详情保留退单日期和原账单。退单前欠款、历史预填、已付、退款及待核记录不改。设备恢复在用且核实退单后绑定的新正式合同后，从新合同起租月恢复账单判断。

`sync_months(period)` 返回所选月及前后各一个月，跳过 2026-12 之前的历史月份。`Ledger.synced_window(batches, table_meta)` 按账期保留各自的设备绑定和收费依据。已有账单却返回全月空结果时保留该月旧记录并在页脚提示，其他月份照常更新。只同步一期的 `Ledger.synced` 仍拒绝用空结果替换旧账单。整批请求取消或失败不落库。

“已付仍试用”列出有付款记录且仍标为试用的绑定。取得清单后排除已退单和仅存于历史台账的桌台，保留历史付款。清单中新装设备在安装前且没有账单的接口月显示“/”。`CollectionView.trial_source(row)` 优先显示仍适用的试用合同，其次取最近已匹配账单的明确 isTrial 值，缺失时用原表收费模式。接口月的已付候选要求 paymentState 为 1 且 payableAmount 为正，零元和退款记录不作收款凭证。首个已付月按账期展示，精确到账时间及当前设备状态仍需后台复核。

### core.payment_year

`PaymentYear(model, year)` 汇总所选自然年 1 至 12 月的 `CollectionView`。每月按 `rows_for(month)` 取桌台，全年按绑定行去重。同桌号不同设备保留各自的行，只在部分月份存在的绑定，其余月份显示“/”。未同步月份不推断欠款，跨月补缴按对应账期计算。

`groups(keyword="", owner="", mode="", *, pay_state="", channel="", bill_state="")` 返回逐桌明细、未付桌台、可催款球房和已付仍试用四组记录。筛选条件须在同一月命中。逐桌明细显示入选桌台的全年状态，`paid_months(row)`、`unpaid_months(row)` 分别统计已付、未付月数，一桌可同时计入两组。催款按球房和场地汇总，`due_months(row)` 只取当前筛选命中且当月符合 `eligible` 的账期。试用核对仅取年内有付款凭据、当前仍标为试用的桌台。

### core.payment_roster

`DeviceRoster(history, devices, resolutions=())` 对照历史台账和最近一次完整球桌清单。2026-11 及以前每行对应一条原台账绑定。2026-12 起按设备 ID 逐台展示，含退单和手动版本，排除公司测试球房。各接口月共用最新清单，分月账单和合同设备映射分别保存。首次还没有清单时暂用历史绑定，页面提示数据来源。

`Ledger.with_difference_resolution(entry, note="")` 支持确认原表多录和同场地球房更名，备注最多 100 字，传入 `None` 逐条撤销。处理记录保存在 `table_meta.difference_resolutions`，沿用共享台账的版本校验。确认后从 `CollectionView.differences` 移到 `resolved_differences`，`difference_note(entry)` 返回处理说明。“确认多录”只适用于唯一的“仅历史台账”行。

“场地不符”只有在两侧桌号唯一、场地号相同且非空、两个名称均已填且不同时才允许“确认更名”。`Ledger.with_difference_resolutions(entries, note="")` 支持同场地、同一对新旧球房名称的多桌一次保存，任一条已变化则整批取消。更名确认在原历史行标识上增加当前球房名和设备 ID，换机、再次改名、换场或无法唯一定位时失效。清单使用当前球房名称并复用历史行号，年度按一桌汇总。历史名称、历史付款及补缴匹配依据保留。接口月仍按设备和当月合同绑定核实，不从旧合同编号推定付款。确认和撤销时，接口月人工归属按同一设备 ID 迁移。

同步账单、更新清单和重新预填时，按历史球房、场地号、桌号和台账编号核对，不依赖行号。原记录消失、同号设备重新出现或无法唯一识别时，清除旧确认，按最新数据重新判断差异。其他类型的差异不能通过“确认多录”排除。

两侧桌号各自唯一、球桌管理的球房和场地号齐全、历史已填字段与当前一致时，沿用台账行号。2026-12 起，历史空缺的球房和场地号按球桌管理补齐，仅用于接口月份。旧快照中按负设备 ID 保存的人工归属随同一设备转到对应台账行号。历史月份、原表和补缴匹配依据不变。

补齐场地后仍按合同和当月账单核对，不能仅凭同名球房的付款认定该桌已付。账单球房不符、收费数量不一致时仍进“冲突核对”。补齐场地的桌台不延续原表买断、退单或免赠，已同步月没有对应账单且无冲突时显示“无合同”。球桌管理退单日期已生效时优先显示“退单”。

手动版换自动版时，同一桌号在清单和台账各有两条记录，球房和场地号均一致，旧设备为手动退单（`tableType=2, status=2`），新设备为自动在用（`tableType=1, status=0`），且两台建档时间可核实先后，才按台账中唯一无编号的退单行和有编号的生效行分别配对。两台都计入清单，未满足条件的重号仍列入差异。旧手动版未提供退单日期时，从自动版建档月起，无明确账单的接口月份显示“退单”，日期保留空值。自动版台账标记试用、设备合同编号一致，且已安装、尚未到合同开始月，已同步无对应账单且无冲突时显示“试用”。

换版前人工确认的账单按原设备 ID 保留。接口月自动匹配排除已换版的旧手动版，换版球房不能仅凭剩余桌数分摊。自动版建档前的账单、台账合同和当月绑定冲突的账单均需核对。历史月份仍按原台账处理。

无法配对的设备在内部用设备 ID 的相反数区分，`row_label(number)` 分别展示设备 ID 和历史行号。旧球房的付款记录不转给新球房。

`CollectionView.trial_contract(row, month)` 从 2026-12 起按已同步账期查找该设备的试用合同。设备档案的试用合同 ID 或同球房的唯一合同编号用于核实绑定，正式合同和试用合同的数字 ID 分开处理。`table_meta.trial_bindings` 保存球房、桌号、清单设备 ID、合同编号、开始时间及转正月份。试用到期、解绑或后续列表不再返回该合同，仍沿用原设备的试用记录。同球房其他桌转正不影响本桌。拆除或退单停止延续，设备绑定正式合同后从正式合同起租月核对账单。仍在试用的桌台即使出现已付账单也显示“试用”，正金额实付保留在“已付仍试用”和账单详情中。退款和归属冲突仍按原规则待核。详情和支付记录按所选账期展示试用合同编号。

已同步月份中，新装在用桌与已确认改号的桌台按当前桌号核实合同。场地完整、桌号唯一，租赁设备能按球房和桌号唯一核实未绑合同，且当期没有试用合同、绑定、相关账单或同球房生效未分配的合同时，显示“无合同”。改号保留旧桌号和历史收款记录。能核实生效收费合同已绑定但本月没有账单时显示“未出账”。设备身份不明或账单归属有争议时保留“待核对”。只有关联到待核账单的桌台才在详情中提供“冲突核对”入口。已生效的退单仍优先，未同步月份显示“待同步”。“无合同”“未出账”和“待核对”都不计入催款。

历史台账固定到 2026-11。当前清单中桌号唯一、场地完整且原表无同号记录的设备正常进入逐桌明细，不计入设备差异，导出时设备差异栏显示“—”。合同归属、付款和催款规则不变。

`Ledger.renumbered(history_row, device_id)` 只接受人工确认、球房和场地相同、桌号唯一的对应关系。新号没有台账行时，更正本机桌号并备注“原桌号 改为 新桌号”。历史补缴仍可用原桌号匹配。新号已有台账行时，两行都保留备注和各自的合同、付款状态，只从设备差异中排除已确认的原桌号。绑定设备 ID 或场地变化时重新核对。预填同一原表时按场地与桌号恢复更正，不依赖历史行号。逐桌明细可按旧号搜索，列表、详情和导出同步展示备注。

`DeskDifference(kind, current, history, candidates)` 分为仅历史台账、场地缺失、场地不符、重复桌号。“仅历史台账”表示原表有桌号，当前完整清单没有同号设备。保留历史收款记录，不认定退单，不将账款转给同场地其他设备。球桌管理缺少球房或场地号列为场地缺失。当前场地完整但历史已填字段与之冲突时列为场地不符。仅历史场地缺失且已补齐的设备不计差异。重复桌号按当前设备逐台列出，历史候选行只供核对。

### core.app_paths

应用路径解析（兼容 PyInstaller 打包）。

| 函数 | 签名 | 说明 |
|------|------|------|
| `get_app_dir()` | `() -> str` | 获取应用根目录。开发环境=项目根；打包环境=exe 所在目录 |
| `get_resource_dir()` | `() -> str` | 获取只读资源目录（styles/ 等）。打包环境=`sys._MEIPASS`（_internal/） |

---

### core.conn_logger

SSH/SFTP 连接统一文件日志 + Qt 消息处理器。

#### 类 `ConnLogger`

线程安全的文件日志器，单文件超过 2MB 自动轮转。

| 方法 | 签名 | 说明 |
|------|------|------|
| `info(op, msg, **kw)` | 记录 INFO 级别日志 | kw 可含 host/port/user |
| `error(op, msg, **kw)` | 记录 ERROR 级别日志 | 同上 |
| `exception(op, msg, exc, **kw)` | 记录异常（含完整调用栈） | exc 为异常对象 |

**模块级单例**：`conn_logger = ConnLogger()`

#### 模块级函数

| 函数 | 说明 |
|------|------|
| `qt_message_handler(msg_type, context, message)` | Qt 消息处理器：将 Warning/Critical/Fatal 级别消息落盘；经 `qInstallMessageHandler` 注册 |

---

### core.utils

通用工具函数。

| 函数/常量 | 签名 | 说明 |
|-----------|------|------|
| `classify_conn_error(e)` | `(Exception) -> str` | 将网络异常转为中文用户友好提示 |
| `natural_sort_key(s)` | `(str) -> list` | 自然排序 key（数字段按数值比较） |
| `safe_close_transport(transport, join_timeout=3)` | `(Transport, float) -> None` | 安全关闭 paramiko Transport：close + 有界 join；仍未退出（判活看线程 is_alive）时放入 `_retired_transports` 保活到线程结束。GUI 线程调用请传 `join_timeout=0` 避免阻塞事件循环 |
| `close_ssh_client(client, join_timeout=0)` | `(SSHClient, float) -> None` | 幂等关闭 `paramiko.SSHClient` 及其 Transport（默认 GUI 非阻塞 `join_timeout=0`，不向外抛异常） |
| `release_qthread(worker, pending_set)` | `(QThread, set) -> None` | 把运行中的 QThread 挂入 `pending_set` 强引用保活，线程 finished 后自动摘除并 deleteLater（含已结束分流与连接后复核，防 QThread 运行中被析构触发 0xC0000409）；纯鸭子类型实现 |
| `qobject_alive(obj)` | `(object) -> bool` | 用 `shiboken6.isValid` 判断包装器对应的 C++ 对象是否仍存活（`deleteLater` 后返回 False 不抛错；纯 Python 测试替身返回 True），顶层不 import Qt |
| `qthread_running(w)` | `(QThread?) -> bool` | 安全判断线程是否在运行：先过 `qobject_alive` 再调 `isRunning()`，C++ 已销毁时返回 False 绝不抛 RuntimeError；清理 `_health_worker`/`_connect_worker` 等缓存引用时应优先用它，并在 `finished` 回调里同步清空实例属性 |
| `install_paramiko_console_filter()` | `() -> bool` | 给 `paramiko.transport` logger 装安静 Handler（纯 stdlib logging，不触发 paramiko 导入，幂等）：只吞掉 banner 握手断连的多行 traceback（真实连接失败已由 worker 走 `conn_logger` 与 InfoBar 反馈），其余日志照常输出到 stderr |
| `cleanup_log_dir(dir_path, max_files=500, max_age_days=30, suffix='.log')` | `(str, int, int, str) -> int` | 日志目录闭环清理（超龄/超量），返回删除文件数，失败静默降级 |
| `show_info_bar(message, message_type="info", title=None, duration=2500, parent=None, bottom_offset=0, key=None, action=None)` | `(...) -> InfoBar` | **统一 InfoBar 提示**：位置固定 BOTTOM_RIGHT，标题按类型自动映射（success→成功/info→提示/warning→警告/error→错误），默认时长 2500ms（<=0 常驻）；parent 缺省取当前活动窗口；返回 bar 实例供追加 Action/Widget。`action=(文案, 回调)` 给新建提示条挂右侧按钮，点击先执行回调再关闭；`key` 复用同业务提示条时只原地更新标题与正文（沿用首次时长及动作）；`bottom_offset` 为向上抬升的像素数 |
| `launch_sibling_app(exe_name, args=None)` | `(str, list?) -> bool` | 拉起同包分发的独立 exe（如 aftersale.exe），开发环境自动映射到 dist/，失败返回 False |
| `PARAMIKO_AVAILABLE` | `bool` | paramiko 是否可用（环境探测） |
| `RETRYABLE_KEYWORDS` | `tuple` | 可重试错误关键词 |
| `RETRY_MAX` | `int = 5` | 最大重试次数 |
| `RETRY_DELAY` | `int = 2` | 重试间隔（秒） |

> 提示规范：全项目 InfoBar 显示统一走 `show_info_bar()`，禁止各模块直调 `InfoBar.success/error/...`（样式、位置、标题映射、时长集中维护）。主窗口 `MainWindow._show_info_bar` 为兼容入口，内部转调本函数。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `clip_base_name(fname: str)` | `(fname: str) -> str` | 截取文件名 'kd' 之前的部分作为基础名，找不到 kd 时去掉扩展名。 |
| `parse_upload_conn_settings(settings: dict)` | `(settings: dict) -> tuple` | 从设置字典解析上传目标 (host, port, remote_dir, username, password)；端口非法回退 22。 |
| `validate_form_required(form, parent=None, show_fn=None)` | `(form, parent=None, show_fn=None) -> bool` | 校验表单必填项；缺失时弹提示并聚焦首个缺失控件，返回是否通过。 |

---

### core.acrylic_patch

亚克力效果 PIL 替代补丁。在 `main.py` 最顶部导入：

```python
import core.acrylic_patch  # noqa: F401
```

- 使用 `importlib.util.find_spec('numpy')` 零副作用探测
- numpy/scipy 不可用时注入 PIL 实现的 `gaussianBlur` 到 `sys.modules['qfluentwidgets.common.image_utils']`
- 必须在 qfluentwidgets 任何导入之前执行

---

### core.perf

运行时性能开关中心（亚克力/动画/表格平滑滚动，切换即时生效，经 `core.app_settings` 门面持久化到 `config/perf.json`；兼容旧字段 `performance_mode` 与旧 settings.json 键位自动迁移）。纯配置解析已下沉 `core.perf_settings`，诊断文本格式化已下沉 `core.perf_diagnostics`，Mica/亚克力/hover/页面切换/菜单/表格滚动/弹窗补丁执行已分别下沉对应 `core.perf_patch_*` 模块；本模块保留读取/缓存、环境探测、阈值判定、快照构建/阴影恢复与旧 API。

#### 全局开关

| 函数 | 签名 | 说明 |
|------|------|------|
| `is_acrylic_enabled()` | `() -> bool` | 亚克力磨砂效果是否开启（默认 true） |
| `set_acrylic_enabled(enabled)` | `(bool)` | 设置亚克力开关（持久化 + 生效） |
| `is_animation_enabled()` | `() -> bool` | 菜单弹出动画是否开启（默认 true） |
| `set_animation_enabled(enabled)` | `(bool)` | 设置动画开关（持久化 + 生效） |
| `is_performance_mode()` | `() -> bool` | 兼容旧接口：亚克力关闭即视为性能模式 |
| `is_table_smooth_scroll_enabled()` | `() -> bool` | TableWidget 平滑滚动动画是否开启（**默认关闭**：大表格逐帧重绘卡顿） |
| `set_table_smooth_scroll_enabled(enabled)` | `(bool)` | 设置全局表格平滑滚动开关（持久化 + 生效） |
| `invalidate_cache()` | `()` | 使运行时缓存失效（下次读取重载 config/perf.json） |

#### 面板级覆盖（面板开关单独生效，未设置回退全局）

| 函数 | 签名 | 说明 |
|------|------|------|
| `get_table_smooth(panel=None)` | `(str?) -> bool` | 生效的表格平滑滚动；panel ∈ aftersale/video/management/payment/remote |
| `set_table_smooth(panel, enabled)` | `(str?, bool)` | 设置面板级（panel 非空，键 `perf_table_smooth_<panel>`）或全局开关 |
| `apply_table_smooth_mode(table, panel=None)` | `(TableWidget, str?)` | 把当前生效值应用到单个 TableWidget（开=LINEAR / 关=NO_SMOOTH，即时） |
| `apply_table_smooth_globally()` | `()` | 全局开关变更后刷新所有已打开窗口的表格（按 覆盖→全局 逐窗生效） |
| `get_animation(panel=None)` | `(str?) -> bool` | 生效的弹出动画；panel ∈ aftersale/video |
| `set_animation(panel, enabled)` | `(str?, bool)` | 设置面板级或全局动画开关 |

#### 中央补丁（main.py 启动时调用一次，幂等）

| 函数 | 说明 |
|------|------|
| `patch_menu_animation()` | 拦截 qfluentwidgets 菜单/ComboBox 下拉弹出动画，按「面板覆盖→全局」生效值降级 |
| `patch_dialog_animation()` | 拦截 MaskDialogBase 弹窗淡入/淡出：动画关闭时直接显示（规避整窗离屏渲染卡顿） |
| `patch_table_hover_repaint()` | 拦截 TableWidget hover 重绘：鼠标扫过行只重绘新旧两行条带（替代库默认整视口重绘，≈1/23 面积） |
| `patch_mica_policy()` | 云母环境兜底（2026-09-24）：DWM 在 **RDP 会话** / **系统透明效果关闭**（含省电模式自动关）时静默不渲染 Mica backdrop，而 qfw 已把窗口背景置全透明 → "同一份产物有的电脑没云母"。命中时双层短路——①`FluentWidget.setMicaEffectEnabled` 开关路径强制不开（背景保持实色）；②`WindowsWindowEffect.setMicaEffect` no-op（FluentWidget 基类 FramelessWindow 在 Win11 分支构造时**绕过开关直调**此方法，必须一并拦）。判定：`mica_block_reason()` ∈ below-win11 / rdp-session / transparency-off / ''（支持）。环境支持时零 patch；不支持时窗口回退纯主题色背景，日志记 `[perf] Mica 云母已禁用（原因）` |

#### 轻量表格委托（LeanTableDelegate 开关，配 `core.lean_table_delegate`）

| 函数 | 说明 |
|------|------|
| `is_lean_delegate_enabled()` | 是否启用轻量表格委托（**默认开启**；关闭即回退 qfluentwidgets 自带委托） |
| `set_lean_delegate_enabled(enabled)` | 设置轻量委托开关并持久化；已打开的表格一并切换（即时生效） |
| `patch_lean_table_delegate()` | 新建的 qfluentwidgets 表格自动挂轻量委托（幂等，启动时调用一次） |
| `apply_lean_delegate_globally()` | 按当前开关刷新所有已存在表格的委托（设置页切换后立即生效） |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `apply_table_blit(table)` | `(table)` | 把位块搬移修复应用到单个表格：条带必须在每次重布局后重新预留。 |
| `apply_table_blit_globally()` | `()` | 按当前开关刷新所有已存在表格。现场遍历而不是维护弱引用注册表：表格随页面反复创建销毁，注册表很容易拖住已关闭的表格，遍历一次的成本远低于一次泄漏与一批幽灵表格。 |
| `degrade_diagnostics_text()` | `() -> str` | 降级判定诊断摘要。 |
| `detect_system_scale_percent()` | `() -> 'int \| None'` | 读取系统缩放百分比。 |
| `get_auto_degrade_pixels()` | `()` | 自适应阈值。方向刻意是「基准/本机」：本机越慢，rate 越大，倍率越小，阈值越低，于是更早进入降级。上下限夹取是防止一次异常标定把阈值推到 120 万以下或 2400 万以上，那等于永久降级或永久不降级。 |
| `get_dialog_fade_mode()` | `() -> str` | - 'auto'：自动选择 —— 大屏性能模式 → 'direct'；超阈值→ 'snapshot'；其余 → 'card'。 |
| `get_dpi_degrade_pixels()` | `() -> int` | 自动降级阈值。这里是「显式配置 → 静态默认」，不含自适应层。配置里没写 perf_dpi_degrade_pixels 时返回静态默认 600 万，并记下「未显式指定」，供自适应层判断能否接管。 |
| `get_dpi_stack_warning()` | `() -> 'str \| None'` | 读取「应用内缩放 × 系统缩放」叠加告警。供设置页「界面缩放」行内提示消费。 |
| `get_effective_degrade_pixels()` | `() -> int` | 当前实际生效的降级阈值：0 = 关闭降级。 |
| `is_bigscreen_mode()` | `() -> bool` | 「大屏性能模式」：True = 无视像素阈值强制全量降级。与阈值的组合语义：开启 → 弹窗/切换/菜单动画一律降级；关闭 → 回到自动判定。切换即时生效，供设置页一键开关使用。 |
| `is_degrade_adaptive_enabled()` | `() -> bool` | 自适应阈值开关。默认开是因为静态阈值只在标定机上验证过，其它机器需要靠倍率纠偏；真出现标定异常时可以关掉它退回固定 600 万，作为应急逃生门。关掉 → 完全退回静态 600 万。 |
| `is_table_blit_enabled()` | `() -> bool` | 表格滚动「位块搬移」修复开关：四边外 6px 屏幕采色要求多点 RGB 完全一致，子页滑入动画、悬浮条/tooltip 压边或间距不足时极易判 ``no_bg`` 失效，且失败后不再随滚动重试。现在标定必须过两道防线：近纯黑拒采 +间隔二次复核，两次采样完全一致才启用。 |
| `is_table_smooth_animating(table)` | `(table) -> bool` | 售后时间驱动平滑动画是否正在播放。 |
| `make_smooth_wheel_controller(widget, vertical: bool=True)` | `(widget, vertical: bool=True)` | 为非表格滚动容器创建售后时间驱动滚轮控制器。 |
| `measure_raster_rate_ms_per_mpx()` | `()` | 实测本机「整面半透明合成」吞吐：工作量与基准机标定时逐条相同：1414×1414 ARGB32 源图以 painter.setOpacity(0.5) 混合到同尺寸目标图，热身 2 轮后取 3 轮中位。 |
| `patch_acrylic_downsample()` | `()` | 亚克力模糊降采样补丁。 |
| `patch_switch_animation()` | `()` | 统一页面切换过渡补丁。 |
| `patch_table_scroll_blit()` | `()` | 表格滚动位块搬移补丁。 |
| `resolve_dialog_fade_mode(dlg=None)` | `(dlg=None) -> str` | 解析本次弹窗实际使用的实现：其余：显式四值照还，'auto' → 'card'。 |
| `screen_physical_pixels(widget)` | `(widget) -> int` | widget 所在屏幕的物理像素数。 |
| `set_bigscreen_mode(enabled: bool)` | `(enabled: bool)` | 设置大屏性能模式并立即持久化。不刷新已打开窗口：所有判定都在下次绘制/弹窗/切页时现场读取，这里重刷只会重复一遍下次必然要做的工作。 |
| `set_dpi_stack_warning(app_scale: int, sys_scale: int)` | `(app_scale: int, sys_scale: int)` | 记录「应用内缩放 × 系统缩放」叠加告警。双 150% → 实际 dpr 2.25 → 物理像素 ×5，可把任何机器推入「未响应」量级。告警信息落连接日志 + 供设置页「界面缩放」行内提示。 |
| `set_table_blit_enabled(enabled: bool)` | `(enabled: bool)` | 设置位块搬移修复并持久化；已打开的表格即时生效。 |
| `stop_table_smooth_animation(table)` | `(table)` | 外部主动停止售后时间驱动平滑动画。 |
| `table_blit_status()` | `() -> dict` | 汇总当前存活表格的位块搬移状态。判定以运行期事实为准，不看记账字段 —— 这样任何绕过 apply_table_blit 的路径都能被发现。遍历顶层窗口现场找表格，不缓存引用。 |
| `table_blit_status_text()` | `() -> str` | 把 table_blit_status 汇总成一行中文。 |
| `window_physical_pixels(widget)` | `(widget) -> int` | widget 所属顶层窗口的物理像素数。DPR 平方而不是一次方：宽高都按设备像素比放大，整窗像素数是两个方向之积，所以 150% 缩放是 2.25 倍而不是 1.5 倍，这也是双重缩放会迅速压垮渲染的原因。 |

---

### core.perf_settings

性能选项纯解析（B1 第一步），从 `core/perf.py` 下沉。不 import Qt / qfluentwidgets / core.perf；core.perf 负责读取 `app_settings` 与维护缓存，本模块只做纯函数。

| 函数 | 签名 | 说明 |
|------|------|------|
| `default_global_settings()` | `() -> dict` | 默认全局开关副本（亚克力/动画开，表格平滑关，轻量委托开） |
| `resolve_global_settings(data)` | `(dict) -> dict` | 解析 perf 域顶层键，兼容旧 `performance_mode`；返回 acrylic/animation/table_smooth/lean_delegate |
| `panel_overrides(data, keys)` | `(dict, dict) -> dict` | 提取面板级覆盖 `{panel: bool}`，未设置的面板不出现 |
| `effective_value(global_value, overrides, panel)` | `(bool, dict, str) -> bool` | 指定面板有覆盖则用覆盖，否则回退全局 |

---

### core.perf_diagnostics

性能诊断文本纯格式化（B1 第二步），从 `core/perf.py` 下沉。不 import Qt / core.perf；core.perf 负责采集状态与异常兜底。

| 函数 | 签名 | 说明 |
|------|------|------|
| `format_table_blit_status(status)` | `(dict) -> str` | 表格滚动加速状态行：关闭文案/已生效计数/未取底色提示 |
| `format_degrade_diagnostics(limit, explicit, auto_pixels, raster_rate, ref_ms_per_mpx, bigscreen)` | `-> str` | 自动降级阈值诊断行：关闭/配置指定/自适应/静态默认 + 大屏模式后缀 |

---

### core.perf_patch_mica

Mica 云母环境兜底补丁（B1 patch 层第一片），从 `core/perf.py` 下沉。只接收已判定的 `reason`，不探测系统环境、不读配置；`core.perf` 保留 `patch_mica_policy` 旧入口。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_mica_policy(reason, log=None)` | `(str, callable?) -> None` | reason 为空时保持库原行为；非空时短路 `FluentWidget.setMicaEffectEnabled` 与 `WindowsWindowEffect.setMicaEffect`，并通过 `log` 记录 |

---

### core.perf_patch_acrylic

亚克力模糊降采样补丁（B1 patch 层第二片），从 `core/perf.py` 下沉。只安装 `AcrylicBrush.setImage` 补丁，不依赖 core.perf / 配置。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_acrylic_downsample_patch()` | `() -> None` | 幂等安装：`blurPicSize is None` 时置 `(450,450)`，避免主线程全分辨率高斯模糊 |

---

### core.perf_patch_table_hover

表格 hover 条带重绘补丁（B1 patch 层第三片），从 `core/perf.py` 下沉。不依赖 core.perf / 配置。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_table_hover_patch()` | `() -> None` | 幂等替换 `TableBase._setHoverRow`：hover 行变化时只重绘新旧两行水平条带，而非整视口 |

---

### core.perf_patch_switch

大屏页面切换直切补丁（B1 patch 层第四片），从 `core/perf.py` 下沉。阈值判定由 core.perf 注入，保留 `_over_dpi_degrade` monkeypatch 点。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_switch_animation_patch(over_degrade)` | `(callable) -> None` | 幂等替换 `PopUpAniStackedWidget.setCurrentIndex`：over_degrade 回调为真时走 `QStackedWidget` 基类直切，跳过 250ms 滑入动画 |

---

### core.perf_patch_menu

菜单弹出动画降级补丁（B1 patch 层第五片），从 `core/perf.py` 下沉。判定回调由 core.perf 注入，保留 `get_animation` / `_over_dpi_degrade` monkeypatch 点。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_menu_animation_patch(animation_enabled, over_degrade)` | `(callable, callable) -> None` | 幂等替换 `MenuAnimationManager.make`：动画关或超阈值 → NONE；否则 DROP_DOWN/PULL_UP → FADE_IN_* |

---

### core.perf_patch_table_scroll

表格滚动位块搬移补丁（B1 patch 层第六片），从 `core/perf.py` 下沉。`apply_table_blit` 由 core.perf 注入，保留其 monkeypatch 点。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_table_scroll_blit_patch(apply_blit)` | `(callable) -> None` | 幂等包装 `TableBase.__init__` / `updateGeometries` 后调用 apply_blit；主题切换清空 `_perf_blit_bg` 并重应用 |

---

### core.perf_patch_dialog

弹窗淡入/淡出降级补丁（B1 patch 层第七片），从 `core/perf.py` 下沉。快照构建、阴影恢复、模式解析与动画开关仍由 core.perf 注入，保留既有 monkeypatch 点。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_dialog_animation_patch(animation_enabled, over_degrade, resolve_mode, restore_shadow, start_snapshot_fade, cleanup_snapshot_fade)` | `-> None` | 幂等替换 `MaskDialogBase.showEvent` / `done`：按 direct/snapshot/card 路径处理淡入淡出；回调由 core.perf 提供 |

---

### core.app_settings

**配置门面（2026-09-06 起 settings.json 已拆分下线）**：原单文件 settings.json 的 51+ 顶层键按域拆分为 `config/` 目录 8 个域文件，本模块是唯一读写入口（按键自动路由 + 进程缓存 + RLock + 敏感域透明 DPAPI 加解密）。

#### 域文件映射（`DOMAIN_FILES`）

| 域 | 文件 | 代表键 | 加密 |
|----|------|--------|------|
| aftersale | config/aftersale.json | `aftersale_cycle`、`aftersale_quick_phrases`、`aftersale_last_creator/resolver` | 否 |
| perf | config/perf.json | `perf_acrylic`、`perf_animation`、`perf_table_smooth*` | 否 |
| database | config/database.json | `mysql_sync`、`data_retention` | ✅ DPAPI |
| credentials | config/credentials.json | `ssh_pass`、`upload_*`、`api_credentials`、`ai_api_keys`、`frpc_server`、`deepseek_api_key` | ✅ DPAPI |
| ui | config/ui.json | `theme_*`、`font_*`、`dpi_scale`、`classic_layout`、`log_highlight_rules` | 否 |
| paths | config/paths.json | `exe_dir`、`videos_dir` 等 11 个路径键 | 否 |
| remote | config/remote.json | `remote_sessions`、`tcp_servers`、`restore_remote_sessions` | 否 |
| misc | config/misc.json | `web_port` 及一切未登记键兜底 | 否 |

未在 `KEY_DOMAIN` 登记的键一律归 misc 域（动态键如 `shortcut_*`、`ssh_commands`、`local_web` 即走此兜底，调用方无需登记）。

| 函数 | 签名 | 说明 |
|------|------|------|
| `get(key, default=None)` | `(str, Any) -> Any` | 按键读配置（自动路由所属域；容器值返回深拷贝防缓存污染） |
| `set(key, value)` | `(str, Any) -> bool` | 按键合并写（域内其他键不动；加密域自动加密落盘） |
| `remove(key)` | `(str) -> bool` | 按键删除（迁移清理旧字段等场景） |
| `get_domain(domain)` | `(str) -> dict` | 整域明文副本（深拷贝） |
| `update_domain(domain, data)` | `(str, dict) -> bool` | 锁内读现值→覆盖同键→落盘→失效缓存 |
| `replace_domain(domain, data)` | `(str, dict) -> bool` | 整域覆写（不合并） |
| `get_merged()` | `() -> dict` | 全域合并视图，**语义等同旧 settings.json 整文件**（明文），供「读整文件后多处取键」的调用点零逻辑改动迁移 |
| `invalidate_cache()` | `()` | 清空进程缓存（外部手改配置文件后的刷新入口） |
| `domain_of(key)` | `(str) -> str` | 键所属域 |
| `config_dir()` / `domain_path(domain)` / `legacy_settings_path()` | `() -> str` | config/ 目录 / 域文件路径 / 旧 settings.json 路径 |
| `migrate_legacy()` | `() -> bool` | 旧 settings.json 按域分拣 + 敏感字段加密 + 改名 `.bak`（幂等，只补缺键不覆盖新值） |

**迁移约定**：任何读写前惰性触发 `_ensure_migrated()`——应用首启自动完成拆分（旧文件保留为 settings.json.bak 可回滚），升级用户无感。**例外**：`database/backend.py` 与 `database/data_retention.py` 为避免导入 core 包触发 PySide6 依赖链，直接读 `config/database.json`（字段级只读，不经门面）。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `backup_root()` | `() -> str` | 外置配置备份根目录。默认落 %LOCALAPPDATA%\AutoWork\config_backup；无 LOCALAPPDATA 时退回系统临时目录。环境变量 BACKUP_DIR_ENV 可显式指定。 |
| `recover_missing_config_dir()` | `() -> str` | 启动自愈：若 exe 旁 config/ 缺失或无任何域 json，从更新前备份自动恢复。 |
| `snapshot_for_update(app_dir: str)` | `(app_dir: str) -> str` | 更新安装前打一份带时间戳的配置外置快照。复制 config/ 与根目录 frp 持久配置到 %LOCALAPPDATA% 下独立目录；任何异常只记日志不抛出——快照是保险，不能反过来阻断正常升级。 |

---

### core.local_web_server

本地售后面板 Web 服务：daemon 线程托管前端静态页 + 反代云端 API，浏览器访问 `http://localhost:<port>`。GUI 主程序启动时调用，失败仅记日志不影响桌面功能。

| 函数 | 签名 | 说明 |
|------|------|------|
| `start_local_web_server(settings)` | `(dict) -> dict` | 按 `settings['local_web']`（缺省 enabled=True, port=8787）启动，幂等；返回 `{started, url, ...}` |
| `stop_local_web_server()` | `()` | 停止服务（程序退出时由 atexit 自动调用） |

---

### core.frps_admin

frps admin API 感知客户端（frps 0.65 v1 端点，**只读**，二期 P0）。权威数据源 `GET /api/proxy/xtcp`：现场 frpc 注册 xtcp proxy 且控制连接存活 ⇔ status=online。另经 `GET /api/serverinfo`（概览）与 `GET /api/proxy/{type}` ×8 + `GET /api/clients`（frps 网页面板 Proxies 页同源清单，best-effort）扩展展示。

**状态口径**（`online()` 返回值）：`online`（名单内且在线，放行建会话）/ `offline`（名单内但掉线）/ `unregistered`（名单内无此 snk）；感知不可用返回 `None`——调用方必须按「未知」回退纯本地行为，绝不阻塞连接。

**设计约束**：纯 GET 零写端点；连续 3 次失败熔断静默 60s（只停请求不清缓存，缓存超 TTL 90s 后查询自动降级为未知）；凭据走 credentials 域（DPAPI），仅内存持有；HTTP 强制空 `ProxyHandler` 直连（绕本机调试代理）。

#### 类 `FrpsAdminClient`

frps 感知客户端（进程级单例，主线程 QTimer 周期刷新；感知 HTTP 一律在后台线程执行，绝不阻塞 GUI）。

**信号**：`proxies_changed` dict（xtcp 名单更新，失效时发空字典。用 `online` 区分未注册与无法感知）、`serverinfo_changed` object（概览，失败发 None）、`all_proxies_changed` dict（全类型清单）、`channel_state_changed` str（ok/unreachable/unauthorized/error/unconfigured）、`refresh_finished` str（request_refresh 完成回执，queued 投递主线程供 UI 一次性反馈）。

| 方法 | 签名 | 说明 |
|------|------|------|
| `start()` | `()` | 启动周期感知（配置缺失/关闭时状态 unconfigured，不报错） |
| `stop()` | `()` | 停止周期感知 |
| `restart_timer()` | `()` | 配置面板改 URL/凭据/间隔后热生效（清缓存重读配置并立即感知一次） |
| `request_refresh()` | `()` | 后台线程执行 refresh（定时器周期与「立即感知/测试连接」统一入口；完成经 refresh_finished 回执） |
| `refresh()` | `() -> str` | 同步拉取 xtcp 名单并返回通道状态（熔断静默期内直接返回当前状态不发请求） |
| `online(snk)` | `(str) -> str?` | 优先匹配全名，再匹配唯一的 `.snk` 后缀。有效名单返回 online、offline 或 unregistered。通道异常、缓存超过 90 秒、同名歧义或状态不明时返回 None |
| `info(snk)` | `(str) -> dict?` | 按相同的匹配规则返回当前代理的连接数、上线时间与流量，无唯一匹配时返回 None |
| `serverinfo()` | `() -> dict?` | frps 概览（version/bindPort/curConns/clientCounts/流量/proxyTypeCounts） |
| `all_proxies()` | `() -> dict` | 全类型代理清单 {type: [proxy,…]}（proxy 字段含 name/user/clientID/status/conf 等）；过期返回空 dict |
| `client_version(client_id)` | `(str) -> str` | proxy.clientID → frpc 版本（网页面板 ClientVersion 列同源） |
| `snapshot()` | `() -> dict` | UI 一次性快照（state/fresh/age_sec/proxies/serverinfo，总览表与球桌页富集用） |
| `configured()` | `() -> bool` | 是否已配置 base_url |

**模块级单例**：`get_frps_client()`（懒建；首次获取不自动 start，由 UI 初始化显式启动）。

---

### core.frp_p2p

本机 XTCP 打洞与 STUN 诊断只依赖 AutoWork 和现有 frpc。

| 接口 | 说明 |
|------|------|
| `port_bound(port)` | 通过回环绑定判断本地端口占用，不建立 TCP 连接。绑定状态不证明远端可用 |
| `stun_endpoint(value)` | 校验主机名、IPv4 或方括号 IPv6 加端口。留空使用 frpc 默认值，错误抛出 `ValueError` |
| `stun_result(output)` | 解析本机 `frpc nathole discover` 输出，返回可用性和诊断文字。只提取 NAT 类型和行为，不显示内外网地址 |
| `PunchHistory` | 以访客名归集 frpc 明确的打洞结果。`feed` 分流拼接日志，`begin`、`finish` 和 `cancel` 标记手动连接窗口，`reset_process` 清除未完成的记录，`stats` 返回统计快照 |

会话总览的打洞统计保存在内存中。打洞成功率的分母取最近 500 次可识别的 frpc 打洞结果，包括预检、准备、交换或打洞失败。首次和含重试成功率的分母另取最近 500 个出现过打洞结果且已经完成的手动连接请求。一次请求可以有多次打洞。连接复用、取消和没有结果日志的请求不进入这两个请求级指标。平均耗时和 P95 从开始前台准备算到收到首条打洞成功日志，包含重试等待。SSH 服务响应与登录成功另行判断。

### core.visitor_probe

XTCP 访客从本地建连开始计时，到收到完整的 SSH 服务端版本行为止。这个耗时包含打洞、转发和目标服务响应。探测不发送登录凭据，也不验证主机身份或登录权限。

后台串行探测，每轮结束后默认等 30 秒。活跃会话参加周期探测，最近使用或关闭的隧道保活 15 分钟，最短间隔 60 秒。每个目标每小时最多记录 12 次后台失败，失败后至少等 60 秒。其他隧道按需连接，手动探测可检查全部符合条件的目标。

首次、预热和失败后的探测限时 8 秒，常规响应默认限时 1500 毫秒。首次成功计入样本，首次失败只提示待复测。其后默认连续 3 次失败判为异常，收到新响应后解除。每个目标保留最近 120 次有效尝试。过期后清空窗口。有效期取 90 秒、三个探测间隔、参与调度目标的串行超时预算加两个间隔中的最大值，避免长轮询反复触发首次探测。

均值与 P95 只统计成功耗时，P95 取升序第 `ceil(0.95 × 成功数)` 项。成功率分母包含失败。优要求均值 ≤60 毫秒且成功率 >95%，良要求 ≤150 毫秒且 ≥90%，一般要求 ≤300 毫秒且 ≥80%，其余有响应的目标为差。连续失败达到阈值后隐藏均值与 P95，保留窗口成功率。

| 函数 | 签名 | 说明 |
|------|------|------|
| `tcp_connect_rtt_ms(host, port, timeout_ms)` | `(str, int, int) -> float?` | 仅作 TCP 监听诊断，不纳入隧道质量 |
| `ssh_response_ms(host, port, timeout_ms)` | `(str, int, int) -> float?` | 返回收到 SSH 版本行的耗时，单位毫秒。超时、错误协议或提前断开时返回 None |

#### 类 `VisitorProber`

管理器在主线程发布当前可探测的目标。frpc 停止、访客停用、frps 明确离线或未注册时移除目标。管理通道不可用时，允许通过 SSH 响应独立验证。测试可注入返回 `{snk: bindPort}` 的 `targets_provider`。

**信号**：`sample` (snk, response_ms，失败为 None)、`changed`（一轮探测完成，UI 刷新触发）、`verdict_changed` snk（判定翻转 ok↔bad 时告警刷新）。

| 方法 | 签名 | 说明 |
|------|------|------|
| `start()` / `stop()` | `()` | 启停后台探测，停止后丢弃未完成的自动探测结果 |
| `run_once()` | `()` | 串行探测一轮。手动与自动探测共用互斥锁，已有任务时跳过重复请求 |
| `set_activity(active, recent)` | `(set, dict)` | 发布会话中目标和最近使用目标的单调时钟截止时间 |
| `warm_targets()` | `() -> dict` | 返回当前有保活需求且已到期的目标 |
| `reserve(target, enabled)` | `(tuple, bool)` | 标记或释放前台占用，后台探测在重试期间让行 |
| `prepare_ssh(snk, target, cancel)` | `-> float?` | 前台等待版本行，失败后依次等待 2 秒、5 秒再试，最多重试两次。`retrying` 信号携带访客名、目标和重试序号 |
| `prewarm(snk, target)` | `-> float?` | 和质量探测共用本地连接检查，预热结果独立于周期统计 |
| `set_targets(targets)` | `(dict)` | 更新 `{snk: (bindPort, 标识)}`，移除旧目标的样本并拒收其迟到结果 |
| `interval_sec` | `int` | 当前轮询间隔，单位秒 |
| `stats(snk)` | `(str) -> dict` | 返回 verdict、grade、avg_ms、p95_ms、samples、ok、recent、cold_timeout 和 idle |
| `verdict(snk)` | `(str) -> str` | 当前判定 ok/bad/unknown |

**模块级单例**：`get_prober()`。

预热和质量探测共用 `ssh_response_ms`。预热成功只记录本次运行的预热状态，独立于质量样本。

---

### core.updater

自动更新核心逻辑（纯逻辑层，无 Qt 依赖，可单测；线程与信号适配在 `workers/update_worker.py`，UI 编排在 `main_window/update_mixin.py`）。链路：检查 → 下载 → 校验 → 解压 staging → 拉起外部 updater → 主程序退出 → updater 三向原子换位 → 重启 → 回执消费（`update_result.log` 防死循环绝不重试）。SOP 见 docs/auto_update_research.md §7.4。

**关键常量**：`DEFAULT_UPDATE_BASE_URL`（生产更新源）、`CHANNEL_AUTOWORK` / `CHANNEL_AFTERSALE`（渠道名）、`PENDING_FLAG`（`.update-pending` 安装发起标记）、`RESULT_LOG`（updater 回执）、`STAGING_DIRNAME`（`_update_staging`）、`EXCLUDE_DIRS`（更新覆盖时排除的用户数据目录 config/logs/database）。

| 函数 | 说明 |
|------|------|
| `parse_version(v)` | 解析 `3.11.273-branch` → (3,11,273)；用 search 容忍 `v` 前缀（match 会解析成 (0,0,0) 致**永不更新**）；失败返回 (0,0,0) |
| `is_newer(remote, local)` | 远端版本是否新于本地 |
| `fetch_latest(base_url, channel, timeout=8.0)` | 拉 latest.json 抽取 channel 条目（兼容 channels/扁平两形态）；⚠️ 校验响应确实是 JSON——nginx SPA try_files 回退会以 200+text/html 返回首页 |
| `check_update(base_url, local_version, channel)` | 有新版本返回 latest 条目（附加 `_resolved_url` / `_remote_version`），否则 None |
| `sha256_of_file(path, chunk=256KB)` | 分块计算文件 sha256 |
| `download_file(url, dest, expect_sha256="", timeout=20.0, progress_cb=None, should_stop=None)` | 流式下载到 `.part` → 校验 sha256 → 原子改名；`should_stop` 回调返回 True 时中止（删 .part 抛 InterruptedError）；⚠️ Content-Type 含 HTML 即抛错（拦截 SPA 回退假包） |
| `verify_and_extract_zip(zip_path, dest_dir)` | zip 完整性校验 + 防 zip-slip 越界路径 + 解压；坏包抛 ValueError |
| `flatten_extract_root(dest_dir, main_exe="")` | onedir zip 常带一层顶级目录，返回真正含主 exe 的安装根 |
| `manifest_diff(files, local_root)` | 增量清单与本地 sha256 对比，返回需下载条目 |
| `download_incremental(base_url, files, staging_dir, progress_cb=None, should_stop=None)` | 逐文件下载到 staging（保持相对路径），进度为跨文件全局累计 |
| `build_bat(install_dir, staging_dir, main_exe, wait_pid, mode, result_log="", new_dir="", bak_dir="")` | 渲染 updater bat（所有路径生成期内联，运行期零参数零引号风险；外部命令全部 System32 绝对路径防 PATH 污染；vbs 引号用 Chr(34) 拼） |
| `write_updater_scripts(work_dir, install_dir, staging_dir, main_exe, wait_pid, mode)` | 写 update.bat + launcher.vbs（GBK 落盘；bat 放 %TEMP% 不进安装目录——整目录 rename 不能把 updater 卷进去） |
| `mark_update_pending(app_dir, info)` | 写 `.update-pending` 安装发起标记（重启后消费） |
| `consume_update_receipt(app_dir)` | 启动时消费回执；无 pending 返回 None；有 pending 无回执（updater 没跑完）返回失败并清理——**绝不重试安装**，防「每次启动重试失败」死循环 |
| `launch_updater(app_dir, staging_dir, main_exe, mode="full", pending_info=None, pid=None, work_dir="")` | 写标记 → 生成脚本 → vbs 隐藏拉起（失败回退直跑 bat 闪黑窗）；调用方成功后应尽快退出主程序 |
| `launch_updater_and_exit(...)` | `launch_updater` 兼容封装（拉起后返回 True） |
| `resolve_mode(entry, local_version)` | full/incremental 决策：本地低于 `min_version` 时增量强制降级全量 |
| `resolve_package_url(base_url, entry)` | package.url → 绝对下载地址 |
| `prepare_update(base_url, entry, app_dir, main_exe="", progress_cb=None, should_stop=None, local_version="")` | 下载 + 校验 + 解压 staging（full/incremental）；staging 放安装目录同级（同卷 move 才瞬时）；失败清理脏 staging，zip 保留复用 |
| `get_install_info()` | {app_dir, main_exe, frozen, local_version} |
| `get_update_base_url(settings_get=None)` | 更新源地址（`update_base_url` 配置优先，默认生产地址） |

---

### core.log_rules

日志高亮规则：默认值与编译函数。自原 settings_dialog 迁移（2026-09-07 项目清理）。

**常量**：`DEFAULT_LOG_RULES` —— 默认规则列表 `[{name, pattern, color, notify}]`：「错误」（红，通知）/「警告」（橙，静默）/「返回」「加分」「add」（旧版硬编码关键词迁移，橙，静默）。

| 函数 | 签名 | 说明 |
|------|------|------|
| `compile_log_rules(raw_rules)` | `(list) -> list` | 把规则配置编译为可匹配对象列表（非法正则跳过不抛错） |

---

### core.endpoints

远端服务默认地址常量单一来源（运行时代码统一引用，避免公网 IP 散落在多个模块）。

**常量**：`DEFAULT_SERVER_HOST`（默认 `49.235.34.253`）、`DEFAULT_SERVER_BASE_URL`（`http://{DEFAULT_SERVER_HOST}`）、`DEFAULT_UPDATE_BASE_URL`（`{DEFAULT_SERVER_BASE_URL}/update`）。

---

### core.log_setup

标准 `logging` 文件落地配置：补齐根 logger 无 Handler 时 `info` 全丢、`warning` 只进 stderr 的缺口。

| 函数 | 签名 | 说明 |
|------|------|------|
| `setup_logging(app_dir=None, level=logging.INFO)` | `(str \| None, int) -> str` | 把根 logger 接到 `logs/autowork.log`（2MB 轮转 ×3，UTF-8），返回日志文件绝对路径；按路径幂等，路径变更自动替换旧 Handler，同时静默 `paramiko`/`urllib3` 噪音并开启 `logging.captureWarnings(True)` |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `redact_log_text(text: str)` | `(text: str) -> str` | 写入日志和读取旧日志时隐藏常见凭据。 |

---

### core.lean_table_delegate

轻量表格委托 LeanTableDelegate（滚动性能优化 P0-1）：保留 qfluentwidgets 表格全部视觉，仅替换文本绘制路径（去掉逐 cell 控件级绘制开销），大表格滚动帧率显著提升。开关与全局挂载见 `core.perf` 轻量委托组（`patch_lean_table_delegate` 启动时幂等挂载，设置页可即时切换回退）。

#### 类 `LeanTableDelegate`

继承 qfluentwidgets `TableItemDelegate`，仅覆写 `paint`：文本走原生 QStyle 绘制路径，勾选列/富文本语义不变；配合 `core/ops_link_delegate.py` 的 OpsLeanDelegate 提供操作列链接形态。

---

### core.ops_link_delegate

表格「操作列」文字链接委托：单元格内自绘多段可点击文本（零子控件，rebuild 无 cellWidget 卡顿问题）。**常量**：`LINKS_ROLE`（UserRole+2，链接定义存 item data）。

#### 类 `OpsLeanDelegate(_OpsLinkMixin, LeanTableDelegate)` / `OpsPlainDelegate(_OpsLinkMixin, TableItemDelegate)`

- `OpsLeanDelegate`：轻量文本绘制 + 操作列文字链接（**默认形态**）
- `OpsPlainDelegate`：库委托绘制 + 操作列文字链接（轻量委托关闭时的回退形态）
- `_OpsLinkMixin`（内部混入）：`init_ops_links` 绑定点击回调、`eventFilter` 悬停反馈与吞双击、`editorEvent` 命中判定、`teardown_ops_links` 委托被取代时摘过滤器防残留实例响应

| 函数 | 签名 | 说明 |
|------|------|------|
| `install_ops_links(table, handler)` | `(TableWidget, callable) -> delegate` | 把表格当前委托换成带操作链接的同族委托，返回新委托 |
| `rebuild_ops_delegate(table)` | `(TableWidget)` | `core.perf` 全局刷新委托时调用（保持链接能力不丢） |

---

### core.switch_cn_patch

SwitchButton 状态文本中文化补丁：qfluentwidgets SwitchButton 默认状态文本为英文 "On"/"Off"，本补丁统一改为中文「开/关」。

| 函数 | 签名 | 说明 |
|------|------|------|
| `patch_switch_cn_text()` | `()` | 状态文本中文化（幂等，重复调用无害；main.py 启动时调用） |

---

### core.spin_fit_patch

qfw `SpinBox` 宽度自适应补丁（2026-10-04）：qfluentwidgets 的 `SpinBox`（`InlineSpinBoxBase`）关掉 Qt 原生按钮（setButtonSymbols(NoButtons)）、把自绘上下按钮叠在控件右侧，**Qt 因此不为文本预留按钮空间**；本项目这些控件普遍写死 setFixedWidth(100~150)，放大字号（统一设置页可运行时调用 QApplication.setFont）后数字会钻到箭头下面（用户截图：TCP 端口 "9897" 只看见一半）。实测（微软雅黑）按钮区恒 71px（up 31 + down 31 + spacing 5 + 右边距 4），文本左内边距 11px ⇒ 宽度须 ≥ 文本宽 + 92。

| 函数/类 | 签名 | 说明 |
|---------|------|------|
| `spin_width_for(spin, sample="65535")` | `(QWidget, str) -> int` | 按控件当前字体算「文本 + 间隙 + 按钮区」所需宽度（px） |
| `FittedSpinBox` | `(parent=None, sample="65535")` | 宽度随字体自适应的 `SpinBox`；`set_fit_sample(text)` / `refit(min_width=None)`（`min_width` 作设计稿定宽下限） |

已接入：`windows/remote_session/remote_hub.py`（TCP 直连端口、XTCP 本地端口、隧道配置 serverPort）、`main_window/tool_hub.py`（端口占用）、`windows/tools/port_fake.py`、`windows/aftersale/settings.py`（周期天数）、`main_window/setting_cards.py::make_spinbox`（设置页数字，`width` 参数降为下限）。回归 `tests/test_spin_fit.py`；冒烟 `tools/smoke/smoke_port_spin_fit.py`。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `FittedDoubleSpinBox(parent=None, sample: str='24.0')` | `(parent=None, sample: str='24.0')` | 小数版自适应微调框：工时这类 0.5 步进的量。qfw `SpinBox` 没有 setDecimals，0.5 步进只能落在 DoubleSpinBox 上；宽度算法与整数版完全一致，所以共用 mixin。 |
| `FittedSpinBox(parent=None, sample: str='65535')` | `(parent=None, sample: str='65535')` | 宽度随字体自适应的整数 SpinBox。Args:sample: 该控件可能出现的最长文本。构造后若改了 range/suffix，可再调:meth:`refit` 重算。 |

---

### core.frp_remote

frpc 管理 + 统一远程会话中心（XTCP 隧道 / SSH / SFTP / RDP 会话协调）。

| 函数/常量 | 签名 | 说明 |
|-----------|------|------|
| `get_session_manager()` | `() -> RemoteSessionManager` | 获取全局会话管理器单例 |
| `SOURCE_MANUAL` / `SOURCE_SNK` / `SOURCE_TABLE` | `str` | visitor 来源标记（手工添加 / snk 快捷 / 球桌库选择） |

#### 类 `RemoteSessionManager(QObject)`

| 信号 | 类型 | 说明 |
|------|------|------|
| `log_message` | `Signal(str)` | frpc 日志转发（主窗口日志区订阅） |
| `frpc_state_changed` | `Signal(bool)` | frpc 运行状态变化 |
| `tunnel_issue_changed` | `Signal(str, str)` | (snk, "lost"/"ok") 隧道失联/恢复翻转（P2-5，`report_tunnel_issue` 上报去重后发出） |
| `tunnel_notice_requested` | `Signal(str, str)` | (snk, state) 转给 UI 层：由 `windows.remote_session.tunnel_notice.install` 监听并给已打开面板加/撤提示条；core 不再 import windows |
| `punch_changed` | `Signal()` | 打洞结果或请求统计发生变化 |
| `prewarmed` | `Signal(list)` | 预热成功的 snk 列表（预热线程 queued 回主线程，标记 `prewarmedAt` 仅内存态） |
| `async_done` | `Signal(int, object)` | 后台任务结果分发（P0-2：`_run_bg` 后台线程 emit，`_on_bg_done` 在 GUI 线程按 seq 分发 on_done/on_error） |

| 方法 | 说明 |
|------|------|
| `open_session(kind, snk, table_id, notifier=None, source="")` | 建立远程会话（kind: ssh/sftp/rdp），自动确保 frpc 运行与隧道就绪；受理即 InfoBar 反馈，先检查本地端口绑定，再通过 `prepare_tunnel` 等待 SSH 响应；预检 frps 缓存过期时**挂起 + `request_refresh` 后台感知，回执后经 `_on_refresh_finished_resume` 续接**（P0-1，2026-09-24，不再同步阻塞 GUI） |
| `open_direct_session(kind, host, port, name="", notifier=None, username=None, password=None)` | **TCP 直连会话**（2026-09-24，不经 frpc）：对任意 host:port 开 SSH/SFTP 面板（远程页「连接」TCP 模式与 frps 代理 tcp 页签「直连」用）；**凭据显式传入优先，`None` 才回退 `settings.ssh_user/ssh_pass`（2026-10-04）**——远程页 TCP 卡传 `tcp_ssh_user/tcp_ssh_pass` 的主机凭据，frps 代理页不传即沿用设备凭据；进全局会话窗口；host/port 校验失败与 paramiko 缺失走 `_notify` 拒绝 |
| `open_panel_session(kind, host, port, username=None, password=None, *, server_name="", start_dir="", default_remote_path=None, default_local_path=None, notifier=None, direct=False)` | `direct` 标记直连来源，会话保存、恢复和互跳时保留该标记。按目标建面板进全局唯一会话窗口（`RemoteMixin` 各按钮/会话恢复共用）：经 `_build_session_panel` 走 `SessionUi` 构造并自动接好 SFTP⇄终端双向跳转，返回面板或 None |
| `resolve_sftp_local_dir(server_name, videos_dir=None)` / `table_id_from_server_name(server_name)` | 模块级纯函数：从会话别名（`球桌号（snk）` / `球桌号(...)`）提取球桌号并映射 `videos_dir/{球桌号}`（目录不存在返回 None），供 `_do_open` 与 `RemoteMixin` 共用 |
| `_do_open(kind, snk, table_id, port, notifier=None, host=None, username=None, password=None)` | 会话面板的实际创建点（内部）：`username/password` 为 `None` 时回退 `settings.ssh_user/ssh_pass`；省略 host 表示本机隧道，显式 host 表示直连，即使目标是本机也单独管理；面板构造委托注入的 UI 工厂（B2） |
| `set_session_ui(ui)` | 注入会话面板/窗口工厂（B2）：main_window 启动时注入 `SessionUi`；core 只按鸭子类型调 `create_*`，不再 import windows |
| `_require_session_ui()` | 取已注入的工厂；未注入时抛 `RuntimeError`，由 `_do_open`/`_open_terminal_from_sftp` 接住转成 InfoBar 提示（内部） |
| `frps_server_addr()` | frps 服务器地址（`frpc_server.serverAddr`，缺省回退默认值）——frps 代理视图 tcp 页签直连的目标主机 |
| `disconnect_visitor(server_name)` | 隧道面板「断开连接」：仅 frpc 运行中生效（返回 ok/not_running/not_found/error），先关相关会话再把 visitor 置 `disabled` 态并 apply 摘除隧道、释放端口；**注册与持久化保留**（记录落 `frpc_xtcp_disabled.json` 侧车，不进 frpc TOML），重新连接自动恢复启用，绝不自动启动 frpc |
| `delete_visitor(server_name)` | 隧道面板「删除 snk」：从注册表与持久化文件（含 disabled 侧车）彻底移除，frpc 未运行时也可执行且不启动 frpc |
| `ensure_visitor_async(snk, table_id="", source="", on_ready=None, on_error=None)` | `ensure_visitor` 异步包装（P0-1）：复用且端口在听→GUI 线程同步回调零延迟；需补齐/注册→`apply_async` 后台；on_ready(port, cold_start) / on_error(exc) 均 GUI 线程回调 |
| `apply_async(on_done, on_error=None)` | apply 异步包装（P0-2）：仅热重载分支（HTTP 往返）真后台；停/重启 frpc 涉及 QProcess 留 GUI 线程；result 语义同 apply |
| `disconnect_visitor_async(server_name, on_done)` / `delete_visitor_async(server_name, on_done)` | 断开/删除的异步包装（P0-2）：门控与置标记仍在 GUI 线程毫秒级完成，apply 移后台；on_done(result) 在 GUI 线程收到与同步版相同的结果码；apply 失败自动回滚 disabled 标记 |
| `active_count()` | 启用中（非 disabled）隧道数——静默预连必要性判定 |
| `autostart()` | 开机静默预连：自动拉起 frpc 恢复启用隧道（返回 started/restarted/reloaded/skipped_running/skipped_no_tunnel/failed），绝不弹窗抛错；失败自动**有界重试**（P1-2：60s/120s 各一次，成功清零并补预热）；配置键 `frp_autostart`（misc 域，默认开） |
| `schedule_autostart(callback)` | 延迟 6 秒执行启动回调，期间手动停止或退出会取消该次预连 |
| `stop_frpc()` | 停止进程并作废挂起的预检、监听等待、自动重试与重载回调，保留注册表 |
| `prepare_tunnel(snk, port, kind, on_ready, notifier=None)` | 同访客的 SSH 和 SFTP 连接共用一次后台准备流程。只重试读取 SSH 版本行，验证通过后在主线程各打开一个会话。停止、离线、删除或更改目标会取消请求 |
| `punch_stats(name=None)` | 返回指定访客或全局的打洞次数、成功次数、手动请求数、首次及含重试成功次数、平均耗时和 P95 |
| `prewarm_async()` | 对活跃和最近使用的目标串行等待 SSH 版本行，限时 8 秒。仅当前目标的成功结果可标记 `prewarmedAt`，不持久化 |
| `prewarm_when_ready()` | frpc 启动后每 200 毫秒检查待预热目标的端口绑定，最多等 8 秒后预热 |
| `wait_ports_ready(ports, on_ready, on_deadline=None)` | 轮询本地端口监听就绪：全部就绪立即回调，超上限走 `on_deadline`（缺省落 on_ready） |
| `report_tunnel_issue(snk, lost)` | 管理器处理进程意外退出、明确离线和连续探测失败，状态变化才发 `tunnel_issue_changed`。仅凭管理通道不可用或名单恢复在线不能解除告警 |
| `notify_tunnel_issue(snk, state)` | 只发 `tunnel_notice_requested` 信号；UI 层 `tunnel_notice.install` 负责查端口和给面板加/撤提示条（B2：core 不再 import windows） |
| `sessions_on_port(port)` / `is_transferring_on_port(port)` | 仅匹配本机隧道的会话及 SFTP 传输，排除同端口直连 |
| `close_sessions_on_port(port, reason)` / `close_tunnel_sessions(reason)` / `close_all_sessions(reason)` | 分别关闭指定隧道、所有隧道或全部会话，返回关闭数量。停止 frpc 时保留直连 |
| `shutdown()` | 停止 frpc 并关闭全局会话窗口（主窗口 closeEvent 调用） |

**P1-1 意外退出自愈**：frpc 崩溃/被回收且注册表仍有启用隧道时，按 5s→30s→2min 退避自动重启（`_on_frpc_finished` → `_schedule_recover` → `_recover_frpc`）；上次进程健康运行 ≥60s 即清零失败计数（长跑偶崩仍秒级首档恢复），三档用尽放弃到手动路径。恢复成功自动补预热。

#### 类 `FrpRemoteBridge(QObject)`

主窗口注入的远程桥接（`window()._remote_bridge`），供管理面板等子窗口委托建立会话。

---

### core.secrets

敏感配置 DPAPI 加解密（Windows 环境），其他平台自动降级为明文透传。

| 函数 | 签名 | 说明 |
|------|------|------|
| `dpapi_available()` | `() -> bool` | DPAPI 是否可用（仅 Windows） |
| `encrypt_secret(value)` | `(str) -> str` | 加密单个值，返回 `"enc:base64"`；空值/非字符串/加密失败原样返回 |
| `decrypt_secret(value)` | `(str) -> str` | 解密单个值；无 `enc:` 前缀原样返回，密文损坏（换用户/机器）返回空串 |
| `encrypt_settings(settings)` | `(dict) -> dict` | 返回敏感字段已加密的副本（不修改入参） |
| `decrypt_settings(settings)` | `(dict) -> dict` | 返回敏感字段已解密的副本（不修改入参） |
| `has_plaintext_secret(settings)` | `(dict) -> bool` | 检测是否存在未加密的敏感值（自动迁移判断用） |
| `migrate_settings_file(path=None)` | `(str?) -> bool` | **已由 `core.app_settings.migrate_legacy()` 接管**（拆分迁移时统一加密分拣）；本函数保留为兼容入口，主流程不再调用 |

敏感字段集合：顶层键（`ssh_pass` 等）+ 嵌套路径（`api_credentials.api1.password` 等）统一由 `SENSITIVE_KEYS` / `NESTED_SENSITIVE_PATHS` 维护。**2026-09-06 起**：加密落盘由 `core.app_settings` 门面在写 `config/credentials.json`、`config/database.json` 时统一执行（`ENCRYPTED_DOMAINS`），本模块的 encrypt/decrypt_settings 被门面复用。

---

### core.version

应用版本号：基于 git 分支与提交次数自动计算。

| 常量/函数 | 签名 | 说明 |
|-----------|------|------|
| `BASE_VERSION` | `str = "3.13"` | 主.次版本（手工维护，新增功能集 → 次版本 +1） |
| `APP_VERSION` | `str` | 模块级缓存完整版本号（导入时计算一次） |
| `get_branch_name()` | `() -> str` | 当前分支名；detached HEAD / 非 git 环境返回空串 |
| `get_commit_count()` | `() -> int` | 当前分支累计提交次数；失败返回 0 |
| `get_app_version()` | `() -> str` | 完整版本号 `BASE.提交数[-分支]`，如 `2.8.114` 或 `2.8.114-ai_build` |

非主分支（main/master）版本号附带分支标记；git 不可用时回退 `{BASE_VERSION}.0`，保证版本号始终可用。

---

### core.ai_providers

AI 厂商注册表：统一各厂商的 OpenAI 兼容接入参数（DeepSeek / 通义千问 / Kimi / 智谱 GLM / OpenAI GPT / Gemini）。

| 函数/常量 | 签名 | 说明 |
|-----------|------|------|
| `AI_PROVIDERS` | `tuple` | 厂商注册表：`{id, label, base_url, default_model, env_key}` |
| `DEFAULT_VENDOR` | `str = "deepseek"` | 默认厂商标识 |
| `get_provider(vendor_id)` | `(str) -> dict` | 按标识取注册信息，未知名/空值回退 DeepSeek |
| `resolve_ai_config(settings)` | `(dict) -> dict` | 解析完整 AI 调用配置 `{vendor, label, base_url, api_key, model, env_key}`；API Key 优先级：`ai_api_keys[厂商]` > 旧键 `deepseek_api_key` > 厂商环境变量 |

相关配置键：`ai_vendor`（厂商标识）、`ai_api_keys`（各厂商 Key，DPAPI 加密落盘）、`ai_model`（模型名，空用默认）、`forensic_ai_analysis`（AI 分析总开关）。

### core.theme_qss

窗口级 QSS 应用工具：主界面的 dark.qss/light.qss 过去只挂在 MainWindow，独立窗口的原生控件掉出主题；本模块把同一份主题 QSS 应用到任意窗口（含 SFTP/SSH/管理面板等 QDialog）。

| 函数 | 说明 |
|------|------|
| `apply_window_qss(window)` | 按当前 Fluent 主题加载 `styles/{dark\|light}.qss` 应用到窗口并订阅主题切换自动重应用 |
| `load_window_qss()` | 按当前主题加载窗口 QSS 文本（强调色已替换），找不到文件返回空串 |
| `substitute_accent(qss_text)` | 把 QSS 中的固定青色锚点替换为当前主题强调色 |
| `current_accent_hex()` | 当前主题强调色 hex（`qconfig.themeColor`，带容错回退） |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `bind_table_theme(table)` | `(table)` | 随表格销毁自动断开信号。 |
| `highlight_cell(item)` | `(item)` | 设置 `QTableWidgetItem` 的高亮标记数据（内部 `_HIGHLIGHT` 角色为 `True`）并立即按当前亮暗主题刷背景色。 |
| `ink_pair(tone)` | `(tone)` | 语义角色使用统一色板，自定义业务色保留浅色原值。 |
| `set_cell_tone(item, tone)` | `(item, tone)` | 清空状态时交还默认画刷，避免下次切换又恢复旧色。 |
| `set_label_tone(label, tone, extra='')` | `(label, tone, extra='')` | 状态改变时一起替换两套颜色，切换主题无需重新查询状态。 |
| `set_theme_style(widget, light, dark)` | `(widget, light, dark)` | 原生控件先注册样式源，Fluent 控件保留已有的基础样式。 |
| `set_transparent_bg(widget)` | `(widget) -> None` | 把控件及其后代设成透明底，同时不污染 QToolTip 样式。 |

### core.theme_policy

主题/外观配置的纯逻辑解析（无 Qt / 无 qfluentwidgets 依赖）：把配置解析、系统深浅色判定从 `main_window/ui_mixin.py` 抽成可单测函数，UI 层只负责应用结果。

| 函数/常量 | 签名 | 说明 |
|------|------|------|
| `DEFAULT_THEME_COLOR` | `str = "#00BCD4"` | 默认强调色（唯一来源，设置页与主窗口共用） |
| `VALID_THEME_MODES` | `tuple = ("auto", "light", "dark")` | 合法主题模式 |
| `parse_theme_color(settings, default=DEFAULT_THEME_COLOR)` | `(dict, str) -> str` | 优先 `theme_color`（HEX 原样返回），兼容旧 `highlight_color` RGB 三元组（逐通道钳制 0..255），都没有时返回 default |
| `theme_mode(settings)` | `(dict) -> str` | 返回 `auto/light/dark`；兼容旧 `dark_theme`（True→dark，否则 auto） |
| `system_is_dark()` | `() -> bool` | 读系统深浅色（darkdetect）；缺失/异常返回 False |
| `effective_is_dark(settings, system_dark_fn=None)` | `(dict, callable?) -> bool` | 解析实际生效的深浅色；auto 模式调用系统判定，可注入 `system_dark_fn` 便于单测 |

### core.ui_scale

启动期 DPI 缩放策略（无 Qt 依赖，必须在 `QApplication` 创建前调用）：写 `QT_SCALE_FACTOR`，并叠加系统缩放告警。

| 函数 | 签名 | 说明 |
|------|------|------|
| `apply_dpi_scale(settings)` | `(dict) -> None` | 读取 `dpi_scale`（百分比，默认 100）；非 100 时写 `QT_SCALE_FACTOR = scale/100`；系统缩放 ≥150% 时经 `core.perf.set_dpi_stack_warning` 落告警（只告警不阻断），任何异常静默 |

### core.system_notify

阶段完成类系统通知：Windows 走 `QSystemTrayIcon.showMessage` 系统托盘气泡（进入通知中心），其他平台或托盘不可用时返回 False 由调用方退回任务栏闪烁。托盘图标惰性创建，通知展示期保留以接收点击，过期自动隐藏并释放回调。

| 函数 | 签名 | 说明 |
|------|------|------|
| `notifications_supported()` | `() -> bool` | 仅 `win32` 且 `QApplication` 存在、`QSystemTrayIcon.isSystemTrayAvailable()` 为真时返回 True，异常返回 False |
| `notify_system(title, body, msecs=6000, on_click=None)` | `(...) -> bool` | 发送系统通知；成功交给系统展示返回 True，不支持或发送异常返回 False；绑定方法回调以弱引用保存，窗口销毁后点击为空操作 |

### core.design_tokens

设计令牌（Design Tokens）：消除 `windows/*.py` 与 `styles/*.qss` 中散落的硬编码颜色/间距/字号，统一主题色、语义色、灰阶、间距、圆角、排版刻度。纯常量、不依赖 qfluentwidgets；运行时主题色（accent）仍由 `qconfig.themeColor` 提供。

| 常量 | 说明 |
|------|------|
| `SEMANTIC` | 语义色（success/info/warning/danger/neutral 等） |
| `lighten(color, ratio)` / `darken(color, ratio)` | 颜色明暗工具（hover +10~15% / pressed -15~20%） |
| `pt_to_px(pt_size, min_px=12)` | pt→px 换算单一来源（1pt≈4/3px，最小 12px），替代 main.py / ui_mixin.py 的重复逻辑 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `text_color(role: str, dark: bool)` | `(role: str, dark: bool) -> str` | 小字号状态文字在浅底压暗，在深底提亮。 |
| `ui_color(role: str, dark: bool=False)` | `(role: str, dark: bool=False) -> str` | 按语义角色取中性灰；暗色主题用同一色板反相，不维护第二套色值。 |
| `ui_hover_colors(dark: bool=False)` | `(dark: bool=False) -> dict` | 统一 hover 状态色：所有可 hover 控件共用，禁止逐个微调。 |
| `ui_qss(kind: str)` | `(kind: str) -> str` | 生成字号与字重 QSS，颜色交给调用方按主题注入。 |
| `ui_self_check()` | `() -> list` | V2 契约自检：返回违规项列表，空列表表示令牌自洽。 |
| `with_alpha(hex_color: str, alpha: float)` | `(hex_color: str, alpha: float) -> str` | 令牌色 → ``rgba(r,g,b,a)`` 串，供 QSS 的半透明底使用。QSS 不认 8 位 #RRGGBBAA，只能写 rgba()；alpha 传 0~1 小数与设计稿口径一致。 |

### core.flow_widgets

流式工具栏共享组件：与主界面工具栏同一范式（qfluentwidgets `FlowLayout` 换行 + 高度自适应滚动容器），供主界面与售后面板/跑视频面板等复用，防止控件重叠。

| 类 | 说明 |
|------|------|
| `FlowToolbarScrollArea(QScrollArea)` | 工具栏专用滚动区域：按自身宽度计算内容高度并锁定（单行=单行高，折行=多行高，超上限滚动）；视口透明无边框 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `make_flow_toolbar(parent, max_height=132, is_tight=True)` | `(parent, max_height=132, is_tight=True)` | 按全仓统一范式搭一条流式工具栏，返回 (滚动容器, 内容控件, FlowLayout)。 |

---

### core.ssh_session

基于 paramiko 的 SSH 会话 I/O 组件（**纯 Python、零 Qt**，模块顶层不 import paramiko）。交互式 shell 的收发与 exec 命令执行统一在这里收口，供 `workers` 与 `windows` 复用。

| 成员 | 说明 |
|------|------|
| `SSHShellSession(channel, on_ready=None, on_closed=None, *, max_pending_chars=512*1024, idle_wait_s=0.01, recv_chunk=65536, encoding='utf-8')` | 包装一条已打开的交互式 shell Channel，单一后台线程统一执行 send / resize_pty / recv：GUI 只调用 send(text)、resize(cols, rows)（自动合并最新尺寸）与 take_output（原子整批取走增量解码文本并复位单飞唤醒标志）。on_ready 在后台线程回调（单飞：队列最多一条唤醒通知），on_closed 在远端 EOF 或异常时只回调一次（reason 为 'eof' 或 'error'，用户主动 stop 不回调）。积压超 `max_pending_chars` 时暂停 recv 利用 SSH 窗口流控限内存。**上行优先**：每轮先取 `_tx` 发送；收包批量循环每轮最多 4 次且**每次 `recv` 前都复查 `recv_ready()`**，管道一空立即 break 回头处理键盘队列，绝不在空 `BufferedPipe` 上阻塞 0.5s 超时导致打字延迟。stop(join_timeout=0.8) 幂等停止线程并只关闭 channel（不关外部 Transport）。`encoding` 属性返回当前 codec 规范名；`set_encoding(encoding)` 在锁内重建增量解码器（丢弃旧编码半截字节）并同时切换 `send` 上行编码，非法编码名回退 `'utf-8'`，返回实际生效编码名 |
| `exec_command_capture(client, command, timeout=30.0, cancel_event=None, errors='replace') -> (str, str)` | 在独立 channel 执行命令并同时排空 stdout/stderr（避免 stderr 撑满窗口互等），按「无数据空闲超时」抛 `socket.timeout`，`cancel_event` 置位抛 `InterruptedError`，任何出口都在 `finally` 关闭 channel 并增量解码返回 `(stdout, stderr)` |

### core.vt_screen

VT100/xterm 屏幕模型（**零 Qt 依赖**，可离线单测）：固定 `cols × rows` 网格 + 光标 + 属性 + 回滚，供 `windows/remote_session/ansi_terminal.py` 渲染。设计说明见 [终端全屏应用渲染修复.md](终端全屏应用渲染修复.md)。

```python
VTScreen(cols=80, rows=24, max_scrollback=2000, palette=None)
```

| 成员 | 说明 |
|------|------|
| `feed(text)` | 喂入终端输出（可跨调用切断转义序列，解析状态保留） |
| `set_palette(colors=None)` | 更换本实例 16 基色调色板（None 恢复默认 `COLORS`），同步把已有格子与回滚里的旧 16 色 hex 重映射到新 16 色并标全屏脏；只改本实例，不影响其他终端共享的模块常量 |
| `resize(cols, rows)` / `clear()` / `reset()` | 改网格尺寸 / 清屏+清回滚 / RIS 复位 |
| `cols` `rows` `cursor_row` `cursor_col` `cursor_visible` `alt_screen` | 只读状态 |
| `revision` / `structure_revision` / `dirty_rows()` / `clear_dirty_rows()` | 渲染侧增量依据（`structure_revision` 只在改尺寸/清屏/切屏/RIS/ED3 等硬结构变化递增；纯滚入回滚不递增） |
| `sb_appended` / `sb_trimmed` | 自上次 `clear_dirty_rows()` 以来滚入回滚尾部新增 / 从回滚顶部淘汰的行数（增量块搬移依据，`clear_dirty_rows()` 一并清零） |
| `scrollback_rows` / `total_rows()` / `cursor_display_row()` | 回滚与渲染行号（回滚行在前） |
| `row_cells(i)` / `row_text(i)` / `row_width(i)` | 按渲染行号取单元格 / 纯文本 / 显示宽度 |
| `app_cursor_keys` `bracketed_paste` `mouse_mode` `mouse_sgr` `focus_events` | 输入侧模式（控件据此选键序列、是否上报鼠标） |
| `WIDE_SENTINEL`（模块常量） | 宽字符续格哨兵 `\x00`：宽字符占两格，第二格是它，渲染层据此只画一次字形 |

支持：CUP/HVP/VPA/HPA/CHA/CUU/CUD/CUF/CUB/CNL/CPL/NEL/IND/RI、EL/ED、ICH/DCH/ECH、IL/DL、SU/SD、DECSTBM、SGR（16/256/真彩 + 粗体/下划线/反显）、`\E(0`/`\E(B`、SO/SI(G0/G1)、备用屏幕 1049/47/1047/1048、DECSC/DECRC、DECOM、IRM、DECAWM、DECTCEM、宽字符与组合符。未实现项见设计文档"序列→行为"对照表。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `VTScreen(...)` | `(cols=80, rows=24, max_scrollback=2000, palette=None)` | 一块 ``cols`` × ``rows`` 的终端屏幕 + 光标 + 属性 + 回滚。只做屏幕语义、不碰 Qt：上层喂字符串，再把行取去渲染。坐标统一 0 基，ANSI 的 1 基参数在解析层换算掉，避免两种基准在调用链里混用。；公开方法：`set_palette(colors=None)`、`reset()`、`clear()`、`cols()`、`rows()`、`cursor_row()`、`cursor_col()`、`cursor_visible()`、`alt_screen()`、`revision()` 等 30 个公开方法 |

### core.wecom_clip

企微售后群聊天记录的**剪贴板文本解析 + 归档导入**（纯函数为主，写库部分延迟导入 `database.chat_archive_db`）。输入是用户在企微客户端「拖选 → PageUp → Ctrl+C」得到的纯文本，格式为「发送人显示名 + M/D H:MM:SS」头行 + 正文，空行分隔；零第三方依赖。采集侧驱动见 `win_api.wecom_clip_driver`。

| 函数/常量 | 签名 | 说明 |
|------|------|------|
| `ChatMessage` | dataclass | 归档入站契约：source / msg_id / room_id / sender_id / sender_name / sender_raw / sender_kind / msg_ts / msg_ts_inferred_year / msg_type / content / mentions / batch_index / line_no |
| `ParseWarning` | dataclass | 解析告警，code ∈ no_header / leading_text / empty_body / bad_datetime / time_regression |
| `HEADER_RE` / `EXTERNAL_SUFFIXES` / `MENTION_SEP` / `SOURCE` | 常量 | 头行正则（发送人非贪婪 + 月/日 + 时:分:秒）；外部联系人后缀；@提及分隔符 U+2005；本采集来源 `wecom_clip` |
| `normalize_clip_text(raw)` | `(str) -> str` | 去 BOM、CRLF→LF、**只去行尾**空白（行首空白在 @提及 场景有意义） |
| `split_sender(raw_name)` | `(str) -> (str, str)` | 拆显示名与 sender_kind（`external_wechat` / `internal`） |
| `extract_mentions(content)` | `(str) -> list` | 提取 @ 提及（可能是显示名，也可能是 `xxx`openim` 原始 id） |
| `classify_content(content)` | `(str) -> (str, str)` | 判定 msg_type：空正文→`empty`、`[视频]`→`video`、其余 `text` |
| `message_fingerprint(...)` | `(room_id, sender_raw, month, day, hour, minute, second, content) -> str` | sha1[:20] 作 msg_id，**刻意不含年份**（年份靠推断，含之会让去重失效） |
| `infer_years(dates, collected_at)` | `(list, datetime) -> list` | 头行无年份：按采集时刻与「月/日递减即跨年」推断 |
| `parse_clip_text(raw, room_id="", collected_at=None, batch_index=0)` | `-> (list, list)` | 单批文本 → (消息, 告警) |
| `dedup_messages(messages)` | `(list) -> list` | 按 msg_id 去重；再按「同 sender_raw + 同 msg_ts 且归一化正文互为子串」合并保留最长（修拖选截断 @ 前缀导致的重复） |
| `parse_batches(texts, ...)` / `load_batches(out_dir)` | | 多批次解析（含统计）/ 读产物目录 `batch_*.txt` |
| `message_to_row(msg, room_name="", pull_batch="")` | `-> dict` | 转归档行；media_count：image/video/file/voice 记 1 |
| `import_messages(...)` / `import_clip_text(...)` / `import_batches_dir(out_dir, room_id, ...)` | `-> dict` | 写归档库并推进 `chat_archive_cursor`（返回 inserted/skipped/invalid） |

CLI：`python core/wecom_clip.py <文件或目录> [--room-id X] [--json]`（只解析打印，不写库）。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `ChatMessage()` | `()` | 与 docs/售后群消息归档可行性评估2026-10-05.md 的入站契约对齐。msg_id 是稳定指纹：同一 (群, 发送人, 时间, 正文) 在任何一次采集里都得到同一个 id，因此跨批次重叠、跨次运行重复采集都靠它去重。 |
| `ParseWarning()` | `()` | 解析过程中发现的可疑点，不进 messages，但要给人工核对看。code 供脚本归类统计，detail 是给人读的一句话，line_no 指向原始文本行号。 |
| `main(argv: Optional[List[str]]=None)` | `(argv: Optional[List[str]]=None) -> int` | CLI 入口（`argv=None` 时读 `sys.argv`）：解析剪贴板文本文件或采集批次目录并打印摘要/JSON，**只读不写库**（入库须显式调用 `import_*`）；输入路径不存在时向 stderr 输出错误并返回退出码 `2`（其余分支返回值见源码）。 |

### core.credentials

远程会话凭据的**来源解析与落盘策略**（零 Qt、零 I/O，纯函数 + 一个进程级会话表）：回答"这次连接用的账号密码从哪来、会不会被写进配置文件"。三处 UI（远程页 XTCP 卡 / TCP 卡、主面板 P2P 表单）与三条消费路径（SFTP / SSH / 会话恢复）都走这里。设计说明见 [远程会话凭据与传输可靠性.md](远程会话凭据与传输可靠性.md)。

| 成员 | 说明 |
|------|------|
| `KIND_DEVICE` / `KIND_DIRECT` | 凭据类别：设备（XTCP 隧道主机）→ `ssh_user`/`ssh_pass`；直连主机 → `tcp_ssh_user`/`tcp_ssh_pass` |
| `credential_keys(kind)` | 该类别的 `(user_key, pass_key)`；未知 kind 抛 `ValueError` |
| `SOURCE_FORM` `SOURCE_SESSION` `SOURCE_SAVED` `SOURCE_NONE` | 来源：表单刚输入 / 本次会话未落盘 / 已保存（DPAPI 加密）/ 未填写 |
| `Credentials(username, password, source)` | 冻结 dataclass：`has_user` `has_password` `is_complete` `source_text` `source_persisted` `describe()`（**describe 绝不含密码明文**） |
| `resolve_credentials(kind, *, form_username, form_password, settings, session)` | 逐字段取「表单 > 会话表 > 设置」，`source` 以密码来源为准 |
| `credential_patch(kind, username, password, remember=True)` | 生成设置补丁；**`remember=False` 时构造上不含密码键**（不覆盖已存密码） |
| `clear_patch(kind, *, include_username=False)` | 清零补丁：默认只 `{pass_key: ""}`（空串即清除，见 `core.secrets`） |
| `source_hint(kind, creds)` | 状态条文案："凭据来源：… · ssh_pass 已落盘/未落盘/不会写入配置文件" |
| `SessionCredentialStore` / `get_session_store()` / `reset_session_store()` | 进程级"仅本次运行"凭据表（加锁；不落盘；可在测试里重置） |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `SessionCredentialStore()` | `()` | 进程内的「本次会话」凭据表。用途：用户在「记住密码」取消勾选后输入的密码，仍需在本次运行里对后续连接生效。按 kind 隔离，设备与直连互不影响。读取方与主线程并发访问，故加锁。；公开方法：`set(kind: str, username: str, password: str)`、`get(kind: str)`、`clear(kind: str)`、`clear_all()`、`kinds()`、`snapshot()` |
| `describe_source(source: str)` | `(source: str) -> str` | 来源 → 界面文案；未知来源回退 SOURCE_NONE 文案。 |
| `is_persisted_source(source: str)` | `(source: str) -> bool` | 该来源是否已落盘。 |
| `kind_label(kind: str)` | `(kind: str) -> str` | kind 的中文名，未知 kind 原样返回。 |

### core.transfer_queue

SFTP **未完成传输队列的持久化**（纯 stdlib）：关标签/重启后还能把"排队中/传输中/已暂停"的任务捞回来。只存"怎么重做"（操作 + 两端路径 + 名称 + 大小），**不存密码**。设计说明见 [远程会话凭据与传输可靠性.md](远程会话凭据与传输可靠性.md)。

| 成员 | 说明 |
|------|------|
| `QUEUE_KEY` | 设置键 `sftp_pending_queue`（域 `remote` → `config/remote.json`） |
| `PENDING_STATES` | 视为"未完成"的状态：`queued` / `running` / `paused`（与 sftp_window 的 `info['state']` 对齐） |
| `VALID_OPS` / `OP_LABELS` | `upload` `download` `upload_dir` `download_dir` 及中文标签 |
| `target_key(host, port)` | 按目标隔离的键：`"host:port"` |
| `build_record(op, local_path, remote_path, name="", size=0)` | 造一条记录（非法 op 抛 `ValueError`）；`normalize_record(raw)` 只保留这 5 个键，容忍手改配置 |
| `load_target` / `save_target` / `clear_target` | 读/写/清某个目标的记录（空列表即删键、超 `MAX_RECORDS_PER_TARGET` 截断、保 FIFO 序） |
| `total_pending(store)` / `describe_pending(records)` | 汇总数量 / 文案（"N 个未完成的传输任务（上传 2 · 下载 1）"） |
| `prune_store(store, max_targets=50)` | 目标数上限（`-> (store, dropped)`） |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `clear_target(store, host, port)` | `(store, host, port)` | 删除某目标的记录，返回新的 store。 |
| `load_target(store, host, port)` | `(store, host, port)` | 取某目标下待恢复的记录；损坏项被丢弃。 |
| `save_target(store, host, port, records)` | `(store, host, port, records)` | 写入某目标的记录，返回新的 store；空列表则删除该目标键。本函数不碰 settings.json：落盘由调用方统一做，便于批量合并一次写入。 |

### core.transfer_verify

SFTP 传输**两侧大小校验**（零 Qt/零 paramiko/零磁盘）：上传/下载结束后比对本地与远端字节数，不一致即判失败——此前"文件被截断"也会 emit `success`，用户看到"已完成"却在远端拿到半个文件。设计说明见 [远程会话凭据与传输可靠性.md](远程会话凭据与传输可靠性.md)。

| 成员 | 说明 |
|------|------|
| `DIRECTION_UPLOAD` / `DIRECTION_DOWNLOAD` | 方向（决定默认"哪一侧被截断"文案） |
| `TransferSizeMismatch(name, expected, actual, *, direction, side="")` | 异常：`delta` `truncated` `hint()` `message()`；`unreadable()` 类方法用于"读不到大小"（不谎报差值） |
| `check_transfer_size(expected, actual, name, *, direction)` | 一致则静默返回，不一致抛 `TransferSizeMismatch` |
| `describe_size(num)` | 人类可读大小（文案用） |

调用侧：`workers.network_workers.SFTPOperationWorker` 的 `verify_size=True`（默认）在 `success.emit` 之前校验；目录传输 `SFTPDirTransferWorker` 逐文件校验、不一致计入"部分失败"。

---

---

### core.dahua_sdk（大华摄像头 SDK 封装）

大华 SDK 封装：负责加载 NetSDK、管理全局初始化和设备登录会话。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `classify_error(raw: str)` | `(raw: str) -> tuple` | SDK 原始错误串 → (处置建议, 归类)；认不出的原样返回、归类 other。 |
| `DahuaSdkError(message: str, kind: str='other')` | `(message: str, kind: str='other')` | 统一异常类型：把 SDK 错误码翻成中文原因再抛给调用方展示。 |
| `bootstrap()` | `() -> None` | 定位 vendor/dahua/NetSDK 并完成 SDK 全局初始化。 |
| `sdk()` | `()` | 每次返回新的 NetClient，SDK 按句柄管会话，多路预览不能共用实例。 |
| `module()` | `()` | 取 NetSDK 模块入口，结构体统一从这里拿，保证是同一份定义。 |
| `DahuaClient(host: str, port: int, user: str, password: str)` | `(host: str, port: int, user: str, password: str)` | 一台设备的登录会话，构造即登录，close 时登出。；公开方法：`close()`、`login_id()`、`realplay_start(hwnd: int, channel: int=0, sub_stream: bool=True, use_gdi: bool=True)`、`pop_preview_frame()`、`realplay_stop()`、`snap_to_file(path: str, channel: int=0)`、`ptz(command: str, speed: int=4, stop: bool=False)`、`ptz_preset(action: str, index: int)`、`ptz_presets()`、`preset_aliases()` 等 34 个公开方法 |
| `connect(host_port: str, user: str, password: str)` | `(host_port: str, user: str, password: str) -> DahuaClient` | 把 IP 或 IP:端口解析成已登录会话，纯 IP 默认走 37777。 |

---

### core.diagnostic_logs（诊断日志合并解析与统计）

合并连接日志和应用日志，保留异常堆栈与来源文件。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `parse_log_text(text: str, source: str)` | `(text: str, source: str)` | 兼容连接日志的方括号操作名和标准 logging 的模块名。 |
| `log_files(log_dir)` | `(log_dir)` | 仅读取本程序的两组轮转日志，排除会话录屏和其他业务文件。 |
| `log_signature(log_dir)` | `(log_dir)` | 文件变化和日志轮转都需要刷新。 |
| `DiagnosticReader(log_dir)` | `(log_dir)` | 按文件复用未变化的解析结果，缓存只跟随当前面板。；公开方法：`read(signature)` |
| `load_all_records(log_dir: str)` | `(log_dir: str)` | 按时间合并两组归档，同一毫秒内保留各文件的写入顺序。 |
| `is_success_record(r)` | `(r) -> bool` | 返回 `not r['fail']` 且 `msg` 含「连接成功」或「连接验证成功」的布尔值。 |
| `is_conn_fail_record(r)` | `(r) -> bool` | 仅统计一次连接的最终结果，重试中间错误仍在明细和错误分布里。 |
| `aggregate_stats(records)` | `(records)` | 错误按事件计数，连接成功率只使用有结果的连接。 |

---

### core.fluent_icons（Fluent 图标 SVG 缓存）

复用 Fluent 内置静态图标的 SVG 解析结果。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `install_icon_cache(app)` | `(app)` | 仅在 GUI 线程复用 Fluent 自带资源，其他图标保留原有绘制路径。 |

---

### core.media_process（可取消超时的媒体子进程执行）

媒体进程即使没有输出也能响应取消和超时。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `media_process(cmd, should_stop=None, timeout=3600, **kwargs)` | `(cmd, should_stop=None, timeout=3600, **kwargs)` | `@contextmanager`：用法 `with media_process(cmd, should_stop=None, timeout=3600, **kwargs) as proc:`。yield 子进程 `Popen`（`stdin=DEVNULL`）；监视线程每 0.15s 检查 `should_stop()` 与超时（秒），触发即 `proc.kill()`，退出 `with` 块时抛 `InterruptedError`（取消）或 `subprocess.TimeoutExpired`（超时）；`with` 块正常结束但子进程仍存活时同样 kill 并 `wait()` 回收。 |

---

### core.nav_transition（页面栈切换过渡引擎）

统一页面栈切换过渡引擎：快速连点时每一跳都重起 300ms 动画，中间页根本来不及看清就互相打断。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `default_over_degrade(widget: QWidget)` | `(widget: QWidget) -> bool` | 默认大屏/超高 DPI 降级判定。 |
| `default_anim_enabled(panel: str \| None=None)` | `(panel: str \| None=None) -> bool` | 默认读取性能设置里的动画总开关。 |
| `PageStackTransition(...)` | `(stack: QStackedWidget, over_degrade: Callable[[QWidget], bool] \| None=None, anim_enabled: Callable[[str \| None], bool] \| None=None, panel_getter: Callable[[], str…)` | 单个 QStackedWidget / PopUpAniStackedWidget 实例的切换过渡控制器。Thread Safety:只在 GUI 线程使用，调用方需为 Qt 主线程或对应 widget 的亲和线程。；公开方法：`is_running()`、`stop_and_reset()`、`switch(index: int, duration: int \| None=None, easing_curve: QEasingCurve \…)` |

---

### core.newlog（视频/日志按署名批量整理）

斯诺克视频日志全自动整理工具：按当天 Excel 中的署名筛选记录，逐条把视频、同名 log、daily 日志、detect.bin、日期文件夹从 videos/{球房}归档到输出目录下的「球房 and 球房」总文件夹。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `parse_time_from_line(line)` | `(line)` | 解析日志行开头的 [时间戳] 前缀，取不到合法时间就返回 None。日志里混着启动横幅、分隔线这类无时间戳的行，调用方靠 None 判断该行是否参与时间窗口过滤；解析异常统一归成 None。 |
| `get_log_start_end_time(log_path)` | `(log_path)` | 取日志首/末行时间戳作为时间范围，任一端取不到就返回 None。 |
| `filter_daily_log(...)` | `(daily_path, expand_start, expand_end, save_path)` | 按时间窗口截取 daily 日志行另存为 UTF-8，返回是否写成功。 |
| `read_excel_data(excel_path, target_name=DEFAULT_TARGET_NAME)` | `(excel_path, target_name=DEFAULT_TARGET_NAME)` | 按署名从三个 sheet 提取 (球房, 视频名)，返回 (记录列表, 球房集合)。 |
| `get_video_date_from_name(video_name)` | `(video_name)` | 把视频名前 8 位数字日期转成 YYYY-MM-DD，格式不符返回 None。 |
| `find_daily_log(table_path, date_str)` | `(table_path, date_str)` | 在球桌目录找以 daily 开头且文件名含指定日期的日志，找不到返回 None。 |
| `find_log_file(table_path, video_name)` | `(table_path, video_name)` | 找与视频同名的 .log 文件，不存在返回 None。录像程序把 log 写在视频旁边并用视频名命名，所以只做同名探测；不做模糊匹配，避免把别的场次日志一起带进归档目录。 |
| `get_today_excel_path()` | `()` | 当天 Excel 路径：{excel_dir}/{YYYY MM DD}.xlsx。文件名用空格分隔日期，与台账模板的命名约定一致，改成短横线就读不到当天的表。每次调用都重读配置，设置页改完目录立刻生效。 |
| `main(...)` | `(target_name=None, interactive=False, return_stats=False)` | 整理主流程：读 Excel、逐条归档并写日志，默认返回输出总目录；return_stats=True 时返回 (输出目录或 None, 统计字典)。 |

---

### core.record_metrics（分页与占比文案纯计算）

售后与收款列表共用的分页和占比格式。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `pages_of(total: int, page_size: int)` | `(total: int, page_size: int) -> int` | 空表保留一页，缺少每页条数时按每页一条计算。 |
| `pager_text(page_no: int, total: int, page_size: int)` | `(page_no: int, total: int, page_size: int) -> str` | 分页栏的当前页和总页数。 |
| `format_rate_pct(count: int, total: int)` | `(count: int, total: int) -> str` | 占比文案：小样本保留 1 位小数、大样本半进位取整，避免 round(12.5)=12。 |

---

### core.runtime_diagnostics（运行时异常钩子与上次未正常退出标记）

记录 Python 异常，并在下次启动时找回未正常结束的运行记录。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `finish_run()` | `()` | 正常退出和更新程序接管时撤销本次运行标记。 |
| `install_runtime_diagnostics()` | `()` | 在加载 Qt 前安装异常钩子，日志不可用时仍允许启动。 |

---

### core.table_shortcuts（表格 Ctrl+C / 页面 F5 作用域快捷键）

表格通用键盘快捷键辅助：作用域限定在表格子树内，不与同窗口其他表格的 Ctrl+C 抢键或互判歧义。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `selected_table_text(table)` | `(table) -> str` | 按行拼选中单元格文本为 TSV（行间换行、同行制表符分隔），无选中返回空串。 |
| `copy_table_selection(table)` | `(table) -> None` | 把 `selected_table_text(table)` 写入系统剪贴板；无选中内容时不写剪贴板，返回 `None`。 |
| `bind_table_copy_shortcut(table, parent=None, *, slot=None)` | `(table, parent=None, *, slot=None)` | 在 table 上绑定 WidgetWithChildrenShortcut 范围的 Ctrl+C 复制并返回 QShortcut。 |
| `bind_refresh_shortcut(widget, slot)` | `(widget, slot)` | 在页面 widget 上绑定子树内 F5 刷新快捷键，替代把工作台 F5 误当成全局刷新。 |

---

### core.video_enhance（画质提升 ffmpeg 滤镜链与评分引擎）

ffmpeg 画质提升后端：设计稿：design/video_enhance_tool.html。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `EnhanceError()` | `()` | 可展示给用户的失败原因。 |
| `EnhanceCancelled()` | `()` | 用户取消：调用方据此清理半成品输出，不当作错误上报。 |
| `default_params()` | `()` | 一份完整的增强参数。UI 与单测都从这里取初值，避免两处各写一份默认值慢慢漂移。 |
| `apply_preset(params, name)` | `(params, name)` | 把预设覆盖到参数副本上；未知预设名原样返回。 |
| `locate_ffmpeg(settings=None)` | `(settings=None)` | 返回 (ffmpeg, ffprobe) 路径，找不到时为 None。 |
| `detect_capabilities(ffmpeg)` | `(ffmpeg)` | 探测 ffmpeg 能力，返回 dict。编码器「编译进来」和「这台机器上能跑」是两件事：*_nvenc 还要 NVIDIA 驱动。所以这里只报编译结果，真实可用性由 test_encoder() 单帧试编一次才算数。 |
| `test_encoder(ffmpeg, encoder)` | `(ffmpeg, encoder)` | 单帧真实编码测试，返回 (ok, reason)。 |
| `test_fruc_vulkan(ffmpeg, gpu_index=0)` | `(ffmpeg, gpu_index=0)` | 真跑一段极小片段验证 GPU 光流插帧可用，返回 (ok, reason)。 |
| `probe(path, ffprobe)` | `(path, ffprobe)` | 探测视频信息，返回 dict。一次 JSON 调用拿全 format + streams，不像根目录 video_ai_enhance.py 那样分五次 ffprobe——那个写法在大文件上要重复打开五遍容器。 |
| `target_height(p, info)` | `(p, info)` | 算出放大后的目标高度，未开启放大时返回源高度。返回 0 表示源高度未知、无法计算。 |
| `build_filter_chain(p, info=None)` | `(p, info=None)` | 拼出完整的 -vf 值：顺序固定为去噪 → 放大 → 锐化 → 色彩 → 补帧 → format，理由见模块 docstring。 |
| `output_dir(p, src, videos_dir='')` | `(p, src, videos_dir='')` | 按 out_mode 决定输出目录；自定义目录没填时回落到源目录，不抛错。 |
| `resolve_output_path(src, p, info=None, videos_dir='')` | `(src, p, info=None, videos_dir='')` | 算出输出文件全路径；on_exist="skip" 且目标已存在时返回 None 表示跳过。返回 None 是有意为之的第三态：调用方要能区分「跳过」和「失败」，前者在任务列表里显示灰色已完成，后者显示红色。 |
| `target_bitrate_kbps(target_mb, duration)` | `(target_mb, duration)` | 目标体积 → 码率，沿用仓库根 video_ai_enhance.py:246 的算式。1 MB = 8192 kbit；乘 0.98 是给容器头与音轨留余量，否则成品会稳定超出目标几个百分点。 |
| `build_command(...)` | `(src, dst, p, info=None, ffmpeg='ffmpeg', passlogfile=None, pass_no=0)` | 构建单遍的 ffmpeg argv。-progress pipe:1 -nostats 是关键：ffmpeg 会输出机器可读的键值行，比用正则刮 stderr 里的 time= 稳得多。 |
| `build_two_pass_commands(...)` | `(src, dst, p, info=None, ffmpeg='ffmpeg', passlogfile=None)` | 目标体积模式的两遍命令；编码器不支持两遍时退化成单遍。 |
| `parse_progress(line, duration)` | `(line, duration)` | 从 -progress 输出行解析百分比，非进度行返回 None。out_time_ms 这个名字是历史遗留——它和 out_time_us 一样是微秒，不是毫秒。按毫秒算会让进度条快 1000 倍直接冲到满格，这里统一按微秒处理。 |
| `parse_speed(line)` | `(line)` | 解析 speed=1.36x，用于估算剩余时间；非速度行返回 None。 |
| `is_progress_line(line)` | `(line)` | 判断一行是不是 -progress 的键值噪声，含值为 N/A 的行。 |
| `run_enhance(...)` | `(src, dst, p, ffmpeg, ffprobe, on_line=None, should_stop=None, on_progress=None, info=None, passlogfile=None)` | 增强单个文件，返回报告 dict。info 可由调用方预先探测好传进来。 |
| `cleanup_passlog(passlogfile)` | `(passlogfile)` | 删掉两遍编码留下的 passlog。 |
| `build_metric_command(...)` | `(src, dst, kind, ffmpeg='ffmpeg', log_path=None)` | 构建客观指标评测命令：libvmaf/psnr/ssim 都要求两侧分辨率一致，所以输出被放大过时必须先把源 lanczos 放大到同尺寸，否则滤镜直接报 dimension mismatch。 |
| `build_scaled_metric_command(...)` | `(src, dst, kind, ffmpeg='ffmpeg', log_path=None, width=0, height=0)` | 输出与源分辨率不同时的评测命令：先把参考源放大到输出尺寸再比。分数口径要在 UI 上标注清楚——这时衡量的已经不是「同分辨率下的编码损失」，而是「放大 + 编码整体相对源的偏离」。 |
| `parse_metric_output(kind, text, log_path=None)` | `(kind, text, log_path=None)` | 从评测输出里取分数，取不到返回 None。psnr/ssim 的结果打在 stderr 末尾；vmaf 指定了 log_path 时优先读 JSON 的 pooled_metrics，比刮文本可靠。 |
| `run_metric(...)` | `(src, dst, kind, ffmpeg, ffprobe, on_line=None, should_stop=None, log_path=None)` | 跑一次指标评测，返回分数或 None。 |
| `build_frame_command(video, t_sec, out_png, ffmpeg='ffmpeg')` | `(video, t_sec, out_png, ffmpeg='ffmpeg')` | 抽单帧命令；-ss 放在 -i 之前是关键帧快定位，放到后面会逐帧解码到该点。 |
| `extract_frame(...)` | `(video, t_sec, out_png, ffmpeg, should_stop=None)` | 抽一帧存成 PNG，返回 (ok, reason)。 |
| `build_preview_command(...)` | `(src, t_sec, out_png, p, info=None, ffmpeg='ffmpeg')` | 单帧滤镜预览命令：把当前 -vf 链跑在一帧上，秒级出图。补帧刻意排除：单帧看不出插帧效果，而它要先缓冲若干帧才吐出第一帧，留着会把「秒级预览」拖成十几秒，用户还以为界面卡死了。 |
| `extract_preview_frame(...)` | `(src, t_sec, out_png, p, ffmpeg, info=None)` | 抽一帧并过一遍滤镜链，返回 (ok, reason)；与 extract_frame 的原帧配对使用。 |
| `append_history(history, entry)` | `(history, entry)` | 把一条记录追加进历史并做环形裁剪，返回新列表。不原地 append 是刻意的：调用方传进来的往往是 settings 缓存里的同一个 list 对象，原地改会让「保存」和「当前值」指向同一份数据，回滚时无从比对。 |
| `summarize_params(p)` | `(p)` | 参数摘要，用于历史表格与终端一行回显。 |

---

### core.video_repair（掉电截断 mp4 无损修复后端）

掉电截断 mp4 的无损修复后端，服务工具页「视频修复」工作区。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `RepairError()` | `()` | 可展示给用户的修复失败原因，终端与 InfoBar 直接用这条文案。 |
| `RepairCancelled()` | `()` | 用户取消：调用方据此清理半成品，不当作错误上报。 |
| `find_ffmpeg()` | `()` | 返回 (ffmpeg, ffprobe) 可执行路径，缺失时为 (None, None)。 |
| `scan_boxes(path)` | `(path)` | 顺序走顶层盒，返回结构体检结果；走 mmap，不把整个文件读进内存。录像动辄几百 MB，read() 全量载入会直接吃掉同量级内存并把 UI 进程顶到换页。 |
| `scan_frames(path, off, size, head_scan=1 << 20)` | `(path, off, size, head_scan=1 << 20)` | 在 mdat 负载上扫起始码，返回相对负载起点的帧/GOP 偏移与末帧残量。 |
| `parse_esds(buf)` | `(buf)` | 从 esds 盒负载里剥出 DecoderSpecificInfo，即 VOL 配置头。 |
| `read_vol(path)` | `(path)` | 从正常 mp4 的 esds 里读出 VOL 头原始字节，读不到返回 None。 |
| `probe_reference(path, ffprobe=None)` | `(path, ffprobe=None)` | ffprobe 读参考文件的编码参数，供界面核对与体检判定。 |
| `discover_reference(...)` | `(broken_path, ffprobe=None, limit=_DISCOVER_LIMIT)` | 在损坏文件同目录里自动找一个可当参考的正常 mp4，找不到返回 None。 |
| `probe_broken(path, ffprobe=None)` | `(path, ffprobe=None)` | 对损坏文件做完整体检，返回 {ok, reason, ...统计}。ok 为真才允许修复；为假时 reason 就是给用户看的那句话，必须说清是哪一条前提不满足，不能只回一个「失败」。 |
| `pick_cut(vops, gops, mode='auto')` | `(vops, gops, mode='auto')` | 决定裸流裁到哪里：auto 是默认档，取「小于最后一个 VOP 偏移的最大 GOP 偏移」，把残帧连同它所属的 GOP 头一起丢掉。 |
| `sha_range(path, off, size)` | `(path, off, size)` | 分块计算文件 [off, off+size) 区间的 SHA-256。 |
| `probe_output(path, ffprobe)` | `(path, ffprobe)` | ffprobe 数输出文件的真实帧数：-count_frames 逐帧解，nb_read_frames 才可信。 |
| `count_decode_errors(path, ffmpeg, should_stop=None)` | `(path, ffmpeg, should_stop=None)` | 完整解码时只保留前五条错误样本。 |
| `repair(...)` | `(broken, reference, out, fps=25, cut_mode='auto', verify_decode=True, on_line=None, should_stop=None, ffmpeg=None, ffprobe=None)` | 修复一个掉电截断的 mp4，返回校验报告 dict。失败抛 RepairError，文案可直接展示；用户取消抛 RepairCancelled。原文件全程只读，输出路径与输入相同时直接拒绝。 |

---


## workers/ 后台线程层

后台任务通过 Qt 信号与 GUI 线程通信。设备收款使用线程池，其余各节注明线程类型。

### workers.payment_worker（租赁账单）

| 入口 | 约定 |
| --- | --- |
| `service_url()` | 复用 `workers/table_worker.py` 的 HTTPS 域名 API1_BASE，租赁服务路径为 `/xqzs/prod-api`。不共享运维登录态，不向球桌清单的 HTTP 地址发送凭据。 |
| `captcha()` / `login(session, credentials, *, with_expiry=False)` / `authenticate(credentials, *, with_expiry=False)` | 登录前查询验证码开关，启用时使用本次返回的图片、uuid 和用户填写的验证码。`authenticate` 独立创建登录会话。默认返回令牌，收款页传 `with_expiry=True` 取得 `LeaseGrant(token, expires_at)`。 |
| `LeaseGrant(token, expires_at)` | 到期时间为 Unix 秒。登录响应的 `expires_in` 或 `expiresIn` 按秒计，`expireTime`、`expiresAt`、`expires_at`、`exp` 按 Unix 秒或毫秒计。与登录返回的 JWT 里可读取的 `exp` 取最早期限。未提供可用期限时，客户端默认 10 分钟。 |
| `LeaseExpiredError(message)` | 账单接口 HTTP 状态或业务码为 401 时抛出，表示可重新登录。403 按无权限处理，不发起重登。 |
| `fetch_bills(auth, month, cancelled, progress, *, with_meta=False)` | 2026-12 之前拒绝请求。以 `GET /system/contractInfo/list?year=…&month=…` 为主表，按总数核对分页，保留尚未生成订单的账单。由 `contract/list` 和 `contract/{contractId}` 补齐合同、球房。单查成功但详情为空、缺失或返回其他合同 ID 时，跳过这份详情，继续用账单和订单核对归属。有详情但未回传 ID 时按请求 ID 归档。租赁接口拒绝访问或合同补查请求失败时中止同步，保留旧快照。返回账单列表，`with_meta=True` 时返回 `(bills, table_meta)`。 |
| `fetch_bill_window(token, month, cancelled, progress)` | 返回中心月及相邻接口月份各自的账单和同批设备档案。合同核对按账期保留本批的正式、试用合同台数与绑定清单。 |
| `fetch_roster(cancelled)` | 只读查询 `listext`，不使用租赁登录凭据。按分页总数和球桌管理的设备 ID 规则校验全量后，排除 `TEST_ROOM_NAMES` 中的公司测试球房。失败或空清单不覆盖上次结果。 |
| `LeaseClient.table_meta()` | 通过 `system/equipment/list` 和合同档案获取桌号、球房、合同号、安装与合同开始时间。按 `pageNum` 分页读取 `system/trialContract/list` 到 `trial_contracts`，排除已删除记录，保留到期记录。试用合同缺页或请求失败时不覆盖原快照。最多 12 个线程补查正式子合同。缺档或错号的详情不并入合同表，其余设备和合同照常处理。球桌清单 `listext` 按 `pageNo` 翻页，以全部返回行数校验 `count` 后生成 `roster`，并提取非空 `cancelOrderDate`。重复、缺页、总数变化或请求失败时返回 `warning`。清单校验失败时 `Ledger.synced` 沿用上次完整名单，页面提示清单未更新。 |
| `Ledger.table_meta` | 存入共享库的 `payment_ledger_state.table_meta`，本地模式存入 `device_payments.json`。除清单及合同档案外，`fee_by_month` 按账期保存收费标记和绑定依据，`shared_by_month` 按账期和合同号保留多店合同的签约球房、合同 ID、设备数和收费设备数，`retired_by_month` 按账期、合同号和桌号保存已解绑退单桌的设备 ID 和退单日期，`invalid_manual` 保留失效人工归属原行号、桌号和设备 ID 供查阅。 |
| `CollectionView.table_fields(row)` | 返回该桌预计算的 `install_time / contract_start / contract_no / cancel_date`（空给 `""`）。设备按 `tableNo`（忽略大小写）匹配，有清单后要求球房名一致且桌号无重复，多记录取最新 `createTime`。安装时间缺失时取球桌管理的 `createTime`。合同编号与开始时间取设备实际绑定的合同，未绑定时留空。台账编号只作为历史参考和账单归属候选。有清单时按设备 ID 取退单日期，旧快照按桌号、场地号和球房名匹配 `cancel_dates`。逐桌明细列表新增「合同编号 / 合同开始时间 / 安装时间 / 退单日期」四列（位于付款渠道后，支持三态排序与导出），桌台详情的设备档案同步展示。 |
| `merge_channel(*values)` | 合并多个渠道字符串，按 `+` 拆分去重排序后重新连接。 |
| `LeaseClient(base, token, session, cancelled)` | 只读请求，取消时抛出 `InterruptedError`。按 `leaseOrder/list` 中的月份或账单指定订单 ID 读取 `contractInfoList/{orderId}`。同账期的额外账单可以并入，排除主表或明细标有 `delFlag=2` 的记录、测试单、失效合同的未付账单、合同号及球房名均空的孤立账单。 |
| `PaymentSignals()` | `progress` 报告进度，`done` 返回本轮完整数据，`failed` 返回可展示的错误消息。 |
| `PaymentTask(action)` | 线程池执行读取和校验。取消、分页不完整、接口异常或空结果覆盖非空时保留上次完整快照；单笔账单跨订单冲突隔离到待核清单，不影响其余账单落快照。 |

**同一账单的合并规则**

- `LeaseClient.fetch` 仍返回所选月份的账单。主表不为空时，通过当月账单引用、覆盖月份或有效当月明细识别相关订单。跨月仅采用有独立账单 ID 和明确 `year`、`month` 的订单明细，复用已请求的合同、订单详情和渠道信息。结果由 `fetch_bills(..., with_meta=True)` 随 `table_meta["related_bills"]` 交给 `Ledger.synced`。本次未查询到的订单不会更新其他账期。
- 对照月度主表和订单明细均已提供的设备数、支付状态、试用标记、减免后金额和收费设备数。跨订单也核对这些字段。金额按数值比较，差异记入 `Bill.issue` 并隔离待核。订单退款中或已退款时显示“退款待核”。
- 当月普通账单还要核对合同 ID、合同号、球房和桌号。剔除已删除订单后，同一账单多次支付成功、账单未付而订单已成功，或账单已付但只有待付或失败订单且缺少付款渠道凭据，均进入账单核对。支付失败后重试成功，不因早先失败订单的支付状态单独报错。
- `Bill.bill_price`、`discount_amount`、`bill_payable` 分别保存月账单的 `price`（本期实际应收）、`discountAmount`（本期优惠）、`payableAmount`（本期实际付款，账单字段）。缺值留空，零元保留。旧快照需重新同步才有原始字段。账单金额不能单独证明收款成功。订单可跨月、跨桌，订单实付金额不能整笔分给每桌。
- `Bill.payable` 用于本期应付参考和既有付款条件，优先取订单明细侧 `payableAmount`，再取主表同名字段和 `price`。账单 `rent`、`totalRent` 可由同月同账单明细补齐。订单级编号、金额跟随主订单 ID。订单详情仅用于补缺，非权限类请求失败时保留已有字段。
- 仅已付账单查询 `paymentRecords/{leaseOrder.id}`，按订单缓存成功流水的渠道并去重。流水缺失或非权限类错误时，只有订单成功或状态缺失才回退到该订单的 `paymentMethod`。

### workers.kd_status_worker

后台反查 kd 记录分类（B4 从 `main_window.main_window` 迁出）。原主线程同步查询在 MySQL 空闲连接断开时会阻塞至 60s，迁入 QThread 后慢/失败不卡 UI。

#### 类 `_KdStatusQueryWorker`

```python
_KdStatusQueryWorker(device_code, date_str, clip_base, parent=None)
```

**信号**：`done` Signal(object)——查询结果 dict；失败/未命中为 None。`run()` 调用 `table_db.find_kd_file_status` 后发射结果。

---

### workers.network_workers

SSH/SFTP/TCP 底层异步连接 Worker 集（无 UI，供 ssh_terminal / SFTPWindow / 远程面板等调用）；连接类 Worker 继承内部基类 `_BaseConnectWorker`（可重试错误自动重试 `RETRY_MAX` 次、间隔递增）。

#### 类 `TCPWorker`

TCP/SSH 连接验证工作线程。

```python
TCPWorker(host: str, port: int, username: str, password: str)
```

**信号**：`result_ready` Signal(str)——连接成功，返回 `hostname && whoami` 输出；`error` Signal(str)——连接失败，返回中文错误描述。

| 方法 | 说明 |
|------|------|
| `run()` | 执行连接（自动在 finally 中关闭 client） |
| `close()` | 手动关闭 paramiko client + transport |

---

#### 类 `SFTPConnectWorker`

异步建立 paramiko.Transport 连接（含自动重试）。

```python
SFTPConnectWorker(host: str, port: int, username: str, password: str, *, max_retries=None)
```

`max_retries=None` 时用全局 `RETRY_MAX`（默认 5 次，保持原有自动重试）；显式传 `1` 时单次尝试立即报结果，供手动点重连避免傻等 5 次退避。`abort()` 优先调 `transport.close()`（先停 packetizer 再关 socket，避免裸关底层 sock 触发 WinError 10038 刷屏），异常时才回退 `sock.close()`。

**信号**：`connected` Signal(object)——成功，发射 paramiko.Transport 对象；`error` Signal(str)——最终失败，返回中文错误。

| 方法 | 说明 |
|------|------|
| `abort()` | 请求中止重试循环 |

---

#### 类 `SFTPListWorker`

异步 SFTP 列目录（使用 `listdir_attr` 单次网络往返）。

```python
SFTPListWorker(transport: paramiko.Transport, remote_path: str)
```

**信号**：`result` Signal(str, list)——(路径, 条目列表)，条目为 dict：`{name, is_dir, size, mtime, perm}`；`error` Signal(str)——列目录失败。

---

#### 类 `SFTPOperationWorker`

异步 SFTP 文件操作（上传/下载/删除/创建目录/重命名/创建文件），支持进度、暂停、取消。

```python
SFTPOperationWorker(conn_params: tuple, operation: str,
                    local_path='', remote_path='', file_size=0,
                    verify_size=True, transport=None)
```

`transport` 可选传共享 `paramiko.Transport` 或返回 Transport 的 callable（`SFTPPanel` 传弱引用 provider 实时取当前连接）：传入且 active 时只在其上开**本任务独立的 `SFTPClient`/channel**，关闭时只 `sftp.close()`，绝不关闭共享 Transport；未传或已失效时回退自建临时 Transport（带 30s keepalive），用完关闭。进度信号经 100ms 节流（首尾帧必发）。

**operation 取值**：`'upload'` | `'download'` | `'delete'` | `'rmdir'` | `'mkdir'` | `'rename'` | `'create_file'`

**信号**：`success` Signal(str)——操作成功消息；`error` Signal(str)——操作失败消息；`progress` Signal(int, int)——(已传输字节, 总字节)。

| 方法 | 说明 |
|------|------|
| `pause()` | 暂停传输 |
| `resume()` | 恢复传输 |
| `stop()` | 取消传输（抛出 InterruptedError） |

---

#### 类 `SFTPDirTransferWorker`

异步 SFTP 目录递归传输（整目录上传/下载）。

```python
SFTPDirTransferWorker(conn_params: tuple, operation: str,
                      local_dir='', remote_dir='', dir_name='',
                      verify_size=True, transport=None)
```

`transport` 参数语义与 `SFTPOperationWorker` 相同（优先借用、独立 SFTP 子通道、自建兜底）。

**operation 取值**：`'upload_dir'` | `'download_dir'`

**信号**：`success` Signal(str)——传输完成（含文件数统计）；`error` Signal(str)——传输失败/部分失败；`progress` Signal(int, int)——(已传输字节, 总字节)。

| 方法 | 说明 |
|------|------|
| `pause()` / `resume()` / `stop()` | 传输控制 |

---

#### 类 `SSHConnectWorker`

异步建立 SSH 连接（保持 client 存活，含自动重试）。

```python
SSHConnectWorker(host: str, port: int, username: str, password: str)
```

**信号**：`connected` Signal(object)——成功，发射 paramiko.SSHClient 对象；`error` Signal(str)——最终失败。

| 方法 | 说明 |
|------|------|
| `abort()` | 请求中止连接与重试循环（唤醒退避 Event 并关闭正在握手的底层 socket；已发 `connected` 后调用不影响已移交 client） |

---

#### 类 `SSHShellOpenWorker`

在已连接的 `SSHClient` 上异步调用 `invoke_shell` 打开交互式 PTY Channel，避免 GUI 线程做多次网络往返。

```python
SSHShellOpenWorker(client: paramiko.SSHClient, cols: int, rows: int,
                   term='xterm-256color')
```

**信号**：`opened` Signal(object)——成功，发射 paramiko.Channel（已设 settimeout 0.5s）；`error` Signal(str)——失败原因（中文归类）。

| 方法 | 说明 |
|------|------|
| `abort()` | 请求中止；若 `invoke_shell` 迟到成功，在 worker 内就地 `channel.close()`，不发 `opened` |

---

#### 类 `SSHExecWorker`

异步执行 SSH 命令（exec_command 模式，无持久 shell）。

```python
SSHExecWorker(client: paramiko.SSHClient, command: str)
```

**信号**：`output` Signal(str)——标准输出内容；`error` Signal(str)——标准错误 / 异常信息；`done` Signal()——命令执行完毕。

---

### workers.table_worker（球桌/设备数据 Worker）

球桌与设备数据 API 异步请求 Worker（均继承 `QThread`），账号密码统一从配置门面 `core.app_settings` 的 `api_credentials` 键读取（credentials 域，DPAPI 加密落盘）。

#### 模块级函数与常量

| 函数/常量 | 签名 | 说明 |
|-----------|------|------|
| `_load_api_credentials()` | `() -> dict` | 读取 `settings.json` 的 `api_credentials` 配置 |
| `get_active_api_source()` | `() -> str` | 当前启用的设备数据源（`'kd'`/`'xqzg'`，默认 kd） |
| `build_image_path(file_path, device_code, category)` | `(str, str, str) -> str` | 构造迁移路径 `media/{日期}/{设备码}/{分类目录}/` |
| `CATEGORY_DIRS` | `dict` | 中文分类 → 服务器目录名（正常=normal / 操作=except / 待处理=pending / 使用=operation / 精度=accuracy / 问题=already / 废弃=rubbish） |
| `DIR_CATEGORIES` | `dict` | `CATEGORY_DIRS` 的反向映射 |

#### 类 `TableFetchWorker`

拉取球桌列表（`xqzg.newbv.cn:15082`，无认证，pageSize=1000 翻页拉全写入本地库；2026-12-21 由 wechat2-billiard.newbv.cn 迁入——旧域名证书 2026-12-20 过期，admin-billiard.newbv.cn 反代尚未配好，暂走后台管理系统同源后端的 xqzg 域名+15082 端口，明文 HTTP 同 kd 现状）。

```python
TableFetchWorker()
```

**信号**：`result_ready` Signal(list)——全量球桌数据列表；`error` Signal(str)——错误信息。

#### 类 `SnookerOmFetchWorker`

拉取接口1（xqzg.newbv.cn）设备状态数据，Session + CSRF 认证，401/403 自动重登录重试一次。响应数据在 `results` 键。

```python
SnookerOmFetchWorker(file_path="", page=1, pagesize=1000,
                     username=None, password=None)
```

**信号**：`result_ready` Signal(dict)——完整 JSON（含 total / results / summary_row）；`error` Signal(str)——错误信息。

#### 类 `DevicesFetchWorker`

拉取接口2（kd.newbv.cn:30005）设备状态数据，JWT Bearer Token 认证（登录端点 `/api/getAccessToken/`），401 自动重登录重试一次。响应数据在 `lists` 键，`file_path` 参数为日期分区（如 `2026/08/02`）。

```python
DevicesFetchWorker(file_path="", page=1, pagesize=1200,
                   username=None, password=None)
```

**信号**：`result_ready` Signal(dict)——完整 JSON（含 lists）；`error` Signal(str)——错误信息。

#### 类 `MigrateImageWorker`

异步执行图像分类迁移，按数据源分派端点与认证（2026-08-22 修复：此前误调 kd 端点导致 xqzg 假成功）：

- **kd**：JWT + `POST /api/devices/migrate_image/`（接口2）
- **xqzg**：Session + `Referer` + `X-CSRFToken` + `POST /api/snooker_om/migrate_image/`（接口1，Django HTTPS CSRF 校验需带 Referer）
- **成功判定**：HTTP 200 且响应体 `status != "error"`（xqzg 用 200+`{"status":"error"}` 表达业务失败，只看状态码会假成功）
- 401/403（含 xqzg Session/CSRF 过期）自动重登重试一次，支持批量

```python
MigrateImageWorker(file_path, device_code, file_names,
                   src_category, dest_category,
                   username=None, password=None, source="kd")
```

- `file_path`：日期路径，如 `"2026/08/02"`
- `src_category` / `dest_category`：中文分类名（见 `CATEGORY_DIRS`）
- `source`：`"kd"`（默认）/ `"xqzg"`，决定端点与认证方式；面板调用时传 `self._active_source()`

**信号**：`success` Signal(int)——成功迁移的图片数量；`error` Signal(str)——错误信息（含失败文件列表摘要）；`progress` Signal(int, int)——(当前进度, 总数)。

#### 类 `LoginTestWorker`

测试 API 登录是否可用（管理设置页「测试连接」按钮）。

```python
LoginTestWorker(api_name, username=None, password=None)
# api_name: "api1"（xqzg）或 "api2"（kd）
```

**信号**：`success` Signal(str)——成功提示；`error` Signal(str)——失败原因。

#### 类 `HealthUpdateWorker`

异步重置设备健康度（健康度告警面板「一键归零」）：逐台 POST xqzg `/api/snooker_om/update_health/` 把服务端健康度写为 4000（接口默认值，等于清零告警）。Session + CSRF 认证，401/403 自动重登重试一次。**成功判定**：HTTP 200 且响应体 `code == 200`（只看状态码会假成功）。

```python
HealthUpdateWorker(items, username=None, password=None)
# items: [(球桌名, device_code), ...]
```

**信号**：`result_ready` Signal(list, list)——(成功球桌名列表, 失败列表 [(球桌名, 失败描述), …])；`error` Signal(str)——账号未配置 / 登录失败等整体错误。

#### 类 `TodeskToggleWorker`

ToDesk 远程指令 Worker（球桌管理「打开 ToDesk」后台执行器）：登录 → `csrftoken` → form POST `value/`（datacode=**设备编码**）→ 后台轮询 `status/?keyword=桌号` 等待设备上报状态。球桌管理右键菜单固定只保留「打开 ToDesk」（不再提供关闭项），每次都下发 `datavalue=20`（已点击过、已变绿或上一次轮询仍在运行时再次点击也会重新下发，旧轮询先 `requestInterruption` 停止）。初始列表着色沿用 `query_page` 的 `todesk_action` 富集口径；但右键下发后的**实时变绿只认 `confirmed`（设备状态回报）**，`sent_ok`（服务端受理）、轮询超时未回报或下发失败均保持原字体颜色不变。登录、POST、轮询 sleep 与 DB 回写全部在 `QThread` 工作线程执行，不阻塞 GUI。

```python
TodeskToggleWorker(device_code, table_id, turn_on, parent=None)
# turn_on: True（开，datavalue=20）/ False（关，datavalue=80，仅 Worker 层保留兼容，球桌页恒传 True）；凭据自动从 api1 读取
```

**信号**：`sent_ok`——指令已被服务端受理（仅表示已下发，UI 不据此置绿）；`confirmed` str——轮询读到设备上报的目标状态 `'1'`/`'0'`（球桌页收到 `'1'` 才将 ToDesk 号置绿并异步回写本地）；`unconfirmed` str——轮询窗口内未收到目标回报（UI 不改变字体颜色）；`error` str——登录失败/网络异常（UI 不改变字体颜色）。

> ⚠️ `value/` 三坑：必须 form 提交（JSON 返回 415）；errorcode 嵌在 data 里；datacode 传 todesk_id 会报「设备号没找到」。

#### 模块级函数（todesk 辅助）

| 函数 | 签名 | 说明 |
|------|------|------|
| `parse_value_response(data)` | `(dict) -> tuple` | 解析 value/ 响应，返回 (ok, errtext)——⚠️ errorcode 嵌在 data 里，只看顶层会假成功 |
| `pick_todesk_status(rows, table_id, device_code)` | `(list, str, str) -> str?` | 从 status/ 返回行中挑出目标设备的 todesk_status 原始值（未命中 None） |

#### 迁移说明：SingleVideoWorker → workers/single_video_worker.py

> 2026-09 起迁移至独立模块 [workers/single_video_worker.py](#workerssingle_video_worker单杆视频生成-worker)（信号签名不变）。

单杆视频生成工作线程（工具菜单「单杆视频」）。日志解析（帧级计分提取）、视频水印合成均在子线程执行，逐行进度通过信号回传。

```python
SingleVideoWorker(params: dict)
```

**信号**：`line` Signal(str)——处理进度日志（追加到对话框输出区）；`finished_ok` Signal(str)——生成成功，返回视频路径；`error` Signal(str)——生成失败，返回错误首行。

---

### workers.collect_worker（收集与上传 Worker）

设备文件收集（视频/日志/CPP 日志/detect.bin）与打包上传后台线程。

#### 模块级函数

| 函数 | 签名 | 说明 |
|------|------|------|
| `clip_base_name(fname)` | `(str) -> str` | 截取文件名 `kd` 之前的部分作为基础名（视频/日志同名关联） |
| `date_from_base(base)` | `(str) -> str` | 从基础名提取日期（`20260724_225031` → `2026-07-24`），无法解析返回空串 |
| `norm_device_suffix(name)` | `(str) -> str` | 设备后缀归一化：只留数字并去前导零（S8/08/TV2 → 8/8/2） |
| `fuzzy_match_device_dir(videos_dir, candidates)` | `(str, list) -> tuple` | 模糊搜索本地设备目录（命名与球桌号不一致时兜底）：店号前缀相同 + 后缀归一化匹配 |
| `resolve_device_dir(videos_dir, candidates)` | `(str, list) -> tuple` | 收集入口的设备目录三级解析（C4）：精确目录 → 球桌号变化匹配 → 模糊搜索 |

#### 类 `FileCopyWorker`

异步文件拷贝（`shutil.copy2` 的线程替代）。

```python
FileCopyWorker(src, dst)
```

**信号**：`copy_finished`——拷贝成功完成；`error` Signal(str)——拷贝失败。

#### 类 `CollectFilesWorker`

异步收集设备视频/日志/CPP 日志/detect.bin 到 `upload` 工作区。已存在的目标文件直接跳过（重复点击不重复复制）。

```python
CollectFilesWorker(videos_dir, device_id, base_names)
```

**信号**：`done` Signal(str, int, list)——(设备目录名, 实际复制文件数, 缺失项说明列表)；`error` Signal(str)——错误信息。

#### 类 `ZipUploadWorker`

打包 upload 目录为 zip → SFTP 上传 → 清空本地 upload 目录。凭据用上传专用字段（不复用 SSH 凭据），支持取消（取消后自动清理临时 zip）。

```python
ZipUploadWorker(upload_root, host, port, username, password,
                remote_dir, parent=None, content_root=None,
                zip_prefix="upload", zip_dir=None, remove_zip_after_done=False)
```

**信号**：`progress` Signal(str)——阶段提示（打包中/连接中/上传中）；`percent` Signal(int)——上传字节进度 0-100；`done` Signal(str)——成功信息（zip 名与远端路径）；`error` Signal(str)——错误信息；`cancelled`——用户取消完成（临时 zip 已清理）。

---

### workers.newlog_worker（批量整理 Worker）

#### 类 `NewLogWorker`

后台运行 NewLog 批量整理主流程（按 Excel 署名筛选，批量归类视频/日志/配置文件）。

```python
NewLogWorker(target_name)
```

**信号**：`line` Signal(str)——逐行运行日志（临时 Handler 转发 NewLog 模块 logger 输出）；`finished_ok` Signal(str)——整理完成，返回输出目录；`error` Signal(str)——运行失败。

---

### workers.db_worker（通用后台 DB Worker）

#### 类 `DBWorker`

通用后台 DB 操作 Worker：把任意同步 DB 函数（`aftersale_db` / `ledger_db` / `table_db` 等）移到工作线程，避免阻塞 GUI。售后、跑视频、运维、远程会话与统计图表等模块共用，新代码统一从本模块导入。

```python
DBWorker(func, *args, _cooperative=False, **kwargs)
```

**信号**：`result_ready` Signal(object)——查询/保存结果（**不能命名为 finished，会遮蔽 Qt 原生 finished**）；`error` Signal(str)——异常信息 `类型名: 描述`；`progress` Signal(int, int)——协作任务的进度；`cancelled` Signal()——已请求中断且未产生结果。

- **默认模式**保持原样：调用 func(*args, **kwargs)，开跑前已中断则直接退出；运行中被中断则丢弃结果、不触发 `error`。
- **协作模式**需显式传 `_cooperative=True`：向 `func` 注入 progress(done, total) 与 is_cancelled()；取消后不再发进度，返回 `None` 表示未提交即取消并发 `cancelled`。返回非 `None` 表示文件或事务已提交，此后才到的取消不会把成功改判为取消。
- **保活与清理机制**（防频繁刷新时旧 worker 被 GC 销毁导致 `QThread: Destroyed while thread is still running` 崩溃）：
- 模块级 `_running` 集合强引用，线程退出前不被 GC
- 用 Qt **原生** `finished` 信号挂 `_release`（run() 返回后由 Qt 发射，线程已标记结束，销毁安全）
- `run()` 内用 `isInterruptionRequested` 丢弃过期结果（新查询取代旧查询时不回调）

> 坑：PySide6 中 super().finished 会被子类同名信号遮蔽，不能用于此目的；自定义信号必须避开 QThread 原生信号名（finished/started）。

---

### workers.aftersale_worker（旧路径兼容 shim）

仅作旧模块路径兼容层：从 `workers.db_worker` re-export 同一个 `DBWorker` 类对象（旧类名 `AftersaleDBWorker` 指向该类）和同一个模块级保活集合 `_running`，不复制实现。历史 import、`inspect.getsource` 源码契约与测试 monkeypatch 继续有效；新代码请从 `workers.db_worker` 导入 `DBWorker`。

---

### workers.worklog_worker（工作留痕 Worker）

不另写一份 QThread 封装：复用 `workers/db_worker.py` 的通用 `DBWorker`（本模块以别名 `WorklogDBWorker` 导出）。本模块的增量只有 `spawn()`——把 `result_ready` 与 `error` 做成两个**必填位置参数**，让「漏接 error」在调用点就写不出来；只接 result 的 worker 一旦抛异常就静默失败，界面停在旧数据上不报错。

```python
spawn(func, on_result, on_error, *args, **kwargs) -> WorklogDBWorker
```

| 函数 | 说明 |
|------|------|
| `spawn(func, on_result, on_error, *args, **kwargs)` | 起一个后台 DB 任务并已连接双信号，返回 worker 本体 |

**线程归属**：调用方（各页签的 `WorklogController`）把返回值存到 `_xxx_worker` 属性上，`PivotPage.detach_workers` 靠这个后缀扫描并请求中断；出栈即丢引用会让线程跑到一半被 GC，触发 `QThread: Destroyed while thread is still running`。过期响应的代数守卫（带 `seq` 丢弃）由调用方在闭包里做，本函数不掺和。

---

### workers.mysql_sync_worker（MySQL 连接测试 Worker）

镜像推送 Worker（MysqlSyncWorker）已随机制 B 下线（2026-08-23），本模块只保留连接测试。

#### 类 `MysqlTestWorker`

异步测试 MySQL 连接。

```python
MysqlTestWorker(cfg, parent=None)
```

**信号**：`finished` Signal(bool, str)——(是否成功, 描述)。

### workers.backup_worker（周备份 Worker）

异步执行 `fallback_backup.maybe_backup`（MySQL → SQLite 兜底基线刷新），避免阻塞 UI。

#### 类 `BackupWorker`

**信号**：`progress` Signal(str)——阶段进度；`result` Signal(bool, str, int)——完成 (ok, message, count)。

### workers.cleanup_worker（数据保留清理 Worker）

异步执行 `data_retention.run_cleanup`（过期分区删除 + 按大小清理），避免阻塞 UI。由主窗口 `_init_data_retention` 挂载：启动延迟 8s 首次检查 + 每 24h 周期执行，仅在确有删除时提示。

#### 类 `CleanupWorker`

**信号**：`progress` Signal(str)——阶段进度（各表删除行数）；`result` Signal(bool, str, int)——完成 (ok, message, deleted_count)。

### workers.merge_back_worker（合并回写 Worker）

异步执行 `merge_back.merge_back`（MySQL 恢复后 LWW 合并兜底增量），避免阻塞 `_get_conn` 调用方。

#### 类 `MergeBackWorker`

**信号**：`progress` Signal(str)——阶段进度；`result` Signal(bool, str, int)——完成 (ok, message, count)。

worker 可能从非主线程的 `_trigger_merge_back` 创建：result 通过 `QApplication` 顶层窗口找 MainWindow 弹 InfoBar，找不到则降级 conn_logger 落盘。

### workers.single_video_worker（单杆视频生成 Worker）

#### 类 `SingleVideoWorker`

后台执行单杆视频生成（工具菜单「单杆视频」；单杆模块自 table_json 收编后由本模块承载）。日志解析（帧级计分提取）、视频水印合成均在子线程执行，模块级 logger（`SingleShotVideo`）经 `_LineSignalHandler` 逐行转发为信号回传。

```python
SingleVideoWorker(params: dict, parent=None)
```

**信号**：`line` Signal(str)——处理进度日志（追加到对话框输出区）；`finished_ok` Signal(str)——生成成功，返回视频路径；`error` Signal(str)——生成失败，返回错误首行。

### workers.update_worker（自动更新 Worker）

自动更新的两段后台线程（检查 / 下载解压）；纯逻辑在 `core/updater.py`（无 Qt 依赖），本模块只做线程与信号适配，均不阻塞 UI。

#### 类 `UpdateCheckWorker`

检查更新：拉 latest.json 比对本地版本。

```python
UpdateCheckWorker(base_url, local_version, channel=CHANNEL_AUTOWORK)
```

**信号**：`found` dict——发现新版本（latest 条目，含 `_resolved_url`）；`up_to_date` str——已是最新（当前版本号）；`error` str——网络/解析错误。

#### 类 `UpdateDownloadWorker`

下载 + 校验 + 解压 staging（不执行安装；安装由主程序退出后外部 updater 完成）。

```python
UpdateDownloadWorker(base_url, entry, app_dir, main_exe, local_version)
```

**信号**：`stage` str——阶段切换（下载/解压）；`progress` (int, int)——(已完成字节, 总字节)；`ready` dict——staging 就绪（`prepare_update` 返回值：mode/staging_dir/zip_path/files_count）；`error` str——校验失败/网络错误；`cancelled`——用户取消完成。

---

### workers.frame_extract_worker（多视频批量切帧 Worker）

多视频批量切帧 Worker：一键流水线：每个视频 -> 均匀粗抽 2K 帧 -> 遮挡过滤->内容去重保留 K 张 -> <输出根>/<视频名>/train_0001.jpg...。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `probe_duration(ffprobe, video, should_stop=None)` | `(ffprobe, video, should_stop=None)` | 读取视频时长，拒绝无效时间戳。 |
| `uniform_extract(...)` | `(ffmpeg, ffprobe, video, outdir, n, prefix='img_', should_stop=None)` | 全程均匀抽取候选帧。 |
| `decode_rgb(ffmpeg, path)` | `(ffmpeg, path)` | 解码原始分辨率 RGB24 rawvideo，返回 (H, W, 3) uint8 数组。 |
| `analyze_frame(arr)` | `(arr)` | 全分辨率遮挡分析。 |
| `fps_select(vecs, k)` | `(vecs, k)` | 最远点采样：返回 k 个下标，帧间内容差异最大化。种子取与其他帧平均距离最大者，避免从时间起点偏向片头。 |
| `safe_stem(video_path)` | `(video_path)` | 视频文件名净化为安全目录名：中文保留，非法字符换 _。 |
| `FrameExtractWorker(videos, out_root, keep=50, parent=None)` | `(videos, out_root, keep=50, parent=None)` | 逐个视频跑「粗抽 2K -> 遮挡过滤 -> 去重 K」流水线，按视频名分文件夹。；信号：`line(str)`、`video_done(strstrint)`、`finished_ok(str)`、`error(str)`；公开方法：`cancel()`、`run()` |

---

### workers.video_enhance_worker（画质提升后台 Worker）

视频画质提升 Worker：五类活儿都必须离开 UI 线程：ffprobe 探一个几百 MB 的录像要几十毫秒、批量增强是分钟级、minterpolate 补帧在 1080p 上能跑到 0.1x 实时速度。 - 注意不要把业务信号命名成 finished——那是 QThread 原生信号，遮蔽过会崩

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `VideoEnhanceWorker(stage, params, parent=None)` | `(stage, params, parent=None)` | 按 stage 后台执行探测 / 增强 / 环境检测 / 评测 / 抽帧。；信号：`line(str)`、`probed(intobject)`、`progress(intintfloat)`、`item_done(intstrstr)`、`item_failed(intstr)`、`env_ready(object)`、`metric_ready(object)`、`frames_ready(object)`；公开方法：`run()` |

---

### workers.video_repair_worker（视频修复后台 Worker）

视频修复 Worker，服务工具页「视频修复」工作区。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `VideoRepairWorker(stage, params, parent=None)` | `(stage, params, parent=None)` | 后台执行体检或修复的 Worker。注意不要把业务信号命名成 finished——那是 QThread 原生信号，遮蔽过会崩，本仓 NewLog 与售后 worker 都踩过。；信号：`line(str)`、`probed(object)`、`finished_ok(object)`、`cancelled()`、`error(str)`；公开方法：`run()` |

---


## database/ 数据层

### database.payment_db

收款复用 `database.backend.create_mysql_connection()`。专用 MySQL 表的定义见 `database/payment_schema.sql`，由管理员预建，不加入 SQLite 回写。只迁移指定的收款台账，不迁移登录凭据、验证码、令牌和其他模块的配置。

| 入口 | 约定 |
| --- | --- |
| `enabled()` | 读取项目的 MySQL 开关。 |
| `initialize(ledger)` | 首次迁移专用。九张表必须全空，事务内回读一致才提交版本 1。客户端不自动执行。 |
| `load()` / `revision()` | 前者在同一事务读取完整台账与版本号，后者仅查询版本。未迁移、连接失败、结构不兼容时抛 `PaymentStoreError`。 |
| `save(ledger, expected_revision)` | 锁定版本记录，旧版本抛 `RevisionConflict`。按外键顺序更新变动的数据组，提交前回读核对。相同内容不增加版本。 |

### database.payment_codec

`encode(ledger)` 生成八张明细表的参数行，`pack_meta(ledger)` 保留设备资料、空集合、原始顺序和无法唯一落入人工明细的待核选择。`decode(table_meta, rows)` 按来源和顺序还原台账。历史状态保留原文，金额列保留四位小数并另存原始金额，不能精确表示时只保存原文。

### database.table_db

SQLite3 本地数据层（`database/tables.db`），线程内共享连接。

#### 球桌数据（billiard listext）

| 函数 | 说明 |
|------|------|
| `parse_snk_code(remark)` | 从 remark 正则提取 snk 标识（如 `snk_001`），无则返回空串 |
| `save_all(rows)` | 全量覆盖写入球桌表，返回条数（自动解析 snk_code；remark 无 snk 时保留旧库手动值） |
| `query_page(page_no, page_size, keyword="", include_test=True, include_manual=True, include_tuidan=True, online_status="", version_kw="", version_mode="contains", version_invert=False, order_by="", desc=False, *, unpaged=False)` | 分页查询，返回 `(total, rows)`；`include_test` 排除内部测试球房（`TEST_ROOM_NAMES`=公司测试/公司球房测试/办公室测试/外借测试）、`include_manual` 排除手动版本设备（`tableType='2'`，2026-12 起取代旧 `@s` 名称规则）、`include_tuidan` 排除退单设备（status=2）、`online_status` 按在线状态等值筛选（运行中/空闲/下线，空串不筛选）、`version_kw`/`version_mode`/`version_invert` 为版本号筛选（见下）；`order_by` 为 `TABLE_SORTABLE_COLUMNS` 白名单排序字段（直列下推 `ORDER BY col ASC/DESC, id DESC`，`name` 按桌号自然序——数字段按数值比较，全量取数 Python 稳定排序再分页；`todesk_id`/`sunflower_id` 全量富集后 Python 稳定排序再分页，空/非法回退既有默认 `id DESC`） |
| `parse_version_filter(text, mode="contains")` | 版本号条件文本 → `(op, values)`；空输入返回 `None`，非法输入抛 `ValueError`。文本自带运算符（`<200072` / `>=200078` / `!=200072`）时覆盖 `mode`；全角 `＜＞≤≥` 与全角数字自动归一；区间写作 `200070~200078`（也认 `..` 与逗号，含两端、自动升序） |
| `build_version_cond(text, mode="contains", invert=False)` | 版本号条件 → `(SQL 片段, 参数)`，空输入返回 `None`。`contains` 走 `deviceVersion` 子串 LIKE；其余按主版本号数值比较（`CAST(IFNULL(deviceVersion,'') AS DECIMAL)` 取首段，MySQL/SQLite 同方言），仅固件格式（含 `-` 分段）且首段 >0 的行参与——无版本号/非数字/人工 placeholder 版本（如 `123456`）不参与数值比较；`invert` 取反整个条件（这些行会被括回来） |
| `insert_one(record)` | 手动插入一条记录（API 失效时的兜底入口） |
| `update_snk_by_name(name, snk_code)` | 按球桌号手动写入/修改 snk（TRIM 匹配），空串表示清空 |
| `get_snk_by_name(name)` | 按球桌号查 snk（设备状态页 table_id ↔ 球桌管理 name 关联） |

球桌表字段（`FIELDS`）：`name`、`roomName`、`onlineStatusName`、`remark`、`cameraPassExt`、`snk_code`（SNK 标识，手动维护）、`code`（设备编码，接口同步）。旧库自动惰性迁移：首次连接时 `ALTER TABLE ADD COLUMN` 补列并重建 FTS 索引，数据无损。

**关键词搜索口径（2026-11-28）**：`query_page` 三级递进，上一级命中即停。L1 为原 FTS trigram / 8 列 `LIKE`（`SEARCH_FIELDS`）；L1 为 0 时 L2 用 `normalize_search_text` 归一关键词，SQL 侧 `REPLACE` 去空白并把全角冒号转半角后重扫 8 列，修「备注写 `todesk：122 338457`、表格显示 `122338457`」这类可见不可搜；L2 仍为 0 且关键词为不少于 6 位纯数字时 L3 到 `xqzg_status` 按去空格 `todesk_id` 反查 `device_code`，覆盖号码只在状态表、备注没写的设备。常态命中零额外 SQL，补充查询只发生在 0 结果时，导出 Excel（xlsx）复用同一口径。回归见 `tests/test_table_search_todesk.py`。

**版本号筛选 UI（2026-11-14）**：`windows/management/table_page.py` 工具栏「在线状态」右侧为版本号搜索框 + 比较口径下拉（包含/低于/不高于/高于/不低于/等于/区间）+ 常驻「反选」开关。三者经 `_version_args()` 统一取值后透传 `_query_tables_page_with_stats` → `query_page`，导出 Excel（xlsx）复用同一份口径；非法条件不抛错，按不筛选处理并在状态栏标注「版本号条件无效，已忽略」+ InfoBar 提示。回归见 `tests/test_table_version_filter.py`。

**表头排序（2026-12-22；2026-12-27 改三态）**：球桌管理表格改用 `_SortableTableWidget` 并直连表头 `sectionClicked` → `_on_header_clicked`，交互与设备状态页一致：**三态循环（2026-12-27 起）同列依次 升序 → 降序 → 还原默认排序**，换列一律从升序开始；还原时 `_sort_key` 置空、`_sort_desc=False` 并隐藏排序箭头（`setSortIndicatorShown(False)`），查询层回默认序（球桌管理 `id DESC`、设备状态 `id ASC`），导出也随之回默认序；排序状态变化回第一页并重查。排序下推查询层 `ORDER BY`（跨页正确，恒补 `id DESC` 并列键）；`todesk_id`/`sunflower_id` 派生列走全量富集排序后分页，`frps_online` 实时列由 `_query_tables_page_with_stats` 取全量按 `_sort_rows_by_frps` 排序后本地分页；操作列不参与排序。导出 Excel 透传当前排序。回归见 `tests/test_table_sort.py`。

**桌号自然排序（2026-12-26）**：`name`（球桌管理）与 `table_id`（设备状态 xqzg/kd）按 `natural_sort_key` 自然序——数字段转数值比较、文本段小写比较（`2-v4 < 05-3 < 12-29 < 99 < 111-2`），修字典序把 `05-3` 排到 `2-v4` 前、`111-2` 排到 `12-29` 前、`99` 降序霸榜的用户实报问题。SQL 无跨方言自然序函数，两列均取全部命中（初序 `id DESC` 即并列键）Python 稳定排序再切片分页，跨页/导出全量通道同序；`query_tables_by_room` 候选同口径（全量命中再排再截断，避免 SQL LIMIT 先按字典序截掉真正最小桌号）。安装清单排序复刻人工样例口径不变。回归见 `tests/test_natural_sort.py`。

#### 安装清单视图（createTime 视角，2026-10-11）

数据源：wechat listext 接口 `createTime`（安装时间）/ `roomAddress`（球房地址）/ `sales`（销售）三列随球桌同步链路落 `billiard_tables`（2026-10-11 实测：接口 2026-09 当月 createTime 台子数 143，与人工样例《球房安装清单202609.xlsx》143 行逐台日期吻合，无需独立台账表；「本月安装数量」由 room+month 分组动态计算，不落库）。`sales_transfer`（销售转移，如 "谢正钱 → 贾高阳"）仅 xqzg `status/` 接口返回，由 `save_xqzg` 落库时按 `table_id ↔ name` 回填 `billiard_tables`（仅回填非空值，宁缺勿回退；`save_all` 全量替换保护回填值不被清空）。

| 函数 | 说明 |
|------|------|
| `query_install_page(page_no, page_size, keyword="", ym="", sales="", include_test=False, include_manual=True, include_tuidan=True)` | `-> (total, rows)` 安装清单分页查询；`ym`='YYYY-MM' 按安装月份过滤，keyword 模糊匹配 name/roomName/roomAddress/sales/sales_transfer/code；rows 每行含 `room_count`（该球房当月安装数量）与 `sales_transfer`；排序=球房分组聚合、组按最晚安装时间倒序（同球房相邻，导出按此合并单元格）；手动版本/退单默认包含（安装台账语义），内部测试球房默认排除 |
| `install_month_options()` | `-> list` 安装月份候选（'YYYY-MM' 倒序，createTime 非空行去重） |
| `install_sales_options()` | `-> list` 销售候选（非空去重升序） |
| `export_install_xlsx(path, keyword="", ym="", sales="", include_test=False, include_manual=True, include_tuidan=True)` | `-> int` 按当前筛选导出 xlsx，返回导出行数；格式复刻人工样例：前 7 列（球房名字/球房地址/本月安装数量/球桌编号/安装时间/销售-归属/销售-催款）+ 第 8 列「销售转移」增量信息；同球房（同月）连续行 A/B/C 纵向合并、列宽 30/67/14.4/18.2/32/14/14/20、D 列 '@' 文本格式、E 列 date 值 + mm-dd-yy |
| `update_sales_transfer_from_xqzg(rows)` | `-> int` 独立回填入口：xqzg status/ 行的 sales_transfer 按 `table_id ↔ TRIM(name)` 合并进 billiard_tables（仅非空值；save_xqzg 已内置同款逻辑随事务提交） |

UI 层入口：`windows/management/install_page.py` 的 `InstallPage`（主窗口 ManagementHub「安装清单」页签 + 弹出面板 ManagementPanelWindow 双宿主；「同步数据」= listext 全量 + xqzg 实时行追加回填销售转移）。

**全文搜索（FTS5）**：三张表均建 trigram 虚拟表 + 触发器增量同步（external content 模式）；关键词 ≥3 字符走 FTS 子串匹配，短关键词或 SQLite 缺 FTS5 支持时自动回退多列 `LIKE`。排序列名经白名单校验，数值字段（TEXT 存储）自动 `CAST AS REAL` 防字典序错误。

#### 健康度告警（health_alerts）

| 函数/常量 | 说明 |
|------|------|
| `HEALTH_WARN = 4000.0` / `HEALTH_SEVERE = 5000.0` / `HEALTH_INVALID_MAX = 400000.0` | 阈值：4000 为接口默认值视为空值；4000~5000 异常；>5000 严重异常；>40 万脏数据 |
| `sync_health_alerts(rows)` | 按最新球桌数据同步告警表，返回当前应展示条数（排除默认值/脏数据/内部测试球房/退单设备 status=2；已处理且 health 变化时清除标记重新展示；消失设备与新增退单设备清理） |
| `query_health_alerts()` | 查询未处理告警，按需排序：空闲且严重异常 > 健康度异常 > 其余严重异常，同级按 health 降序 |
| `mark_health_alerts_resolved(names)` | 标记告警为已处理（记录当时 health 值），返回受影响行数 |

#### 设备状态数据（xqzg / kd）

| 函数 | 说明 |
|------|------|
| `save_xqzg(rows, file_path="")` / `query_xqzg_page(page_no, page_size, keyword="", file_path="", order_by="", desc=False, include_files=False)` | xqzg 数据按日期分区存取（2026-08-22 起与 kd 同构，按 `file_path` 分区；`include_files=True` 时返回 8 类文件清单反序列化，列表页默认轻量模式） |
| `save_kd(rows, file_path="")` / `query_kd_page(page_no, page_size, keyword="", file_path="", order_by="", desc=False, include_files=False)` | kd 数据按日期分区存取（自动序列化/反序列化文件列表字段）；`include_files=False` 时轻量查询不含 8 类文件 JSON |
| `upsert_kd(rows, file_path="")` | 按 `(file_path, device_code)` 增量更新/插入（keyword 搜索拉取专用，不覆盖同日期其他设备） |
| `get_kd_row_full(row_id)` / `get_xqzg_row_full(row_id)` | 按 id 查完整行（含文件清单反序列化，配合轻量列表页懒加载） |
| `get_kd_dates()` / `get_xqzg_dates()` / `get_xqzg_synced_dates()` | 本地已有的日期分区列表（降序）/ xqzg 本地分区 / xqzg 已同步分区 |

kd_status 历史分区保留 60 天（`_KD_KEEP_DAYS`），每次保存后自动清理过期分区；手动/配置化清理入口 `prune_kd_history(keep_days=60)`（数据保留清理 Worker 兜底执行），返回删除条数。

#### ToDesk 开关状态（球桌管理 todesk 列）

| 函数 | 说明 |
|------|------|
| `get_todesk_ids(codes)` | 按设备编码取最新非空 ToDesk 号与开关状态（球桌管理 todesk 列数据源）。全量映射进程内缓存，避免每次分页扫 7 万行 `xqzg_status`；`save_xqzg` 与 `update_todesk_status` 写后失效，TTL 60 秒兜底跨进程同步，空 codes 不建缓存 |
| `parse_todesk_id(item)` | 从 xqzg status 行提取 ToDesk 号 |
| `parse_sunflower_id(item)` | 从 remark 文本提取向日葵识别码（球桌管理「向日葵」列数据源） |
| `update_todesk_status(device_code, todesk_status)` | 开关指令确认后回写该设备最新分区行（返回受影响行数） |

#### 跨面板联动查询（球房 ↔ 球桌 ↔ 设备）

| 函数 | 说明 |
|------|------|
| `parse_city(item)` | 从接口记录解析城市（字段 `roomCity`，容错大小写/别名），售后面板球房带出地区用 |
| `query_tables_by_room(room_kw, limit=30)` | 按球房名模糊查询球桌列表（售后面板：输入球房带出桌号/SNK/地区候选），桌号自然升序（`natural_sort_key`），全量命中排序后再截断 limit |
| `get_table_name_by_snk(snk)` | 按 snk 标识反查球桌号（隧道面板「关联球桌」展示用） |
| `get_table_info_by_snk_or_host(snk="", host_hint="")` | 按 snk 或 host 反查球桌信息 dict（取证报告「关联球桌」用；双后端安全 API） |
| `get_meta()` | 返回球桌表 `(总条数, 最后同步时间字符串)`，无数据时 `(0, "")` |
| `close()` | 关闭数据库连接（应用退出时调用） |

#### 设备状态扩展查询与统计（kd_status）

| 函数 | 说明 |
|------|------|
| `get_kd_synced_dates()` | 从 sync_meta 提取曾同步过的 kd 日期（含接口返回空数据的日期，与本地分区 `get_kd_dates()` 区分） |
| `get_latest_kd_status(table_id)` | 查指定球桌最近一次上报的设备状态（轻量单条 SQL，远程连接前置检查用） |
| `get_latest_kd_status_by_code(device_code)` | 按设备码模糊匹配最新分区设备状态（球桌面板离线前置检查降级用） |
| `query_latest_kd_full(table_id="", device_code="")` | 查指定球桌/设备码最新分区的完整 kd 行（含文件清单，取证报告用） |
| `query_kd_by_device(device_code, file_path="")` | 按 device_code 精确查询单台 kd 设备完整信息（含文件清单反序列化） |
| `query_xqzg_by_device(device_code, file_path="")` | 与上者对称的 xqzg 版：文件面板刷新按当前数据源选表（2026-10-04 新增，此前固定查 kd_status） |
| `find_kd_file_status(device_code, date, clip_base)` | 按 设备码+日期分区+文件基础名 反查所属分类（C6 文件归类迁移用） |
| `query_kd_trend(device_code, days=30)` | 单设备近 N 天按日期的指标序列（单条 SQL，趋势折线图数据源） |
| `query_kd_ranking(date="", top=10, by="error_rate")` | 指定日期设备指标 TOP N 排行（排序字段白名单校验） |
| `query_kd_alerts(days=7)` | 突增预警：最新分区 error_rate > 前 N 日均值×2 的设备（单条 CTE SQL） |

#### 文件迁移的本地即时对账（2026-10-04）

图片迁移接口确认成功后，静默刷新要翻页拉全接口再整分区 DELETE/INSERT（xqzg 千台设备实测 5-10s），期间文件面板清单与表格计数停在旧值（用户报障：提示迁移成功但原来 3 条还是 3 条）。以下两个函数把这次迁移立刻落到本地快照，界面无需等接口往返；随后静默刷新以服务端口径覆盖（幂等）。

| 函数/常量 | 说明 |
|------|------|
| `move_file_in_row(row, src_field, dest_field, file_name)` | 在设备行快照上就地执行一次迁移：源清单移除 + 目标清单追加（已存在不重复），对应计数列 ±1（映射见下 `FILE_COUNT_FIELDS`；空/非数字计数保持原样不臆造）；轻量行（无清单）只调计数；同分类迁移视为无变更。返回 `变更字段 → 新值`，界面据此就地重绘 |
| `apply_file_move(table, device_code, file_path, src_field, dest_field, file_name)` | 上者的落库版（经 `_DBQueryWorker` 异步调用）：按 `device_code` + 日期分区定位单行，只 UPDATE 变更列，不触碰其他设备；未命中/无变更返回 0，表名或字段非法抛 `ValueError` |

模块常量 `FILE_COUNT_FIELDS`：文件清单字段 → 计数列映射（`normal_files→normal_count`、`except_files→except_count`、`untreated_files→untreated_count`、`operation_files→operation_count`、`accuracy_files→accuracy_count`、`already_files→already_count`、`rubbish_files→rubbish_count`；`version_files` 无计数列）。

**修复记录（2026-10-04）**：设备状态页文件迁移的两个缺陷——①`FileListPanel.refresh_if_visible` 固定查 `kd_status`，xqzg 数据源下刷新要么查不到该设备（清单永远停在迁移前的条数）要么取回同名设备的 kd 行（清单串源）；②迁移成功后只等接口全量往返，无本地即时回显。已修复：刷新按当前数据源（xqzg / kd）分派 `query_xqzg_by_device` / `query_kd_by_device`；`DevicePage._on_migrate_ok` 先 `_apply_local_move`（面板清单 + 表格行计数就地更新 + `apply_file_move` 异步落库）再 `_silent_refresh` 对账（在途刷新改为记「补一次」标记，不丢弃）。回归 `tests/test_status_file_move.py`（18 例）。

#### 提交台账（submission_log）

| 函数 | 说明 |
|------|------|
| `log_submission(device_code="", table_id="", club_name="", category="", file_name="", file_path_date="", collect_ok=False)` | 写入一条精度/问题提交台账，返回新记录 id |
| `update_submission_collect(log_id, ok)` | 回填收集结果（collect_ok），log_id 无效返回 0 |
| `update_submission_upload(upload_zip, ok, within_hours=24)` | 回填上传结果：打包上传是整目录 zip（多设备合并），按时间窗匹配当日未上传记录批量回填 |
| `get_submission_stats(device_code=None, days=30)` | 近 N 天提交次数聚合（单条 GROUP BY，列表页批量匹配无 N+1） |

#### 设备映射（device_mapping）

设备码 → 本地目录映射（收集/上传入口按映射定位文件，替代历史硬编码）。

| 函数 | 说明 |
|------|------|
| `get_device_mapping(device_code)` | 按设备码查映射，返回 dict（无记录返回空 dict） |
| `set_device_mapping(device_code, local_dir, source='auto')` | 写入/更新映射（source: auto=自动发现 / manual=手动指定） |
| `get_all_device_mappings()` | 全部映射 `{device_code: local_dir}`（收集入口批量预取） |
| `delete_device_mapping(device_code)` | 删除指定映射（清除错误映射入口），返回受影响行数 |

**两数据源字段对照（同套接口字段，无独有字段）**：

接口1（xqzg，`https://xqzg.newbv.cn/api/snooker_om/status/`）与接口2（kd，`http://kd.newbv.cn:30005/api/devices/status/`）返回同套字段集（约 50 个）：`device_code` / `room_id` / `table_id` / `club_name` / `status` / `address` / `local_code` / 各类计数 / `target_directory` / `normal_total` / `pic_total` / 8 类文件清单（`normal_files`…`version_files`）/ `region` / `error_rate` / `operation_rate` 等。`xqzg_status` 与 `kd_status` 表均按「13 个统计字段（`STATUS_FIELDS`）+ 10 个扩展字段（`KD_EXTRA_FIELDS`：`device_code`、`target_directory`、`status`、8 类文件清单）」落库，文件清单 JSON 序列化；FTS 搜索字段 = 统计字段 + `device_code`。

**设计上就不同的点（非 bug，勿按缺陷处理）**：

| 差异 | kd（接口2） | xqzg（接口1） |
|------|------|------|
| 数据组织 | 按日期分区快照（`file_path`=`2026/08/02`），历史保留 60 天 | 按日期分区快照（`file_path`，2026-08-22 起与 kd 同构），面板日期选择器可用 |
| `target_directory` 路径 | `/home/opt/backend/media/{日期}/{device_code}`（含日期分区） | `/opt/rbac-SnookerOm/backend/media//{device_code}`（无日期、双斜杠） |
| 图片迁移（migrate_image） | 可用（JWT + `POST /api/devices/migrate_image/`） | 可用（Session + Referer + X-CSRFToken + `POST /api/snooker_om/migrate_image/`，2026-08-22 修复：此前误调 kd 端点导致假成功——xqzg 文件从未被移动） |
| 服务端关键词过滤 | 支持（`DevicesFetchWorker(keyword=...)`） | 不支持（全量拉取后本地 FTS 过滤） |
| 每小时定时刷新 | 启用（status 时效性高） | 停用 |
| 响应键名 | `lists` | `results` |
| 认证 | JWT（`/api/getAccessToken/`），401 自动重登 | Session + CSRF，401/403 自动重登 |
| `photo_list` | 有内容 | 恒为空数组 |

**修复记录（2026-08）**：历史版本 `save_xqzg` 只落库 13 个统计字段，丢弃 `device_code`/`status`/`target_directory`/8 类文件清单，导致 xqzg 源下状态列恒为「未知」、文件面板/右键复制为空、CSV 缺设备编码列、status 列排序 SQL 报错（旧表无该列）且 error 信号未连接静默失败。已修复：`save_xqzg` 全字段落库；旧库（SQLite `PRAGMA` / MySQL `SHOW COLUMNS`）启动时自动 `ALTER TABLE ADD COLUMN` 补列并重建 FTS（`xqzg_fts` 补 `device_code` 列后 drop 重建）；查询/排序/FTS/懒加载全覆盖扩展字段；两个拉取 Worker 按 `total` 自动翻页拉全（单页 1000/1200，上限 50 页），超过单页大小的设备不再静默丢失；`_DBQueryWorker` 信号改名 `result_ready`（避免遮蔽 Qt 原生 `finished`）并补齐 error 连接，切换数据源来回切换不报错、不丢缓存。

**MySQL 迁移二坑（2026-08 二次修复）**：(1) MySQL 的 TEXT/BLOB 列不允许字面量 `DEFAULT` 子句（`ALTER ... ADD COLUMN normal_files LONGTEXT DEFAULT '[]'` 报 1101），迁移循环在第一个文件列中断且异常被吞 → 标量列补上、8 个文件列永久缺失（点文件列报 1054 Unknown column）。迁移改为**逐列检测**（缺哪列补哪列），文件列 `LONGTEXT` 不带 DEFAULT，读取端 `json.loads(None)` 兼容 NULL。(2) `save_xqzg` 是 DELETE 全表 + INSERT，若 INSERT 因缺列失败会把整表数据清空（MySQL autocommit 不可回滚）→ 列表 total=0、翻页按钮禁用。写入前新增列探测 `_probe_status_ext_cols`：缺扩展列时先报错不删数据；落库 Worker 补连 error 信号，失败弹「保存失败」而非静默。**注意**：修复前同步的旧行扩展列（device_code/status/文件清单）为 NULL/空，需在 xqzg 源下重新点一次「搜索」拉取全字段数据后，状态列/文件面板才完整。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `backfill_todesk_current(conn=None, rebuild: bool=True)` | `(conn=None, rebuild: bool=True) -> int` | 从 xqzg_status 历史快照全量重算物化表并事务内替换。升序遍历分区并对非空字段覆盖，等价于旧缓存「file_path DESC 各字段首个非空」，补拉旧日期分区不会覆盖新分区的非空值。仅用于首次构建/离线核对重建。 |
| `clamp_page(page_no, page_size)` | `(page_no, page_size) -> tuple` | 分页参数夹逼：页码≥1，页大小 1..500。必须在查询入口夹住，不能只依赖 UI 自觉。 |
| `ensure_todesk_current_table(conn)` | `(conn) -> None` | 确保 ToDesk 物化表存在：单元测试常绕过 _ensure_initialized 直接调用 save_xqzg，此处在事务外幂等建表，避免依赖全局 _initialized 标志，也避免 MySQL 事务内 DDL 隐式提交。 |
| `escape_like_keyword(kw)` | `(kw) -> str` | 用户关键词转 LIKE 字面量：%/_ 不再当通配符。转义符用 ! 避开反斜杠：MySQL 字符串字面量会吃掉反斜杠而 SQLite 不会，ESCAPE '\' 两端语义不同；! 无方言歧义。SQL 侧需配 ESCAPE '!'。 |
| `invalidate_todesk_cache()` | `()` | xqzg_status 写入后调用，下一次查询重建映射。 |
| `natural_sort_key(text)` | `(text)` | 桌号自然排序键：数字段转 int 比较，非数字段按小写字符串比较。 |
| `normalize_search_text(value)` | `(value) -> str` | 关键词归一：去全部空白，全角数字/冒号/连字符转半角。 |
| `page_dict_from_cursor(cur, ps: int)` | `(cur, ps: int) -> dict` | 把已按 ps+1 取出的游标结果组装成 {rows, next_cursor, has_more, page_size}。 |
| `query_status_cursor(...)` | `(table_name: str='kd_status', last_id=None, page_size: int=50, file_path: str='', device_code: str='') -> dict` | 状态表 keyset 游标分页：WHERE id < last_id ORDER BY id DESC。 |
| `require_online_for_unsynced_writes()` | `()` | 对尚无回写策略的表拒绝降级写入，避免产生无法合并的本地分叉。 |
| `unsynced_write_conn()` | `()` | 取连接时也可能触发降级，无回写策略的写操作只能使用预期后端。 |
| `update_snk_by_id(table_id: int, snk_code: str)` | `(table_id: int, snk_code: str) -> int` | 按球桌主表行 id 精确更新 snk_code。table_id <= 0 返回 0；snk_code 传空串表示清空。返回受影响行数。 |
| `validate_table_snapshot(rows, expected=None)` | `(rows, expected=None)` | 拒绝缺页、空快照和重复球桌，避免全量替换丢数据。 |

---

### database.backend

数据库后端切换层（测试模式：MySQL 完全替代本地 SQLite）。`table_db` / `aftersale_db` 的所有读写均经此模块路由：开关关闭走 sqlite3 本地连接（原行为零改动），开关开启走 `MysqlConnectionAdapter` 包装的 pymysql 连接，调用方无需感知方言差异。

| 函数/常量 | 签名 | 说明 |
|-----------|------|------|
| `is_mysql_test_mode()` | `() -> bool` | MySQL 测试模式是否开启（读 `config/database.json` → `mysql_sync.enabled`；热路径函数，配置进程内缓存） |
| `invalidate_mysql_settings_cache()` | `()` | 使 MySQL 配置缓存与已有线程连接失效（保存 MySQL 配置后必须调用，generation 递增驱动各线程重建连接） |
| `mysql_settings_generation()` | `() -> int` | 当前配置代次，连接层据此判断是否需重建连接 |
| `get_state()` | `() -> str` | 当前后端状态：`ONLINE`=MySQL 主库 / `DEGRADED`=SQLite 兜底（降级期间本地写入，恢复后由 merge_back 合并） |
| `mark_degraded()` / `mark_online()` | `() -> bool` | 标记降级/恢复，返回是否发生状态切换（切换时触发合并回写/状态提示） |
| `create_mysql_connection()` | `() -> MysqlConnectionAdapter` | 创建 MySQL 连接适配器；pymysql 未安装抛 RuntimeError。关键参数：`autocommit=True`（QThread 结束后 thread-local 连接被丢弃，若留未提交事务会持元数据锁级联卡死）、读写超时 60s |
| `convert_placeholders(sql)` | `(str) -> str` | SQLite 占位符 `?` → MySQL `%s`（跳过字符串字面量内的 `?`） |
| `convert_on_conflict(sql)` | `(str) -> str` | `ON CONFLICT(col) DO UPDATE SET ...=excluded.x` → `ON DUPLICATE KEY UPDATE ...=VALUES(x)` |
| `convert_insert_or_replace(sql)` | `(str) -> str` | `INSERT OR REPLACE` → `INSERT`（MySQL 无此语法） |
| `escape_literal_percent(sql)` | `(str) -> str` | 字符串字面量内的单个 `%` → `%%`（pymysql 参数化执行所需） |
| `MYSQL_DDL` | `dict` | 12 张表的 MySQL 建表语句（IF NOT EXISTS 幂等，与 SQLite DDL 一一对应） |

#### 类 `MysqlConnectionAdapter`

模拟 `sqlite3.Connection` 接口。`execute` / `executemany` 自动套用全部方言转换；`PRAGMA` 静默跳过；`executescript` 按分号拆条执行。

| 方法 | 说明 |
|------|------|
| `healthy()` | 连接是否仍可复用；一次连接级错误后由 table_db 重建 |
| `begin()` | 显式开启原子批量写事务（连接默认仍使用 autocommit） |
| `column_exists(table, column)` / `table_exists(table)` | 检查列/表是否存在（替代 SQLite PRAGMA table_info） |
| `commit()` / `rollback()` / `close()` | 事务与连接管理 |

#### 类 `MysqlCursorAdapter`

模拟 `sqlite3.Cursor` 接口（可迭代）。

| 方法 | 说明 |
|------|------|
| `execute(sql, params)` / `executemany(sql, seq_params)` | 执行 SQL（方言转换经所属 ConnectionAdapter） |
| `fetchone()` / `fetchall()` | 取结果行 |
| `description` / `rowcount` / `lastrowid` | 游标元数据（属性语义） |
| `close()` | 关闭游标 |

方言转换还涵盖：SQLite `date` 函数 → `DATE_SUB/DATE_FORMAT`、去除 `COLLATE NOCASE`、`sync_meta.key/value` 保留字加反引号。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `note_probe_success()` | `() -> bool` | DEGRADED 期间试连成功上报：连续 _ONLINE_CONFIRM_N 次成功才真正翻回 ONLINE。 |

---

### database.aftersale_cycle

售后周期计算纯逻辑（无 DB / 无 Qt / 无 app_settings），A3 第一步从 `aftersale_db` 下沉。周期模式以显式 dict 传入（`{type, start, span}`），`aftersale_db` 保留同名包装函数并注入当前周期模式，外部调用与 monkeypatch 点不变。

| 函数 | 签名 | 说明 |
|------|------|------|
| `parse_occurred(value)` | `(str) -> datetime\|None` | 解析记录日期 `YYYY-MM-DD`（允许带时间，取前 10 位），非法返回 None |
| `parse_cycle_start(value)` | `(str) -> datetime\|None` | 解析周期起点，兼容 `yyyy-MM-dd` 与 `yyyy/MM/dd` |
| `span_days(mode, today=None)` | `(dict, datetime=None) -> int` | 周期天数：tue/mon 固定 7，custom 取配置（≥1），month 取当月天数 |
| `start_of(dt, mode)` | `(datetime, dict) -> str` | 计算所属周期起始日 `yyyy/MM/dd` |
| `current_start(mode, now=None)` | `(dict, datetime=None) -> str` | 当前周期起始日 |
| `label(cycle_start, mode)` | `(str, dict) -> str` | 周模式区间标签；month 模式 `YYYY-MM` |
| `date_range(cycle_start, mode)` | `(str, dict) -> (date, date)` | month 为整月，其余为起始日 + span-1 天 |
| `record_cycle(occurred_at, created_at, mode)` | `(str, str, dict) -> str\|None` | 记录归属周期：优先 occurred_at，回退 created_at |
| `match_cycle(record, cycle_start, mode)` | `(dict, str, dict) -> bool` | 记录是否属于所选周期，空周期不过滤 |
| `is_valid_start(cycle_start, mode)` | `(str, dict) -> bool\|None` | 周期起点合法性：True/False/None（不可解析） |
| `previous_start(cycle_start, mode)` | `(str, dict) -> str\|None` | 上一周期起点 `yyyy/MM/dd`：month 回退上个自然月 1 号（跨年正确），tue/mon 减 7 天，custom 减配置 span 天；空串/不可解析/非当前模式真实起点返回 None（不臆造上一周期） |

---

### database.aftersale_settings

售后面板设置读写（无 DB / 无 Qt），A3 settings 切片从 `aftersale_db` 下沉。只依赖 `core.app_settings`，配置写 `config/aftersale.json`；`aftersale_db` 保留同名包装函数，配置键与调用方不变。

| 函数 | 签名 | 说明 |
|------|------|------|
| `load_settings_str(key)` | `(str) -> str` | 读取非空字符串配置，空/非字符串返回空串 |
| `load_quick_phrases()` / `add_quick_phrase(text)` | `() -> list` / `(str) -> list` | 常用句读取/新增（新句置顶、去重、空白忽略） |
| `load_last_creator()` / `load_last_resolver()` | `() -> str` | 上次填写人 / 解决人 |
| `save_last_people(creator, resolver)` | `(str, str) -> None` | 记住填写人/解决人（仅非空写） |
| `remember_occurred_enabled()` | `() -> bool` | 「记住上次发生日期」开关，缺省开启 |
| `load_last_occurred()` / `save_last_occurred(occurred)` | `() -> str` / `(str) -> None` | 上次发生日期读取/记忆；开关关闭或空值不写 |
| `set_remember_occurred(enabled)` | `(bool) -> None` | 写开关；关闭时清除已记住日期 |
| `auto_refresh_enabled()` / `set_auto_refresh(enabled)` | `() -> bool` / `(bool) -> None` | 「自动刷新记录」开关，缺省关闭 |
| `auto_refresh_interval()` / `set_auto_refresh_interval(seconds)` | `() -> int` / `(int) -> None` | 自动刷新间隔（缺省 30，读写均按 ≥5 钳制；非法入参不写） |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `clear_entry_draft()` | `() -> None` | 清除录入草稿。 |
| `default_hidden_table_columns()` | `() -> list` | 返回出厂默认紧凑隐藏列。 |
| `load_entry_draft()` | `() -> dict` | 读取录入草稿。 |
| `load_hidden_table_columns()` | `() -> list` | 返回记录表隐藏列的数据键列表；从未设置时返回默认紧凑集。 |
| `load_page_size()` | `() -> int` | 每页条数：默认 60，仅接受白名单档位。 |
| `save_entry_draft(draft: dict)` | `(draft: dict) -> None` | 保存录入草稿；空草稿等价于清除。 |
| `save_hidden_table_columns(keys)` | `(keys) -> None` | 持久化隐藏列 key 列表。 |
| `save_page_size(size: int)` | `(size: int) -> None` | 保存每页条数。 |

---

### database.aftersale_query_sql

售后查询 SQL 构造纯逻辑（无 DB / 无 Qt / 无 app_settings），A3 queries 第一步从 `aftersale_db` 下沉。`aftersale_db` 直接导入这些名字，既有的 `adb._build_where` / `adb._build_order` / `adb.LIST_SORT_KEYS` 访问路径不变。

#### 常量

| 常量 | 说明 |
|------|------|
| `_SEARCH_FIELDS` | 关键词搜索覆盖列（桌号/球房/问题/地区/原因/方案/解决人/填写人） |
| `_RECORD_DATE_EXPR` | 记录日期表达式：优先合法 `occurred_at`，否则回退 `created_at`，取前 10 位 |
| `LIST_SORT_KEYS` | 列表可排序键集合（未知键回退 id DESC） |

#### 函数

| 函数 | 签名 | 说明 |
|------|------|------|
| `_build_where(keyword, issue_type, resolved, is_initiative="", is_our_problem="")` | `-> (str, list)` | 构造 `deleted=0` + 类型/状态/判定/关键词 WHERE 与参数 |
| `_yes_no_rank(col)` | `(str) -> str` | 是/否文字列转 1/0/-1 数值排序表达式 |
| `_build_order(sort_key, sort_order)` | `(str, str) -> str` | 排序白名单 → ORDER BY；末尾统一 `id DESC` 防跨页漂移 |

---

### database.aftersale_queries

售后查询执行层（A3 queries 第二步），从 `aftersale_db` 下沉：周期筛选拼接、分页/统计/排行/周期下拉。查询 SQL 构造在 `database.aftersale_query_sql`；周期物化与模式读取仍由 `aftersale_db` 持有，函数内延迟取用，保证既有 monkeypatch 点继续生效。`aftersale_db` 保留同名包装函数。

| 函数 | 签名 | 说明 |
|------|------|------|
| `_append_cycle_where(where, params, cycle_start)` | `-> (str, list)` | 周期物化列等值过滤；非法起点追加 `1=0`，触发存量兜底回填 |
| `query_page(page_no, page_size, keyword="", cycle_start="", issue_type="", resolved="", is_initiative="", is_our_problem="", sort_key="", sort_order="desc")` | `-> (total, rows)` | 分页查询；COUNT/LIMIT/OFFSET 与排序下沉 SQL |
| `query_with_stats(...)` | `-> (total, rows, stats)` | 分页 + 同口径统计（total/resolved/unresolved/initiative/our_problem/rate） |
| `query_stats_detail(keyword="", cycle_start="", issue_type="", trend_start="", trend_end="")` | `-> dict` | 统计弹窗 summary/daily/regions/types 聚合 |
| `query_rank(level="room", limit=10, sort="total", start="", end="", cycle_start="", resolved="", is_initiative="", is_our_problem="", region="", room_name="", keyword="")` | `-> dict` | 球房/球桌售后排行，与 Web 端同口径 |
| `get_cycle_options()` | `-> list` | 库中实际存在数据的周期下拉选项 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `query_page_cursor(...)` | `(page_size: int=50, cursor: str='', keyword: str='', cycle_start: str='', issue_type: str='', resolved: str='', is_initiative: str='', is_our_problem: str='', extra…) -> dict` | keyset 游标顺序翻页。 |

---

### database.aftersale_excel

售后 Excel 导出/导入（A3 excel 切片），从 `aftersale_db` 下沉：表头样式、按问题类型分 sheet、统计图表、按筛选导出、历史 Excel 解析与批量导入。连接/周期/字段常量仍由 `aftersale_db` 单一维护，函数内延迟取用；`aftersale_db` 保留同名包装函数。

| 函数 | 签名 | 说明 |
|------|------|------|
| `_safe_sheet_title(title)` | `(str) -> str` | Excel sheet 名约束：≤31 字符，`: \ / ? * [ ]` 转 `-`，空串回退「未分类」 |
| `_is_resolved_yes(rec)` | `(dict) -> bool` | 是否解决唯一判定（精确 `resolved == "是"`，不 strip），主表着色与统计表计数共用 |
| `_sheet_metrics(rows)` | `(list) -> dict` | 汇总单个 sheet 范围指标：总数/已解决/未解决/解决率、问题类型/地区/响应档位/解决人计数（Counter）、去重球房/地区集合、时间范围；对比块两周期共用同一口径 |
| `_compare_metric(cur, prev, *, kind="count", polarity="neutral", matched=True, prev_scope_empty=False, empty_note="上周期无记录", current_missing=False)` | `-> dict` | 单指标跨周期对比（静态值）：`prev/diff/rate/status/note/tone` 与 `value_fmt/diff_fmt/rate_fmt`。`diff = 本周期 - 上一周期`，`rate = diff / 上一周期`（`round(...,3)` 且 `abs<0.0005→0` 防 `-0.0%`）；`kind=count/float/rate` 对应格式 `#,##0 / 0.0 / 0.0%`、差额 `+0;-0;0 / +0.0;-0.0;0.0 / +0.0%;-0.0%;0.0%`、变化率 `+0.0%;-0.0%;0.0%`；上一周期为 0 时 `rate=None`、状态「无法对比」、标注「上期为 0，变化率不适用」；`prev_scope_empty`/`matched=False` 时三项数值均 None 并标注「上周期无记录」/「无法匹配上一周期」；状态分 上升/下降/持平，`polarity=up_good/up_bad/neutral` 决定语义色（绿/红/蓝） |
| `_write_compare_side_panel(ws, rows, *, compare, first_row=2, avail_rows=None, first_col=None, col_widths=_SIDEBAR_WIDTHS_COMPARE, title=None)` | `(Worksheet, list) -> dict` | 上一周期对比统计块（仅指定周期导出时启用）：8 列 `指标 / 本周期 / 占比说明 / 上一周期 / 差额 / 变化率 / 对比状态 / 缺失标注`，默认写 `P:W`，统计 sheet 复用同一布局写 `A:H`（字段名与格式完全一致）。含 记录总数/已解决/未解决/已解决率/未解决率/平均每类数量/球房数/地区数/最多问题类型/时间范围 及 问题类型/地区/响应档位/解决人 TOP 分布；数值缺失留 `None`（不写 0/—占位），原因写状态与标注文本列；数据 sheet 传 `avail_rows=数据行数` 只占已有数据行、不扩 max_row（回导 zero 影响），`avail_rows=None` 完整展开；返回侧栏行号元数据供 `_add_export_side_charts` 复用 |
| `_write_export_sheet(ws, rows, *, on_row=None, is_cancelled=None, tab_color=None, compare=None, compare_full=False)` | `(Worksheet, list) -> bool` | 深青表头白字 + 斑马纹 + 仅横线与外框 + 彩色编码（问题类型按枚举调色板着浅底标签色 `_type_color`、响应档位按快慢分色 `_response_tone`、是否解决：是=绿粗体浅底、否=琥珀粗体浅底、空值/脏值中性灰常规）+ 14 列表头口径批注；数据一律 `str` + `@` 文本格式（`=` 开头强制文本，桌号/时间/周期不被改写）；行高估算上限 `_ROW_MAX_LINES=6`→94pt；右侧 `P:W` 统计侧栏（`_write_export_side_panel`：指标卡 + 类型/地区/响应档位/解决人分布 + 注释，只占已有数据行、不扩 max_row）+ 悬浮饼图/柱图（`_add_export_side_charts`，不占单元格）；传入 `compare` 时改为 `_write_compare_side_panel` 上一周期对比版（主表受回导约束侧栏不超数据行，类型 sheet 传 `compare_full=True` 完整展开）；冻结 A2、自动筛选、打印横向 A4（打印区域仍 A1:N{last}）。周期列按发生时间动态归属；取消返回 False；0 条仅写表头 |
| `_write_stats_sheet(wb, rows, compare=None)` | `(Workbook, list) -> None` | 统计图表 sheet：类型×状态数据表 + 数量柱状图 + 解决状态饼图；0 条不建表。数据表 `A1:D{last}`（合计行静态 int，不写公式、不进柱图系列），`pr = last + 3` 空一行后放状态源（已解决=0 也保留 0 行），`A{pr+3}` 起 4 行口径注释（不合并、不参与图表引用）；`A{pr+8}` 起「关键指标」块（已/未解决率、平均每类、覆盖球房/地区、最多类型）与地区分布 TOP5（彩色标签）；未解决用琥珀色，图表显式配色/字体/数据标签（类别 > 8 关闭值标签）、不设内置 style。传入 `compare` 时在既有内容与图表区下方 `A:H` 追加「上一周期数据对比」块（复用 `_write_compare_side_panel`，字段/格式与数据 sheet 完全一致），既有的类型表、合计行、饼图源与图表 Reference 位置不变 |
| `export_xlsx(path, keyword="", cycle_start="", issue_type="", resolved="", is_initiative="", is_our_problem="", *, progress=None, is_cancelled=None)` | `-> int \| None` | 按筛选导出全部记录；主 sheet + 按类型分 sheet + 统计图表，返回条数。**指定 `cycle_start` 时每个 sheet 输出「上一周期数据对比」**：用同一套筛选条件 + `previous_cycle_start` 查询上一周期记录（类型 sheet 只取同类型），各 sheet 按对应指标补上一周期数值、差额、变化率、对比状态与缺失标注；选择全部周期（`cycle_start` 为空）不输出对比。`progress(done, total)` 汇报整数百分比（0→100）；同目录临时文件写完后原子替换，取消或失败保留旧目标并清理临时文件，取消返回 None |
| `parse_excel_rows(xlsx_path, *, progress=None, is_cancelled=None, with_report=False)` | `-> (headers, rows)` 或 `ImportParseResult \| None` | 只读解析售后汇总 Excel：中文表头定位、类型向下填充、解决只认是或否并默认「否」、缺必需列抛 ValueError。全空行计入 `skipped`；有内容但缺必需字段的行计入 `errors` 并记入 `error_rows`，不写入。`progress(done, total)` 按已扫描数据行汇报；取消返回 None；`with_report=True` 返回 `ImportParseResult(headers, rows, skipped=0, errors=0, error_rows=[])`，其中 `will_write` 属性等于 `len(rows)`，默认仍返回旧二元组 |
| `import_excel_rows(xlsx_path, *, progress=None, is_cancelled=None)` | `-> int \| None` | 解析后批量写入，返回实际导入条数、取消返回 None。进度：扫描行映射到 0 至 70，75 准备写入，85 开始落库，100 提交完成。每条生成独立 `record_uuid`，提交不可中断；提交后取消仍按成功返回。成功后失效候选缓存 |

---

### database.aftersale_db

售后记录数据层（SQLite / MySQL 双后端，自动跟随 MySQL 测试开关）。连接复用 `table_db` 双后端路由（SQLite 单连接 / MySQL thread-local）；MySQL 模式下多人各自提交即提交即落库，其他用户刷新/手动同步后可见。

#### 常量

| 常量 | 说明 |
|------|------|
| `ISSUE_TYPES` | 类型枚举（11 值：硬件问题/程序相关/识别问题/...） |
| `REGIONS_PRESET` | 地区预置（9 值，允许自由输入新地区） |
| `RESPONSE_TIME_PRESET` | 响应时间预置档位（5 档，允许自由输入） |
| `RECORD_FIELDS` | 记录字段元组（与建表 DDL 一致，不含 id） |

#### 面板设置联动（记住日期 / 自动刷新，config/aftersale.json）

以下为兼容包装，实现见 `database.aftersale_settings`。

| 函数 | 说明 |
|------|------|
| `remember_occurred_enabled()` | 「记住上次发生日期」开关（缺省开启） |
| `load_last_occurred()` / `save_last_occurred(occurred)` | 上次新增记录的发生日期（yyyy-MM-dd）读取/记忆（开关关闭或空值时不写） |
| `set_remember_occurred(enabled)` | 写「记住上次发生日期」开关（统一设置-面板设置-售后 联动入口） |
| `auto_refresh_enabled()` / `set_auto_refresh(enabled)` | 「自动刷新记录」开关（缺省关闭；统一设置-面板设置-售后 联动入口） |
| `auto_refresh_interval()` / `set_auto_refresh_interval(seconds)` | 自动刷新间隔秒数（缺省 30；仅接受 ≥5 的整数，防误配高频轮询） |
| `change_fingerprint()` | 全表轻量指纹 (条数, 最大 updated_at, 最大 id)——记录页自动刷新判据，指纹不变跳过重查 |

#### 周期计算（可配置模式 + 物化列）

周期模式：`tue`=周二起（默认）/ `mon`=自然周（周一起）/ `custom`=自定义起始日+周期天数 / `month`=自然月。配置经 `core.app_settings` 门面持久化到 `config/aftersale.json` 的 `aftersale_cycle` 键。

| 函数 | 签名 | 说明 |
|------|------|------|
| `load_cycle_mode()` | `() -> dict` | 读取周期模式 `{type, start, span}`，缺省/非法回退周二起。**进程内缓存**（`_cycle_mode_cache`），`save_cycle_mode` 成功后失效重读；外部手改配置文件需 `app_settings.invalidate_cache()` |
| `save_cycle_mode(mode)` | `(dict) -> dict` | 经门面合并写（域内其余键不动），成功后失效缓存并置重算待办标志 `aftersale_cycle_recalc_pending=true`，返回规范化配置 |
| `cycle_span_days()` | `() -> int` | 当前模式周期天数；包装 `database.aftersale_cycle.span_days(load_cycle_mode())` |
| `cycle_start_of(dt)` | `(datetime) -> str` | 计算给定时间所属周期起始日；包装 `database.aftersale_cycle.start_of(dt, load_cycle_mode())` |
| `current_cycle_start()` | `() -> str` | 当前周期起始日 |
| `cycle_label(cycle_start)` | `(str) -> str` | 周期展示标签：周模式 `08/18 - 08/24`；month 模式 `2026-08` |
| `cycle_date_range(cycle_start)` | `(str) -> (date, date)` | 周期起止日期：month 模式为整月，其余为起始日 + span-1 天 |
| `previous_cycle_start(cycle_start)` | `(str) -> str\|None` | 上一周期起始日；包装 `database.aftersale_cycle.previous_start(cycle_start, load_cycle_mode())`，供导出「上一周期对比」查询上周期记录 |

**周期归属 = 物化列等值过滤（2026-09-06 S3 优化，替代旧 Python 侧动态计算）**：`aftersale_records.cycle_start` 物化列在写入时按当时周期口径落库（`insert_record`/`update_record`/导入均维护），查询侧 `cycle_start = ?` 等值过滤直接走 `idx_aftersale_cycle` 覆盖索引（24.2ms → 0.9ms）。周期口径变更（`save_cycle_mode`）后触发全表重算 `recalc_cycle_starts`（分批幂等）；重算失败自愈：`aftersale_cycle_recalc_pending` 标志残留，下次面板首载 `recalc_cycle_starts_on_load` 全量追平。存量空值行由 `_ensure_cycle_materialized` 在首次周期筛选时自动兜底回填。

> 旧版「周期在 Python 侧按 occurred_at 动态归属、SQL 不落库」方案已整体替代；occurred_at 缺失/非法的记录归属空串（不进任何周期），与旧口径一致。

#### 增删改

| 函数 | 签名 | 说明 |
|------|------|------|
| `insert_record(record)` | `(dict) -> int` | 新增记录返回 id。created_at 取填写时刻；occurred_at 缺省取当日；cycle_start 按发生时间归属物化；snk_code/device_code 未提供时按桌号精确匹配球桌库自动带出；成功后失效动态候选缓存 |
| `update_record(record)` | `(dict) -> int` | 按 id 更新（created_at 保留原值），cycle_start 按新发生时间重算；成功后失效候选缓存 |
| `delete_record(rec_id)` | `(id) -> int` | 按 id 删除，返回受影响行数；成功后失效候选缓存 |
| `delete_records(rec_ids)` | `(list) -> int` | 批量删除（记录页多选），返回受影响行数；成功后失效候选缓存 |
| `mark_resolved_batch(rec_ids)` | `(list) -> int` | 批量标记已解决（resolved=是 + resolved_at 戳），返回受影响行数 |

#### 查询与统计

以下为兼容包装，实现见 `database.aftersale_queries`。

| 函数 | 签名 | 说明 |
|------|------|------|
| `query_page(page_no, page_size, keyword="", cycle_start="", issue_type="", resolved="", is_initiative="", is_our_problem="")` | `-> (total, rows)` | 分页查询。周期为物化列等值过滤（走覆盖索引），其余为类型/状态/判定开关/关键词过滤 |
| `query_with_stats(...)` | `-> (total, rows, stats)` | 分页 + 同口径统计，参数同上。stats 不带 resolved 筛选（避免已解决/未解决计数退化），返回 `{total, resolved, unresolved}` |
| `query_stats_detail(keyword="", cycle_start="", issue_type="", trend_start="", trend_end="")` | `-> dict` | 售后统计弹窗详细统计（分类分布/解决率/按日趋势/按周期汇总），与四卡片/列表完全同口径 |
| `get_cycle_options()` | `() -> list` | 周期下拉选项：`SELECT DISTINCT cycle_start`（物化列，走索引）去重降序。**仅返回确有数据的周期**；触发 `_ensure_cycle_materialized` 存量兜底 |
| `get_field_candidates()` | `() -> dict` | 动态候选 `{problems, resolvers, regions, creators}`（按使用频次降序各取前 60），问题候选为空时合并预置常见项。**写后失效缓存**（insert/update/delete/导入后重建，命中 0.001ms） |
| `query_rank(level='room', limit=10, sort='total', start='', end='', cycle_start='', resolved='', is_initiative='', is_our_problem='', region='', room_name='', keyword='')` | `-> dict` | 球房/球桌售后排行（**与 Web 端 /api/stats/rank 同口径**）：WHERE 复用 _build_where + 账期物化列，单组一次 SQL 算齐 总量/未解决/我方问题/主动发起/最近发生；summary 反映同 WHERE 全量口径（不受 TOP N 截断）；球桌级联合名「球房 · 桌号」Python 侧拼装（避开双后端方言差异）；sort 白名单校验，room_name/table_no 精确下钻 |

#### 周期物化维护（S3 自愈机制）

| 函数 | 签名 | 说明 |
|------|------|------|
| `recalc_cycle_starts(batch=2000)` | `(int) -> int` | 按当前周期配置全表重算 cycle_start 物化列（分批提交，幂等），返回更新行数 |
| `recalc_cycle_starts_on_load()` | `() -> int` | 面板首载兜底：有待办标志或存量空值行才全量重算，否则仅索引探测（干净库微秒级）；重算失败标志残留、下次再试 |

#### 常用句 / 署名记忆（config/aftersale.json 持久化）

| 函数 | 签名 | 说明 |
|------|------|------|
| `load_quick_phrases()` / `add_quick_phrase(text)` | `-> list` | 常用句列表（录入页快捷输入）；新增去重置顶并写回配置 |
| `load_last_creator()` / `load_last_resolver()` / `save_last_people(creator, resolver)` | `-> str` | 上次填写的填写人/解决人记忆（非空才写，下次打开面板预填） |

#### 导出 / 导入

以下为兼容包装，实现见 `database.aftersale_excel`。

| 函数 | 签名 | 说明 |
|------|------|------|
| `export_xlsx(path, keyword="", cycle_start="", issue_type="", resolved="", is_initiative="", is_our_problem="", *, progress=None, is_cancelled=None)` | `-> int \| None` | 按筛选条件导出全部记录为 xlsx（不分页），返回条数、取消返回 None。表头与售后汇总 Excel 对齐，附加填写时间/填写人/周期列；周期列取物化值；指定 `cycle_start` 时每个 sheet 附「上一周期数据对比」（全部周期不输出）。进度按百分比汇报，取消或失败不覆盖已有目标文件 |
| `parse_excel_rows(xlsx_path, *, progress=None, is_cancelled=None, with_report=False)` | `-> (headers, rows)` 或 `ImportParseResult \| None` | 解析售后汇总 Excel（不写库），供导入预览与正式导入共用。表头按中文名定位，类型列分组首行向下填充，空行计入跳过，有内容但缺必需字段计入错误且不写入，是否解决只认是或否并默认「否」，缺必需列抛 ValueError。`with_report=True` 返回含写入、跳过、错误计数及错误行明细的 `ImportParseResult`；取消返回 None |
| `import_excel_rows(xlsx_path, *, progress=None, is_cancelled=None)` | `-> int \| None` | 一次性导入历史 Excel，返回导入条数、取消返回 None（内部用 `with_report=True` 调 `parse_excel_rows` 后批量写库，cycle_start 按导入时周期口径物化，每条生成独立 record_uuid，成功后失效候选缓存）。进度覆盖扫描、准备、落库、提交；取消仅在提交前生效，提交后按成功返回 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `clear_entry_draft()` | `() -> None` | 清除填写录入页草稿。 |
| `default_hidden_table_columns()` | `() -> list` | 出厂默认紧凑隐藏列 key 列表。 |
| `load_entry_draft()` | `() -> dict` | 填写录入页未提交草稿。 |
| `load_hidden_table_columns()` | `() -> list` | 记录表隐藏列 key 列表。 |
| `load_page_size()` | `() -> int` | 记录表每页条数。 |
| `query_page_cursor(...)` | `(page_size: int=50, cursor: str='', **filters) -> dict` | keyset 游标顺序翻页入口。 |
| `restore_resolved(previous: dict)` | `(previous: dict) -> int` | 撤销「标记已解决」：按 {记录 id: 原 resolved 值} 恢复该字段。 |
| `save_entry_draft(draft: dict)` | `(draft: dict) -> None` | 保存填写录入页草稿。 |
| `save_hidden_table_columns(keys)` | `(keys) -> None` | 持久化记录表隐藏列 key 列表。 |
| `save_page_size(size: int)` | `(size: int) -> None` | 持久化记录表每页条数。 |

---

### database.mysql_sync

MySQL 连接工具。镜像推送（push_all/push_table/push_aftersale 及 `_DDL_*` 等）已于 2026-08-23 随机制 B 整体下线，本模块只保留连接测试，供设置页「测试连接」使用。当前双后端是「MySQL 主库 + SQLite 兜底」：`mysql_sync.enabled` 由 `backend.py` / `table_db._get_conn()` 直接路由（直连 MySQL 替代 SQLite），不经过本模块。

| 函数 | 签名 | 说明 |
|------|------|------|
| `_load_mysql_config()` | `() -> dict` | 经 `core.app_settings` 门面读 database 域的 mysql_sync 节点（password 解密；未启用返回 {}） |
| `_get_pymysql()` | `() -> module` | 取 pymysql，未安装返回 None |
| `_connect(cfg=None, use_database=True)` | `() -> conn` | 建立连接；`use_database=False` 不选库（测基础连通性） |
| `test_connection(cfg=None)` | `() -> (ok, msg)` | 先无 database 连测基础连通性，再连目标库，返回 (是否成功, 描述) |

### database.schema

表结构单一来源：12 张表的列元数据（`TABLE_COLUMNS`）与索引（`TABLE_INDEXES`）收敛于此，`to_sqlite_ddl(table)` / `to_mysql_ddl(table)` 生成双方言 DDL，消除 table_db/backend 的重复定义。

| 函数/常量 | 说明 |
|------|------|
| `TABLE_NAMES` | 12 张表名列表（末 3 张为 `CHAT_ARCHIVE_TABLES` 分组常量：chat_archive_messages / chat_archive_tags / chat_archive_cursor） |
| `ColumnDef(name, sqlite_type, mysql_type, sqlite_default, mysql_default, sqlite_extra, mysql_extra)` / `IndexDef(sqlite_name, sqlite_cols, mysql_name, mysql_cols)` / `ColumnMigration(table, col, sqlite_type, sqlite_default, mysql_type, mysql_default)` | 列 / 索引 / 列级迁移定义 dataclass（两方言类型、默认值、附加子句；字段即括号内所列） |
| `MIGRATIONS` | 列级迁移注册表（`ColumnMigration`），驱动 `table_db._migrate_sqlite_add_columns`（SQLite 自动补列）与 `_ensure_mysql_tables`（MySQL 幂等补列兜底） |
| `sqlite_alter_sql(m)` / `mysql_alter_sql(m)` | 按注册条目生成两方言 `ALTER TABLE ADD COLUMN` |
| `sqlite_alter_for(table, col)` / `mysql_alter_for(table, col)` | 按表+列名取 ALTER SQL（迁移函数内特殊补列用） |

迁移约定：SQLite 模式首次连接自动补列；MySQL 模式上线时人工执行注册表生成的 ALTER（`_ensure_mysql_tables` 仅作幂等兜底）。新增列只改本模块一处。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `mysql_column_ddl(col: ColumnDef)` | `(col: ColumnDef) -> str` | 公开完整 MySQL 列定义。 |
| `mysql_create_index_sql(table: str, idx: IndexDef)` | `(table: str, idx: IndexDef) -> str` | 生成已有 MySQL 表的显式索引迁移 SQL。 |
| `sqlite_create_index_sql(table: str, idx: IndexDef)` | `(table: str, idx: IndexDef) -> str` | 生成幂等 SQLite 索引 SQL；老库须先补列/回填再调用。 |

### database.ledger_db

跑视频记录数据层（与 `aftersale_db` 同套路，连接复用 `table_db` 双后端路由）。字段与在线模板.xlsx 对齐，系统附加 `occurred_at`（视频日期，缺省当天）/ `created_at` / `updated_at`。

| 函数 | 签名 | 说明 |
|------|------|------|
| `insert_record(record)` | `(dict) -> int` | 新增记录返回 id；`occurred_at` 缺省取当天，显式传入（看昨天的视频）则保留 |
| `update_record(record_id, record)` | `(int, dict) -> bool` | 只更新传入字段 |
| `delete_record(record_id)` | `(int) -> bool` | 按 id 删除 |
| `query_page(page_no, page_size, keyword="", category="", kind="", signer="", date_from="", date_to="", repro="")` | `-> (total, rows)` | 分页查询；日期范围按视频日期 `occurred_at` 过滤（旧数据回退 `created_at`，COALESCE+substr 取日期前缀比较）；`repro` 是/否精确过滤 |
| `get_kind_candidates(category)` | `(str) -> list` | 类别候选：模板预置 + 库中历史自由输入合并（去重保序） |
| `stats_by_signer()` | `() -> list` | 按署名汇总四分类计数（模板「计数」sheet 口径） |
| `export_xlsx(path, category="")` | `(str, str) -> int` | 按分类分 sheet 导出全部未删记录（表头与在线模板一致，首位附加「日期」，不随界面筛选过滤），返回条数 |
| `load_hidden_table_columns()` / `save_hidden_table_columns(keys)` | `() -> list` / `(list) -> None` | 跑视频记录表隐藏列持久化（misc 域独立键 `ledger_hidden_table_columns`，与售后键完全隔离） |
| `default_hidden_table_columns()` | `() -> list` | 出厂默认隐藏列（当前为 `[]`，日期与备注均默认显示） |

#### 面板设置联动（记住日期 / 自动刷新，misc 域）

| 函数 | 说明 |
|------|------|
| `remember_occurred_enabled()` | 「记住上次视频日期」开关（misc 域，缺省开启） |
| `load_last_occurred()` / `save_last_occurred(occurred)` | 上次新增记录的视频日期（yyyy-MM-dd）读取/记忆（开关关闭或空值时不写） |
| `set_remember_occurred(enabled)` | 写「记住上次视频日期」开关（统一设置-面板设置-跑视频 联动入口） |
| `auto_refresh_enabled()` / `set_auto_refresh(enabled)` | 「自动刷新记录」开关（misc 域，缺省关闭；统一设置联动入口） |
| `auto_refresh_interval()` / `set_auto_refresh_interval(seconds)` | 自动刷新间隔秒数（缺省 30；仅接受 ≥5 的整数，防误配高频轮询） |
| `change_fingerprint()` | 全表轻量指纹 (条数, 最大 updated_at, 最大 id)——记录页自动刷新判据，指纹不变跳过重查 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `delete_records(refs)` | `(refs) -> int` | 整批核对身份后再删除，写入失败时一并回滚墓碑和离线队列。 |
| `query_cursor(...)` | `(page_size: int=50, last_id=None, keyword: str='', category: str='', kind: str='', signer: str='', date_from: str='', date_to: str='', repro: str='') -> dict` | 跑视频 keyset 游标分页。 |

### database.worklog_db

工作留痕数据层（设计稿 `design/worklog_hub_v1.html`，界面落点 `windows/worklog/`）。连接复用 `table_db` 双后端路由；建表 DDL 的单一来源在 `database/schema.py` 的 `WORKLOG_TABLES`，本模块不写裸 CREATE TABLE。日期一律存 'yyyy-MM-dd' 串（字典序即时间序，双后端免日期函数分支）；**所有删除都是软删**（`deleted=1`），查询与统计自动过滤，历史可考古。

**常量**

| 名称 | 说明 |
|------|------|
| `CATEGORIES` | 内置 7 分类；稿 348-356 的标签配色按名字取，改名会打散颜色，故内置项锁名 |
| `STATUSES` / `DONE_STATUS` | 4 态词汇与「已完成」；完成率的 SQL 只认这个字面量 |
| `HOURS_MAX` / `PROGRESS_STEP` | 工时上限 24.0 与进度步进 5（稿 660 / 408） |
| `RECORD_FIELDS` | 可写字段：既是 INSERT 列序也是 UPDATE 白名单，改动要同步 `schema.TABLE_COLUMNS` |
| `PERIOD_RANGES` | 周期键 → 区间函数（day/week/month） |

**周期与日期**

| 函数 | 签名 | 说明 |
|------|------|------|
| `now_str()` | `() -> str` | 统一时间串 `yyyy-MM-dd HH:mm:ss`；`work_date` 取前 10 位可直接比较 |
| `day_range(anchor)` / `week_range(anchor)` / `month_range(anchor)` | `(锚点) -> (起, 止)` | 自然日 / 自然周（周一起，与售后周期口径一致）/ 自然月 |
| `period_range(period, anchor)` | `(str, 锚点) -> (起, 止)` | 未知键退回按天，避免条件为空打全表 |
| `recent_days(anchor, count=7)` | `(锚点, int) -> list` | 近 count 天（含锚点当天，升序）——统计页柱图横轴刻度 |

**成员（页签5）**

| 函数 | 签名 | 说明 |
|------|------|------|
| `list_members(active_only=False)` | `(bool) -> list` | 成员清单（含停用行，按 `sort` 再按 id） |
| `member_map()` | `() -> dict` | `{member_id: 成员名}`，供记录行 join 出的头像/别名 |
| `get_member_by_name(name)` | `(str) -> dict\|None` | 精确取名下成员，无则 None（可编辑下拉的历史回填） |
| `ensure_member(name, alias='')` | `(str, str) -> int` | 按名取名下成员 id，没有就建；返回 0 表示名字为空被拒 |
| `insert_member(name, alias='', sort=0, active=1)` | `(...) -> int` | 新增返回 id；重名不拦（由界面层提示） |
| `update_member(member_id, fields)` | `(int, dict) -> bool` | 只更新 `_MEMBER_FIELDS` 白名单内的字段 |
| `set_member_active(member_id, active)` | `(int, bool) -> bool` | 停用而非删除：历史记录的 `member_id` 原样保留 |

**分类（页签5，存 `config/misc.json` 的 `worklog_categories` 键）**

| 函数 | 签名 | 说明 |
|------|------|------|
| `list_categories(active_only=False)` | `(bool) -> list` | 内置 7 项在前，自定义追加在后 |
| `category_names(active_only=True)` | `(bool) -> tuple` | 下拉候选用的纯名字 |
| `add_category(name)` | `(str) -> bool` | 新增自定义分类；已存在（含内置）返回 False |
| `set_category_active(name, active)` | `(str, bool) -> bool` | 停用而非删除；内置项可停用，但不可改名与删除 |
| `rename_category(old, new)` | `(str, str) -> bool` | 仅自定义可改名，且连带把记录列一起换；内置项/重名/空名一律 False |
| `delete_category(name)` | `(str) -> bool` | 仅未被未删记录引用的自定义分类可彻底删除；内置/被引用返回 False |
| `category_usage(name)` | `(str) -> int` | 该分类被多少条未删记录使用，>0 时界面不提供删除 |
| `category_usage_map()` | `() -> dict` | 一次查出各分类的未删记录引用数，供页签 5 一次刷新用 |
| `project_candidates()` | `() -> list` | 历史项目名（去重保序）——「项目」列的可编辑下拉候选 |

**常用模板与周目标（存 `config/misc.json`）**

| 函数 | 签名 | 说明 |
|------|------|------|
| `list_templates()` | `() -> list` | 常用任务模板，字段含 id/name/title/project/category/note/member_id/hours/progress/status；坏配置项丢弃并补齐 id |
| `save_template(template)` | `(dict) -> int` | 新增或按 id 更新模板，成功返回模板 id，名称或标题为空返回 0 |
| `delete_template(template_id)` | `(int) -> bool` | 删除模板；不存在返回 False |
| `get_week_goal()` | `() -> float` | 周工时目标（小时），0 表示未启用，范围 0~168 |
| `set_week_goal(hours)` | `(any) -> float` | 钳位后落盘并返回保存值 |

**记录**

| 函数 | 签名 | 说明 |
|------|------|------|
| `normalize_record(record)` | `(dict) -> dict` | 入库清洗：钳位 + 去空白 + 进度 100% 自动落「已完成」；**只改副本不改入参** |
| `insert_record(record)` | `(dict) -> int` | 返回新 id；0 表示标题为空被拒 |
| `update_record(record_id, record)` | `(int, dict) -> bool` | 只更新 `RECORD_FIELDS` 白名单，其余键静默丢弃 |
| `get_record(record_id)` | `(int) -> dict\|None` | 单条（含成员名/别名）——编辑对话框的数据源 |
| `delete_record(record_id)` | `(int) -> bool` | 软删置 `deleted=1`，记录可在回收站恢复 |
| `delete_records(record_ids)` | `(iterable) -> int` | 批量软删未删记录并返回实际行数；画布多选删除与撤销共用，单事务 |
| `restore_records(record_ids)` | `(iterable) -> int` | 批量恢复软删记录并返回实际行数；已被彻底删除的 id 自动跳过 |
| `set_progress(record_id, progress)` | `(int, int) -> dict\|None` | 改进度并回读整行（含成员名/别名），100% 自动落「已完成」；改不到返回 None |

**回收站（页签1 弹窗）**

| 函数 | 签名 | 说明 |
|------|------|------|
| `list_deleted(keyword='')` | `(str) -> list` | 已软删记录，按 `updated_at` 倒序，关键词搜标题/项目/备注，返回行含 `deleted=1` |
| `count_deleted()` | `() -> int` | 回收站记录条数 |
| `restore_record(record_id)` | `(int) -> bool` | 恢复软删记录（`deleted=0` 并刷新 `updated_at`）；非删除状态返回 False |
| `purge_record(record_id)` | `(int) -> bool` | 彻底删除单条，只允许删已软删的行 |
| `purge_all_deleted()` | `() -> int` | 清空回收站，返回删除行数；彻底删除时同步清理相关导图关联线 |

**导图关联线（存 `config/misc.json` 的 `worklog_mindmap_links` 键）**

| 函数 | 签名 | 说明 |
|------|------|------|
| `list_mindmap_links()` | `() -> list` | 记录间关联线，返回去重后的 `(小id, 大id)` 列表；脏配置项丢弃 |
| `add_mindmap_link(a, b)` | `(any, any) -> bool` | 新增无序对关联；自关联、非法 id 或已存在返回 False |
| `remove_mindmap_link(a, b)` | `(any, any) -> bool` | 删除关联；不存在返回 False |

**查询与聚合**

| 函数 | 签名 | 说明 |
|------|------|------|
| `query_records(date_from, date_to, member_id, category, status, keyword, limit, ascending)` | `-> list` | 明细整表（不分页；`limit>0` 才截断）。记录表、时间轴、思维导图、导出共用这一个出口——导出刻意不走分页，分页查询被钳在 1~500 会静默少行 |
| `query_day(anchor, member_id, category, status, keyword)` | `-> list` | 某一天（记录页默认视图的取数口径） |
| `totals(date_from, date_to, member_id, category, status, keyword)` | `-> dict` | 区间总计：`count/hours/members/days/done/done_rate/avg_progress/per_capita`；比率在 Python 侧算，避免双后端整数除法与 ROUND 差异 |
| `daily_groups(date_from, date_to, member_id, category, status, keyword)` | `-> list` | 按 `work_date` 聚合（记录页分组带 + 「今日*」卡 + 统计页日口径） |
| `stacked_daily(date_from, date_to, member_id=0)` | `-> list` | 按 (日, 成员) 聚合工时——统计页堆叠柱切片 |
| `category_hours(date_from, date_to, member_id=0)` | `-> list` | 按分类聚合工时（工时降序）——环图与「分类占比」 |
| `member_summary(date_from, date_to)` | `-> list` | 成员汇总行：任务数 / 已完成 / 工时 / 完成率 / 平均进度（稿 576） |

**报告与导出**

| 函数 | 签名 | 说明 |
|------|------|------|
| `build_report_text(date_from, date_to, member_id, title)` | `-> str` | 按成员分段的纯文本报告（复制到剪贴板，不进任何富文本控件）；段落顺序与成员管理页「排序」列一致 |
| `export_xlsx(path, date_from, date_to, member_id)` | `(str, ...) -> int` | 导出 xlsx 并返回行数；走 `query_records` 整表路径，openpyxl 延迟 import |

### database.merge_back

MySQL 从 DEGRADED 恢复 ONLINE 时把降级期间的本地增量按「时间戳 LWW」合并回 MySQL（阶段二）。与已下线的镜像推送不同：这是恢复后显式回写兜底增量。

| 函数 | 说明 |
|------|------|
| `merge_aftersale(mysql_conn)` | 售后按业务键 `(created_at, creator, table_no, problem)` LWW（有 updated_at） |
| `merge_ledger(mysql_conn)` | 跑视频按业务键 `(created_at, signer, category, kind, video_name)` LWW |
| `merge_device_mapping(mysql_conn)` | 按 device_code 主键 LWW |
| `merge_ops_tables(mysql_conn)` | 运维表（无 updated_at）退化 SQLite 优先 |
| `merge_back(progress_cb=None)` | 入口：串行执行上述合并，返回 `(ok, msg, total)` |

### database.fallback_backup

MySQL → SQLite 周备份（兜底基线刷新）：ONLINE 期间每周拉全量到本地，保证降级时本地基线 ≤7 天；降级期间不备份（避免覆盖兜底增量）。与 `merge_back` 互补。

| 函数 | 说明 |
|------|------|
| `backup_mysql_to_sqlite(progress_cb=None)` | 全量拉取替换本地表，返回 `(ok, msg, count)` |
| `maybe_backup(progress_cb=None)` | 按上次备份时间判断是否到期（≥7 天）再备份 |
| `is_backup_due()` / `get_last_backup_time()` / `set_last_backup_time(t)` | 到期判断 / 读 / 写上次备份时间（sync_meta） |

### database.data_retention

数据保留自动清理（双后端兼容，纯逻辑层不依赖 PySide6）。两类清理：

- **A 按时间过期清理**：`xqzg_status` / `kd_status` 无独立时间列，日期编码在 `file_path`（`yyyy/MM/dd` 分区，字典序即时间序），按 `file_path < today-age_days` 删除过期分区；`file_path != ''` 防御空串整表误删。每日执行幂等。
- **B 按大小清理**：范围 `aftersale_records` / `ledger_records` / `submission_log` / `health_alerts`（`device_mapping` 为设备→目录映射不纳入；`billiard_tables` / `sync_meta` 永不清理）。每 `check_interval_days` 天检查一次（`sync_meta.last_size_check` 记录），表大小超过 `max_size_gb` 时按日期桶从最早逐日删除直到低于 `min_size_gb`；最近 `min_keep_days` 天保护期内不删。
- 表大小统计：MySQL 用 `information_schema.tables`（`data_length + index_length`）；SQLite 用 `dbstat` 虚表（不可用时跳过该表）。
- 日期桶提取：按 `occurred_at`（空值回退 `created_at`）取前 10 位日期前缀（与跑视频面板筛选同口径）；`submission_log` 用 `created_at`；`health_alerts` 用 `updated_at`。

配置读取 `config/database.json` 的 `data_retention` 节点（经 `backend._read_mysql_settings` 同款免 core 直读，规避 PySide6 依赖链；缺省回落模块内 `DEFAULT_CONFIG`；`tables` 白名单过滤未知表名）。

| 函数 | 签名 | 说明 |
|------|------|------|
| `run_cleanup(progress_cb=None)` | `(callable?) -> (bool, str, int)` | 执行一轮清理（A + B），返回 (ok, msg, 删除总行数) |
| `is_enabled()` | `() -> bool` | 总开关（worker 挂载时判断） |

### database.sqlite_io

SQLite 只读工具（数据层基础设施）：只读、列交集、缺列补 None、表不存在返回空列表。原镜像推送 `_read_sqlite` 的列交集语义由本模块承接。

| 函数 | 说明 |
|------|------|
| `read_sqlite_table(conn, table, columns)` | 按实际列 ∩ 请求列读取，返回 dict 列表（缺列补 None） |

### database.mysql_sync_card_logic

MysqlSyncCard 入口判定纯函数（无 PySide6 依赖，可单测）：根据表单配置决定「测试连接」/同步相关操作是否可执行及提示文案。未启用 MySQL 时统一提示「当前数据库为本地 SQLite，未启用 MySQL」。

| 函数 | 说明 |
|------|------|
| `should_attempt_sync(cfg)` | 是否可执行同步操作（返回 (ok, hint)） |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `should_attempt_test(cfg: dict)` | `(cfg: dict) -> tuple` | 是否允许执行「测试连接」。Returns:(can: bool, hint: str) can=False 时 hint 为向用户展示的提示。 |

### database.chat_archive_db

企微聊天归档数据层（`chat_archive_messages` / `chat_archive_tags` / `chat_archive_cursor` 三张表，DDL 见 `database.schema`，连接复用 `table_db` 双后端路由）。两条硬约定：**不用 `INSERT OR IGNORE`**（`backend.convert_insert_or_replace` 只转 `INSERT OR REPLACE`）→ 一律先查后插；不用 SQLite 专有函数。透视**按 room_id 分组**、room_name 仅作展示（群改名不撕裂、重名不合并）；`chat_archive_cursor` 不在 `data_retention` 的清理白名单内，天然豁免。

| 函数 | 签名 | 说明 |
|------|------|------|
| `SOURCE_CLIP` / `SOURCE_MANUAL` / `SOURCE_OFFICIAL` | 常量 | 来源：本仓库剪贴板采集 / 人工导出导入 / 企微官方存档 SDK |
| `MESSAGE_FIELDS` / `TAG_FIELDS` / `UNCATEGORIZED` | 常量 | 消息 16 列清单 / 标签列清单 / 未分类标签名「未分类」 |
| `normalize_row(row, default_room_id="", default_room_name="", default_batch="")` | `-> dict` | 补默认值、mentions list→JSON 文本、created_at 强制服务端时间 |
| `existing_msg_ids(msg_ids)` | `-> set` | 批量查已存在 msg_id（分块 400） |
| `insert_messages(rows, ...)` | `-> {"inserted","skipped","invalid"}` | 先查后插、多行 VALUES 分块 60；批内重复计 invalid |
| `get_cursor(scope)` / `set_cursor(scope, next_cursor="", last_msg_ts="", last_success_ts="")` | `-> dict` / `-> None` | 断档自愈游标（不存在返回空串字典，调用方无需判 None；先 SELECT 再 UPDATE/INSERT，刻意不用 ON CONFLICT） |
| `latest_msg_ts(source="", room_id="")` | `-> str` | 取最新 msg_ts |
| `count_messages(...)` / `query_messages(..., limit=200, offset=0)` | `-> int` / `-> list` | 过滤维度：room_id / 日期区间（字符串比较 `msg_ts >= 'YYYY-MM-DD 00:00:00'`，吃索引）/ 关键词 / msg_type / source |
| `stats_by_room(date_from="", date_to="", source="")` / `stats_by_day(room_id="", ...)` | `-> list` | 按群 / 按天（`substr(msg_ts,1,10)`）汇总 |
| `query_pivot(room_id="", date_from="", date_to="", category="", source="")` | `-> list` | 群 × 时间段 × 问题类型三维透视（LEFT JOIN 标签，未打标归「未分类」；**未分类按 room_id 分行，跨群汇总需自行求和**） |
| `delete_room(room_id)` | `-> int` | 删该群消息与标签（**保留 cursor**） |
| `add_tag(msg_id, category, matched_rule="", confidence=0.0, tagged_by="rule")` / `tags_for(msg_id)` | `-> int` / `-> list` | 打标与查询 |

---

### database.constraints（第二批数据约束幂等迁移）

第二批数据约束的幂等迁移。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `ensure_mysql_constraints(conn)` | `(conn) -> None` | 幂等施加 MySQL NOT NULL、CHECK、FK；前置违规非 0 时一条 DDL 都不执行。 |
| `ensure_sqlite_constraints(conn)` | `(conn) -> list` | 在单个 SQLite 事务内重建缺失 CHECK/NOT NULL/FK 的表，返回实际重建表名。 |
| `ensure_mysql_type_narrowing(conn)` | `(conn) -> list` | 收敛 aftersale 是/否标志列 VARCHAR(255) → VARCHAR(8)。 |
| `drop_obsolete_mysql_indexes(conn)` | `(conn) -> list` | 确认替代新索引已存在后再删除旧索引。 |
| `drop_obsolete_sqlite_indexes(conn)` | `(conn) -> list` | SQLite 侧在替代索引已存在后幂等删除旧索引。 |

---

### database.device_keys（设备业务码规范化与占位识别）

设备业务码规范化与占位码识别。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `normalize_device_code(value)` | `(value) -> str` | 去首尾空白；上游普通设备码中间不含空格，内部内容不擅自改写。 |
| `is_unique_device_code(value)` | `(value) -> bool` | 归一化后非空且不在占位码集合 `NON_UNIQUE_DEVICE_CODES`（大小写不敏感比较）内返回 `True`，否则 `False`。 |
| `device_uid_for(value)` | `(value)` | 真实设备返回归一码；占位/空码返回 None，让唯一索引允许多行 NULL。 |

---

### database.query_cache（分页 COUNT 短 TTL 缓存）

分页总数的短 TTL 筛选哈希缓存：不使用 COUNT(*) OVER()。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `make_filter_hash(where: str, params)` | `(where: str, params) -> str` | 对 `(str(where or ''), tuple(params or ()))` 的 `repr` 做 UTF-8 SHA-1，返回 40 位十六进制摘要；同 SQL 与参数必得同哈希，供 `FilterCountCache` 做键。 |
| `current_backend_key()` | `() -> tuple` | 当前数据源路由身份：隔离 MySQL↔SQLite 降级切换与切库。若不含此维度，同样的 WHERE 在 MySQL 与本地兜底库之间切换时会误命中对端缓存的总数。 |
| `FilterCountCache(...)` | `(ttl_seconds: float=DEFAULT_TTL_SECONDS, max_entries: int=512)` | 线程安全的有界 TTL 缓存，按 scope 分组失效，键含数据源身份。；公开方法：`get_or_compute(scope: str, filter_hash: str, compute, backend_key=None)`、`invalidate(scope: str \| None=None)`、`clear()` |

---

### database.record_identity（record_uuid 生成与存量回填）

售后/跑视频的稳定同步身份与存量回填。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `new_record_uuid()` | `() -> str` | 新记录使用随机 32 位 UUID，允许相同业务内容合法共存。 |
| `legacy_record_uuid(table: str, values)` | `(table: str, values) -> str` | 按旧业务键生成跨端一致的 64 位身份，供既有行一次性回填。values 可为旧键序列或包含旧键的 dict；JSON 数组避免分隔符注入，None 与空串统一为历史 SQL 匹配时的空值口径。 |
| `ensure_new_uuid(table: str, record: dict)` | `(table: str, record: dict) -> str` | 写入新记录时保留调用方合法 UUID，缺省生成随机值。 |
| `backfill_record_uuids(...)` | `(conn, table: str, column: str='record_uuid') -> int` | 为空身份列的存量行做幂等回填；重复旧键在写任何行前 fail fast。同一旧键在 SQLite/MySQL 会得到同一哈希。`column` 仅允许本模块登记过身份表的固定列名，防止拼接受外部输入影响。 |
| `write_ref(row)` | `(row)` | 列表操作携带稳定身份，旧调用方仍可传本库数字 ID。 |
| `resolve_ids(conn, table, refs)` | `(conn, table, refs)` | 在写事务内按 UUID 锁定目标，允许不同库自增号不同。 |

---

### database.sync_outbox（离线写队列与幂等重放）

本地 SQLite 离线写队列与远端 MySQL 幂等重放。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `is_offline_connection(conn)` | `(conn) -> bool` | 当前拿到的是规范兜底文件 DB_PATH 上的 SQLite 连接。 |
| `ensure_outbox_schema(conn: sqlite3.Connection)` | `(conn: sqlite3.Connection) -> None` | 幂等建本地队列；用单条 execute 而非 executescript，避免隐式提交调用方事务。 |
| `record_change(...)` | `(conn, table: str, payload: dict, op_type: str='upsert') -> str \| None` | 在调用方当前本地事务内登记一次变更；非离线连接不登记。op_type 取 insert / update / upsert 或 delete。delete 对业务表只记录墓碑字段，避免把离线旧的其他字段覆盖到线上。 |
| `record_row_by_key(...)` | `(conn, table: str, key_value, op_type: str='update') -> str \| None` | 从刚写过的本地行生成队列快照；行不存在时不登记。 |
| `record_row_by_id(...)` | `(conn, table: str, row_id, op_type: str='update') -> str \| None` | 从刚写过的本地自增 id 行读回数据，队列键自动取其业务身份列。 |
| `replay_pending(...)` | `(local_conn: sqlite3.Connection, mysql_conn, batch_size: int=100, max_batches: int=100) -> dict` | 按 seq 顺序重放 pending；遇运行错误停在当前操作，下次从未完成处续传。 |

---

### database.sync_service（/api/sync 增量同步落地本地）

步骤 3 客户端接入：/api/sync 增量读路径落地本地 SQLite。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `SyncService(...)` | `(transport, conn: sqlite3.Connection, table: str=TABLE, max_batches: int=MAX_BATCHES)` | 把服务端增量行按 TABLE_SPECS.strategy 合并进本地表，并记录水位。；公开方法：`from_settings(cls, conn, table: str=TABLE)`、`run_if_enabled(cls, conn, table: str=TABLE, **kwargs)`、`pull_incremental(page_size: int=200, active_only: bool=False)` |

---

### database.sync_transport（/api/sync HTTP 客户端传输层）

桌面端 /api/sync HTTP 传输层。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `SyncTransportError(message, status=None)` | `(message, status=None)` | `Exception` 子类，保存 `self.status`（HTTP 状态码，非 HTTP 网络错误时为 `None`）与可读 `message`。 |
| `default_opener()` | `()` | 构造绕过 HTTP_PROXY 的 opener。 |
| `SyncTransport(...)` | `(base_url: str, device_id: str, token: str, timeout: float=10.0, opener=None)` | 服务端 /api/sync 的最小调用封装；网络动作集中在 _request 便于 mock。；公开方法：`from_settings(cls)`、`health()`、`get_contract()`、`check_contract()`、`query(table: str, cursor: str=None, page_size: int=200, active_only: bool=Fa…)`、`upsert(table: str, rows: list, dry_run: bool=False)` |

---


## windows/ 独立窗口层

### windows.payment

主导航“设备收款”使用 `paymentHub` 懒加载路由，可设为启动页。主窗口和弹出运维面板的“安装清单”均回到同一收款页。独立运维程序从 `windows.payment` 打开 `PaymentWindow(parent)`。命令行入口为 `python -m windows.payment_panel`。主窗口、弹出面板和独立窗口由 Fluent 宿主绘制背景，Mica 不可用时按项目设置使用主题底色。表格平滑滚动使用独立的 `payment` 设置，未单独设置时跟随全局。

### windows.payment.hub

主窗口的 `PaymentHub(parent)` 继承 `PivotPage`。`create_popout(parent)` 复用会话，弹出后改为左侧子导航。打开面板时默认显示系统当前月份，沿用主窗口的子页、筛选、排序和页码。再次激活已打开的面板时保留它自己的视图。关闭弹窗不会取消主窗口任务。

| 子页 | 路由 | 口径和操作 |
| --- | --- | --- |
| 逐桌明细 | `paymentTables` | 每条桌台绑定一行，展示收费模式、当月付款渠道与相邻月份支付状态。四张 `Summary(index, parent)` 卡片仅筛选本页（点击卡片会把支付状态下拉复位为全部，避免交集误伤），按搜索和下拉筛选后的记录统计全部桌台、选月已付、选月未付和其他状态。卡片下方依次显示场地号去重后的球房数、已付桌台占比、可催款球房数和其他状态中的待核对桌数。未同步时各分项显示“—”。重置恢复全部桌台。 |
| 催款球房 | `paymentRooms` | 按场地汇总可催款的未付桌台。点「未付桌号」展开或收起子行，每桌按未付账期列出负责人、收费模式和账单信息。历史月份保留台账编号，单台月租只取账单的 `rent`。点子行打开该桌当月详情。「催款明细」仍按球房生成文案。子行不参与排序、分页、计数和导出。 |
| 已付仍试用 | `paymentTrials` | 展示首个和最近已付月及试用依据。勾选“仅选月已付”后限定到所选账期有付款的记录。 |

### windows.payment.page

`set_period(value)` 支持月度 `YYYY-MM` 和年度 `YYYY`。同一窗口三个页签的“按月”和“按年”联动，弹出窗口独立切换。按年显示完整账期数和仅有跨月账单的月份数，逐桌明细从 12 月排到 1 月，催款球房列出欠费月份、去重桌数和分月未付桌号，复制文案保留年月。已付仍试用的首个和最近已付月均限定在所选年。年度导出保留完整年月，文件名带年份。“同步账单”按所选月份同步上月、当月和下月，年度视图先选中心月份，允许跨年。冲突核对仍只针对所选月份。

三个 `PaymentPage(hub, view)` 共用所选账期。搜索、销售、收费模式、支付状态、付款渠道和分页在各子页独立保留。逐桌明细另可按 Excel 台账状态筛选。底部分页栏为「上一页 / 当前页 / 总页数 / 下一页 / 跳页 / 每页条数下拉」，每页可选 `30 条/页`、`60 条/页`、`100 条/页`、`200 条/页`（默认 200，`PAGE_SIZE_OPTIONS` / `DEFAULT_PAGE_SIZE`），切换条数回到第 1 页，「跳页」弹窗输入合法页码后跳转（支持回车提交，非法页码提示并留在弹窗）。各页工具栏「导出」将当前筛选后的全部结果（跨分页）写成 xlsx。

三个子页使用 `windows/record_widgets.py` 的 `RecordTable`，与球桌管理共用排序表头和 38px 行高。月度视图把月份列放在桌号后，默认宽 88px，年度视图用 68px 和月份短标题。带核对图标的月份默认多留 24px，按该月完整数据判断，筛选或翻页不改变列宽。长文本列分配剩余空间。当前窗口内按字段保留手调列宽，筛选、排序、翻页、切换账期和调整窗口大小不会重置。月度与年度的月份列分开记宽度。单击表头循环切换升序、降序和默认顺序。排序在分页前作用于全部筛选结果，导出顺序与列表一致。默认按桌号自然升序，未付桌数和月数按数值排，月份支付状态升序依次为未付、待核对、退款待核、未出账、待同步、无合同、未填、试用、已付，同值保持桌号自然序。双击可选月份的表头切回对应月度账期。

### windows.payment.room_table

`RoomTable(page)` 继承 `RecordTable`。球房行保留当前页的分组下标，子行通过 `deskRequested(row, month)` 打开桌台详情。主表重新筛选、排序、翻页或切换账期时收起子行。年度子行仅使用当前筛选下的 `due_months(row)`。

### windows.payment.reconciliation

2026-12 起，“逐桌明细”提供“更新清单”。有完整清单后，“设备差异”直达核对窗口的 `DifferencePage(parent, session, month)`。入口数量只计待处理记录，清零后仍可查看已处理和撤销。支持按差异类型、球房、桌号、场地号、设备 ID、台账行号及处理说明筛选，复制桌号或导出当前结果。“仅历史台账”详情列出当前同球房、同场地号的桌号，提供“确认多录”和“撤销处理”。保存失败时保留选择和备注。逐桌明细导出同步附带设备 ID 和设备差异。

同场地的名称差异可逐桌确认更名。勾选“同场地更名”仅处理当前筛选可见且新旧名称相同的一组桌台，详情列出涉及桌号。“已处理”保留原名、当前名、设备 ID 和处理说明，可单独撤销。场地号不同、重号、场地缺失仍需在后台核实。

“核对账单”优先定位当月同球房的待核账单，没有待核时查人工归属。只有一笔时直接定位，多笔时需先选定账单。跳转使用账单 ID，不会自动分配桌台。

### windows.payment.summary

`Summary(index, parent)` 展示当前筛选结果的桌台数，点击时只改变逐桌明细中的支付状态筛选。

### windows.payment.common

`available_months(ledger)` 生成可选账期。`TABLES`、`ROOMS`、`TRIALS` 标识三个子页，列宽、状态顺序与归属方式说明也在此维护。

### windows.payment.dialogs

`PaymentDialog(parent, title, action, *, cancel="关闭", width=None, height=None)` 使用 QFW `MessageBoxBase` 的遮罩、标题和底部按钮区。内嵌弹窗由宿主绘制背景，仅用 Qt 遮罩着色，避免 Windows 为原生子窗口叠加透明图层。登录、跳页、催款明细和桌台详情通过 `present()` 非阻塞显示，以 `finished` 返回结果。重复打开会激活已有弹窗，宿主主动隐藏时关闭下属遮罩，最小化保留输入。弹窗内 Tab 不穿透遮罩。导入和导出 Excel 时保留系统文件选择器。

`JumpDialog(page)` 校验页码，输入无效时保留输入框并显示错误。`ReminderDialog(parent, title, message, copy_text, label)` 展示只读明细，仅将催款文案复制到剪贴板。复制、保存或清除归属后仍可继续核对。归属候选使用 QFW `ListWidget`。

### windows.payment.assignment

从 2026 年 12 月起，“冲突核对”“合同核对”和“设备差异”在同一页面和账期复用独立的 `ConflictDialog(page, month, bill_id=..., contracts=False)`，分别定位“账单核对”“合同核对”和“设备差异”页签。年度核对菜单和待核笔数只包含接口账期。窗口支持最大化、还原和拖动分栏。账单页左栏按合同号、球房、订单号或账单 ID 搜索待核账单及原人工归属。中栏列出接口账单，右栏展示该账期的绑定桌号、当前设备 ID 和版本、免赠标记、支付状态和台账参考。待核候选、同球房与全部桌台可按桌号、球房、场地号、设备 ID 或台账编号筛选。

`windows/payment/contract_review.py` 的 `ContractReviewPage(parent, session, month)` 按级别、球房、桌号、合同编号和账单 ID 筛选，支持列排序、复制和导出。未查到账单时仍可查看合同。逐桌详情通过 `show_contracts(table_no)` 精确定位相关桌号。有对应待核账单或旧人工记录时可切换到账单核对。

账单核对页和待核导出共用三项台数。“合同设备数”优先取所选账期合同档案 `equipmentNum`，旧缓存缺少分月档案时沿用最近的合同资料。“账单设备数”取本期 `Bill.count`，月账单和订单明细均无有效设备数时，沿用同步时的合同设备数。“实际绑定数”按所选账期 `bridge_by_month` 中同合同的桌号去重，含免赠桌，不随候选或搜索结果变化。缺少资料或无法唯一确认时界面显示“—”，导出留空。收费设备数单列，取账单 `payNum`。导出保留原列顺序，将“设备数”改为“账单设备数”，末尾追加“合同设备数”“实际绑定数”和“接口绑定桌号”。

账单核对只读，支持复制合同号和导出筛选后的待核账单。没有勾选、保存或清除归属入口。后台网页更正合同绑定、收费台数或设备类型后，需要重新同步账单。历史补缴同步付款月份。窗口按账单 ID 更新当前项，同一笔保留桌台筛选。待核清零后仍有旧人工记录时保留“人工归属”入口，展示原桌号与当期采用的依据。“设备差异”中的原表多录确认和撤销不影响账单。

### windows.payment.details

| 详情弹窗 | 入口与内容 |
| --- | --- |
| `MonthDetailDialog(parent, model, row, month, *, on_conflict=None)` | 桌台详情。双击月份格打开该月，双击备注列直接编辑备注。其他列、「查看详情」或「核对试用」沿用页面选月。支付记录可在原窗口切换账期，年度视图仅列当年。历史月份可从表格右键菜单或当月详情修改支付状态，详情底部可编辑备注。订单摘要列出 `orderNo` 和整单实付，账单详情可查看系统订单 ID、原价、优惠、收费设备数与归属方式。待核账单显示候选和原因，核对入口跟随所选月份。设备档案保留台账字段、合同、安装与退单日期、设备变更、已付月份、最新试用标记和备注，从「核对试用」进入时默认展开。支持复制桌号、所选账单的 `contractNo` 和字段原文。 |

### windows.payment.detail_widgets

桌台详情使用 `DetailScrollArea` 限制可滚动内容的高度，`DetailPanel` 和 `Disclosure` 分别承载摘要和折叠区。`PaymentBadge` 展示支付状态，`detail_link` 创建账期和明细入口。`field_grid` 以两列显示 `DetailValue`，长编号换行后仍可复制原文。

### windows.payment.login

首次进入设备收款时，三个子页都用 `PaymentPlaceholder(parent)` 显示空表骨架。可见页打开 `LeaseLogin(parent, *, manage=False, challenge=None, error="")`，模块入口使用 `manage=True`，只接受后台验证成功的账号登录。主窗口和弹出面板共用一个登录框。取消或登录失败后保留骨架，可再次登录。独立窗口关闭后重新打开也需要登录。

首次账号登录默认勾选“记住账号和密码”，验证成功后才保存。已保存账号只显示账号名，仍需用户确认登录，后台要求验证码时需填写本次验证码。带验证码的登录失败后，保留账号和密码，清空旧验证码并自动换图，焦点回到验证码框。换图失败可点“换一张”重试，不会自动重新提交登录。工具栏的“收款账号”可更换或忘记账号，忘记时清除本机保存项并锁定会话。

### windows.payment.account

`saved_account()`、`remember_account(credentials)`、`forget_account()` 只操作收款凭据。账号和密码一起用 Windows DPAPI 加密，验证可解密后才写入配置。加密或保存失败仍可在当前会话使用已获得的令牌。验证码、uuid 和令牌均不落盘。

### windows.payment.session

`PaymentSession(parent, cache, source)` 初始锁定。后台验证通过后调用 `sign_in(token, expires_at)`，再由 `start()` 读取台账。按登录时的截止时间计时，切换页面和同步账单不会续期。定时器、回到前台和重新显示页面都会检查期限。到期时 `lock()` 通知所有页面切回骨架，关闭收款详情与核对窗口，停止轮询并清空内存快照。当前不在收款页时，等下次进入再弹登录框。

未指定缓存且项目启用 MySQL 时，登录后只读共享台账，前台激活和每 20 秒检查版本，后台任务和遮罩弹窗期间暂停轮询。版本冲突时拒绝覆盖并重读。连接失败保留现有显示，禁止改写本机旧快照。`apply_local(ledger, message)` 在共享模式下将设备差异处理结果交给后台保存，提交成功后两窗一起刷新。进入提交阶段后不再接受取消。锁定时已提交的事务等待服务器确认，重登后重新读取台账。

显式指定缓存或未启用 MySQL 时使用本地文件。写入前用同目录文件锁校验版本，再用临时文件替换。文件损坏或已被其他进程更新时拒绝覆盖。

旧快照缺少清单时，首次查看接口月自动尝试一次 `refresh_roster()`。登录后手动更新清单无需重复登录，失败或取消后保留原快照。同步账单时也会刷新清单。

登录后 `sync_month(page, month, *, token="")` 默认使用两窗共享的内存令牌。当前令牌收到 HTTP 或业务码 401 时立即锁定，不自动续登。环境变量 `AUTOWORK_LEASE_TOKEN` 只能在登录后用于单次同步，独立令牌失败不替换或续期当前登录。403 按无权限处理。取消和失败均保留已存快照。

`fetch_bill_window(token, month, cancelled, progress)` 对每个接口月分别请求月度账单，同批共用订单列表、订单明细、流水、正式与试用合同及球桌清单。返回分月账单和一份设备档案，保留其他月份的补缴及预付记录。请求缓存只在本批有效，本地文件或共享库一次保存全部结果。

### windows.payment.window

`PaymentWindow(parent)` 是独立运行用的 Pivot 窗口，`main()` 创建并运行该窗口。

仅在本地模式首次打开且没有快照时，从桌面的“设备支付状态.xlsx”预填历史。可在窗口内重新选择表格。每次进入设备收款或打开独立窗口，默认显示系统当前月份。手动切换账期后，切换子页、刷新或同步数据都保留所选账期。接口月由“同步账单”或窗口内 F5 触发。核对详情可复制桌号和催款文案，不改表格、试用状态或后台账单。

### windows.payment_panel

独立启动入口。导出 `PaymentWindow`、`PaymentHub` 和 `main()`。

### windows.remote_session.sftp_window（SFTPWindow 双面板文件管理）

#### 类 `SFTPWindow`

SFTP 双面板文件管理窗口（QDialog）。

```python
SFTPWindow(host, port, username, password,
           server_name='', log_callback=None, parent=None)
```

**功能**：
- 本地/远程双面板文件浏览（TreeWidget）
- 上传/下载（单文件 + 整目录递归）
- 删除/重命名/创建目录/创建文件
- 传输队列（暂停/恢复/取消）
- 实时搜索过滤（Ctrl+F）
- 右键上下文菜单（RoundMenu）

**列定义**：
- 本地：文件名(220px) | 大小(80px) | 类型(60px) | 修改时间(100px)
- 远程：文件名(220px) | 大小(80px) | 类型(60px) | 权限(80px) | 修改时间(130px)

#### 类 `SFTPPanel`

SFTP 文件管理面板形态（QWidget，可嵌入标签页容器，也可独立使用）；`SFTPWindow` 为其独立对话框包装。工具条「终端」按钮发 `open_terminal_here(当前远端目录)` 打开 SSH；`change_remote_directory(path)` 供复用已有 SFTP 标签时切换到指定远端目录（复用路径框回车跳转逻辑）。

手动重连入口（与 SSH 对齐）：① 底部常驻「手动重连」按钮（`_btn_reconnect`，始终可点），② 顶部「连接已断开 + 重新连接」重连条（`_reconnect_bar`）。健康轮询发现 transport 失效（非建连中）或探测失败、列目录因断线失败时都会自动亮出顶部重连条；手动点重连走 `_manual_reconnect()`（打断当前后台重试 → 清理旧 transport → `_connect_and_list(single_attempt=True)` 单次尝试），不再傻等 worker 内部 5 次退避。

---

### windows.remote_session.ssh_terminal（SSHTerminalWindow 交互式终端）

#### 类 `SSHTerminalWindow`

SSH 交互式终端窗口（invoke_shell PTY + ANSI 渲染）。

```python
SSHTerminalWindow(host, port, username, password,
                  log_callback=None, parent=None)
```

**功能**：
- 直接键盘输入（Windows Terminal / Xshell 混合惯例；聚焦时快捷键独占，主窗口 Space/P/Ctrl+L/F5 不抢键）
- Tab 命令/路径补全（Ctrl+Tab / Ctrl+Shift+Tab 切会话标签）
- 上下键命令历史（快捷命令栏内 ↑/↓ 翻最近 50 条历史）
- Ctrl+C 有选中复制并清选区 / 无选中发 SIGINT；Ctrl+D / Ctrl+L 控制键
- Ctrl+F 回滚+屏幕搜索、Ctrl+点击 URL、双击选词/三击选行、可选选中即复制/右键粘贴
- Ctrl+滚轮或 Ctrl +/- / Ctrl+0 字体缩放，右键切换 4 套配色与字体族
- ANSI 彩色输出渲染（Overlay 光标：聚焦实心闪烁、失焦空心）
- 全屏应用支持（nano/vim/less/top：备用屏幕、滚动区、行定位序列；滚轮在未开鼠标上报时转 3 次方向键；见 [终端全屏应用渲染修复.md](终端全屏应用渲染修复.md)）
- 底部快捷命令栏：回车执行、Shift+Enter 仅上屏、多会话广播勾选、字符编码下拉（UTF-8/GBK/GB2312/Big5/Shift-JIS/EUC-KR/Latin-1）
- 右键扩展：SFTP 打开目录、断线自动重连（默认关，3/6/12/24/30s 退避最多 8 次）、快捷命令栏显隐、全屏显示（F11 或菜单进入，`RemoteSessionWindow` 联动隐藏标题栏与标签栏沉浸全屏，Esc 退出）
- 外部客户端打开（CMD / Xshell）
- 底部常驻「SFTP 打开」按钮：不依赖 OSC 7，有已知远端目录时带目录打开 SFTP、未上报时走配置默认路径；`change_directory(path)` 供复用已有 SSH 标签时向会话发送 `cd` 并同步本地目录缓存。状态栏 cwd 旁的小图标按钮保持原语义（仅在 shell 上报 OSC 7 时可用）。

**Xshell 手感偏好持久化**：沿用 `_load_settings`/`_save_settings` 经 `app_settings` 读写，未登记新键统一落 `misc` 域兜底（不改 `KEY_DOMAIN`）：`ssh_terminal_encoding`、`ssh_terminal_font_family`、`ssh_terminal_font_size`（缩放写盘 300ms 去抖）、`ssh_terminal_palette`、`ssh_copy_on_select`、`ssh_right_click_paste`、`ssh_cursor_blink`、`ssh_quick_bar_visible`、`ssh_quick_cmd_history`（最多 50 条）、`ssh_auto_reconnect`。字体/配色初始恢复均 `emit=False` 不在启动时重复写盘。自动重连仅在非 `_closing` 且开关开启时由断线/连接失败触发，`shutdown()` 停定时器并移出模块级弱引用表 `_LIVE_SSH_PANELS`（广播目标集）。

**PTY 尺寸契约**（2026-10-05）：`invoke_shell` 的 `width/height` 取自终端控件实测网格
（`ANSITerminalWidget.sync_grid(force=True)` → `grid_size()`），并记为"已同步尺寸"；
控件 `grid_resized` 信号经 120ms 去抖后 `channel.resize_pty()`。禁止再写死 120x40——
远端 ncurses 应用完全按 PTY 尺寸排版。控件宽高瞬态低于 120×80 像素（切全屏/折叠过渡帧）时保持原网格不下发畸形 resize。

**会话日志与 I/O**：交互 shell 由 `core.ssh_session.SSHShellSession` 在单一后台线程统一收发并用
codecs 增量解码器按当前会话编码解码（默认 UTF-8，切 GBK 后上下行同步切 GBK，多字节字符跨包不乱码），通过单飞唤醒信号整批投递到 GUI；键盘输入经
send 进队列由后台线程写出（窗口满重试不丢字节，不在 GUI 线程直调 channel.send），PTy 尺寸
也经会话的 resize 由后台线程执行；invoke_shell 由 `SSHShellOpenWorker` 在工作线程完成。会话录像由
`SessionLogRecorder`（`windows/remote_session/session_log.py`）在后台线程剥离 ANSI、按批写盘并 flush；
备用屏幕期间把 `\r` 归一化为 `\n`，普通 shell 保留 `\r`（文件以 newline='' 打开避免二次换行转换），
历史日志保留期清理也在写入线程建文件前执行。连接/重连/关闭均递增代次 `_conn_seq`，迟到的 connected
/ opened / 输出信号会被丢弃并就地关闭收到的 client/channel。

**安全关闭策略**：
- `shutdown()` 幂等：置 `_closing` 并递增 `_conn_seq`，断开内部信号与定时器；
- `SSHShellSession.stop` 以 join_timeout=0.3 停止后台 I/O 线程（recv 非阻塞检查后进行，线程毫秒级退出）并关闭 channel；
- Transport/client 经 `core.utils.close_ssh_client` 以 join_timeout=0 非阻塞关闭，未退出线程由 `_retired_transports` 保活回收（不在 GUI 线程长 join）；
- invoke_shell / connect worker 仍在运行时调用其 abort 方法并交由 `_pending_workers`（共享 `core.utils.release_qthread`）保活到线程结束。

**其他**：`SSHTerminalPanel(QWidget)` 可嵌入面板形态；`SshCommandEditDialog(QDialog)` 常用命令管理（增删命令写入 `ssh_commands` 配置键）；模块级 `get_session_log_dir()` 返回 SSH 会话日志目录（logs/ssh_sessions，与 conn_logger 同级机制）。

---

### windows.remote_session.session_log

SSH 会话录像与命令行重组（**纯 Python、零 Qt**）。由 `ssh_terminal.py` 使用，把 ANSI 剥离、换行归一化、写盘 flush、历史日志清理与键流命令重组从 GUI 线程移出。

| 成员 | 说明 |
|------|------|
| `SessionLogRecorder(log_dir, retention_days=30, max_files=500, log_fn=None)` | 异步会话记录器。`open_session(tag, target_line, cleanup=True) -> str` 立即返回日志路径并启动后台写入线程（清理超龄/超量历史日志与建文件、写头部均在后台线程完成）；`write_output(text, alt_screen=False)`、`write_command(line)`（落盘 `> line`）按批合并写盘 flush（文件以 `newline=''` 打开）；`close(reason="结束")` 投递关闭哨兵（锁内入队保证排在最后写入之后）并 join 写入线程收尾关闭句柄，幂等且通常毫秒级返回。`path` / `is_open` 只读属性 |
| `CommandLineTracker()` | 四态转义解析的小状态机，把上行键流重组成命令行：`feed(data) -> list[str]` 返回回车时确认的非空命令（退格/Ctrl+C/Ctrl+U 生效，方向键/功能键转义不进命令）；`reset()` 清空状态 |
| `strip_ansi(text)` / `ANSI_RE` | 剥离 CSI/OSC/字符集设计符的函数与正则（兼容 `ssh_terminal._strip_ansi` / `_ANSI_RE` 别名） |

### windows.remote_session.ansi_terminal（ANSITerminalWidget 终端控件）

基于 `QTextEdit` 的终端控件（**顶层只 import PySide6 与 `core.vt_screen`，不 import qfluentwidgets**，便于轻依赖环境单测）：屏幕语义在 [`core.vt_screen`](#corevt_screen)，本类负责输入编码、Overlay 光标、终端内搜索与增量块渲染。默认配色为深色经典（背景 `#1e1e1e`、前景 `#e5e5e5`、光标 `#00ff00`，不随应用深浅主题自动变白）。

| 成员 | 说明 |
|------|------|
| 信号 `key_input(str)` | 用户键盘/鼠标/粘贴产生的字符序列（编码由会话层决定，上层写回 channel） |
| 信号 `grid_resized(int, int)` | 网格 (cols, rows) 变化 → 上层 `resize_pty` |
| 信号 `cwd_changed(str)` | OSC 7 远端工作目录变化 |
| 信号 `fullscreen_requested()` | F11、全屏态 Esc 或右键「全屏显示」触发 |
| 信号 `font_prefs_changed(str, int)` / `palette_changed(str)` / `term_prefs_changed(dict)` | 用户通过快捷键或右键菜单改字体/配色/鼠标与闪烁偏好时发出，供面板持久化（`emit=False` 时静默应用不发信号） |
| 信号 `context_menu_populate(object)` | 右键菜单弹出前发出（参数为 QMenu），供外层面板追加会话动作 |
| `write_output(text)` / `clear_terminal()` / `set_input_enabled(bool)` | 写数据 / 清屏清回滚并清搜索 / 是否接受输入 |
| `grid_size()` / `set_grid_size(cols, rows)` / `sync_grid(force=False)` | 网格尺寸读取/显式设置/按控件尺寸对齐（连接前用 `force=True`） |
| `screen_text(strip=True)` | 导出屏幕纯文本（调试/冒烟断言） |
| 属性 `alt_screen` / `cwd` | 是否处于备用屏幕 / 最近上报的远端目录 |
| `set_font_config(family='', pt=None, *, emit=False)` / `font_config()` | 设置/读取字体族（空串恢复默认 NSimSun 2:1 族）与字号（6–32pt）；字距关闭、固定间距 |
| `zoom_in()` / `zoom_out()` / `zoom_reset()` | 字号加/减 1（范围 6–32）/ 重置为 10pt，返回是否改变并 `emit=True` |
| `set_palette(name, *, emit=False)` / 属性 `palette_name` / `TERMINAL_PALETTES` | 切换配色（`深色经典` / `亮色经典` / `Solarized Dark` / `Solarized Light`），已有 SGR 16 色同步重映射 |
| `set_blink_enabled(bool)` / `set_fullscreen_state(bool)` | 光标闪烁开关 / 同步外层全屏态（全屏态 Esc 触发 `fullscreen_requested`） |
| `open_search()` / `close_search()` / `search(text, *, reset_index=True) -> int` | 打开（自动带入单行选中文本）/ 关闭 / 执行搜索返回命中数；搜索范围含回滚 |
| `next_match()` / `prev_match()` / `search_count()` / `search_index()` / 属性 `search_bar_visible` | 下一个/上一个（`% n` 循环回绕）、命中总数、当前索引（0 起）与搜索条可见性 |
| `paste_text(text)` / `_paste_from_clipboard()` / `copy()` / `select_all_text()` | 括号粘贴 / 剪贴板粘贴 / 复制（`\u2029`→`\n`、`\xa0`→空格）/ 全选 |

输入与手感：DECCKM 应用光标键、修饰键组合、括号粘贴、SGR 鼠标上报、焦点事件；`Ctrl+Space`→`\x00`、`Alt+Backspace`→`\x1b\x7f`、`Ctrl+Backspace`→`\x17`、`Ctrl+\`→`\x1c`、`Alt+Return`→`\x1b\r`。`event()` 在 `ShortcutOverride` 阶段认领按键（Ctrl+Tab/Shift+Ctrl+Tab、Alt+F4、纯 Alt 菜单助记键除外），阻止应用窗口 `QShortcut` 抢键。搜索条浮在视口右上角不改变视口高度，命中高亮只用 `QTextEdit.ExtraSelection` 铺视口附近最多 200 处（匹配总数硬上限 50000），不打断用户选区。

光标与增量渲染契约（2026-12-27 起）：光标改为 `paintEvent` 在 `viewport()` 上叠加绘制（聚焦实心反色字形+530ms 闪烁、暗相位与失焦空心框），原生 caret 宽度置 0，文档文本不再混入光标伪字符或光标行补白。每个终端行对应一个独立 QTextBlock（`<pre>` 内 `\n` 分隔），关闭撤销栈；硬结构变化全量 `setHtml`（**无条件执行**，不拿过期 `_cached_html` 短路）；普通帧按 `sb_trimmed`/`sb_appended` 删顶部块、末尾补块后重写 `[max(0, sb-appended), total)` 区间（覆盖一帧滚过多屏的新回滚段）与脏行（`QTextCursor.insertText` + 缓存 `QTextCharFormat`）。`_in_render` 期间 `resizeEvent` 只记 `_grid_sync_pending` 延迟到帧尾同步，且只记录帧首 `structure_revision`，防止 `endEditBlock` 布局结算重入撕裂块号；块数守恒校验失败自动全量自愈。重渲染保持用户选区与滚动位置，网格按实测 `<pre>` 行高计算不裁行。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `ANSITerminalWidget(parent=None)` | `(parent=None)` | 支持 ANSI 序列解析 + 键盘直接输入 + Xshell 式交互手感的终端控件。；信号：`key_input(str)`、`grid_resized(intint)`、`cwd_changed(str)`、`fullscreen_requested()`、`font_prefs_changed(strint)`、`palette_changed(str)`、`term_prefs_changed(dict)`、`context_menu_populate(object)`；公开方法：`set_font_config(family: str='', pt=None, *, emit: bool=False)`、`font_config()`、`zoom_in()`、`zoom_out()`、`zoom_reset()`、`set_blink_enabled(enabled: bool)`、`set_fullscreen_state(active: bool)`、`palette_name()`、`set_palette(name: str, *, emit: bool=False)`、`cwd()` 等 49 个公开方法 |

---

### windows.remote_session.rdp_window（RDPWindow 远程桌面嵌入）

#### 类 `RDPWindow`

远程桌面嵌入窗口（mstsc.exe 窗口嵌入）。

```python
RDPWindow(host, port, username, password,
          server_name='', log_callback=None, parent=None)
```

**实现架构（持续看门狗）**：
1. `cmdkey` 静默注册 RDP 凭据
2. 启动 `mstsc.exe /v:host:port`
3. 每 800ms 看门狗轮询：查找窗口 → 嵌入
4. `AttachThreadInput` + `SetParent` 跨进程嵌入
5. 去除标题栏、同步尺寸、进程退出检测

**窗口查找策略（评分制）**：
- 通道1：按启动进程 PID
- 通道2：按所有 mstsc.exe 进程 PID（Win11 进程委托）
- 通道3：全局类名兜底

#### 类 `RDPPanel`

远程桌面面板形态（QWidget，嵌入系统 mstsc.exe 窗口到应用内，可嵌入标签页容器）；`RDPWindow` 为其独立对话框包装。

---

### windows.single_video_dialog（SingleVideoDialog 单杆视频参数对话框）

#### 类 `SingleVideoDialog`

单杆视频参数对话框。继承 `MessageBoxBase`（透明模态窗口）。工具页 `SingleVideoWork` 直接从本模块导入默认值常量（`_DEFAULT_SESSION_CODE/_DEFAULT_FORMAT/_DEFAULT_USER_x/_DEFAULT_AVATAR_x` 等）内嵌表单；独立对话框形态保留供直接调用/测试（主窗口旧入口已随 G9 删除）。

```python
SingleVideoDialog(parent, settings=None)
```

**场次自动识别**：选择日志文件后，从文件名解析 `session_date`（正则 `^(\d{8})`，如 `20260810_230635.log` → `20260810`），并自动生成 `session_code`（`{日期}_{21位随机串}`，字符集 `[A-Z0-9]`，与球桌接口 code 同格式）。

**文件对话框异步化**：使用 `QFileDialog.open()` 非阻塞模式（而非 `getOpenFileName` 阻塞调用），选择期间对话框锁定（`_phase = "browsing"` 禁用按钮/拦截 closeEvent），结果经 `fileSelected`/`finished` 信号异步回调——避免从透明模态窗口弹原生对话框导致的卡死。

**关键方法**：

| 方法 | 说明 |
|------|------|
| `collect_params()` | 校验并收集生成参数（日志路径、session_date/code、帧区间、选手信息等） |
| `append_line(text)` | 追加输出日志行 |
| `enter_running()` / `enter_done(path)` / `enter_failed()` | 运行中/成功/失败状态切换 |
| `closeEvent(e)` | 运行中（running/browsing）拦截关闭 |

表单控件使用 `CompactSpinBox`（紧凑版微调框，继承 QSpinBox，API 兼容）。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `collect_single_video_params(widget)` | `(widget)` | 收集并校验单杆视频表单参数（日志可读、两个目录已存在），失败输出提示并返回 None。 |

---

### windows.remote_session.session_ui

远程会话面板/窗口 UI 工厂（B2）。`core/frp_remote.py` 只描述「要开什么」，本模块负责构造真实控件；四个 `create_*` 方法内部延迟 import 各重面板，模块顶层只依赖标准库，因此注入动作不会拉起 qfluentwidgets/PySide6/paramiko。

| 函数 | 签名 | 说明 |
|------|------|------|
| `install(manager)` | `-> None` | 幂等注入：已有 `_session_ui` 则原样保留，否则 `manager.set_session_ui(SessionUi())` |

#### 类 `SessionUi`

| 方法 | 说明 |
|------|------|
| `create_ssh_panel(host, port, username, password, *, server_name="", log_callback=None, start_dir="")` | 构造 `SSHTerminalPanel`（SSH 会话与 SFTP「终端」按钮共用） |
| `create_sftp_panel(host, port, username, password, *, server_name="", log_callback=None, default_remote_path=None, default_local_path=None)` | 构造 `SFTPPanel`；初始目录由调用方算好传入 |
| `create_rdp_panel(host, port, username, password, *, server_name="", log_callback=None)` | 构造 `RDPPanel` |
| `create_session_window()` | 构造 `RemoteSessionWindow`（单例复用由 core 的 `ensure_session_window` 管） |

---

### windows.remote_session.tunnel_notice

隧道失联/恢复时给已打开的 SSH/SFTP/RDP 会话面板加/撤顶部提示条（P2-5）。core 层只发信号，本模块的 install 负责 UI 接线。

| 函数 | 签名 | 说明 |
|------|------|------|
| `show(panel, snk)` | `-> None` | 在面板顶部懒创建/更新失联提示条 |
| `clear(panel, snk)` | `-> None` | 撤除提示条（恢复/关闭时） |
| `install(manager)` | `-> None` | 幂等连接 `manager.tunnel_notice_requested`，按 snk 查 bindPort 和会话面板 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `style_health_indicator(label, color)` | `(label, color)` | 把 `green/orange/red` 映射为语义色角色 `success/warning/danger`（其余值回退 `secondary`），经 `set_label_tone` 更新标签颜色并同步主题。 |
| `style_warning_bar(bar)` | `(bar)` | 重连和隧道失联提示共用警告色，背景仅作用于提示条。 |

---

### windows.remote_session.remote_session_window（RemoteSessionWindow 远程会话）

#### 类 `RemoteSessionWindow`

远程会话标签容器窗口（`FramelessWindow` + `FluentTitleBar` + `TabWidget`），承载 SSH/SFTP/RDP 会话标签，由 `RemoteSessionManager` 与 `RemoteMixin` 统一复用。

| 成员 | 说明 |
|------|------|
| `add_session(panel, title='', icon=None)` | 加入会话标签（非 Ctrl 时按面板类型+host+port+server_name 去重聚焦已有标签；若新面板带目标目录则同步给已有 SSH/SFTP 标签切过去），新标签延迟一帧置顶 |
| `remove_session(panel)` / `shutdown_all()` | 关闭指定面板标签（调 `panel.shutdown()` 后 `deleteLater`）/ 关闭全部面板；最后一个标签关闭后窗口自动关闭 |
| `set_terminal_immersive(enabled: bool)` | 终端沉浸模式：开启时隐藏标题栏与标签栏、布局边距归零并 `showFullScreen()`；关闭时恢复标题栏/标签栏/边距并回到进入前的最大化或普通窗口态 |
| `keyPressEvent` | 支持 `Ctrl+Tab` / `Ctrl+Shift+Tab`（含 `Key_Backtab`）在会话标签间循环切换 |

---

### windows.remote_session.window（TunnelPanelWindow 当前隧道面板）

#### 类 `TunnelPanelWindow`

「当前隧道」面板（`FramelessWindow`），主窗口远程面板入口打开，展示全局活跃隧道；内置 SFTP 传输中断二次确认、frpc 状态联动与 `_apply_smooth_mode` 表格平滑滚动适配。操作列为 `core.ops_link_delegate` 委托自绘文字链接（断开/删除，disabled 行省略断开），断开/删除走 `disconnect_visitor_async`/`delete_visitor_async` 后台路径。

---

### windows.remote_session.conn_diag_panel（ConnDiagPanel 连接诊断）

#### 类 `ConnDiagPanel` / `ConnDiagWidget`

连接诊断面板（`QDialog`，设置-工具行入口独立弹窗）；`ConnDiagWidget(QWidget)` 为诊断主体（2026-09-07 自 QDialog 抽出，可嵌入 RemoteHub 等容器）。

#### 模块级函数（连接日志解析与聚合）

| 函数 | 说明 |
|------|------|
| `parse_log_text(text, source)` | 解析单个日志文件文本 → 记录列表（保持文件内时序） |
| `load_all_records(log_dir)` | 按从旧到新顺序读取归档（.3→.2→.1）+ 当前日志，合并为全局时序列表 |
| `is_success_record(r)` / `is_conn_fail_record(r)` | 单条记录成功/失败判定 |
| `aggregate_stats(records)` | 对记录列表聚合连接质量统计（纯函数，便于脚本验证） |

---

### windows.management.moyu_widgets（MoyuReaderWidget 摸鱼阅读器）

#### 类 `MoyuReaderWidget`

摸鱼阅读器（`QWidget`），内置文本阅读（TXT/粘贴）、网页正文抓取；与 2048/贪吃蛇/扫雷/俄罗斯方块小游戏同属摸鱼中心（`GamePage`）。对 `biquge.mom` 走专用接口通道：阅读页/详情页链接或纯书号（如 `525`）直达章节，输入非 URL 书名/作者回车或点「搜书」弹出渐进搜索窗口（`_MomSearchWorker` 并发扫描 `search-docs` 分片）；正文由 `_FetchWorker` 请求 `apibi.cc/api/chapter`（`token` 为 md5('book@token.html') 派生 key/IV 的 AES-128-CBC + Base64，交 `requests` params 编码），目录取自 `apibi.cc/api/booklist` 真实章节名，自动映射 `source_book_id` 并过滤投毒/过短文本，目录弹窗支持关键词筛选；正文用 `_reader_html` 生成网页风富文本（居中 H1 章节标题、居中「书名 · 第 x / y 章」副标题、`line-height` 与段间距留白，段落内联 `font-size` 使 A−/A+ 真实改字号并尽量保持滚动位置），正文聚焦支持 `←`/`→` 翻章。其余小说站仍走原有 HTML XPath / trafilatura 提取链。

#### 类 `Game2048Widget(QWidget)` / `SnakeWidget(QWidget)` / `MinesweeperWidget(QWidget)`

小游戏控件（流式工具栏 + 棋盘，均带 `auto_pause`/`auto_resume` 钩子；工具栏经 core.flow_widgets 统一流式装配避免窄宽裁切）：`Game2048Widget`（得分/最高分/步数/最大块，Z 撤销、3×3/4×4/5×5 模式切换持久化于 `board_2048_size`、新块主题色描边、鼠标滑动）、`SnakeWidget`（得分/最高分/长度/速度，难度选择，`snake_wrap` 穿墙循环开关，每 4 个食物限时奖励金果三倍得分，空格暂停/继续、R 重开；蛇身连续渐变、蛇头朝向眼睛、金果倒计时环）、`MinesweeperWidget`（雷数/用时/最快纪录/难度，`mines_question` 问号三态标记开关，「智能一步」标必然雷并翻开安全格，A 键触发）；阅读器新增纸色模式（`reader_paper`）与实时阅读百分比，工具栏改流式避免「老板键」被挤出。成绩与偏好均存 `moyu_state.json`。

| 模块级函数 | 说明 |
|------|------|
| `load_moyu_state()` | 读摸鱼状态，文件缺失/损坏返回空字典 |
| `save_moyu_state(patch)` | 读-改-写合并落盘，失败静默（摸鱼状态丢失不影响主业务） |
| `polish_game_toolbar(scroll, flow, row_h)` | 摸鱼工具栏收尾对齐：把工具栏流式布局内各项统一锁高 32px（标签垂直居中，CheckBox 经外层透明等高容器包裹），再立即重算滚动容器高度，消除 qfw FlowLayout 顶排不同高子项导致的文字中心线错位 |

---

### windows.management.tetris_game（俄罗斯方块新游戏页签）

在摸鱼中心 `GamePage` 内作为第五个独立子页签「俄罗斯方块」注册（routeKey `tetris`，属性 `game_tetris`），不在 `ManagementHub` 与一级导航额外占位。规则核心复用自 GitHub 开源项目 **injekim/PYTRIS**（MIT License，固定提交 `6563f14abafc92ec5dbc4ee5c53375aae478fcb5`），许可证原文逐字收录于 `licenses/pytris/pytris.LICENSE` 并登记在 `licenses/INDEX.md` §三之二；模块 docstring 逐项写明复用范围与自研范围。纯逻辑引擎与 Qt 控件解耦，引擎本身不依赖 Qt 与 pygame。

| 类 | 说明 |
|------|------|
| `TetrisEngine` | 纯 Python 规则引擎：10×20 棋盘，上游 7 种四格矩阵与色值索引、统一碰撞 `_collides`、旋转踢墙偏移序列、落地 `10×level` 与消行 `50/150/350/1000×level` 计分、`level×5` 升级目标与 15 级上限、300ms 起步每级乘 0.8 间隔；7-bag 随机袋（项目增强，支持传入 seed 复现）。落地锁定为毫秒级 `LOCK_DELAY_MS`（500ms），贴地后横移或旋转成功会重置锁定等待（每块上限 `MAX_MOVE_RESETS`=15 次防无限拖延），20ms 心跳按 `tick(dt_ms)` 推进 |
| `TetrisBoard` | QPainter 棋盘与固定 20ms 心跳定时器（运行中不因按键重启定时器，避免连按时重力被推迟）：圆角高光方块、Ghost 虚线投影、四消金色描边提示（450ms 单次定时器撤除）、键盘左右移动/上下或 Z 旋转/软降/空格硬降/C 或 Shift 暂存/P 或 Esc 暂停/R 重开，`auto_pause` 由外层 `auto_pause`/`auto_resume` 协议驱动 |
| `TetrisWidget` | 页签容器：流式工具栏（得分/最高分/等级/消行/起档 1、5、10 级下拉/开始暂停/重开）+ 棋盘 + 右侧 Next 与 Hold 预览画布及升级目标提示；最高分 `best_tetris` 与起档 `tetris_start_level` 存 `moyu_state.json` |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `TetrisBoard(parent=None, start_level=1)` | `(parent=None, start_level=1)` | 俄罗斯方块画布：持有纯逻辑引擎、走块定时器与键盘事件，QPainter 负责绘制。；信号：`state_changed(str)`、`stats_changed()`；公开方法：`engine()`、`state()`、`start()`、`restart()`、`pause()`、`resume()`、`set_start_level(level)`、`keyPressEvent(e)`、`keyReleaseEvent(e)`、`hideEvent(e)` 等 12 个公开方法 |
| `TetrisEngine(start_level=1, seed=None)` | `(start_level=1, seed=None)` | 俄罗斯方块纯逻辑引擎：不依赖 Qt，便于单测与无界面复用。；公开方法：`reset()`、`set_start_level(level)`、`state_name()`、`start()`、`restart()`、`pause()`、`resume()`、`move_left()`、`move_right()`、`set_soft_drop(on: bool)` 等 16 个公开方法 |
| `TetrisWidget(parent=None)` | `(parent=None)` | 俄罗斯方块页签：流式工具栏 + 棋盘 + 右侧 Next/Hold 预览与升级目标。；公开方法：`setFocus(reason=Qt.FocusReason.OtherFocusReason)`、`auto_pause()`、`auto_resume()` |

### windows.management.window（ManagementPanelWindow 运维管理面板）

#### 类 `ManagementPanelWindow`

运维管理面板宿主（qfluentwidgets `FluentWindow` + 左侧导航），六个业务页面（球桌管理 / 安装清单 / 设备状态 / 设备健康度管理 / 管理设置 / 小游戏）。支持 `python -m windows.management_panel` 独立调试；主窗口内「运维管理」入口默认跳转内嵌 `ManagementHub`（球桌管理子页），「弹出面板」走 `HubPopoutWindow` 承载 `ManagementHub`。原「组件测试」已独立为一级页「组件画廊」，本窗口不再注册。各业务页面类实现于 `windows/management/` 子包（table_page / install_page / device_page / health_page / settings_page / moyu_page）。

```python
ManagementPanelWindow(parent=None)
```

**页面构成**：

| 页面 | 类 | 说明 |
|------|------|------|
| 球桌管理 | `TablePage` | billiard listext 球桌数据：表格/搜索/分页/表头三态排序/列筛选/多选批量操作/右键菜单/手动添加记录；含 `code`（设备编码）列，默认隐藏可在「筛选」菜单勾选显示（`_hidden_cols = {在线状态, 设备编码}`） |

**多选与批量操作（2026-12-27）**：保持 `SelectItems` 单元格选区（不破坏拖选复制），所有批量口径按**选中行去重**（有任一选中单元格的行号集合 `_selected_row_indices()`）。选中后表格下方、分页栏上方浮现批量操作条：「全选本页」三态复选框（未选/半选仅由代码置位，点击规则：未选或半选 → 全选本页；全选 → 清空选择，用 `_batch_chk_prev` 记录前值避免 Qt tristate 循环误触）+ 「已选 k 条」+「复制桌号」「导出选中」（写选中行 dict，复用 `_write_table_xlsx`）「批量打开 ToDesk」（过滤有 ToDesk 号且有设备编码的行、按设备编码去重，确认后走 FIFO 队列限流下发：单次不限总台数，同时最多并发 `_BATCH_TODESK_CONCURRENCY=4` 个 worker，由 `finished` 回调 `_pump_todesk_queue` 依次补位；按 `device_code` 去重防重复入队，进度汇总用同 key InfoBar 就地更新；可下发数超过 `_BATCH_TODESK_WARN=20` 时确认框加【请核对】警示并列出前 5 个桌号，确认按钮带台数）「更多复制」下拉（选中单元格/整行/ToDesk 号/SNK 标识，后两者去空去重）「取消选择」。底部计数在选中时追加进既有筛选提示括号：未选中 `共 N 条`、部分选中 `共 N 条（已选 k 条）`、本页全选 `共 N 条（本页全选 k 条）`（有筛选时合并为 `共 N 条（搜索: xx　已选 k 条）`）。同步唯一入口为 `itemSelectionChanged → _sync_selection_ui`；`_populate` 在 `blockSignals` 内显式 `clearSelection`（`setRowCount` 行数不变时不清选区），末尾手动补一次同步。右键菜单规则：点选区内保留多选（多行弹批量菜单，单行弹原整行菜单），点选区外切选到该行（`selectRow`）。回归见 `tests/test_table_batch_select.py`。
| 设备状态 | `DevicePage` | kd / xqzg 数据源切换（`get_active_api_source`），按日期分区查看；集成图片迁移 |
| 设备健康度管理 | `HealthPage` | 健康度异常告警：每 30 分钟全量拉取 health（`TableFetchWorker` → `sync_health_alerts` 落库），每 1 小时重载展示；阈值 4000/5000/40 万；支持标记已处理 |
| 安装清单 | `InstallPage` | 与球桌管理共用 billiard_tables 同步链路，按安装维度查看清单 |
| 管理设置 | `AdminSettingsPage` | 数据源选择（kd/xqzg）、双接口账号密码、测试连接，合并写入 `settings.json` |
| 小游戏 | `GamePage` | 摸鱼中心（小说阅读 / 2048 / 贪吃蛇 / 扫雷 / 俄罗斯方块五个内嵌 Pivot 子页）；实现于 `windows/management/moyu_page.py`：首次显示懒构建，顶部 Pivot 右侧随页展示快捷键速览（按 Pivot 实宽限宽省略），子页栈直接铺满剩余空间（不套外层 ScrollArea），切页自动暂停/恢复带钩子的游戏，关闭时经 detach_workers 钩子请求中断阅读抓取 worker |
| （隐藏）健康趋势 | `TrendPage` | 健康度趋势看板（C3）：突增预警 + 单设备趋势折线 + TOP N 排行，仅 kd 数据源可用；导航入口已注释隐藏，恢复取消注释即可 |

**图片迁移交互（DevicePage，实现于 `windows/management/device_page.py`）**：

- `总数`(pic_total) / `正常`(normal_count) / `操作`(except_count) 三列为链接色可点击单元格（`_FILE_VIEW_FIELDS`）
- 点击后右侧滑出 `FileListPanel`（QPropertyAnimation，宽 360，需 `WA_StyledBackground` 才不透明）展示 [分类, 文件名]
- 点击文件条目弹 RoundMenu 四选项（问题/精度/使用/废弃，`MIGRATE_DEST_OPTIONS`）→ `DevicePage.migrate_file` → `MigrateImageWorker` 迁移单文件 → 成功后**本地即时回显**（`_apply_local_move`：面板清单 + 表格计数就地更新、`apply_file_move` 异步落库）→ `_silent_refresh` 静默重拉对账（2026-10-04：此前只等接口全量往返，列表要 5-10s 才变、xqzg 源下因刷新固定查 kd 表而根本不刷新）

| DevicePage 关键方法 | 说明 |
|------|------|
| _on_cell_clicked(row, col) | 单元格点击 → 打开文件面板 |
| migrate_file(fname, src_cat, dest_cat) | 发起单文件迁移（成功回调带源分类 + 设备码） |
| _apply_local_move(fname, src_cat, dest_cat, device_code) | 迁移成功即时回显：面板清单 + 表格行计数 + 本地快照落库（面板已切设备时不误改，返回该设备行快照供收集） |
| apply_local_move(fname, src_cat, dest_cat) | `FileListPanel` 侧：内存快照移动 + 重绘（复用 `move_file_in_row`） |
| refresh_if_visible() | 面板按当前数据源（xqzg / kd）异步重载该设备行 |
| _silent_refresh() | 迁移后静默重拉当前数据源（服务端口径对账）；已有刷新在途时记「补一次」标记而非丢弃（整分区重拉是发起时刻的快照，丢弃会让期间迁移的条目被旧快照落回原分类） |

**模块级辅助**（`windows/management_panel.py` shim 提供）：_load_settings / _save_settings（settings.json 合并读写）、_copy_table_selection（表格选中内容复制）、FILE_FIELD_CATEGORIES（文件字段 → 中文分类）。

---

### windows.aftersale.window（AftersalePanelWindow 售后面板）

#### 类 `AftersalePanelWindow`

售后面板宿主（qfluentwidgets `FluentWindow` + 左侧导航，风格仿运维管理面板）。由主窗口 `_on_open_aftersale`（单例复用，**内置窗口**，不拉起外部进程）或运维面板入口打开，支持 `python -m windows.aftersale_panel` 独立调试。数据层 `database/aftersale_db.py`，所有 DB 读写经 `DBWorker` 后台线程，UI 零阻塞。窗口类本身负责导航装配与联动：`_on_cycle_saved`（周期设置保存 → 记录页刷新）、`open_records_for_table(table_no)`（球桌右键跳转记录页预筛选）、`_on_rank_jump_records`（Web 排行页联动入口）、`_on_nav_changed`（页面切换联动）。

**独立打包（单文件）**：`AfterSale.spec` 用 PyInstaller onefile 模式打包为 `dist/aftersale.exe`，内置全部依赖、独立分发。单文件模式下 `sys._MEIPASS` 为临时解压目录，入口文件顶部会把 `table_db` 的 DB 路径重定向到 exe 旁 `database/tables.db`（首启从 `_MEIPASS` 复制种子库），保证数据持久化；与完整版 AutoWork 的数据相互独立、互不关联。

```python
AftersalePanelWindow(parent=None)
```

**页面构成**：

| 页面 | 类 | 说明 |
|------|------|------|
| 填写录入 | `EntryPage` | 售后问题登记表单（`AftersaleForm`），提交后写库并通知记录页刷新 |
| 记录与统计 | `RecordsPage` | 筛选（周期/类型/状态/是否我们发起/是否我方问题/关键词）+ 分页 + 统计 + 编辑/删除 + 批量操作（勾选标记已解决/批量删除）+ 导出 xlsx/导入 Excel |
| 设置 | `SettingsPage` | 统计周期设置（`CycleSettingsPage`）+ 数据库设置（`MysqlSyncCard` sync_scope="aftersale"） |

**共享表单 `AftersaleForm`**（录入页与编辑弹窗复用，实现于 `windows/aftersale/form.py`）：字段与售后汇总 Excel 对齐 + 系统附加字段。球房输入防抖搜索球桌库，候选点选/唯一命中自动带出桌号/SNK/城市；发生时间步进按钮补录历史日期；「是否我们发起售后」（`is_initiative`，默认否）与「是否我方问题」（`is_our_problem`，默认是）两个判定用 `YesNoSegment` 分段开关，参与筛选与统计口径。

| AftersaleForm 方法 | 说明 |
|------|------|
| load_candidates(cands) | 填充动态候选（问题/解决人/地区），保留已输入文本 |
| set_values(rec) / collect() / validate() / clear_form() | 编辑回填 / 收集值 / 必填校验 / 清空 |

**周期筛选**（`RecordsPage`，实现于 `windows/aftersale/records/page.py`）：周期下拉选项来自 aftersale_db 的 `get_cycle_options`（库中记录实际归属周期）；当前周期仅在库中有数据时出现。切换周期后列表与统计按同一套归属规则重查，一一对应。

| RecordsPage 关键方法 | 说明 |
|------|------|
| _load_cycles_then_data() | 先异步拉周期选项填充下拉，再加载数据 |
| _on_cycles_loaded(cycle_starts) | 填充周期下拉（当前周期仅有数据时显示），默认选中当前周期否则全部周期 |
| _load() | 按当前筛选异步查询（分页 + 统计一次返回） |
| set_keyword(kw) | 球桌管理右键跳转：按桌号预筛选，周期放宽为全部 |

**弹窗**：`EditRecordDialog`（MessageBoxBase）编辑记录（复用共享表单）；`ImportPreviewDialog`（QDialog，实现于 `windows/aftersale/dialogs.py`）导入预览：字段要求与缺列警告 + 前 20 行只读效果 + 将写入、跳过、错误计数 + 确认导入。构造函数 `ImportPreviewDialog(excel_headers, rows, parent=None, skipped=0, errors=0)`，拒绝预览不写库且不新增确认层。下拉组件统一 qfluentwidgets：`ComboBox`（周期/非可编辑筛选）、`EditableComboBox`（类型等可编辑下拉）、`YesNoSegment`（是/否判定）、`ZhDatePicker`（日期）。

**异步任务反馈（记录页工具栏）**：导入、导出、统计按钮右侧各有一个 `TaskFeedback`（`windows/aftersale/records/task_feedback.py`），空闲隐藏，运行时显示任务名及确定进度，取消请求后显示「取消中…」并锁住取消入口，最终保留结果条数或「已取消」。取消只代表请求已发出，按钮等后台确认终态后恢复；不可中断的保存、提交或图表渲染返回后若已提交则成功优先，若尚未落盘则丢弃。

- **导出**：后台按当前筛选写出 xlsx，进度紧邻按钮；成功时 InfoBar 保留「打开所在文件夹」动作（优先在资源管理器选中文件，文件已移走则退到父目录），动作闭包捕获本次导出路径。查询未回落时直接忽略点击；当前结果 0 条在选路径前拦截并提示（有筛选给「清除筛选」动作），不生成/不覆盖旧文件；竞态下后端返回 0 条提示「文件仅含表头」；失败保留异常原文、按钮 tooltip 常驻原因并给「重试导出」动作。`TaskFeedback.finish(text, kind=...)` 仅按语义给终态文字着色（默认 neutral）。
- **导入**：解析阶段显示扫描进度，预览展示将写入、跳过、错误计数；用户确认后进入独立提交阶段并汇报写入进度，解析取消不弹预览，提交前取消不写库。
- **统计**：`StatsOpener` 数据加载阶段显示「统计中…」，数据就绪后显示「生成图表… N 条」；取消加载不会导入 pygwalker 或启动浏览器，取消生成在其返回后丢弃 HTML 且不打开浏览器。

**周期设置 `CycleSettingsPage`**：统计周期模式单选（周二起默认/自然周/自定义起始日+天数），保存写 settings.json 并 `saved` 信号通知记录页刷新周期下拉与统计。

---

### windows.run_video.window（LedgerPanelWindow 跑视频面板）

#### 类 `LedgerPanelWindow`

跑视频有两套宿主（2026-12-28 重构对齐现状）：

- **主链路宿主**：`main_window/hub_pages.py` 的 `LedgerHub(PivotPage)`（两页 Pivot：「填写录入」「记录与统计」；内部已连 `entry_page.saved -> records_page.refresh_async`）。主窗口侧边「跑视频」按钮与 `Ctrl+1` 经 `_on_open_ledger` 切到该 Hub 并调 `open_entry_with_context(ctx)` 预填会话；「弹出面板」走通用 `HubPopoutWindow`（左侧两键子导航），内部同样新建 `LedgerHub` 实例。设置项在统一设置页 `SettingsHubPage._group_ledger`（默认署名、记住上次日期、自动刷新）与 `_group_perf`（跑视频表格平滑滚动）。
- **历史独立窗口宿主（保留导出兼容）**：`LedgerPanelWindow`（qfluentwidgets `FluentWindow` + 左侧三页导航，含独立 `SettingsPage`），主链路不再打开它；支持 `python windows/ledger_panel.py` 独立调试。窗口公开方法 `open_entry_with_context(ctx)`：切到填写录入页并预填会话上下文（非空字段覆盖、空值不清手输、不强制改当前分类）。数据层 `database/ledger_db.py`，DB 后台读写统一经 `workers.db_worker.DBWorker` 后台线程（`AftersaleDBWorker` 仅为旧路径兼容别名）。

```python
LedgerPanelWindow(parent=None)
```

**页面构成**：

| 页面 | 类 | 说明 |
|------|------|------|
| 填写录入 | `EntryPage` | 共享表单 `LedgerForm`（控件定宽靠左，窄屏按 3/2/1 列换位防裁切），提交后写库发 `saved` 通知记录页静默刷新；进度与提交按钮固定在滚动区外 |
| 记录与统计 | `RecordsPage` | 指标卡（选中态品牌边框+淡底）+ 日期/分类/类别/署名/复现筛选 + 分页 + 列显隐 + 编辑/删除 + 「统计 ▾」（署名统计 / 统计图表）+ 导出 |
| 设置（仅独立窗口） | `SettingsPage` | 默认署名 + 自动刷新 + 性能开关 + 数据库设置（`MysqlSyncCard` `sync_scope="run_video"`）；信号 `table_smooth_changed(bool)`、`auto_refresh_changed()` 不变 |

**共享表单 `LedgerForm`**（实现于 `windows/run_video/form.py`）：分类（问题/未复现/精度/使用）→ 类别 → 球房 → 视频名 → 帧数 → 日期 → 描述/备注 → 复现 → 新程序 → 署名。分类必填，切换联动类别候选（模板预置 + 库中历史自由输入）；类别为可编辑下拉（`EditableComboBox`，支持手输新类别）。布局与售后录入一致：卡片通栏、内部控件固定 `UI_V2["size"]` token 宽并靠左排，右侧余量由栅格末尾未占用列 `stretch=1` 吸收不拉伸控件——分类/类别/球房/视频名/描述/备注宽 `field_wide`(320)，帧数宽 `field_narrow`(140)，署名宽 `field_mid`(160)；复现/新程序 `YesNoSegment` 保持自然紧凑宽不拉伸；日期为视频日期（`ZhDatePicker` 宽 `date` 240、高 `control` 32 锁高，默认当天/记住上次日期，带 32×32 `CARE_LEFT_SOLID`/`CARE_RIGHT_SOLID` 前后步进按钮）；描述与备注等高 `textarea`(64) 定宽并排。表单宽度 ≥1048 排 3 列、≥704 排 2 列、否则 1 列（编辑弹窗内宽 840 落 2 列），行内错误提示放在固定 16px 槽位内，显隐不引起下方字段位移。

| LedgerForm 方法 | 说明 |
|------|------|
| prefill(ctx) | 按主界面会话上下文预填非空的球房/视频名/帧数/署名（空值不抹手输内容），不强制修改当前分类 |
| detach_workers() | 中断并摘除类别候选 worker 信号（内部委托 `KindCandidateLoader`，弱引用回调防销毁后 RuntimeError） |
| set_values(rec) / collect() / validate(show_errors=True) / clear_form() | 编辑回填 / 收集值 / 必填校验（show_errors=False 时静默校验不显示红框，供必填进度用）/ 清空 |
| _on_category_changed(category) | 分类切换：类别候选异步联动 + 重建补全器 |

**记录与统计**（实现于 `windows/run_video/records/`，按职责拆为 ≤300 行模块：`page.py` 容器装配/呈现/动作分发、`controller.py` 异步编排、`query_flow.py` 加载/分页/四态/自动刷新、`filter_bar.py` 工具栏构建与筛选逻辑、`column_menu.py` + `column_visibility.py` 列显隐、`view_parts.py` 指标卡/页脚/四态面板、`query_state.py` 纯函数（仅 stdlib `calendar`/`datetime`，含 `row_tooltip`）、`table_adapter.py` 呈现描述、`dialogs.py` 弹窗）：

- **指标卡**：总记录（点击一键清全部筛选：日期回「全部」、基准日归今天、其余回空值，合并为一次查询）与四分类卡（点击切换/恢复分类筛选），随日期范围联动计数；分类计数 SQL 与列表一致过滤 `deleted = 0`（软删墓碑不计入卡片）。
- **筛选**：日期模式「全部/今天/近7天/近30天/本月/自定义」（默认「今天」，基准日步进，仅「自定义」原位显示结束日历 `_date_to` 并调 `refreshHeight()`），起止倒置自动交换；类别 `EditableComboBox` 下拉选中立即查一次（`currentIndexChanged`）、手输 300ms 防抖查一次（`textEdited`），不重复查询；切分类先把类别归位「全部类别」防止旧类别跨分类必空；整页清空筛选统一由 `_apply_filter_preset` 一次触发。
- **表格**：13 列（填写时间、分类、类别、球房、视频名、帧数、描述、日期 `occurred_at`、复现、新程序、备注、署名、操作），默认 13 列全显；行高 32、交替底色；分类纯字色加粗（DemiBold 600）不铺底，复现/新程序「是」分别用 success/info 语义色加粗，帧数右对齐；描述列 Stretch、操作列固定宽；非操作单元格挂恒定全字段 `row_tooltip`（隐藏列的值也能在悬停中看到）；操作列「编辑 / 删除」走 `install_ops_links` 委托自绘，行右键菜单「编辑 / 删除」已接线（动画走 `motion.menu_ani_type`，表头右键留给列菜单）。
- **设置表格显示列（售后同款）**：页脚眼睛图标按钮 `_btn_columns`（点击向上弹）与表头右键两个入口，菜单 `_ColumnSettingsMenu`（`CheckableMenu` 连续勾选不关、最后 1 列防呆禁用、「显示全部列 / 恢复默认显示」可用态与点击后关闭、键盘 Enter/Space、安全区夹取、动画 `NONE` 精确落位）；按钮 tooltip 动态显示「当前隐藏 N 列 / 当前全部显示」。持久化独立键 `ledger_hidden_table_columns`（misc 域），与售后互不影响。
- **四态与错误兜底**：查询走 `QStackedWidget`（表格 + `RecordsStatePanel`）配合 `TableSkeleton`（150ms 延迟、仅空表显示、不盖旧数据）：加载态骨架 +「刷新」按钮禁用（空表页脚显示「正在查询…」，按钮恒为「刷新」不改文案避免挤推相邻按钮），空态分「未找到匹配记录」（清除筛选 / 查看全部记录）与「暂无跑视频记录」（填写录入跳转），错误态原位显示错误说明 +「重试」且页脚显示「加载失败」（手动刷新失败额外保留 InfoBar；有旧数据行时始终保留旧表）；导出、署名统计、pygwalker 图表在 controller（`once=True` 在途守卫）与按钮（只切禁用防重不改文案，进行中说明写页脚 `_lbl_task`）双层防重，后台运行时不遮挡表格浏览。

**弹窗**：`EditLedgerDialog(record, parent=None, continuous=False, on_saved=None)`（`MessageBoxBase`，复用 `LedgerForm`；编辑模式只回传 `collected` 由页面 `controller.update_record` 落库，连续新增 `validate()` 恒 False 由 `_on_yes` 异步落库、保存并继续不关窗；`detach_workers()` 关窗清理）；`SignerStatsDialog(stats, parent=None)`（数字右对齐，空数据显示「暂无署名统计数据」不塞假空行，单个「关闭」按钮）。

---

### windows.worklog（WorkLogHub 工作留痕面板）

设计稿 `design/worklog_hub_v1.html` 的 1:1 实现，主窗口左侧导航「工作留痕」的 Hub 页（objectName=`worklogHub`）。文件分工：`hub.py` 容器 / `records·timeline·mindmap·stats·members·pomodoro` 六个页签包 / `common.py` 共享词汇与外壳控件 / `controller.py` 异步编排 / `delegate.py` 表格自绘委托 / `dialogs.py` 录入与模板弹窗 / `recycle.py` 记录回收站弹窗；思维导图页拆为 `mindmap/page.py`（页面与交互编排）、`mindmap/items.py`（节点/连线/关联线图元）、`mindmap/view.py`（画布视图与缩放控件）、`mindmap/history.py`（撤销栈）。

#### 类 `WorkLogHub`（`windows/worklog/hub.py`）

`PivotPage` 子类。两点与其他 Hub 不同：页头（标题 24px/700 + 副标题 13px + 弹出按钮）画在 Hub 层由六个页签共享；Pivot 项不带图标（稿 299-303 是纯文本），图标只给弹出窗口的左侧子导航（`main_window.open_hub_popout` 的 `nav_icons`，六键须与页签文本逐字一致）。

| 成员 | 说明 |
|------|------|
| `records_page` / `timeline_page` / `mindmap_page` / `stats_page` / `members_page` / `pomodoro_page` | 六个页签实例，注册顺序即页签顺序（记录量化、时间轴、思维导图、统计汇总、成员与分类、番茄钟） |
| `_on_locate(rec)` | 时间轴点条目 → 先 `switchTo(records_page)` 再 `locate_record(rec)`，顺序不能反；目标被筛选挡住时记录页先清筛选再定位 |
| `_on_options_changed()` | 成员/分类/周目标被页签5 改动后广播：逐个调用各页签的 `on_options_changed` 钩子重拉候选 |
| `_on_data_changed(source)` | 某页签写入记录（记录页增删改、导图编辑、番茄钟写入）后刷新其余已加载页签，避免切过去看到旧数据 |

#### 类 `WorklogController`（`windows/worklog/controller.py`）

六个页签所有 QThread 的归属地：页面不 new QThread，也不直接持 worker。每族查询只保留一个 worker，新查询先 `requestInterruption` 旧的再起新的；结果一律带 `seq` 代数，由页面丢弃过期帧。

| 方法 | 说明 |
|------|------|
| `query_records(seq, **filters)` / `query_groups(seq, **filters)` / `query_totals(seq, **filters)` | 三族并发（记录表 / 分组带 / 汇总卡），凑齐同一 seq 才填表 |
| `query_stacked(seq, date_from, date_to, member_id=0)` / `query_categories(...)` / `query_member_summary(seq, date_from, date_to)` | 统计页柱图 / 环图 / 汇总表 |
| `query_goal_totals(seq, date_from, date_to)` | 统计页周目标进度，按当前自然周取全员总工时 |
| `query_deleted(seq, keyword='')` | 回收站弹窗的已删记录查询 |
| `fetch_options()` | 一趟取齐成员、分类、历史项目名、常用模板、周目标与分类引用数（已有在跑则返回 False） |
| `mutate(tag, func, *args)` | 单条写操作；`tag` 告诉页面是哪一种写，据此决定提示与刷新 |
| `export_xlsx(path, date_from, date_to, member_id)` / `build_report(date_from, date_to, member_id, title)` | 已有同类任务在跑返回 False（同一文件并发写会互相截断） |
| `stop_all()` / `is_running(*attrs)` | 扫 `*_worker` 后缀请求中断（只 interrupt 不 wait） |

信号：`rows_ready/groups_ready/totals_ready/stacked_ready/cats_ready/summary_ready/deleted_ready/goal_ready`（均 `(payload, seq)`）、`load_failed(str, seq)`、`options_ready/options_failed`、`mutation_done(tag, payload)`/`mutation_failed(tag, msg)`、`export_done/export_failed`、`report_ready/report_failed`。

#### 页签要点

- **记录量化** `records/page.py`：稿 308-410。汇总四卡 + 周目标进度条 + 流式工具栏 + 按天分组表；分组带、头像、标签胶囊、迷你进度条、操作链接全部由 `delegate.py` 自绘（不用 cellWidget）。取数口径：前三张「今日*」卡取锚点日聚合，「本周人均工时」与整张表取锚点日所在自然周。操作列含编辑、复制为新记录、删除；工具栏含回收站入口；`data_changed` 信号通知 Hub 刷新其余页签；F5 刷新、Ctrl+C 复制表格选区。
- **时间轴** `timeline/page.py`：稿 412-455。`QScrollArea + QWidget` 条目卡，竖线与圆点在 `_TimelineBody` 一层自绘；按天/按成员两轴共用页签1 的 `query_records`，小节汇总数字在 Python 侧聚合明细，不再加一族 SQL。点条目经 Hub 转到页签1 定位；重建小节时旧卡片先摘除父子关系再延迟销毁，避免旧卡片残留命中。
- **思维导图** `mindmap/page.py` + `items.py` + `view.py` + `history.py`：稿 459-518 的自绘三级导图升级为可交互画布（节点与连线均为 QGraphicsObject 自绘）。节点：`_RootNode`/`_GroupNode`/`_LeafNode`（选中环、搜索匹配虚线环、悬停操作按钮、tooltip）、`_LinkItem`（层级贝塞尔连线，拖动时实时改终点并高亮）、`_RelationItem`（记录间虚线关联，不计入层级连线数量）。页面能力：单击选中/Ctrl 多选/Shift 区间/Shift 拖空白橡皮筋框选/Ctrl+A 全选/Esc 清空；工具栏与空白双击「新增记录」弹窗（按当前周期内日期预填）；分组或根节点 `+` 按钮、Enter/Tab 打开的快捷内联新增（按分组轴预填字段，占位图元类名 `_DraftLeafNode`）；F2/双击/悬浮编辑按钮的内联重命名（Enter/Tab/失焦提交、Esc 取消、空标题拒绝，成功就地更新不重建场景）；悬浮删除、Delete 键、右键菜单软删除与批量删除；拖拽叶子到另一分组按当前轴改写下属字段且连线跟随；多选两叶子建立/取消关联线；Ctrl+Z / Ctrl+Y 撤销重做（新增、删除、重命名、移动、关联线，栈深 50，异步成功才移指针，切轴/切周期清栈）；方向键在根/分组/叶子间导航；搜索框防抖匹配并在回车时自动展开折叠分组定位；右键菜单（叶子/分组/根/空白，含复制为新记录与复制大纲）、导出 PNG。视图：`_MindView` 支持 Ctrl+滚轮以光标为锚缩放（0.15~2.5）、Ctrl+0 适应画布/Ctrl+1 复位 100%、中键或空白左键拖拽平移、Shift+滚轮横向滚动、背景点阵按缩放缓存贴图、`_CanvasBox` 自适应高度且右下角悬浮缩放条（缩小/百分比复位/放大/适应画布）。节点上限仍按 1+组+叶 ≤ 500，超过清空场景提示缩小周期。
- **统计汇总** `stats/page.py`：稿 522-595。`SegmentedWidget` 按日/按周/按月（窗口分别取近 7 天逐日、近 4 周逐周、近 6 月逐月），四卡 + 本周目标进度条 + QPainter 自绘堆叠柱（切片色 = 成员语义色，与页签1 头像、页签3 分支同一套 `member_color`）与分类环图 + 成员汇总表（末列「复制日报/复制周报」走 `LINKS_ROLE`）。切换即重查，不靠 `showEvent`；周目标进度由独立 `query_goal_totals` 查询驱动。
- **成员与分类** `members/page.py`：稿 598-628。成员表（新增/改名/停用，界面拦截重名，新成员默认排到末尾）+ 分类标签流（新增/改名/停用/删除未引用自定义分类；胶囊带右键管理提示）+ 周目标设置卡（0~168 小时）；改动经 `changed` 信号由 Hub 广播给其余页签。
- **番茄钟** `pomodoro/page.py`：新增页签。`PomodoroEngine` 纯状态机（`pomodoro/engine.py`，可注入时钟）驱动专注/短休息/长休息循环，盘面自绘圆环，支持开始暂停、重置、跳过、时长与轮数设置、自动开始下一阶段；专注完成累计当日统计（存 `config/misc.json` 的 `worklog_pomodoro_stats`），勾选「完成后自动写入留痕记录」且成员与任务内容齐全时经 `mutate` 异步插入一条记录（工时 = 专注分钟/60）。阶段结束勾选「发送 Windows 系统通知」时经 `core.system_notify.notify_system` 发系统托盘气泡（标题/任务名/下一阶段时长），点击通知切回主窗口；系统通知不可用或关闭开关时退回任务栏闪烁；`reset_cycle` 同时复位当前阶段总时长。切页不停止计时，Hub 关闭时由 `detach_workers` 停止。

#### 共享层

| 名称 | 说明 |
|------|------|
| `common.py` | 分类/状态/成员配色、日期口径（`iso/parse_iso/weekday_zh/day_label/fmt_hours/week_scope_zh`）、`apply_dialog_surface`（原生弹窗按主题铺底色）、页签外壳控件（`WorklogPage/CardBox/IconBlock/SummaryCard/WeekGoalBar/TagPill/AvatarDot/ColorLabel/DateBox/RateRing/FlowToolbar/FlowSpacer/Hairline`）。顶层不 import qfluentwidgets，分类/日期词汇可在无 qfw 的解释器上单测 |
| `delegate.py` | `install_worklog_delegate(table, handler, step_handler=None)` 与自绘角色 `ROLE_GROUP/ROLE_AVATAR/ROLE_TAG/ROLE_BAR`（在 `core.lean_table_delegate` + `core.ops_link_delegate` 之上加四类绘制） |
| `dialogs.py` | `EditWorklogDialog(record=None, continuous=False, on_saved=None, members/categories/projects/templates=None)`：新增/编辑一条记录；新建只列启用候选、编辑保留停用项；顶部常用模板可保存/应用/删除；`continuous=True` 保存后留窗等下一条；保存结果经窗口信号回主线程；保存中拒绝关闭；高度取 `max(S 档, sizeHint)` |
| `recycle.py` | `RecycleBinDialog`：已删记录列表、搜索、恢复、彻底删除与清空回收站；恢复成功后发 `changed` 通知记录页刷新 |
| `mindmap/history.py` | `HistoryEntry(label, undo, redo, meta)` 与 `HistoryStack(limit=50)`：`push/peek_undo/peek_redo/commit_undo/commit_redo/clear`，异步操作先 peek 成功后再 commit，失败保留条目 |
| `mindmap/items.py` | 几何常量（`_ROOT_X` 等）、`_RootNode/_GroupNode/_LeafNode/_LinkItem/_RelationItem`、字体/图标/主题缓存；节点信号 `clicked/doubleClicked/actionRequested/dragStarted/dragMoved/dragEnded/hoverChanged` |
| `mindmap/view.py` | `_MindView(QGraphicsView)`：`reset/set_zoom/zoom_in/zoom_out/reset_zoom/fit_to_view/ensure_scene_contains/node_at_scene/group_at_scene`，信号 `zoomChanged/blankClicked/blankDoubleClicked/rubberBandSelected/contextMenuRequested/keyCommand`；`_CanvasBox` 右下角缩放控件 |

---


### windows.mysql_sync_card（MysqlSyncCard MySQL 连接配置卡片）

#### 类 `MysqlSyncCard`

可复用 MySQL 连接配置卡片（运维面板 / 售后面板 / 跑视频面板共用）。连接表单 + 启用开关 + 测试连接/保存按钮。自动同步与「立即同步」已随镜像推送机制 B 下线，启用开关只控制直连路由；配置读写 DPAPI 加密落盘，以磁盘最新内容为 base 合并写（防双缓存覆盖）。

```python
MysqlSyncCard(parent=None, sync_scope="ops")
```

- `sync_scope="ops"`：运维业务数据，卡片标题「服务器SQL 同步」
- `sync_scope="aftersale"`：售后记录，卡片标题「数据库设置」
- `sync_scope="ledger"`：跑视频记录，卡片标题「数据库设置」（仅影响说明文案，开关与连接配置共用）

`enabled` 开启后 MySQL 完全替代本地 SQLite（`backend.py` / `table_db._get_conn()` 直连路由），关闭回到本地 SQLite；MySQL 不可用时自动降级本地，恢复后 `merge_back` 自动合并兜底增量。

| 方法 | 说明 |
|------|------|
| `load()` | 从 settings.json 加载当前配置填充表单 |
| `_on_test()` / `_on_save()` | 异步测试连接 / 合并写配置即时生效（启用时 backend 各线程下次取连接即走 MySQL） |

---

### windows.remote_session.forensic_report（SSH 故障取证包）

SSH 连接失败时一键生成诊断取证包（模块级函数 + `ForensicWorker` 后台线程）。
支持两种模式：**常规诊断取证**（`FORENSIC_COMMANDS`，现状巡检）与
**死机/异常停止取证**（`CRASH_FORENSIC_COMMANDS`，2026-10-29 D3：面向设备
刚被重启的死机场景，采集启动/关机历史、上次 boot 日志戛然而止、非正常
关机脏标记、OOM/MCE/内核死锁/进程崩溃/文件系统错误、pstore 残留、lockup
开关，全部只读、命令级超时、自带 journalctl→syslog 降级链）。

| 函数 | 签名 | 说明 |
|------|------|------|
| `get_forensic_dir()` | `() -> str` | 取证报告目录 `{app_dir}/logs/forensic`（自动创建 + 闭环清理：保留 90 天且不超 200 个） |
| `get_forensic_commands(crash_mode=False)` | `(bool) -> tuple` | 按模式返回命令组（常规 2 元组 / 死机 3 元组带超时） |
| `lookup_table_info(snk, host)` | `(str, str) -> dict` | 从 billiard_tables 反查球桌信息（匹配优先级：snk_code 精确 → remark 含 snk → remark 含 host） |
| `lookup_kd_status(table_id, snk)` | `(str, str) -> dict` | 查 kd_status 最新分区关键字段（优先 table_id TRIM 匹配，再按 snk 当 device_code） |
| `read_session_tail(path, n=SESSION_TAIL_LINES)` | `(str, int) -> str` | 读会话日志最近 n 行 |
| `collect_conn_log(host, limit=CONN_LOG_ENTRIES)` | `(str, int) -> str` | 从连接日志及归档中提取该 host 最近记录（时间正序） |
| `build_ai_evidence(cmd_results, extra="")` | `(list, str) -> str` | 拼装送 AI 的取证证据（仅成功命令输出，单条/总量截断；extra 追加规则引擎结论） |
| `analyze_with_ai(evidence, system_prompt="")` | `(str, str) -> str` | 调用所选 AI 厂商 OpenAI 兼容接口分析证据，返回 Markdown 文本（system_prompt 不传用常规诊断提示词） |
| `analyze_crash_evidence(cmd_results)` | `(list) -> dict` | 死机证据确定性分析（纯函数）：`{"timeline", "findings", "verdict", "suggestions"}`；带否定守卫（「无 OOM 记录」类降级文案不触发签名） |
| `build_forensic_report(meta, cmd_results, table_info, kd_info, session_tail, conn_log, ai_analysis="", ai_error="", ai_label="")` | `(...) -> str` | 组装常规 Markdown 报告 |
| `build_crash_forensic_report(meta, cmd_results, crash_result, table_info, kd_info, session_tail, conn_log, ai_analysis="", ai_error="", ai_label="")` | `(...) -> str` | 组装死机 Markdown 报告（时间线 + 签名表 + 初步结论 + 建议 + AI 根因分析） |

#### 类 `ForensicWorker`

后台逐条执行诊断命令组并生成报告（exec_command 独立 channel，不阻塞交互）。
`crash_mode=False`（默认）走常规组；`crash_mode=True` 走死机组（先规则引擎
`analyze_crash_evidence`，再让 AI 基于结论复核，提示词换用
`_AI_CRASH_SYSTEM_PROMPT`），报告文件名带 `crash_` 前缀落盘同目录。

```python
ForensicWorker(client, host, port, username, server_name='',
               session_log_path=None, parent=None, crash_mode=False)
```

**信号**：`progress` Signal(int, int, str)——(当前条序号, 总条数, 阶段描述)；
`report_ready` Signal(str)——报告文件路径；`failed` Signal(str)——致命错误；
`cancelled` Signal()——用户主动取消（`cancel()`，命令粒度，不生成报告）。

UI 入口：`windows/remote_session/ssh_terminal.py` 底部工具条「一键取证」
下拉按钮（主体＝常规取证，下拉箭头＝死机/异常停止取证）。

---

### windows.management.image_viewer（ImageViewerDialog 图片查看）

#### 类 `ImageViewerDialog`

设备状态图片查看卡片对话框（左右键翻页，支持分类迁移）。

```python
ImageViewerDialog(entries, index, file_path, device_code, device_page,
                  can_migrate=True, dest_options=(), btn_qss=None, parent=None)
```

- `_ImageFetchWorker`：后台下载图片字节流（静态资源无需认证头，可 cancel）
- `_image_urls(fname, src_cat)`：候选 URL 展开——分类目录优先、`pic/` 目录兜底，文件名按变体展开（原名优先，去 Django 去重后缀的原图兜底）
- 模块级 `is_image_file(fname)`：按扩展名判断是否图片文件

---

### windows.tools.port_fake（PortFakeWidget 虚假端口占用）

#### 类 `PortFakeWidget`

虚假端口占用工具（工具菜单「端口占用」）——真实 `bind + listen` 模拟服务占用，`netstat -ano` 可见 `LISTENING`。

```python
PortFakeWidget(parent=None)
```

- `_occupy()`：占用输入框端口（保持监听）；支持多端口同时占用
- `_release_all()` / `_release_one(port)`：释放端口
- `closeEvent`：页面/窗口关闭时自动释放全部端口，避免占用残留
- 随机端口范围 20000~60000（`_RANDOM_MIN` / `_RANDOM_MAX`）

---

### windows.batch_select

表格多选批量能力共用模块：底部已选计数、纯悬浮批量操作卡片（选满 2 行浮出、不占布局、不压低视口）与右键批量菜单。供球房管理、安装清单、跑视频记录页复用；售后记录页复用其底部选中提示与选中导出/复制工具函数，保留自身勾选列批量条。

| 函数 | 说明 |
|------|------|
| `selection_summary_tip(selected_count, page_row_count)` | 返回空串 / `已选 N 条` / `本页全选 N 条` |
| `write_dicts_xlsx(path, header, keys, rows, sheet_title="数据")` | 把行字典写成 Excel 文本单元格（`@` 格式，`=` 开头不当公式），返回写入行数 |
| `copy_table_rows_tsv(table, rows, skip_cols=())` | 把指定行可见非跳过列拼成 Tab 分隔文本写入剪贴板，返回行数 |
| `copy_table_selection_cells(table)` | 按表格当前选中格子复制 TSV（只读编辑态优先复制框内拖选文字），返回行数 |

类 `RowBatchController(page, table, ...)`：QObject 控制器，内部挂接表格选区信号与自身 `eventFilter`（不改动页面类 `eventFilter` 继承链）。构造参数支持 `columns`、`primary_copy`、`extra_copy`、`skip_row_keys`、`skip_export_keys`、`base_count_fn`、`count_label`、`rows_provider`、`extra_bar_factory`。常用方法：`selected_row_indices()`、`refresh_count_label(force=False)`、`sync_selection_ui()`、`after_populate()`、`copy_selected_text(kind)`、`export_selected()`、`build_batch_menu(count, extra_actions=())`、`prepare_context_menu_rows(pos)`。

### windows.stat_charts

统计图表自助分析窗口（pygwalker Graphic Walker）：售后/跑视频记录页「统计图表」按钮触发，独立窗口内拖拽式自助分析与预置图表。

#### 类 `StatsOpener`

无 UI 宿主的打开器（QObject），记录页持有实例，信号驱动窗口生命周期。

构造：`StatsOpener(builder, kind, parent=None)`。`builder` 是记录页取数回调（复用 `aftersale_db` / `ledger_db` 同口径查询），`kind` 为售后或跑视频。

| 方法 | 说明 |
|------|------|
| `open_analysis(filters=None)` | 返回是否成功启动（已有任务在跑则返回 False）。后台按当前筛选聚合 DataFrame → pygwalker HTML 渲染到独立窗口 |
| `cancel()` | 仅活动任务返回 True。加载阶段立即转入取消终态，不再导入渲染库或启动浏览器；HTML 生成阶段设置取消事件并请求中断，待 `to_html` 返回后丢弃产物、清理临时文件，不调用浏览器 |

**信号**：`finished` Signal(bool, str)——(是否成功, 描述)；旧调用方仍只依赖此信号。`phase_changed` Signal(str, int)——阶段与计数，`loading` 计数 0，`generating` 计数为参与分析行数；`cancelled` Signal()——唯一取消终态，与 `finished` 互斥。缺少 pygwalker 或生成失败也通过 `finished(False, 原因)` 收尾，不悬挂调用方状态。

> pygwalker 首次 import 在主线程执行（约 1-2s，已知权衡，后续打开走 import 缓存）；数据导出走 DataFrame（记录量大时取数受分页查询同口径约束）。

---

### windows.aftersale_panel

售后面板 **re-export shim**：原 2275 行单体文件已按页面/职责拆分为 `windows/aftersale/` 包（window / entry / records / form / dialogs / settings 等），本模块仅做向后兼容的 re-export（`AftersalePanelWindow` 实现于 windows/aftersale/window.py），`python -m windows.aftersale_panel` 独立调试入口保留。

### windows.ledger_panel

跑视频面板 **re-export shim**：功能实现于 `windows/run_video/` 包（window / entry / form / settings / records / common 等），本模块仅做 re-export（`LedgerPanelWindow` 实现于 `windows/run_video/window.py`），并保留 `python windows/ledger_panel.py` 独立调试入口。

### windows.management_panel

运维管理面板 **re-export shim**：原 4483 行单体文件已按页面/职责拆分为 `windows/management/` 包（window / table_page / device_page / health_page / admin_settings / widget_page / game_page / device_common / image_viewer / moyu_widgets 等），本模块仅 re-export（`ManagementPanelWindow` 实现于 windows/management/window.py）。

### windows.update_dialog

#### 类 `UpdateDialog`

更新对话框：新版本详情 → 下载进度 → 安装重启（`MessageBoxBase` 状态机，与 SingleVideoDialog 同模式：对话框持有 Worker，yesButton 按 phase 分发动作）。phase 状态：found（发现新版，确认下载）→ downloading（下载中，进度条 + 可取消）→ ready（下载完成，确认安装重启）→ error（失败，可返回 found 重试）。

| 方法 | 说明 |
|------|------|
| `reject()` | 取消当前动作（下载中先停 Worker 再关窗，需用户确认） |
| `closeEvent(e)` | 下载中拦截关闭（防误触丢包） |

---

### windows.record_widgets（记录表与概览卡共享组件）

球桌管理、跑视频和设备收款共用的记录表与概览卡布局。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `metric_labels(card, title, *, detail=False)` | `(card, title, *, detail=False)` | 标题和数值左对齐，第三行可放统计范围或分项。 |
| `SortableTableWidget()` | `()` | 分页排序由页面处理，表头只同步箭头，避免 Qt 单独重排当前页。；公开方法：`sortByColumn(column, order)`、`setSortIndicator(column, order)` |
| `RecordTable(...)` | `(parent, row_height=RECORD_ROW_HEIGHT, *, extended=False, copy_slot=None)` | 只读记录表。切换表头时按字段保留本窗口拖过的列宽。；公开方法：`set_columns(columns, *, expand=())`、`resizeEvent(event)` |

---

### windows.table_skeleton（表格骨架屏覆盖层）

查询在途骨架屏：数据层灰行占位：纯 QPainter 自绘、零 cellWidget——上百行的表格不能为占位增加控件开销。

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `TableSkeleton(table, delay_ms: int=150)` | `(table, delay_ms: int=150)` | 挂在表格 viewport 上的骨架覆盖层，随查询 begin/end 显隐。用法：建表后实例化一次；查询发起处 begin()，结果/错误回调处 end()。；公开方法：`begin()`、`end()`、`eventFilter(obj, event)`、`paintEvent(event)` |

---


## main_window/ 主窗口层

### main_window.pivot_page（PivotPage 兼容壳）

兼容壳（shim）：re-export 符号：`CardPage`、`PivotPage`，权威实现位于 `windows.pivot_page`。新代码请直接从权威模块导入，不要在 shim 上继续扩展；类与方法签名见对应实现模块小节。

### main_window.setting_cards（设置卡片组件兼容壳）

兼容壳（shim）：re-export 符号：`QSignalBlocker`、`QVBoxLayout`、`QWidget`、`FluentIcon`、`UI_V2`、`SubRow`、`SettingRow`、`SettingGroup`、`make_switch`、`make_combo`、`make_spinbox`、`make_button`、`make_line_edit`、`_make_path_row`、`_IconLabel`，权威实现位于 `PySide6.QtCore`、`PySide6.QtWidgets`、`qfluentwidgets`、`core.design_tokens`、`windows.setting_cards`。新代码请直接从权威模块导入，不要在 shim 上继续扩展；类与方法签名见对应实现模块小节。

本模块本地定义的包装函数（其余公开名由 import 转发）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `make_path_row(key, title, value, mode, win, desc='')` | `(key, title, value, mode, win, desc='')` | 视频目录与日志日期开关相邻，其他路径沿用通用设置行。 |

### main_window.main_window

#### 类 `MainWindow`

主窗口类，组合所有 Mixin（进程管理 / 设置 / 远程 / UI / 自动更新）：

```python
class MainWindow(SettingsMixin, ProcessMixin, RemoteMixin, UIMixin, UpdateMixin, FluentWindow)
```

内部还有 `_DbSettingsDialog`（MessageBoxBase，内嵌 `MysqlSyncCard` 的数据库设置弹窗）与 `_LogLoadWorker`（后台读日志 + 高亮匹配）两个私有类；原 `_KdStatusQueryWorker` 已迁至 `workers.kd_status_worker`。

#### 核心公开方法

| 方法 | 说明 |
|------|------|
| `switch_to_page(page)` | 统一页面路由：Hub 子页 → 切一级 Hub 再容器内切换；其余走 stackedWidget |
| `open_aftersale_records_for(table_no)` | 球桌右键「查看售后记录」→ 售后 Hub 记录页按桌号预筛选 |
| `open_payments()` | 从安装清单跳转到一级收款页，`payment_hub` 返回已加载或按需创建的 `PaymentHub` |
| `open_hub_popout(hub)` | 弹出独立面板。提供 `create_popout(parent)` 的页面可复用主窗口的数据，其他页面按类重新构建 |
| `table_page()` / `device_page()` / `health_page()` / `records_page()` | Hub 子页访问器（ManagementHub / AftersaleHub 供跨页联动刷新） |
| `on_flush_clicked()` | 刷新设备列表和程序列表 |
| `on_open_daily_clicked()` | 打开 CPP 日志文件 |
| `on_open_dir_clicked()` | 打开当前设备目录 |
| `focus_log_file(device_dir, date_str, log_fname)` | C6 反向跳转入口：切换到指定设备+日期并选中日志文件 |
| `on_id_selected(item)` / `on_video_selected(item)` | ID 列表 / 日志目录列表选中事件（加载对应目录/日志内容） |
| `on_log_selected(item)` / `on_log_double_clicked(item)` | 日志选中 / 双击（解析日志、更新 cfg.json，双击额外启动程序） |
| `_apply_startup_default_page()` | 启动时按配置 `startup_default_page` 切换默认展示界面（`_build_hub_pages` 末尾 singleShot(0) 调用；非法值回退工作台，2026-09-19） |
| `_show_info_bar(message, message_type="info", title=None, duration=2500)` | 统一 InfoBar 提示（兼容入口，内部转调 `core.utils.show_info_bar`，位置 BOTTOM_RIGHT、标题自动映射） |
| `closeEvent(event)` | 主窗口关闭清理：转调 `main_window.shutdown.shutdown_main_window(self)` 后执行父类 closeEvent；释放 Hub worker、弹出面板、远程会话、三端进程与各类 worker |

> 进程管理方法（启动/结束/三端）见 [ProcessMixin](#main_windowprocess_mixin)，设置方法见 [SettingsMixin](#main_windowsettings_mixin)，UI/主题方法见 [UiMixin](#main_windowui_mixin)，远程方法见 RemoteMixin，更新方法见 [UpdateMixin](#main_windowupdate_mixin)——各自实现于对应 Mixin 模块。

---

### main_window.shutdown

主窗口关闭清理（B4）。从 `main_window/main_window.py` 的 `closeEvent` 下沉，按原顺序释放：

- Hub 子页 `detach_workers`、`_hub_popouts` 弹窗、`_table_panel`
- 远程会话中心 shutdown 方法、host._save_remote_sessions 方法（必须先于远程窗口 close）
- 运行中的 SnookerTracking / 三端 QProcess
- `_tcp_worker`、`_log_worker`、NewLog/单杆 worker、`_decode_process`
- `_upload_collect_workers` 短等待并清空

| 函数 | 签名 | 说明 |
|------|------|------|
| `shutdown_main_window(host)` | `(object) -> None` | 执行关闭前资源清理；不调用父类 closeEvent，Qt 事件链仍由 MainWindow 负责 |

---

### main_window.settings_mixin

#### 类 `SettingsMixin`

配置管理（配置门面读写、路径加载、快捷键）。

| 方法 | 说明 |
|------|------|
| `_load_settings()` | 返回内存缓存的配置 dict |
| `_save_settings(data: dict)` | 合并写入 settings.json |
| `_reload_settings_cache()` | 从磁盘重新加载到缓存 |
| `_load_paths()` | 加载路径配置到实例属性 |
| `_restore_exe_selection()` | 恢复上次选择的程序 |
| `_init_shortcuts()` | 绑定全局快捷键 |
| `_get_shortcut_settings()` | 获取快捷键配置 dict |

**默认快捷键**：

| 功能 | 默认键 | 配置键 |
|------|--------|--------|
| 刷新 | F5 | `shortcut_flush` |
| 播放/结束 | Space | `shortcut_start` |
| 打开目录 | Ctrl+O | `shortcut_open_dir` |
| 暂停/恢复 | P | `shortcut_pause` |
| 聚焦帧数框 | Ctrl+G | `shortcut_focus_frame` |
| 启动三端 | Ctrl+T | `shortcut_start_three` |
| 查看CPP日志 | Ctrl+L | `shortcut_open_daily` |
| 打开配置 | Ctrl+, | `shortcut_open_config` |
| P2P面板 | F9 | `shortcut_p2p_panel` |
| 跑视频页 | Ctrl+1 | `shortcut_ledger_panel` |
| 售后页 | Ctrl+2 | `shortcut_aftersale_panel` |
| 运维管理页 | Ctrl+3 | `shortcut_table_panel` |

---

### main_window.process_mixin

#### 类 `ProcessMixin`

进程管理（QProcess、三端启动、分辨率切换、暂停/恢复）。

| 方法 | 说明 |
|------|------|
| `on_start_clicked()` | 启动识别程序（含 detect.json 解码前置） |
| `on_end_clicked()` | 强制终止运行中程序 |
| `on_start_three_clicked()` | 切换三端启动/关闭 |
| `_start_three_programs()` | 依次启动识别端/后端/前端（间隔3秒） |
| `_stop_three_programs()` | 关闭三端并恢复分辨率 |
| `_capture_current_resolution()` | 捕获当前显示模式 |
| `_restore_resolution(mode)` | 恢复显示模式 |
| `_on_pause_clicked()` | 挂起/恢复进程（NtSuspendProcess） |

---

### windows.remote_session.remote_mixin

#### 类 `RemoteMixin`

远程连接管理（P2P 面板、XTCP/TCP 双模式、frpc 管理、窗口启动；实现于 `windows/remote_session/remote_mixin.py`）。

| 方法 | 说明 |
|------|------|
| `_init_p2p_panel()` | 初始化远程面板 |
| `_on_p2p_toggled(checked)` | 切换远程面板显隐 |
| `_on_p2p_add()` | 添加 visitor / TCP 服务器 |
| `_on_p2p_delete()` | 删除 visitor / TCP 服务器 |
| `_on_p2p_connect()` | 建立连接（XTCP: 启动 frpc → TCP: 直连） |
| `_on_p2p_disconnect()` | 断开连接（停止 frpc） |
| `_on_sftp_btn_clicked()` | 打开 SFTP 文件管理窗口 |
| `_on_ssh_terminal_btn_clicked()` | 打开 SSH 终端窗口 |
| `_on_rdp_btn_clicked()` | 打开远程桌面窗口 |

#### 类 `TablePickerMenu` / `TablePickerComboBox`

球桌库选择组件（连接视图 XTCP 模式球桌搜索联动用）：`TablePickerComboBox(EditableComboBox)` 输入防抖搜球桌库 + 候选带出 serverName；`TablePickerMenu(CompleterMenu)` 球桌候选弹层（已展示时原位刷新，不重跑淡入动画）。

---

### main_window.ui_mixin

#### 类 `UIMixin`

UI 辅助（状态栏、菜单栏 Action、右键菜单、主题切换、布局切换）。`AboutDialog` / `VisibleAcrylicMenu` / `_ShortcutKeyEdit` / `NewLogDialog` 已迁至 `main_window.ui` 包；本模块仍 re-export 这些名字，旧的 `from main_window.ui_mixin import AboutDialog` 写法继续可用。

2026-11-30 起 `UIMixin` 是六个子 mixin 的组合：`StatusBarMixin` / `ContextMenuMixin` / `MenuBarMixin` / `SettingsDialogsMixin` / `NavigationMixin` / `AppearanceMixin`，定义在对应 `main_window/ui/` 模块的末尾。本类只留主题判定四个 staticmethod（`_parse_theme_color` / `_get_theme_mode` / `_system_is_dark` / `_effective_is_dark`）与 `_release_worker_safe`。下表的入口名全部不变，MainWindow 上照常 `self._xxx` 调用，顶层 mixin 顺序不动。

| 方法 | 说明 |
|------|------|
| `_init_statusbar()` | 初始化底部状态栏 |
| `_init_context_menus()` | 初始化右键菜单 |
| `_init_menubar()` | 初始化设置页复用的主题/布局 Action 与菜单栏对象（2026-09-06 起菜单栏不再插入工作台，入口统一在统一设置页/工具页） |
| `_apply_theme()` | 应用深色/浅色主题 |
| `_parse_theme_color(settings)` | [静态] 解析主题强调色：优先 `theme_color`（HEX），兼容旧 `highlight_color`（RGB 列表） |
| `_apply_theme_color()` | 从配置加载主题强调色到内存（`_apply_theme` 时应用） |
| `_on_modify_shortcuts()` | 快捷键修改对话框（实现见 `main_window.ui.settings_dialogs`） |
| `_on_theme_color()` | 弹出主题强调色选择对话框（实现见 `main_window.ui.settings_dialogs`），选色后经 `_apply_theme_color_set` 生效 |
| `_on_theme_color_reset()` | 还原默认主题强调色（实现见 `main_window.ui.settings_dialogs`），已是默认色时提示不重复执行 |
| `_apply_theme_color_set(color)` | 应用主题强调色：持久化 `theme_color` + `setThemeColor` 全局即时生效 + 日志/InfoBar（实现见 `main_window.ui.settings_dialogs`） |
| `_set_font_size_inline(val)` / `_set_font_family_inline(family)` / `_set_dpi_scale_inline(val)` | 设置页外观行的内联回调（实现见 `main_window.ui.settings_dialogs`） |
| `_apply_font_size()` / `_apply_font_family()` | 应用字号 / 字体设置 |
| `apply_dpi_scale(settings)` | [静态] 在 QApplication 创建后应用 DPI 缩放（settings 为合并配置 dict） |
| `_effective_is_dark(settings)` | [静态] 判断是否深色主题 |
| `_apply_layout()` | 应用布局模式（经典/默认） |
| `_panel_entry_popout_enabled()` | 面板入口弹出策略：读取 `panel_entry_popout`（默认 True），异常回落 True；实现见 `main_window.ui.navigation` |
| `_on_open_table_panel()` | 打开球桌管理（弹出独立面板或跳转运维页）；实现见 `main_window.ui.navigation` |
| `_on_open_aftersale()` | 打开售后面板（弹出独立面板或跳转售后页）；实现见 `main_window.ui.navigation` |
| `_on_open_conn_diag()` | 打开连接诊断单例窗口；实现见 `main_window.ui.navigation` |
| `_on_open_tool_hub(work=None)` | 工具类入口统一跳转二期独立工具页（`main_window.tool_hub`）；`work` 为工作区 objectName（single_video_work / port_fake_work / upload_list_work / newlog_work）；实现见 `main_window.ui.navigation` |

### main_window.ui（UI 资产包）

从 `main_window/ui_mixin.py` 拆出的零主窗口依赖资产；`ui_mixin` 保留同名 re-export 兼容旧导入路径。其中六个模块的末尾各定义一个同名子 mixin，由 `UIMixin` 组合（2026-11-30）。

| 模块 | 内容 |
|------|------|
| `main_window/ui/about_dialog.py` | `AboutDialog`（紧凑复用 AboutView 的关于弹窗，保留 `_links_html` / `APP_VERSION` 兼容入口）、re-export `ABOUT_LINKS` / `ABOUT_OSS_LIBS` / `GITHUB_REPO` |
| `main_window/ui/about_data.py` | 关于页/弹窗共用数据：`GITHUB_REPO` / `GPLV3_URL`、`ABOUT_LINKS`、`ABOUT_OSS_LIBS`（二元组列表）、`ABOUT_OSS_LICENSES`（许可证标识映射）、`links_html`（HTML 转义富文本） |
| `main_window/ui/about_view.py` | `AboutView`（与设置页同款 TitleLabel/CaptionLabel 头部 + SettingGroup 式外置分组标题：概要/版本/检查更新卡、许可证与 Powered by 带、链接与开放源代码库自适应多列网格卡片、`set_checking` / `show_check_result` / `version_text`）、`AboutUrlLink` / `AboutActionLink`（自身订阅主题与强调色变化，脱离 AboutView 亦可换色） |
| `main_window/ui/newlog_dialog.py` | `NewLogDialog`（视频/日志批量整理对话框：`append_line` 输出、enter_running/enter_organized/enter_uploading/enter_failed 状态机、上传字节进度 `set_upload_percent`、运行中拦截 closeEvent） |
| `main_window/ui/acrylic_menu.py` | `VisibleAcrylicMenu` / `_VisibleAcrylicView` / `_create_menu` / `_patch_acrylic_exec` / `_patch_dropdown_button` / `_exec_menu` / `_ensure_menu_fit`（增强可见度亚克力菜单与几何兜底） |
| `main_window/ui/shortcut_edit.py` | `_ShortcutKeyEdit`（Fluent 风格快捷键录入框——点击聚焦后按下目标组合键即记录，`keySequence()` 取当前序列） |
| `main_window/ui/qss_runtime.py` | `load_qss` / `apply_business_qss` / `reset_qss_compose_trees` / `enforce_toolbar_radio_height` / `enforce_toolbar_button_height`（窗口 QSS 运行时原语，调用方传显式 widget） |
| `main_window/ui/status_bar.py` | `init_statusbar` / `show_status_message` / `update_status_device/running/idle/paused/logs`（底部状态栏，host 持原属性名 `_statusbar_widget` 等；模块末尾含 `StatusBarMixin`） |
| `main_window/ui/context_menus.py` | `init_context_menus` / `build_id_list_menu` / `build_log_list_menu` / `build_video_list_menu` / `id_list_context_menu` / `log_list_context_menu` / `local_video_list_context_menu` / `add_file_to_upload` / `on_upload_collect_done`（三个列表右键菜单与上传目录收集，host 暴露 `ui` 与日志/提示回调；模块末尾含 `ContextMenuMixin`） |
| `main_window/ui/menu_actions.py` | `init_menubar`（只创建 `_menubar_widget` 空壳与 5 个跨页面 QAction：`_act_theme_auto` / `_act_theme_light` / `_act_theme_dark`、`_act_layout_classic` / `_act_layout_panel`；这 5 个属性名是 `main_window/hub_pages.py:341-342,413-415` 的直接访问契约，不可改名；模块末尾含 `MenuBarMixin`） |
| `main_window/ui/navigation.py` | `panel_entry_popout_enabled` / `open_table_panel` / `open_aftersale` / `open_conn_diag` / `open_tool_hub`（面板入口弹出策略、球桌/售后/工具页导航、连接诊断单例；host 提供 `_load_settings`、`switchTo`、`open_hub_popout` 与 `*_hub` 属性；模块末尾含 `NavigationMixin`） |
| `main_window/ui/settings_dialogs.py` | `modify_shortcuts` / `theme_color` / `theme_color_reset` / `apply_theme_color_set` / `set_font_size_inline` / `set_font_family_inline` / `set_dpi_scale_inline`（G5/G6 设置对话框与设置页内联外观回调；host 提供设置读写、日志与 InfoBar；模块末尾含 `SettingsDialogsMixin`） |
| `main_window/ui/appearance.py` | `apply_theme` / `apply_global_font` / `set_widget_font_recursive` / `apply_theme_color` / `init_system_theme_monitor` / `sync_theme_polling` / `poll_system_theme` / `on_theme_selected` / `on_layout_selected` / `apply_layout`（主题/字体/轮询/布局；host 提供设置读写与主题策略方法；模块末尾含 `AppearanceMixin`） |

---

### main_window.hub_pages（SettingsHubPage 统一设置页，原 SettingsDialog 已下线）

统一设置页（Watt Toolkit 式：左标题 + 右 SegmentedWidget 分页），收编原菜单栏全部设置 Action 与三个面板的设置项。**原 `main_window/settings_dialog.py` 已删除**（2026-09-06），日志规则迁 `core/log_rules.py`，控件组件在 `main_window/setting_cards.py`（SettingGroup 组标题 + SettingRow 逐项独立圆角卡片：图标+标题+副标题 | 右侧操作控件）。

**七个分段**（键归属）：

| 分段 | 内容 |
|------|------|
| 应用配置 | 路径 / 启动（默认启动页面 `startup_default_page`，2026-09-19）/ 日志高亮 / 配置文件（自工具页迁入） |
| 远程连接 | SSH/SFTP/FRP（为远程页预留落点） |
| 工具 | 快捷键与工具（连接诊断入口、前往工具页）+ AI 分析组（2026-09-07 自应用配置迁入） |
| 性能 | 亚克力 / 动画 / 表格平滑滚动（范围下拉 + 开关） |
| 数据库 | 数据源/双接口账号/MySQL（收集上传与手动添加已迁出） |
| 面板设置 | 售后（周期/自动刷新）+ 跑视频（署名）+ 运维（手动添加球桌记录 + 收集与上传组） |
| 外观 | 主题/字体/DPI/强调色 |

**信号**：`aftersale_cycle_saved`（周期保存 → 主窗口转发售后记录页刷新）、`aftersale_auto_refresh_changed`（自动刷新开关/间隔 → 即时启停定时器，2026-09-16）、`table_smooth_changed`（平滑开关 → 各 Hub 刷新）。

**日志高亮规则**：`log_highlight_rules` 列表 `[{name, pattern, color, notify}]`（引擎 `core/log_rules.py`），默认规则「错误」（红，通知）/「警告」（橙，静默）/「返回」「加分」「add」（旧版硬编码关键词迁移，橙，静默）；主窗口日志区实时匹配着色，`notify=True` 命中弹 InfoBar（每规则 10s 静默期）。

**NewLog 路径默认值**：`newlog_excel_dir` 默认 `~/Desktop/excel`、`newlog_out_dir` 默认 `~/Desktop`。

业务域容器页（Hub）——把原独立 FluentWindow 面板降层嵌入主窗口：

| 类 | 导航 | 说明 |
|------|------|------|
| `ManagementHub(PivotPage)` | 「运维管理」 | 六个子页：球桌管理 / 球房管理 / 安装清单 / 设备状态 / 设备健康度 / 小游戏（原「组件测试」已移至一级页「组件画廊」；设置统一在底部设置页） |
| `AftersaleHub(PivotPage)` | 「售后」 | 售后面板降层，三个子页：填写录入 / 记录与统计 / 售后排行（`RankPage`，支持带筛选跳回记录页）；设置统一迁底部设置页；支持自动刷新 |
| `LedgerHub(PivotPage)` | 「跑视频」 | 跑视频面板降层（填写录入/记录与统计） |
| `SettingsHubPage(QWidget)` | 底部「设置」 | 七分段统一设置页（见上文 SettingsHubPage 节） |
| `AboutPage(AboutView)` | 底部「关于」 | 与设置页同款头部与分组卡片样式（继承 AboutView）：「关于」标题+副标题、版本/更新卡、许可证与 Powered by 带、链接与开放源代码库网格；`on_check_update` / `set_checking` / `show_check_result` / `version_text` 契约不变 |

---

## main_window/ Hub 页面（二级界面，2026-09）

### windows.hub_widgets（Hub 页面通用控件助手）

remote_hub、video_enhance_hub 与 tool_hub 共用的控件助手，2026-11-30 从 main_window/tool_hub.py 下沉；tool_hub 按原名 re-import。

| 名字 | 说明 |
|------|------|
| `_C_SUCCESS` / `_C_DANGER` / `_C_ACCENT` / `_C_MUTED` | 语义色，QColor，供逐单元格 setForeground |
| `_term_font()` | 等宽字体，Consolas 加 Monospace 回退 |
| `style_preview(view)` | 为只读日志和抽帧预览注册浅色、深色样式，随应用主题切换 |
| `_make_terminal(parent, height=200)` | 工具页、弹窗与远程连接日志共用的只读等宽输出框，随应用主题切换。height 为 None 时垂直伸展 |
| `_make_vsplitter(parent, top, bottom)` | 上下两块之间插入可拖动分隔条 |
| `_fmt_size(n)` | 字节数转人类可读，与运维面板 common._fmt_size 同规则 |
| `_make_scroll(body, parent, hscroll=False, fit_content=False)` | 透明背景的通用滚动容器；`fit_content=True` 时给内容布局加 `SetMinimumSize` 保住最小尺寸 |
| `wrap_dialog_form_in_scroll(dlg, form, min_view_w)` | 把 `MessageBoxBase` 大表单装进纵横滚动区，遮罩跟随宿主尺寸，卡片在内容全高与可用高度之间伸缩居中，底部按钮固定可见（返回 `QScrollArea`） |
| `wrap_panel_in_scroll(panel, parent_layout, host_width)` | 给固定宽侧边面板套纵向滚动包装，显隐需同步切换返回的滚动容器 |
| `_transparent(widget)` | 工作区页面本体透明 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `FormFieldLabel(text, required=False, parent=None)` | `(text, required=False, parent=None)` | 必填标记在富文本中单独着色，信号随标签销毁自动断开。 |
| `FormSectionCard(title, parent=None)` | `(title, parent=None)` | 售后和跑视频表单共用的分组标题与内容区。 |
| `style_batch_bar(bar)` | `(bar)` | 批量栏悬浮在表格上，使用实底遮住下面的行文字。 |
| `style_candidate_list(widget)` | `(widget)` | 候选列表的背景、选中态和滚动条由 Fluent 统一换色。 |

### windows.pivot_page（Hub 基建：PivotPage / CardPage）

> 2026-11-30 起实现下沉到 windows 层：四个 windows 面板以它为基类，留在主窗口层会形成反向 import。旧路径 `main_window.pivot_page` 保留为兼容壳，导入到的是同一个类。

FluentWindow 单窗口重构后，原独立面板降层为「Pivot 二级导航 + 工作区」容器页的基建。主窗口导航顺序：**工作台 / 运维管理 / 组件画廊 / 售后 / 跑视频 / 远程 / 相机（可用时）/ 工具 / 工作留痕**，底部 **设置 / 关于**。

#### 类 `PivotPage`

Pivot 二级导航容器页基类（顶部横排 SegmentedWidget + 下方 QStackedWidget 工作区切换；实测嵌套 FluentWindow 会渲染异常，故用 Pivot 容器）。

| 方法 | 说明 |
|------|------|
| `addPage(page, text, icon)` | 注册子页面并生成 Pivot 项（objectName 同时作为 routeKey） |
| `switchTo(page)` | 容器内切换子页（与 FluentWindow.switchTo 同名兼容） |
| `pages()` | 已注册子页列表 |
| `lock_pivot_width()` | 按内容锁定切换条宽度（所有页面注册完成后调用一次） |
| `detach_workers()` | 请求停止所有子页后台线程（只 interrupt 不 wait，等待由主窗口统一做） |

#### 类 `CardPage`

卡片动作页：标题 + 说明 + 竖排动作按钮卡（远程会话/统计/设置/关于共用骨架）。

| 方法 | 说明 |
|------|------|
| `set_callbacks(callbacks)` | 绑定动作回调 |

### main_window.hub_popout（HubPopoutWindow 弹出面板窗口）

#### 类 `HubPopoutWindow`

通用「弹出面板」独立窗口（FluentWindow）：把无旧版独立窗口对应的 Hub（工具/远程）重新以独立 FluentWindow 打开，Hub 内 `self._win` 指向本窗口，故须代理宿主接口（`_show_info_bar` 等）；`videos_dir()` 代理视频目录、`closeEvent` 关闭时停后台 Worker。

### windows.setting_cards（统一设置页卡片组件）

> 2026-12-28 起实现下沉到 `windows/setting_cards.py`（供「组件画廊」与统一设置页在分层内共用）；旧路径 `main_window.setting_cards` 保留为 re-export 兼容壳（含 `_IconLabel`），导入到的是同一组类与函数。

统一设置页的卡片式设置组件（2026-09-07 重构；视觉规格对齐售后运维面板成熟卡片样式 + Watt Toolkit 内联控件）。

#### 类 `SettingGroup(CardWidget)` / `SettingRow(CardWidget)` / `SubRow(QWidget)`

- `SettingGroup`：一组设置——组标题 + 逐项独立卡片；`addRow(row)` 追加设置卡、`addWidget(w)` 嵌入整卡组件（如 AdminSettingsPage / 周期设置卡 / 署名卡）
- `SettingRow`：单张设置卡片——图标 + 标题/描述 + 右侧内联控件区；`add_stretch_hint()` 允许长描述换行拉宽
- `SubRow`：折叠卡（ExpandSettingCard）内部的轻量行（标题 + 右侧控件）

#### 模块级工厂函数

| 函数 | 说明 |
|------|------|
| `make_switch(checked, on_change, text)` | Watt 式开关：左侧带「开/关」文字的 SwitchButton |
| `make_combo(items, index, on_change, width)` | 下拉选择：items=[(文本, data)]，on_change(data) |
| `make_spinbox(value, lo, hi, suffix, on_change, width)` | 内联数字调节（字号等）：先 setValue 再 connect，回显不误触发 |
| `make_button(text, on_click, icon, width, primary)` | 普通/主按钮 |
| `make_line_edit(value, on_change, placeholder, width, password)` | 内联文本/密码输入（弹窗配置域迁入统一设置页） |
| `make_path_row(key, title, value, mode, win, desc)` | 路径配置卡片行：LineEdit + 浏览按钮，编辑即存（config/paths.json） |

### windows.component_gallery（一级页「组件画廊」包）

组件展示中心，由原「运维管理」下的「组件测试」独立升级而来。与 `运维管理`、`售后` 等同级挂在主窗口左侧一级导航 `managementHub` 之后，routeKey / objectName 为 `componentGalleryHub`，图标 `FluentIcon.PALETTE`，走 `_LazyHubContainer` 懒构建。原 `windows/management/widget_page.py` 中的 `TestPage` 保留兼容导出与 `tools/perf/perf_management_panel.py` 基准复用，不再挂在任何导航入口下；新画廊仅按需延迟复用其中的媒体播放器弹窗 `_MediaPlayerDialog`。整个包位于 `windows/` 层，只依赖 `core` 与 `windows`，由 `main_window` 层引用（不反向 import `main_window`）。

- 包路径：`windows/component_gallery/`（`hub.py` 为 `ComponentGalleryHub(PivotPage)`；`cards.py` 通用卡片与 `CatalogTab`；`qfw_catalog.py` / `custom_catalog.py` 目录；`styles_tab.py` 令牌页）。主窗口懒工厂经 `from windows.component_gallery import ComponentGalleryHub` 导入。
- 四个二级子页（`_LazyTab` 首次 `showEvent` 才构建内部内容）：样式与令牌（`tokens_page` / `galleryTokensPage`）、图标库（`icon_page` / `galleryIconsPage`）、qfw 组件（`qfw_page` / `galleryQfwPage`）、自定义控件（`custom_page` / `galleryCustomPage`）。
- 页面入口：左侧导航 `addSubInterface(container, FluentIcon.PALETTE, "组件画廊")`；`MainWindow.component_gallery_hub` 属性；`main_window.ui.navigation.open_component_gallery(host)` / `NavigationMixin._on_open_component_gallery`；设置 → 应用配置 → 启动 →「默认启动页面」`componentGalleryHub`；右上角「弹出面板」经 `HubPopoutWindow` 打开。
- 弹出面板约束：`MainWindow.open_hub_popout` 中 `title["componentGalleryHub"] = "组件画廊"`，`nav_icons["componentGalleryHub"]` 键集必须与四个 `addPage` 文本严格一致（`test_p1_interactions.py` 与 `test_component_gallery.py` 守卫）。
- 隔离约定：SettingCard 演示断开内部 `qconfig.set` 持久化链路或置 `configItem=None`，保证点击切换零磁盘写入；表格、骨架屏与任务反馈演示只用内存数据与页面自父化的 `QTimer`，不触网络与业务库。

| 内部主要类 / 函数（包内模块） | 说明 |
|------|------|
| `ComponentGalleryHub`（hub.py） | Pivot 容器：`tokens_page` / `icon_page` / `qfw_page` / `custom_page` 四个 `LazyTab` 子页 |
| `ComponentCard` / `CatalogTab`（cards.py） | 统一展示卡（名称、来源、实时预览、复制名称按钮，用途按需显示且始终可搜索）与支持类别下拉 + 关键词搜索的目录容器（`set_filter(keyword, category)`） |
| `build_qfw_groups` / `build_icon_page`（qfw_catalog.py） | qfw 13 类共 120 项目录与 FluentIcon 全量图标墙（搜索 + 点击复制 `FluentIcon.枚举名`） |
| `build_custom_groups`（custom_catalog.py） | 自研控件 7 组目录（输入增强 / 设置卡片 / 状态标签 / 指标展示 / 表格与委托 / 异步反馈 / 工具栏与容器） |
| `build_styles_page`（styles_tab.py） | 语义色板、NEUTRAL 灰阶、`ui_color` 角色、字排、间距圆角、日志高亮规则与 QSS 链路展示 |

### main_window.tool_hub（工具页 ToolHub）

`ToolHub(PivotPage)`：横排 Pivot 四项无图标（与运维/售后/跑视频同风格），四个工作区类：

| 工作区 | 类 | 说明 |
|------|------|------|
| 单杆视频 | `SingleVideoWork` | 参数卡（整行铺满，定宽下沉到控件）+ 右侧**日志预览面板**（只读终端、大小·行数、悬停完整路径、刷新按钮、256KB 截断、随选择联动）；参数区与「运行输出」终端间竖直 `QSplitter`（`_make_vsplitter`：handleWidth=2、无自定义 qss，外观对齐主界面工作台列间隔）；生成走 `workers/single_video_worker.SingleVideoWorker` |
| 端口占用 | `PortFakeWork` | 自写表格：TCP listen→LISTENING、UDP bind→BOUND；绑定地址用 `EditableComboBox` |
| 上传清单 | `UploadListWork` | 复选框文件表（表头浮 CheckBox 全选，`clicked` 接管三态；「删除所选」二次确认 + `_safe_upload_path` 越界拒绝）；勾选上传走 `ZipUploadWorker`（files=白名单） |
| 批量整理 | `NewLogWork` | NewLog 整理 + 打包上传，与 SingleVideoWork 同构（splitter/终端） |

工作区类：`SingleVideoWork(QWidget)`、`PortFakeWork(QWidget)`、`UploadListWork(QWidget)`、`NewLogWork(QWidget)`（上表左列即其实例挂载的 Pivot 项）。

busy 守卫共享 `_single_video_worker/_newlog_worker/_newlog_upload_worker`（任一在跑拒绝再启动）。配置键 `single_random_session_code`（默 True）/ `single_auto_open_dir`（默 False）位于 misc 域。辅助工厂 `_transparent()`（消工作区直角底色块）、`_make_terminal(parent, None)`（Expanding 终端，不设固定高）已下沉 `windows.hub_widgets`，本模块按原名 re-import，与 remote_hub、video_enhance_hub 共用。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `FrameExtractWork(win, parent=None)` | `(win, parent=None)` | 切帧训练集工作区：多选视频 → 一键批量切帧去重 → 按视频名分文件夹。零参数设计：固定粗抽 2×50 帧再去重到 50 张，用户只选视频和输出目录，其余全部走 workers.frame_extract_worker 默认值。；公开方法：`detach_workers()`、`append_line(text)` |
| `VideoRepairWork(win, parent=None)` | `(win, parent=None)` | 视频修复工作区：缺 moov 的掉电截断 mp4 借参考文件配置头无损重封装。；公开方法：`showEvent(ev)`、`detach_workers()`、`append_line(text)` |

### windows.remote_session.remote_hub（RemoteHub 远程页）

#### 类 `RemoteHub`

`RemoteHub(PivotPage)` 复用 `core.frp_remote.get_session_manager()` 和 `core.frps_admin`。构造页面时不启动 frpc。主窗口和独立面板共用以下四页。

- `SessionWork` 会话总览含 frps 概览、七张统计卡和十一列隧道表。多次刷新合并到下一轮事件循环。SSH 响应中位数按当前可用隧道的平均响应计算。未注册、设备离线、已断开和进程未启动时，质量三列显示空值。只有明确离线才拦截手动连接。SSH 和 SFTP 复用 22 端口映射，未提供 RDP 映射。断开或删除前检查传输任务。
- `VisitorWork` 连接页记忆 `remote_conn_mode`。XTCP 注册或连接使用设备凭据 `ssh_user/ssh_pass`，注册只持久化。TCP 直连使用 `tcp_ssh_user/tcp_ssh_pass` 和 `settings.tcp_servers`。
- `FrpsProxiesWork` 显示各类代理，支持搜索、XTCP 本地注册及连接、TCP 直连和保存服务器。
- `TunnelConfWork` 管理 frpc 服务器、管理通道、进程与日志。停止 frpc 保留本地注册和直连会话。连接诊断通过设置页打开 `ConnDiagPanel`。

⚠️ 新增视图必须同步 `main_window/main_window.py` 的 `nav_icons["remoteHub"]`：`HubPopoutWindow` 以 `len(entries) == len(meta)` 判定能否切成左侧子导航，缺任一键就静默退回内嵌 Pivot 形态（回归 `tests/test_remote_rdp_tab.py::test_popout_nav_icons_cover_all_tabs`）。

模块级辅助（联动复用）：`load_tcp_servers()` / `save_tcp_server(entry)` / `delete_tcp_server(entry)`（tcp_servers 读写，非法项过滤、去重持久化）、`local_tunnel_state(mgr, name) -> (state, rec)`（state ∈ registered/disabled/none）。

### main_window.update_mixin

#### 类 `UpdateMixin`

自动更新客户端编排层（S3）：纯逻辑在 `core/updater.py`（无 Qt），线程适配在 `workers/update_worker.py`，交互弹窗在 `windows/update_dialog.py`，导航按钮在 `main_window/update_nav.py`——本 Mixin 只做编排与 UI 反馈。

| 方法 | 说明 |
|------|------|
| `check_for_update(silent)` | 检查更新入口（关于页按钮 / 启动自动检查共用；silent=True 静默无 InfoBar） |
| `init_update_nav()` | 导航栏「设置」上方插入更新状态按钮（main_window 导航构建后调用） |
| `consume_update_receipt_on_startup()` | 启动后消费上次更新的回执（成功/失败都要给用户交代） |
| `auto_check_update_on_startup()` | 按配置 `update_auto_check` 决定启动是否静默自检 |

### main_window.update_nav

#### 类 `UpdateNavButton`

导航栏更新状态按钮（NavigationPushButton，不可选中路由，纯动作按钮；2026-09-20 需求：设置图标上方显示下载状态）。状态机由 UpdateMixin 驱动：hidden（隐藏）/ idle（可检查更新）/ checking（检查中转圈）/ downloading（下载中进度）。

| 方法 | 说明 |
|------|------|
| `state()` | 当前状态 |
| `set_state(state, tooltip)` | 切状态；state=hidden 时隐藏按钮 |

---

## win_api/ Windows API 层

### win_api.windows_api

Windows DLL 函数 ctypes 声明（仅 Windows 平台有效）。

#### 进程管理

| 函数 | 说明 |
|------|------|
| `win_suspend_process(pid)` | 挂起进程所有线程 |
| `win_resume_process(pid)` | 恢复进程所有线程 |
| `win_set_process_threads(pid, thread_action)` | 枚举进程全部线程逐个执行 thread_action（挂起/恢复句柄函数），上述两者的通用底座 |
| `get_process_name(pid)` | 按 PID 获取进程名（小写，失败返回空字符串），进程识别辅助 |

#### 显示设置

| 函数/常量 | 说明 |
|-----------|------|
| `_EnumDisplaySettingsW(device, mode, dm)` | 枚举显示设置 |
| `_ChangeDisplaySettingsW(dm, flags)` | 更改显示设置 |
| `DEVMODE` | Windows DEVMODEW 结构体（220字节） |
| `ENUM_CURRENT_SETTINGS` | 当前生效的显示模式 |
| `CDS_UPDATEREGISTRY` / `CDS_FULLSCREEN` | 显示设置标志 |

#### 窗口嵌入（RDP）

| 函数 | 说明 |
|------|------|
| `find_rdp_window_by_pid(pid, log)` | 按 PID 查找 RDP 会话窗口（评分制） |
| `find_rdp_session_window(log)` | 全局查找 RDP 会话窗口 |
| `find_mstsc_pids()` | 获取所有 mstsc.exe 进程 PID |
| `get_window_class_name(hwnd)` | 获取窗口类名 |

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `DEVMODE()` | `()` | Windows DEVMODEW 结构体。 |

### win_api.wecom_clip_driver

企微客户端剪贴板采集的 Windows 输入层（纯 `ctypes`，无第三方依赖）：向 `wxwork.exe` 窗口发鼠标/键盘事件并读系统剪贴板，把消息文本切分成批次交给 `core.wecom_clip` 解析。**不注入进程、不 hook、不读进程内存、不解密本地数据库、不调非公开协议**。真机调用必须脱离文件沙箱：受限令牌下 `SendInput` 返回成功但光标不动。

| 函数 | 签名 | 说明 |
|------|------|------|
| `TARGET_PROC` | 常量 | 目标进程名 `wxwork.exe` |
| `set_dpi_aware()` | `-> str` | per-monitor-v2 DPI 感知（不开则 125%/150% 缩放下拖拽坐标偏移） |
| `screen_size()` / `to_absolute(x, y)` / `cursor_pos()` | | 像素 ↔ 0..65535 归一化坐标 |
| `mouse_move / mouse_down / mouse_up / wheel(notches, up, per)` | | 鼠标事件（滚轮逐格发事件） |
| `advance_up(x, y, notches)` | | 先把鼠标移到 (x,y) 再向上滚（保证滚的是消息列表） |
| `drag_select(x, y_from, y_to, steps=24, hold=False, jiggle=14)` | | 分步拖拽建选区（一次跳到底只会被当成单击）；`hold` 用于「按住左键 + PageUp + 微移」序列 |
| `key_tap(vk, hold_ms=15)` / `ctrl_c()` / `esc_pressed()` | | 键盘事件；`VK_PRIOR`=PageUp 翻页 |
| `find_windows(proc)` | `-> list[dict]` | 枚举该进程可见顶层窗口（hwnd / 标题 / 矩形 / 面积） |
| `activate(hwnd, maximize=True)` | | 经 `AttachThreadInput` 挂前台线程后再置顶+最大化（否则 `SetForegroundWindow` 被静默忽略） |
| `window_rect(hwnd)` / `focus_info()` | | 窗口矩形 / 当前焦点窗口类名（诊断键盘事件落到了谁） |
| `save_placement(hwnd)` / `restore_placement(hwnd, buf)` | | 采集结束还原窗口位置 |
| `read_clipboard(retries=12)` | `-> str` | 读 CF_UNICODETEXT（剪贴板常被占用，需重试） |
| `beep(times, freq, dur)` | | 蜂鸣提示（采集期间独占桌面，靠声音告知用户） |
| `CollectRun` | dataclass | 采集结果：`batches`(轮次, 剪贴板原文)、`aborted`、`chars` 逐轮字符数、`texts()` |
| `collect_stream(hwnd, *, drag_px=0, pages=40, mode="pageup", notches=4, jiggle=14, start=None, hover_delay=6.0, page_wait=0.7, copy_wait=0.45, stable=3, hold=False, pre_delay=0.0, maximize=True, log=None)` | `-> CollectRun` | 采集内核：第 0 轮拖选建选区 → 逐轮 PageUp（+按住左键微移）或滚轮翻页 + Ctrl+C → 连续 `stable` 轮不变即停 / `pages` 上限 / Esc 急停；finally 恢复鼠标与窗口。不落盘、不解析、进度经 `log` 回调 |

CLI 冒烟入口：`tools/smoke/smoke_wecom_clip_collect.py`（`--selftest` / `--probe` / `--dry-run` / 真采）。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `CollectRun(...)` | `(hwnd: int, rect, dpi: str, screen, start, drag_px: int, mode: str)` | 一次采集的原始产物。batches 的每一项是 (轮次, 剪贴板原文)：第 0 轮是初始建立的选区，之后每轮是翻页/滚动后的选区。相邻批次应当有重叠，完全没有重叠就说明翻页跨过了整屏、中间有消息被跳过。；公开方法：`chars()`、`texts()` |
| `GUITHREADINFO()` | `()` | ctypes `Structure` 映射 Win32 `GUITHREADINFO`（含 `cbSize`、各焦点窗口句柄与 `rcCaret`）。 |
| `HARDWAREINPUT()` | `()` | ctypes `Structure` 映射 Win32 `HARDWAREINPUT`（`uMsg/wParamL/wParamH`）。 |
| `INPUT()` | `()` | ctypes `Structure` 映射 Win32 `INPUT`（`type` + 联合体 `u`）。 |
| `KEYBDINPUT()` | `()` | ctypes `Structure` 映射 Win32 `KEYBDINPUT`（`wVk/wScan/dwFlags/time/dwExtraInfo`）。 |
| `MOUSEINPUT()` | `()` | ctypes `Structure` 映射 Win32 `MOUSEINPUT`（`dx/dy/mouseData/dwFlags/time/dwExtraInfo`），供 `SendInput` 组包。 |
| `WINDOWPLACEMENT()` | `()` | 用于采集结束后把企微窗口恢复成原来的位置/最大化状态。 |
| `mouse_down()` | `() -> None` | 通过 `SendInput` 发送鼠标左键按下（`MOUSEEVENTF_LEFTDOWN`）。 |
| `mouse_move(x: int, y: int)` | `(x: int, y: int) -> None` | 用 `MOUSEEVENTF_MOVE \| MOUSEEVENTF_ABSOLUTE` 绝对坐标移动到屏幕 `(x, y)`（先经 `to_absolute` 换算），避免相对移动的鼠标加速误差。 |
| `mouse_up()` | `() -> None` | 通过 `SendInput` 发送鼠标左键抬起（`MOUSEEVENTF_LEFTUP`）。 |
| `wheel(notches: int=1, up: bool=True, per: float=0.03)` | `(notches: int=1, up: bool=True, per: float=0.03) -> None` | 滚轮。一格 = WHEEL_DELTA(120)，正数 = 向远离用户的方向。一格一发而不是一次发多格：企微的滚动带惯性/动画，整批灌进去会被合并成一次，实际滚动距离远小于预期，翻页就会漏消息。 |

---

## windows/tools/ 工具页功能后端

工具页（`main_window.tool_hub`）六工作区的运行时业务逻辑，由 `SingleVideoWorker` / `NewLogWorker` / `PortFakeWidget` 调用；
单杆渲染相关部分从 single_json 项目收编。包内另有 `video_enhance_hub.py`（画质提升五子页工作台）。
`newlog.py`、`video_repair.py`、`video_enhance.py`、`single_shot_video.py`、`single_video_tool.py`
五个纯逻辑模块 2026-11-30 下沉到 `core/`：worker 层要用它们，留在本包是反向依赖；
旧路径保留为模块别名壳，导入到的是同一个模块对象。

### core.single_shot_video

单杆视频渲染服务（计分水印合成）。

| 符号 | 说明 |
|------|------|
| `SingleShotVideoServer` | 渲染服务封装：接收场次参数（日志路径/帧范围/输出目录）执行帧级计分提取与水印视频合成 |
| `build_bar_image(player)` | 比分条底图构建：选手0=模板原样；选手1=模板**整体镜像** + 品牌图形按 `BAR_BRAND_BOXES` 贴回未镜像像素（防 logo 翻反/箭头错位；`image_1.png` 已弃用） |
| `BAR_TEMPLATE_NAME` / `BAR_BRAND_BOXES` | 模板文件名（image_0.png）/ 品牌图形镜像还原框坐标 |
| `resource_path(rel)` | 打包/开发环境自适应资源路径（字体/模板等随包资源） |

> ⚠️ **禁止 cv2 HighGUI 调用**（`destroyAllWindows`/`imshow` 等）：运行环境 opencv 无 GUI 后端，调用抛异常导致「视频已写盘却报失败」。`tests/test_single_shot_bar.py` 用 AST 断言兜底。

补充登记的公开入口（签名与返回约定以当前代码为准）：

| 入口 | 签名 | 返回 / 边界与说明 |
| --- | --- | --- |
| `SingleShotVideoServer(...)` | `(source_dir, single_video_path, processed_dir, abnormal_dir)` | 单杆视频渲染器：按 json 任务把比分条/头像/logo 逐帧叠加到原始视频上。；公开方法：`move_to_processed(file_path, type)`、`process_folder(folder_path)`、`monitor_directory(target_folder=None)`、`load_image_from_url(image_url, user)`、`single_shot_video(task)` |

### core.single_video_tool

单杆 json 生成工具。

| 函数 | 说明 |
|------|------|
| `generate_json(...)` | 按日志解析场次信息并生成单杆 json（帧级计分数据） |
| `extract_break(...)` | 开球局提取（从日志帧序列中定位有效局段） |

---

## p2p.py P2P 工具模块

| 函数 | 签名 | 说明（返回、异常与边界） |
| --- | --- | --- |
| `generate_random_port(exclude_ports=None)` | `(exclude_ports: set\|None=None) -> int` | 在 `10000~65535` 随机取端口，避开内置常用端口集合（含 `22/80/443/3306/3389` 等）与 frpc 管理口 `7400`，以及传入的 `exclude_ports`。注意只排除列表、**不实际 bind 试占用**，调用方拿到后仍须处理瞬时端口竞争 |
| `is_port_in_use(port, host='127.0.0.1')` | `(port: int, host: str='127.0.0.1') -> bool` | TCP `connect_ex` 探测，超时固定 `0.2s`；能建立 TCP 连接返回 `True`，未监听或捕获 `socket.error`/`OSError` 返回 `False`（异常不外抛）。仅测 TCP 不测 UDP，默认只用于回环地址 |
| `open_xshell_and_xftp(host, port, username, password, log=None)` | `(str, int, str, str, callable\|None=None) -> bool` | 经 `subprocess.Popen(..., shell=True)` 执行 `xshell -url "ssh://user:pass@host:port"` 与 `xftp -url "sftp://..."` 双开（`CREATE_NEW_CONSOLE` 免交互），可选 `log(msg)` 回调输出进度。仅捕获 `Popen` 抛出的 `FileNotFoundError`/`OSError` 返回 `False`；因 `shell=True` 由命令解释器转发，PATH 里找不到 `xshell`/`xftp` 时 `Popen` 常成功返回 `True` 而窗口随后退出。密码未做 URL 编码直接拼进命令行，含 `@:/` 等特殊字符或走 shell 时有转义风险 |

---

## Web 端接口（售后面板 Web）

售后面板 Web 端与桌面端售后页共用 MySQL 数据源（默认库 `autowork`，表 `aftersale_records`）。组成：后端 `web/aftersale_api/app.py`（FastAPI）、同步路由 `web/aftersale_api/sync_api.py` + 纯规则 `web/aftersale_api/sync_core.py`、v1 前端 `web/aftersale_front`（Vue3+Vite）、v2 前端 `web/vue-pure-admin`（vue-pure-admin 7.0，售后接口封装 `web/vue-pure-admin/src/api/aftersale.ts`）。入口选择页 `web/aftersale_chooser/index.html`。

### 后端部署与开关（生产机 49.235.34.253）

| 项 | 值/说明 |
|------|------|
| 服务与监听 | systemd `aftersale-web.service`（uvicorn 单 worker），监听 `127.0.0.1:8000`；凭据文件 `/opt/aftersale-web/.env`（chmod 600，由 systemd 注入进程环境） |
| 数据库环境变量 | `MYSQL_HOST`（默认 `127.0.0.1`）、`MYSQL_PORT`（默认 `3306`）、`MYSQL_USER`（默认 `aftersale_ro`）、`MYSQL_PASS`（默认空）、`MYSQL_DB`（默认 `autowork`）；连接固定 `charset=utf8mb4`、`autocommit=True`（写路径显式圈事务，见下） |
| 周期环境变量 | `CYCLE_TYPE` ∈ `tue`/`mon`/`custom`/`month`（默认 `tue`），`CYCLE_SPAN`（`custom` 模式周期天数，默认 7，最小 1） |
| 业务开关 | `WRITE_ENABLED`（默认 `"false"`）、`AUTH_ENABLED`（默认 `"false"`）、`AUTH_SECRET`（JWT HS256 密钥，`AUTH_ENABLED=true` 时**必须配置**，代码直接 `os.environ["AUTH_SECRET"]` 读取，缺失抛 500） |
| 同步 API 开关 | `SYNC_AUTH_ENABLED`（默认 `"true"`，设备头认证；设 `"false"` 仅限本地联调）、`SYNC_WRITE_ENABLED`（默认 `"false"`，非 `"true"` 时 `/api/sync/{table}/upsert` 一律 403）、`SYNC_AVAILABLE_TABLES`（逗号分隔已开通表名，**未设置或空串时默认开放全部 8 张声明表**，设置后未知表名忽略） |
| 静态站根 | `/opt/aftersale-web/dist`：`index.html` 入口页｜`v1/index.html` 老系统｜`v2/**` 新系统（base=`/v2/`） |
| 访问入口 | `http://49.235.34.253/`、`/v1/`、`/v2/`：nginx 80 端口已配 `location /api/` 反代到本机 `8000` 端口 uvicorn；公网 `8080` 端口外部不可达；HTTPS `newball.cloud`（443）历史记录**不反代 `/api/`**（返回 404），调接口统一走 `http://49.235.34.253/api/...` |
| 认证用户文件 | 路径**硬编码** `/opt/aftersale-web/users.json`（`_load_users()` 内写死），格式 `{用户名: {"pw_hash": "<bcrypt 哈希>"}}`。文件不存在/损坏时视为空用户表 → 登录一律 401。本地 Windows 开发即使设 `AUTH_ENABLED=true` 也读不到该路径，本地联调请保持 `AUTH_ENABLED=false` |
| 部署脚本 | `tools/deploy/deploy_parallel_v1v2.py`（v1/v2 并行整包）、`tools/deploy/upload_aftersale_dist.py`（v1 产物）、`tools/deploy/deploy_aftersale_api.py`（后端+重启）；SSH 统一走 `tools/deploy/prod_ssh.py`，密码只从环境变量 `AFT_SSH_PASS` 读取 |
| OpenAPI / Swagger | **已关闭**（`FastAPI(docs_url=None, redoc_url=None, openapi_url=None)`）：访问 `/docs`、`/openapi.json` 均为 404，接口契约以本节为准 |
| CORS 限制 | `allow_origins=["*"], allow_methods=["GET"]`（预检只允许 GET 方法）：浏览器跨域直连后端发 POST/PUT/DELETE 会被 CORS 拦截。生产同源 nginx 反代、前端 dev server 代理（同源转发）或桌面端原生 HTTP（不受浏览器 CORS 约束）均正常 |

> ⚠️ v2 的 `vite-plugin-fake-server` 生产 mock 走 xhook 注入，静态分析看不出、必须实测（正常产物应无 Service Worker、index.html 无额外 script 注入）。

### 开关 × 接口权限矩阵（最容易混淆的地方）

`WRITE_ENABLED` 和 `AUTH_ENABLED` 是**两道独立的门**，`AUTH_ENABLED=true` 时带 `Depends(require_auth)` 的接口额外要求请求头 `Authorization: Bearer <token>`：

| 接口分组 | `WRITE_ENABLED=true` | `AUTH_ENABLED=true`（还需 token） | 默认（两者 false） |
| --- | --- | --- | --- |
| 只读公开接口（含 `POST /api/stats/query`） | 不要求 | 不要求 | 直接可访问 |
| `POST /api/auth/login` | 不要求 | **要求 `AUTH_ENABLED=true`**，否则 503 `auth not enabled` | **503 `auth not enabled`** |
| `GET /api/auth/me` 与需登录读取（`/api/tables/search`、`/api/audit`、`/api/records/recycle`、`GET /api/user/prefs`） | 不要求 | 要求 `Authorization: Bearer`，否则 401 | 直接放行，`require_auth` 返回 `None`（`user` 为 `null`） |
| 记录与批量写接口（增删改、批量解决/删除/恢复/硬删/导入） | **必须 `true`**，否则 503 `write not enabled` | 另需有效 token，否则 401 | 503 `write not enabled` |
| `PUT /api/user/prefs`（写用户偏好） | **不要求**（代码未检查 `_write_enabled()`） | 要求 token，否则 401；`AUTH_ENABLED=false` 时按空用户名 `None` 存取 | 直接可写（`username` 存 NULL/空键，本地联调用） |
| `/api/sync/*` | 看 `SYNC_WRITE_ENABLED`（与 `WRITE_ENABLED` 无关） | 看 `SYNC_AUTH_ENABLED` 与设备 scope（与 `AUTH_ENABLED` 无关） | `/query` 可读，`/upsert` 403 |

### REST API（`web/aftersale_api/app.py`）

#### 通用查询口径

- **软删除隔离**：常规查询强制 `deleted = 0`，回收站（`deleted = 1`）不出现在列表、统计、图表和排行里。
- **记录归属日期表达式 `DATE_EXPR`**（与表达式索引逐字一致）：

  ```text
  substr(CASE WHEN occurred_at LIKE '____-__-__%' THEN occurred_at ELSE created_at END, 1, 10)
  ```

  即只有 `occurred_at` 前 10 位**外形符合 `YYYY-MM-DD`** 才采用它（含 `2026-09-01 10:00:00`），空串、`2026/09/01`、非法日期文本一律回退 `created_at` 前 10 位——比单纯 `NULLIF` 更严格。
- **`cycle_start` 周期筛选**：先经 `_cycle_range` 校验 `yyyy/MM/dd` 格式与星期合法性（`tue` 必须周二、`mon` 必须周一；`month`/`custom` 不校验星期，跨度分别为当月天数/`CYCLE_SPAN`），合法则按物化列 **`cycle_start = %s` 等值**查询（走 `idx_aftersale_cycle`）；非法起点追加 `1 = 0` 返回 0 条。
- **状态字段**：`resolved` / `is_initiative` / `is_our_problem` 均为中文字符串 `"是"`/`"否"`。
- **错误与分页**：所有响应无外层 `code/data` 包装；`page`/`page_size`/`limit` 越界返回 422。`rows` 来自 `SELECT *`（含 `id`、`record_uuid`、`creator`、`created_at`、`updated_at`、`deleted` 等全部列，`datetime` 被 FastAPI 序列化为 ISO 格式字符串，分页列表展示 `created_at` 时前端自行截断）。

#### 只读公开接口（无需登录、不受 `WRITE_ENABLED` 限制）

| 方法 路径 | 参数 | 返回结构与边界说明 |
|------|------|------|
| `GET /api/health` | 无 | `{ok: true, db: "<MYSQL_DB>"}`；只证明进程在跑并返回配置的库名，**不实际 ping MySQL**（数据库挂了本接口仍可能 200） |
| `GET /api/cycle-options` | 无 | `tue`/`mon`/`month` 返回 `{options: [最近 12 个起点 yyyy/MM/dd 倒序], type, current: options[0]}`；**边界：`CYCLE_TYPE=custom` 时返回 `{options: [今天 yyyy/MM/dd], type: "custom"}`，没有 `current` 键**，前端取值须 `data.current ?? data.options[0]` |
| `GET /api/records` | `page=1`（≥1）、`page_size=50`（1~200）、`keyword`、`cycle_start`、`issue_type`、`resolved`、`is_initiative`、`is_our_problem`、`occurred_at`（`YYYY-MM-DD` 精确）、`region`、`room_name`（TRIM 精确）、`table_no`（TRIM 精确，建议配合 `room_name`）、`sort_by`、`sort_order` | 返回 `{total, rows, stats:{total, unresolved, initiative, our_problem}, page, page_size}`。默认排序 `created_at DESC, id DESC`；`sort_by` 白名单 `_SORTABLE`（`id/created_at/occurred_at/issue_type/region/room_name/table_no/resolved/response_time/resolver/creator/cycle_start`）外回退默认；`sort_order=asc` 升序否则降序，追加 `id DESC` 稳定分页。**KPI `stats` 口径与 `total` 不同**：`total` 带全部筛选；`stats` 刻意**剔除 `resolved`/`is_initiative`/`is_our_problem` 三个筛选**（保留关键词/类型/周期/日期/地区/球房/桌号），避免点「已解决」时未解决 KPI 恒为 0。`keyword` 模糊匹配 8 列（`table_no/room_name/problem/region/cause/solution/resolver/creator`） |
| `GET /api/table-columns` | 无 | 返回 `{"columns": [{"key","label","width"}, ...共 11 项]}`（不含操作列 `ops`，比桌面 `windows/aftersale/common.py` 的 `TABLE_COLUMNS` 少 `ops` 且部分 label/宽度略有差异）。注意 `location` 是桌面前端展示拼串虚拟键，**不是数据库列名**：行数据里取不到 `row["location"]`，直接按 `row[key]` 渲染的前端需把它映射为 `room_name`/`region`/`table_no` 拼串。当前 v1/v2 列表页均使用各自本地列定义，未消费本接口 |
| `GET /api/stats/charts` | `cycle_start, issue_type, resolved, is_initiative, is_our_problem`（无 `keyword`） | 一次返回 8 个键：`region_dist`（`[{name,value}]`，上限 200）、`daily`（`[{date:"YYYY-MM-DD", count}]`，按 `count` 降序上限 200，**非按日期升序**）、`our_problem`（`{yes, no}` 计数对象非数组）、`issue_type_dist`（`[{name,value}]`）、`total`（总数 int）、`aging`（未解决时长 5 桶固定顺序 `当日/1-3天/4-7天/8-15天/15天以上`）、`table_top`（球房·桌号 TOP10，`[{name, value, room_name, table_no}]`）、`room_top`（球房 TOP10）。无合法 `cycle_start` 时兜底 `DATE_EXPR >= CURDATE()-90天`（90 天窗，排行 `table_top/room_top` 用同一 `where`）。**边界：传 `resolved="是"` 时 `aging` 会在已含 `resolved='是'` 的 `where` 上再拼 `AND resolved='否'`，5 桶全为 0** |
| `POST /api/stats/query` | JSON body：`dimension`（必填白名单 `region/issue_type/resolved/is_initiative/is_our_problem/table_no/creator/resolver/day/week`）、`measure`（`count`/`percent`，默认 `count`）、`chart`（`bar/line/pie/ring/hbar`，默认 `bar`，仅回显不参与 SQL）、`sort`（`value_desc` 默认/`value_asc`/其他=`name ASC`）、`limit`（夹逼 1~50，默认 20，非法值回 20）、`filter`（仅支持 `keyword/issue_type/resolved/is_initiative/is_our_problem/cycle_start`） | 虽为 POST 但**纯只读聚合**：不校验 `WRITE_ENABLED`，也不挂 `Depends(require_auth)`。返回 `{columns: [{name, value, (percent)}], dimension, measure, chart, total, limit}`（列表键是 `columns`；空名称归一为 `"未填"`；`measure=percent` 时每项多 `percent` 一位小数，此时 `total` 返回同筛选记录数（代码用 `n or 1` 兜底，筛选结果为 0 行时 `total` 会返回 **1**，`columns` 为 `[]`）；`measure=count` 时 `total` 恒为 **`null`**）。维度非法 400 `bad dimension: ...`；`week` 维度格式为 `'%x-W%u'` 的 ISO 周串 |
| `GET /api/stats/rank` | `level`（`room` 默认/`table`）、`limit`（1~200 默认 10）、`cycle_start`、`start`/`end`（`yyyy-MM-dd` 含首尾，与 `cycle_start` 同传时 `cycle_start` 优先）、`resolved`、`is_initiative`、`is_our_problem`、`region`、`room_name`、`keyword`、`sort`（`total` 默认/`total_asc`/`unresolved`/`our_problem`/`last_occurred`） | 返回 `{level, sort, limit, rows: [{rank, room_name, table_no, name, total, share, unresolved, our_problem, initiative, last_occurred}], summary: {rooms, tables, total, unresolved}}`。`level=table` 按 `TRIM(room_name)+TRIM(table_no)` 联合分组（跨球房同名桌不合并；传 `room_name` 时为球房内桌号下钻，`name` 仅桌号，否则 `"球房·桌号"`）。无时间条件时兜底近 90 个自然日（`INTERVAL 89 DAY` 含今天共 90 天，区别于 `stats/charts` 的 90 天写法）。`summary` 统计同一筛选全集（不受 `limit` 截断，但分母含空球房行而 `rows` 排除空球房/空桌号，`share` 以 `summary.total` 为分母）。错误：`level`/`sort` 白名单外 400，日期格式非法 400 `bad date: ...` |

#### 认证接口

| 方法 路径 | 参数与返回 | 错误与边界 |
|------|------|------|
| `POST /api/auth/login` | Body `{username, password}`。成功返回 `{token: "<JWT>", user: "<用户名>"}`（`user` 是字符串不是对象）。JWT HS256，payload 为 `{u: username, exp: now+12*3600}`，有效期 12 小时 | **不看 `WRITE_ENABLED`，看 `AUTH_ENABLED`**：`AUTH_ENABLED=false` → 503 `auth not enabled`；缺 `pyjwt`/`bcrypt` → 500；用户不存在或密码错 → 401 `invalid credentials`；`users.json` 路径写死 Linux 绝对路径 |
| `GET /api/auth/me` | 请求头 `Authorization: Bearer <token>`。成功返回 `{user: "<用户名>"}` | `AUTH_ENABLED=false` 时 `require_auth` 直接返回 `None`，响应为 **`{"user": null}`（HTTP 200）**；`true` 时无 token 401 `missing token`、过期/签名错 401 `invalid token` |

#### 需登录读取接口（`Depends(require_auth)`；不受 `WRITE_ENABLED` 限制）

`AUTH_ENABLED=false` 时这些接口不要求 token（`user=None`），但以下接口返回的数据不依赖用户身份（除 `/api/user/prefs` 按用户名隔离外）：

| 方法 路径 | 参数 | 返回与边界 |
|------|------|------|
| `GET /api/tables/search` | `room`（球房关键字）、`limit`（默认 30，夹逼 1~50，非法值回 30） | 返回 `{rows: [{name, roomName, snk_code, city}]}`（球房名键是驼峰 `roomName`）。`room` 去空格后为空直接返回 `{rows: []}` 不查库。固定排除 4 个测试球房（`公司测试/公司球房测试/办公室测试/外借测试`）与手动版设备（`tableType='2'`；若生产表无 `tableType` 列触发 MySQL 1054，降级为不过滤手动设备重查一次）。返回键 `name` 为桌号/设备名，供前端球房联想 |
| `GET /api/audit` | `page`（≥1）、`page_size`（1~100 默认 20）、`action`（可选精确过滤） | 返回 `{total, rows, page, page_size}`，按 `id DESC` 排，读 `aftersale_audit_log` 表（字段 `id/ts/user/action/record_id/detail`） |
| `GET /api/records/recycle` | `page`、`page_size`（1~100 默认 20）、`keyword`（仅模糊匹配 `table_no/room_name/problem/creator` 4 列） | 返回 `{total, rows, page, page_size}`，仅 `deleted=1`，按 `deleted_at DESC, id DESC` 排序 |
| `GET /api/user/prefs` | 无 | 按当前登录用户名读 `aftersale_user_prefs`：`{prefs: {...}, updated_at: "..."}`；无记录或 JSON 损坏返回 `{prefs: {}, updated_at: null}`。`AUTH_ENABLED=false` 时 `user=None`（SQL 用 `username=%s` 传 `None`，通常查不到行 → 返回空 prefs） |

#### 记录与批量写入接口（须 `WRITE_ENABLED=true`；`AUTH_ENABLED=true` 时还需 token）

写入字段白名单 `_WRITABLE`：`creator, issue_type, table_no, room_name, region, problem, cause, resolved, solution, resolver, response_time, snk_code, device_code, is_initiative, is_our_problem, occurred_at, is_important`（共 18 个；`id/created_at/updated_at/record_uuid/cycle_start/deleted` **不可由客户端直接写**，`None` 值会被跳过不写）。所有写接口成功后调用 `_audit(user, action, ...)` 尽力写审计表——审计写失败只打印日志，**不影响主操作返回成功**。

| 方法 路径 | Body / 行为 | 成功返回与错误、边界 |
|------|------|------|
| `POST /api/records` | 单条新增；`record_uuid` 服务端生成；默认 `resolved="否"`、`is_initiative="否"`、**`is_our_problem="是"`**（注意默认值是「是」）；`occurred_at` 缺省取当天 `YYYY-MM-DD`；服务端按发生时间算 `cycle_start`（`custom` 模式 Web 端**回退按 `tue` 周二起点计算**，见 `_cycle_start_of`）；`snk_code`/`device_code` 未填时按 `(table_no, room_name)` 精确查 `billiard_tables` **仅当候选唯一**才自动补；`creator` 未传时取登录用户 | 返回 `{id: <自增id>, creator: <用户名或null>}`（在 AUTH 关闭且未传 creator 时 `creator` 可能为 `null`）。错误：503 `write not enabled`；无有效白名单字段 400 `no writable fields`；401 |
| `PUT /api/records/{rid}` | 部分更新（只写请求里非 `None` 的白名单字段）；改 `occurred_at` 强制同步重算 `cycle_start`（忽略请求体 `cycle_start`）；`updated_at` 由 SQL 置 `NOW()`；可选乐观锁 `updated_at` | 返回 `{id: rid, updated: true}`。错误：503；无可更新字段（含只传 `updated_at` 不传业务字段）400 `no fields`；`rowcount==0` → **409 `conflict: record changed by another client`**（含 id 不存在、乐观锁不一致、无 `updated_at` 且值完全未变三种情况）；401 |
| `DELETE /api/records/{rid}` | **软删除**（`SET deleted=1, deleted_at=NOW()`），不检查行是否存在 | 返回 `{deleted: rid, soft: true}`（即使 `rid` 原本不存在也返回 200 且 `deleted` 回显传入 `rid`）。错误：503；401 |
| `POST /api/records/batch-resolve` | `{ids: [...]}`，分批 500 个一个事务 `SET resolved='是', updated_at=NOW()` | 返回 `{updated: <实际变更行数>}`（已解决行未变化时 MySQL `rowcount` 不计入）。`ids` 空 400 `ids required`；503；401 |
| `POST /api/records/batch-delete` | `{ids: [...]}`，**软删除**（`deleted=1, deleted_at=NOW()`），单事务分批 | 返回 `{deleted: <行数>, soft: true}`。`ids` 空 400 `ids required`；503；401 |
| `POST /api/records/restore` | `{ids: [...]}`，回收站恢复（`deleted=0, deleted_at=NULL`），单事务分批 | 返回 `{restored: n}`。`ids` 空 400 `ids required`；503；401 |
| `POST /api/records/purge` | `{ids: [...]}`，**物理硬删除 `DELETE FROM`**，不可恢复 | 返回 `{purged: n}`。`ids` 空 400 `ids required`；503；401 |
| `POST /api/records/batch-import` | `{rows: [dict, ...]}`，单次 **1~500 行**；行字段字符串 `strip()` 后非空才写入；每行至少含 `room_name`/`table_no`/`problem` 之一否则跳过该行；系统字段/默认值/`record_uuid`/`cycle_start` 同新增逻辑；**整批显式事务** | 返回 `{imported: n, skipped: m}`。空 `rows` 400 `rows required`；>500 行 400 `too many rows (max 500 per request)`；事务内任一行 SQL 失败整批回滚并抛 500（不会留下部分行）；503；401 |

#### 用户偏好写入接口（不受 `WRITE_ENABLED` 限制）

| 方法 路径 | 参数与行为 | 返回与边界 |
|------|------|------|
| `PUT /api/user/prefs` | Body `{prefs: {...}}`；与当前用户已有 JSON **浅合并**（`cur_prefs.update(patch)`，同键覆盖，不同键保留）；`SELECT ... FOR UPDATE` 行锁 + 显式事务防两客户端同时读后互相覆盖 | 成功返回 `{ok: true}`。`prefs` 非 dict（如传数组/字符串且非空）400 `prefs must be object`；序列化后 UTF-8 字节数 **>128KB** → 400 `prefs too large` 且事务回滚；`AUTH_ENABLED=true` 无 token 401。**注意**：不检查 `WRITE_ENABLED`，且并发删除某个键靠浅合并做不到（`update` 不会移除未传键），需传空值由前端忽略 |

#### 错误响应速查表

| HTTP | `detail` 原文（字符串时）或结构 | 常见场景 |
| --- | --- | --- |
| 400 | `ids required` / `rows required` / `no writable fields` / `no fields` | 批量 `ids` 为空 / 导入 `rows` 为空 / 新增或更新无有效白名单字段 |
| 400 | `too many rows (max 500 per request)` / `prefs too large` / `prefs must be object` | 导入超 500 行 / 偏好超 128KB / `prefs` 非对象 |
| 400 | `bad dimension: <v>` / `bad measure` / `bad chart` | `POST /api/stats/query` 白名单外参数 |
| 400 | `bad level: <v>` / `bad sort: <v>` / `bad date: <v>` | `GET /api/stats/rank` 参数越界或日期非法 |
| 401 | `missing token` / `invalid token` / `invalid credentials` | 缺 Bearer / JWT 无效 / 登录失败 |
| 403 | `sync write disabled` | 同步 `upsert` 在 `SYNC_WRITE_ENABLED` 未开时 |
| 404 | `unsupported table` | `/api/sync/{table}/...` 表名不在 8 表白名单 |
| 409 | `conflict: record changed by another client` | `PUT` 乐观锁失败、id 不存在或无变化的空更新 |
| 409 | `table not provisioned on server` | `/api/sync` 表未列入 `SYNC_AVAILABLE_TABLES` |
| 422 | `[{type, loc, msg, input, ...}]`（数组） | `Query`/`Body` 参数范围或类型校验失败 |
| 503 | `write not enabled` / `auth not enabled` | `WRITE_ENABLED=false` 调写接口 / `AUTH_ENABLED=false` 调登录 |

### 同步 API（`/api/sync`，`web/aftersale_api/sync_api.py`）

桌面端 MySQL 同步 API 化专用通道，由 `app.py` 挂载 `include_router(sync_api.router)`（`app.py` 导入时调用 `set_db_factory(_db)` 注入连接工厂）。认证与权限完全独立于上面的 JWT 登录和 `WRITE_ENABLED`：

- **认证头**：`X-Sync-Device`（设备 ID）+ `X-Sync-Token`（设备令牌，服务端存 `sha256` 哈希比对，见 `sync_core.hash_token`）。`SYNC_AUTH_ENABLED` 默认 `true`；认证失败对外统一 `401 {"detail":"authentication failed"}`（不区分未知设备/错 token/无 scope，具体原因只打印服务端 stdout 日志防泄露设备清单）。设备清单文件每次请求重读，置 `enabled=false` 立即吊销。
- **Scope 按表隔离**：`health`/`contract` 要求 `aftersale_records:read`；`query` 要求 `<table>:read`（`core.read_scope(table)`）；`upsert` 要求 `<table>:write`（`core.write_scope(table)`）。无对应 scope 的设备同样 401。
- **表开通两道门**：先过 `TABLE_SPECS` 8 表代码白名单（不在则 404 `unsupported table`），再过 `SYNC_AVAILABLE_TABLES` 环境开通清单（不在则 409 `table not provisioned on server`）。生产 `.env` 若收窄了清单，客户端应先读 `/contract` 按返回的 `tables` 同步。

| 方法 路径 | 参数 | 返回结构与边界 |
|------|------|------|
| `GET /api/sync/health` | 头 `X-Sync-Device`/`X-Sync-Token` | `{ok, contract_version, server_time, tables, declared_tables, provisioning:{declared, available, pending}}` |
| `GET /api/sync/contract` | 同上（首表读 scope） | `sync_core.contract()` 字典（含 `contract_version`、按已开通表过滤后的 `tables` 与 `table_specs`、及 `provisioning` 统计）。当前 `CONTRACT_VERSION = "1.0.0-alpha.3"`，客户端版本不一致时不应继续同步 |
| `POST /api/sync/{table}/query` | Body `{page_size?, cursor?, active_only?}`（可空 `{}`）；`page_size` 夹逼 1~500（默认 200），`cursor` 为上次返回的不透明游标字符串（原样回传，不要自行拼接），`active_only` 默认 `false`（**默认包含软删除墓碑行**，客户端必须按 `deleted` 处理本地删除） | 返回 `{rows, count, next_cursor, has_more, contract_version}`（`rows` 经 `jsonable_encoder` 转 JSON 安全值；`has_more` 由多拉 1 条判定；空结果 `next_cursor=null`）。排序/游标列由表策略定：有 `updated_at` 的表走时间游标抓更新，快照表走 `id` 游标；SQL 全由 `sync_core` 白名单拼装 |
| `POST /api/sync/{table}/upsert` | Body `{rows: [...], dry_run?: bool}`；须表写 scope 且 `SYNC_WRITE_ENABLED=true` | 返回 `{applied, inserted, updated, skipped, rejected, dry_run, strategy, watermark, contract_version}`。`dry_run=true` 只读裁决计数**不写库、不加行锁、不更新水位**（返回 `watermark=null`）。部分行校验失败时合法行继续写、失败行进 `rejected` 列表；**全部行都不合法**（`errors` 非空且 `rows` 为空）返回 400（`detail` 为前 5 条错误分号拼接）。成功实写后按服务端当前时间写 `sync_meta` 水位（`_upsert_sync_meta` 语义，禁 `INSERT OR REPLACE`）。整批显式事务失败回滚 |

8 张声明表与冲突策略（`sync_core.TABLE_SPECS`；主键中 `record_uuid` 为稳定身份列）：

| 表 | `strategy` | 主键列 | 语义 |
| --- | --- | --- | --- |
| `aftersale_records` | `lww` | `record_uuid` | 远端 `updated_at` 严格更旧才覆盖（Last-Write-Wins），实写用单条原子 `ON DUPLICATE KEY UPDATE` 消除先查后写竞态 |
| `ledger_records` | `lww` | `record_uuid` | 同上（跑视频记录） |
| `device_mapping` | `lww` | `device_code` | 按设备码 LWW |
| `health_alerts` | `overwrite` | `name` | 快照表按主键覆盖（最新快照优先） |
| `billiard_tables` | `overwrite` | `id` | 按主键覆盖 |
| `xqzg_status` | `overwrite` | `id` | 按主键覆盖 |
| `submission_log` | `append` | `log_uuid` | 日志追加，`INSERT IGNORE` 只插新行永不覆盖旧行 |
| `kd_status` | `upsert_kd` | `(file_path, device_uid)` | 按 `(file_path, device_uid)` 增量 upsert，拒绝占位码，绝不按天 `DELETE` |

破坏性整表替换入口刻意不提供 HTTP 端点（留在客户端评审）。`health_alerts`/`kd_status` 等无 `updated_at` 游标的快照/日志策略差异以 `sync_core.TABLE_SPECS` 与 `build_query_sql` 为准。

### 本地反代（`core.local_web_server`）

桌面程序运行时按配置拉起本地 Web（默认 `http://localhost:8787`）：托管 v1 构建产物 + 把 `/api/*` 反代到云端上游（默认取 `core.endpoints.DEFAULT_SERVER_BASE_URL` = `http://49.235.34.253`）。配置键 `local_web` 落在 `config/misc.json`，形如 `{"enabled": true, "port": 8787, "api_base": "http://..."}`（`enabled` 缺省视为启用，`api_base` 缺省用默认上游）。纯标准库 `ThreadingHTTPServer`、daemon 线程、防目录穿越，上游超时 `_API_TIMEOUT=10s`。独立预览测试：`python -m core.local_web_server --port 8787`（独立模式不启 Qt GUI、不读配置文件，端口/目录由命令行指定）。

### 调用示例（Web HTTP）

查询售后记录分页（只读接口，默认无需 token）：

```python
import requests

# 本机 localhost 联调时用 session.trust_env = False，避免系统代理把 localhost 请求劫走
session = requests.Session()
resp = session.get(
    "http://49.235.34.253/api/records",
    params={"page": 1, "page_size": 20, "cycle_start": "2026/12/29", "sort_by": "occurred_at", "sort_order": "desc"},
    timeout=10,
)
if resp.status_code == 422:
    raise RuntimeError(f"参数校验失败（非字符串 detail）: {resp.json()['detail']}")
resp.raise_for_status()
data = resp.json()
print(data["total"], data["stats"]["unresolved"], len(data["rows"]))
```

带乐观锁更新与错误处理（要求服务端 `WRITE_ENABLED=true`；`AUTH_ENABLED=true` 时还需先登录拿 token）：

```python
import requests

base = "http://49.235.34.253"
s = requests.Session()
# AUTH_ENABLED=true 时取消下面两行注释；AUTH_ENABLED=false 时不要调 login（会 503 auth not enabled）
# token = s.post(f"{base}/api/auth/login", json={"username": "...", "password": "..."}, timeout=10).json()["token"]
# s.headers["Authorization"] = f"Bearer {token}"

rid = 123
# 1. 先读最新行拿到当前 updated_at
rows = s.get(f"{base}/api/records", params={"page": 1, "page_size": 1, "keyword": "示例"}, timeout=10).json()["rows"]
if rows:
    item = rows[0]
    rid, stamp = item["id"], item["updated_at"]
    # 2. 部分更新只发白名单字段 + updated_at
    r = s.put(f"{base}/api/records/{rid}",
              json={"solution": "已远程处理并复核", "resolved": "是", "updated_at": stamp},
              timeout=10)
    if r.status_code == 409:
        # 记录已被他人改动（或无变化空更新），重新读取再决定是否覆盖
        print("版本冲突或无变化：", r.json()["detail"])
    elif not r.ok:
        raise RuntimeError(f"HTTP {r.status_code}: {r.json().get('detail')}")
    else:
        print("更新成功：", r.json())
```

---

## 配置门面 config/（原 settings.json，2026-09-06 拆分）

> **单文件 settings.json 已下线**（自动迁移为 `settings.json.bak` 兜底保留）。配置现按域拆分为 `config/` 目录 8 个域文件，唯一读写入口为 [`core.app_settings`](#coreapp_settings) 门面：按键自动路由、进程缓存 + RLock、`credentials`/`database` 两域落盘自动 DPAPI 加密。旧配置在应用首启自动分拣（幂等，只补缺键），升级用户无感。表结构头部注释/文档中出现的「settings.json 某键」一律按本表路由到对应域文件。

### 键 → 域文件路由总表

| 域文件 | 键 | 类型/默认值 | 说明 |
|--------|-----|------------|------|
| paths.json | `exe_dir` | str | SnookerTracking 程序目录 |
| paths.json | `videos_dir` | str | 视频/日志文件目录 |
| paths.json | `cipher_tool` | str | AES 解码工具路径 |
| paths.json | `ffmpeg_path` / `ffprobe_path` | str | 自定义 ffmpeg / ffprobe 可执行文件路径（画质提升/视频修复优先使用，未配置时自动探测） |
| paths.json | `front_exe` / `backend_exe` | str | 前端/后端程序路径 |
| paths.json | `newlog_excel_dir` / `newlog_out_dir` | str | NewLog 批量整理 Excel 目录 / 输出目录 |
| paths.json | `last_exe` | str | 上次选择的程序名 |
| paths.json | `single_pending_root` / `single_videos_root` | str | 单杆视频待处理/产出根目录 |
| paths.json | `newlog_target_name` | str | NewLog 整理署名，同时作为售后面板填写人默认值 |
| ui.json | `dpi_scale` | int = 100 | DPI 缩放百分比 |
| ui.json | `font_size` / `font_family` | int = 10 / `Microsoft YaHei UI` | 全局字号/字体 |
| ui.json | `theme_mode` | str = "auto" | 主题模式 auto/light/dark |
| ui.json | `dark_theme` | bool = false | 深色主题开关（旧字段，theme_mode 兼容回退） |
| ui.json | `classic_layout` | bool = false | 经典布局模式 |
| ui.json | `startup_default_page` | str = "homeInterface" | 启动默认展示页面（homeInterface / managementHub / componentGalleryHub / paymentHub / aftersaleHub / ledgerHub / remoteHub / cameraHub / toolHub / worklogHub，非法值回退工作台；设置 → 应用配置 → 启动） |
| ui.json | `theme_color` | str = "#00BCD4" | 主题强调色（即时生效） |
| ui.json | `highlight_color` | [r,g,b] | 日志高亮颜色（旧字段，仅作 theme_color 兼容回退） |
| ui.json | `log_highlight_rules` | [object] | 日志高亮规则 `[{name, pattern, color, notify}]` |
| ui.json | `home_log_exclude_frp` | bool = false | 工作台日志列表排除 frp 相关日志 |
| ui.json | `panel_entry_popout` | bool | **兼容死键**：`main_window/ui/navigation.py::panel_entry_popout_enabled` 已硬编码返回 `False`，不再读取此键 |
| credentials.json 🔒 | `ssh_user` / `ssh_pass` | str | **设备**（XTCP 隧道目标）SSH 账号密码，与主面板 P2P 表单、统一设置页同键同源（密码 DPAPI 加密） |
| credentials.json 🔒 | `tcp_ssh_user` / `tcp_ssh_pass` | str | **直连主机**（远程页 TCP 卡 / frps 代理直连）SSH 账号密码——2026-10-04 与设备凭据拆开，避免改直连把隧道凭据一起覆盖（密码 DPAPI 加密） |
| credentials.json 🔒 | `tcp_servers` | [str] | 保存的 TCP 服务器列表（ip:port） |
| credentials.json 🔒 | `sftp_default_remote_path` | str | SFTP 默认远程路径 |
| credentials.json 🔒 | `frpc_server` | object | frpc 本地配置含 `serverAddr`、`serverPort`、`auth_method`、`auth_token` 和可选的 `natHoleStunServer`。只在保存并重连后应用新 STUN 地址 |
| credentials.json 🔒 | `frps_admin` | object | frps 网页管理 API 连接配置（`base_url`/`user`/`password` 等，Basic 认证）；空 `base_url` 视为未配置 |
| credentials.json 🔒 | `xtcp_secret_key` | str | XTCP 隧道密钥（`frpc_token`）；按 `KEY_DOMAIN` 归 **credentials** 域（非 remote.json），随整域落盘 DPAPI 加密 |
| credentials.json 🔒 | `upload_host` / `upload_port` / `upload_remote_dir` | str/int | 上传 SFTP 服务器与远端目录 |
| credentials.json 🔒 | `upload_user` / `upload_pass` | str | 上传专用账号密码（不复用 SSH 凭据） |
| credentials.json 🔒 | `api_credentials` | object | 运维面板 API 配置（见下） |
| credentials.json 🔒 | `lease_credentials` | str | 收款账号与密码的独立 DPAPI 密文，由设备收款模块加解密 |
| credentials.json 🔒 | `ai_vendor` | str = "deepseek" | AI 厂商标识（deepseek/qwen/kimi/zhipu/openai/gemini） |
| credentials.json 🔒 | `ai_model` | str | AI 模型名（空用厂商默认） |
| credentials.json 🔒 | `ai_api_keys` | object | 各厂商 API Key 字典（DPAPI 加密） |
| credentials.json 🔒 | `forensic_ai_analysis` | bool = true | 取证报告 AI 分析开关 |
| credentials.json 🔒 | `deepseek_api_key` | str | 旧版单厂商 Key（`ai_api_keys` 优先级更高，兼容保留） |
| database.json 🔒 | `mysql_sync` | object | MySQL 连接配置（见下） |
| database.json 🔒 | `data_retention` | object | 数据保留自动清理配置（见下） |
| aftersale.json | `aftersale_cycle` | object | 售后统计周期模式（见下） |
| aftersale.json | `aftersale_quick_phrases` | [str] | 售后录入页常用句（去重置顶） |
| aftersale.json | `aftersale_last_creator` / `aftersale_last_resolver` | str | 上次填写的填写人/解决人（预填记忆） |
| aftersale.json | `aftersale_cycle_recalc_pending` | bool | 重算待办标志（自愈机制内部键，勿手改） |
| aftersale.json | `aftersale_page_size` | int | 售后记录页每页条数 |
| aftersale.json | `aftersale_hidden_columns` | [str] | 售后记录表用户隐藏的列键列表（默认隐藏 `problem`/`response_time`） |
| aftersale.json | `aftersale_entry_draft` | object | 售后录入页表单草稿（恢复未提交输入） |
| aftersale.json | `aftersale_remember_occurred` | bool = true | 「记住上次发生日期」开关；关闭时会同步删除 `aftersale_last_occurred` |
| aftersale.json | `aftersale_last_occurred` | str | 上次新增记录的发生日期（开关关闭或无记录返回空串） |
| aftersale.json | `aftersale_auto_refresh` | bool = false | 记录页自动刷新开关 |
| aftersale.json | `aftersale_auto_refresh_interval` | int = 30 | 自动刷新间隔秒数；读取时 <5 或非法值回退 30 |
| perf.json | `perf_acrylic` / `perf_animation` | bool = true | 亚克力/动画性能开关 |
| perf.json | `perf_table_smooth` | bool = false | 全局表格平滑滚动（默认关） |
| perf.json | `perf_table_smooth_aftersale` / `perf_table_smooth_video` / `perf_table_smooth_management` / `perf_table_smooth_payment` / `perf_table_smooth_remote` | bool | 面板级平滑滚动覆盖（未设置回退全局 `perf_table_smooth`） |
| perf.json | `perf_animation_aftersale` / `perf_animation_video` | bool | 面板级动画覆盖（未设置回退全局） |
| perf.json | `perf_lean_delegate` | bool = true | 全局 Lean 轻量表格委托（只替换精确基础类，不动自定义委托子类） |
| perf.json | `perf_bigscreen_mode` | bool | 大屏模式手动开关（强制大屏布局/动画降级口径） |
| perf.json | `perf_dpi_degrade_pixels` | int（静态默认 6000000） | DPI 物理像素降级阈值；0 表示显式关闭像素降级 |
| perf.json | `perf_dpi_degrade_adaptive` | bool | 根据实测光栅耗时自适应调整像素降级阈值开关 |
| perf.json | `perf_table_scroll_blit` / `perf_table_scroll_blit_v2` | bool（默认 false） | 表格滚动位块搬移补丁开关（`v2` 默认关闭，仅显式开启才挂 `updateGeometries` 包装） |
| perf.json | `performance_mode` | bool | 旧字段（首次读取后自动移除，迁移为前两项关闭） |
| remote.json | `remote_sessions` | [object] | 保存的远程会话列表 |
| remote.json | `restore_remote_sessions` | bool = false | 启动时自动恢复远程会话（部分调用处默认值以源码 `get` 实参为准） |
| remote.json | `sftp_pending_queue` | list | SFTP 待恢复/断点续传队列持久化 |
| misc.json | `web_port` | int | **历史遗留死键**：当前运行代码不读取（仅迁移与旧测试引用），本地 Web 端口实际由 `local_web.port` 控制 |
| misc.json | `shortcut_*`（12 个固定键名，见 `main_window/shortcut_policy.py` `SHORTCUT_SPECS`） | str | 快捷键配置（如 `shortcut_flush`/`shortcut_start`/`shortcut_table_panel` 等 12 个键；不在 `KEY_DOMAIN` 中显式登记的键兜底落 `misc.json`） |
| misc.json | `local_web` | object | 本地 Web 服务配置 `{"enabled": true, "port": 8787, "api_base": "http://49.235.34.253"}`（`enabled` 缺省为启用，`api_base` 缺省取默认上游） |
| misc.json | `ssh_commands` | [str] | SSH 终端常用命令条 |
| misc.json | `ledger_remember_occurred` / `ledger_last_occurred` | bool=true / str | 跑视频「记住上次视频日期」开关与记忆值（关闭即清除日期） |
| misc.json | `ledger_auto_refresh` / `ledger_auto_refresh_interval` | bool=false / int=30 | 跑视频记录自动刷新（间隔 <5 秒或非法回 30） |
| misc.json | `frp_autostart` | bool = true | 远程 frpc 随程序启动开关 |
| misc.json | `frp_quality` | object | XTCP 打洞探测参数：`enabled`（默认 true）、`interval_sec`、`timeout_ms`（常规响应默认 1500 毫秒，范围 100~5000）、`fail_bad`（夹逼 2~10），默认值常量见 `core/visitor_probe.py` |
| misc.json | `sftp_max_concurrent_transfers` | int = 3 | SFTP 并发传输上限 |
| misc.json | `single_auto_open_dir` / `single_random_session_code` | bool=false / bool=true | 单杆视频：完成后自动打开目录 / 自动生成随机会话编码 |
| misc.json | `enhance_history` / `enhance_last_dir` / `enhance_params` | list / str / object | 画质提升历史记录（环形裁剪）、上次目录、上次参数 |
| misc.json | `update_auto_check` | bool = true | 启动自动检查更新开关 |
| misc.json | `update_base_url` | str | 更新源地址，缺省用 `core.endpoints.DEFAULT_UPDATE_BASE_URL`（`http://49.235.34.253/update`） |
| misc.json | `worklog_categories` / `worklog_templates` / `worklog_mindmap_links` | list / list / object | 工作留痕：自定义分类、记录模板、思维导图关联配置 |
| misc.json | `worklog_pomodoro_settings` / `worklog_pomodoro_stats` | object | 番茄钟时长/轮次设置与累计统计 |
| misc.json | `worklog_week_goal` | float = 0.0 | 周工时目标（小时），落盘前夹逼 `0~168` 并保留 1 位小数，0 表示未设置 |

🔒 = 加密域（落盘自动 DPAPI 加密、读取透明解密，密钥绑定当前 Windows 用户）。

### api_credentials 子结构（credentials.json，管理设置页维护）

| 字段 | 说明 |
|------|------|
| `active_source` | 启用的设备数据源：`kd`（默认）/ `xqzg` |
| `api1.username` / `api1.password` | 接口1 xqzg（Session 认证）账号密码 |
| `api2.username` / `api2.password` | 接口2 kd（JWT 认证）账号密码 |

### mysql_sync 子结构（database.json，MySQL 同步卡片维护）

| 字段 | 说明 |
|------|------|
| `enabled` | 是否启用（开启后 MySQL 完全替代本地 SQLite） |
| `host` / `port` | MySQL 服务器地址与端口（默认 3306） |
| `user` / `password` | 账号密码（密码 DPAPI 加密） |
| `database` | 数据库名（默认 autowork） |
| `auto_sync` | 已废弃（镜像推送机制 B 于 2026-08-23 下线，代码不再读取） |

### aftersale_cycle 子结构（aftersale.json，售后面板「统计周期设置」维护）

| 字段 | 说明 |
|------|------|
| `type` | 周期模式：`tue`（周二起，默认）/ `mon`（自然周）/ `custom`（自定义）/ `month`（自然月） |
| `start` | custom 模式的周期起始日（`yyyy-MM-dd`） |
| `span` | custom 模式的周期天数（≥1，默认 7） |

### data_retention 子结构（database.json，后台自动执行）

| 字段 | 默认值 | 说明 |
|------|--------|------|
| `enabled` | `true` | 总开关 |
| `age_days` | `60` | xqzg_status / kd_status 过期分区保留天数 |
| `check_interval_days` | `60` | 其余流水表的大小检查间隔（天） |
| `max_size_gb` | `3` | 触发按大小清理的表大小阈值（GB） |
| `min_size_gb` | `2` | 清理目标：删到低于该值停止（GB） |
| `min_keep_days` | `30` | 最低保留天数：最近 N 天数据永不删 |

清理范围：A = `xqzg_status` / `kd_status`；B = `aftersale_records` / `ledger_records` / `submission_log` / `health_alerts`（`tables` 白名单可过滤，未知表名忽略）。详见 [database.data_retention](#databasedata_retention)。

---

## 依赖方向

包级允许/禁止方向以 `tests/test_layering.py` 的 `FORBIDDEN` AST 守卫为唯一强制口径：

| 包 | 允许的下层依赖（概括） | 明确禁止 import 的上层包 |
| --- | --- | --- |
| `core` | Python/Qt 基础库、自身 | `workers`、`windows`、`main_window`（注：守卫未禁 `database`，但 `core` 除 `core.wecom_clip.py` 内一处函数内延迟 `import database` 外均不碰数据层，新代码保持 `core` 不依赖业务数据层） |
| `win_api` | `ctypes` / `core` | `workers`、`windows`、`main_window` |
| `database` | `core`（如 `core.secrets`、`core.utils`、`core.conn_logger`、`core.payment_ledger`）、`win_api` | `workers`、`windows`、`main_window`（唯一已登记待清理例外：`database/table_db.py` 内 `_trigger_merge_back` 引用 `workers` 起合并 worker，登记在 `tests/test_layering.py` 的 `KNOWN_EDGES`） |
| `workers` | `core`、`database`、`win_api` | `windows`、`main_window` |
| `windows` | `core`、`database`、`win_api`、`workers` | `main_window`（跨层通过回调/信号/`switch_to_page` 或主窗口注入的 `_remote_bridge` 通信） |
| `main_window` | 以上全部 | —（顶层 `main.py`、`autowork_with_table.py` 引用它） |

- **禁止运行时 import `tools`**：6 个运行包（`core/database/win_api/workers/windows/main_window`）及根入口文件（`main.py`、`autowork_with_table.py`、`p2p.py`、`video_ai_enhance.py`）都不得 import `tools` 包（`test_runtime_never_imports_tools` 等守卫强制）。
- **配置读取的真实例外**：各层默认经 `core.app_settings` 门面按键读写 `config/*.json`；唯一直读文件的主要例外是 `database/backend.py::_read_mysql_settings`（内联计算 `app_dir` 直读 `config/database.json` 并缓存，密码用函数内延迟导入的 `core.secrets.decrypt_settings` 解密）与 `database/data_retention.py`（直读 `config/database.json` 的 `data_retention` 节点）。修改 `database.json` 键名/结构或迁移逻辑时必须同步核对这两处。
