# DEVELOPMENT — 开发、测试与发布流程

> 本文覆盖「从拉代码到发版」的完整流程：环境、日常开发、测试矩阵、
> 提交前检查、发版动作。硬约束（目录边界/命名/禁改清单）以
> [AGENTS.md](../AGENTS.md) 为准，本文只讲**怎么做**。
> 部署到生产服务器的操作细节见 [DEPLOYMENT.md](DEPLOYMENT.md)。

---

## 1. 环境准备

### 1.1 解释器（优先用全依赖的 WorkBuddy venv；conda 历史状态使用前须现场验证）

| 解释器 | Python | PySide6 | 用途 |
| --- | --- | --- | --- |
| WorkBuddy 托管 venv `~/.workbuddy/binaries/python/envs/default/Scripts/python.exe` | 3.13（实测 3.13） | 6.11 ✅ | **当前推荐**：PySide6 / qfluentwidgets / paramiko 等全依赖可用，跑 pytest 与 offscreen 冒烟统一用它 |
| `python`（PATH 默认） | 随 shell PATH 变化（2026-12-29 实测为 3.13.14） | 随环境 | 各终端解析结果可能不同，**不要裸用 `python`**，显式写全路径 |
| `E:\ANACONDA\python.exe` | 3.13.9（2026-09 记录） | 6.9.2（2026-09 记录） | 2026-09 时点缺 `qfluentwidgets` / `paramiko` / `cv2` 等依赖；仅作历史基线溯源，使用前须实测当前依赖 |
| `C:\Users\shen_zhe\miniconda3\python.exe` | 3.13.9（2026-09 记录） | 6.11.0（2026-09 记录 QtCore DLL 报错） | 2026-09 时点 QtCore DLL 冲突；当前状态未重新实测，不作为默认测试解释器 |

- 跑任何命令**必须显式写解释器全路径**，不要裸用 `python`。
- 使用 conda base 解释器时，`import PySide6` 前可能需要「内联引导」，标准写法见
  [Qt内联引导说明.md](Qt内联引导说明.md)（WorkBuddy venv 已验证可直接 import）。
- GUI 脚本一律 `QT_QPA_PLATFORM=offscreen`（无显示器环境）。
- 缺依赖 → 报告给用户，**不擅自 pip/conda install**（AGENTS.md §3.2）。

### 1.2 依赖安装

```bash
pip install -r requirements.txt          # 桌面端
# Web 后端
cd web/aftersale_api && pip install fastapi uvicorn pymysql python-jose bcrypt
# Web 前端
cd web/aftersale_front && npm install    # v1
cd web/vue-pure-admin && pnpm install    # v2
```

## 2. 日常开发

```bash
<解释器全路径> main.py                    # 开发模式运行桌面端
<解释器全路径> -m core.local_web_server    # 独立跑本地 Web（默认 :8787）
cd web/aftersale_front && npm run dev      # v1 前端 dev
cd web/vue-pure-admin && pnpm dev          # v2 前端 dev
```

开发约定高频条目（完整见 AGENTS.md）：

- 改界面：项目**没有 .ui**（`autowork_with_table.py` 已被人手维护，改动前读
  [售后期记录页分层改造与UI组织评审2026-10-18.md](售后期记录页分层改造与UI组织评审2026-10-18.md)）；
  FluentWindow 各页直接改 `main_window/` 与 `windows/<module>/` 的 Python 代码。
- 改表结构：只改 `database/schema.py`，两侧自动迁移；新增 SQLite 专有 SQL 先扩
  `database/backend.py::_convert_sql`。
- 新增脚本：按前缀语义落目录（`test_`→tests/，`smoke_`/`verify_`/`regression_`→tools/smoke/，
  `perf_`/`bench_`/`scroll_`/`shot_`→tools/perf/，`probe_`→tools/probe/，
  `deploy_`/`upload_`/`publish_`→tools/deploy/，`sim_`→tools/update_sim/）。
- 脚本定位仓库根一律 `__file__` 上溯（tools/ 根=2 层，子目录=3 层），禁止 `sys.path.insert(0,'.')`。
- 一切临时产物落 `tools/_scratch/`（gitignore）；需留档的图落 `design/shots/` 或 `docs/<topic>/assets/`。
- 新增文档同一次提交内挂进 [docs/README.md](README.md)。

## 3. 测试矩阵

| 层 | 命令 | 说明 |
| --- | --- | --- |
| 离线单测（默认定向） | `<解释器> -m pytest tests/test_<相关模块>.py -q` | 用全依赖解释器；判定是否改坏用**同一解释器前后 A/B 对比**（不套用 AGENTS.md §5.2 的 `E:\ANACONDA` 缺依赖历史基线） |
| 离线单测（全量，限条件） | `<解释器> -m pytest tests/ -q` | 约 2658 条、8–10 分钟；仅在公共底座改动、跨模块重构、发版前或用户要求时执行（见 AGENTS.md §4 第 2 条） |
| GUI 冒烟（offscreen） | `<全依赖解释器> tools/run_with_qt.py run tools/smoke/smoke_<name>.py` | 界面骨架与集成点自证，如 `smoke_video_enhance_hub.py`、`smoke_worklog_hub.py`、`smoke_dahua_camera_ui.py`；`run_with_qt.py` 只做 Qt 内联引导，不改环境 |
| 真机冒烟 / 等价性验证 | `python tools/smoke/<name>.py` | 需真机/真实网络/真实 frpc，人工执行 |
| 真机端到端回归 | `python tools/smoke/regression_*.py` | 如 `regression_aftersale_ui.py` |
| 性能测量 | `python tools/perf/<name>.py` | 如 `scroll_profile.py`、`column_merge_probe.py`、`shot_fluent_mainwindow.py`（真机截图） |
| 压测 | `python -m tools.stress_test.run_stress` | 见 `tools/stress_test/README.md` |
| 更新链路仿真 | `python tools/update_sim/sim_*.py` | 不碰真机，本地仿真 zip+updater 全链路 |
| Web E2E | `node web/aftersale_front/tools/verify_*.mjs`、`web/vue-pure-admin/tools/verify_pure_admin.mjs` | Playwright，executablePath 指本地 Chrome；`serve_dist_v2.mjs` 本地仿真 v2 产物 |
| 仓库自检 | `python tools/check_refs.py --all`、`python tools/api_doc_audit.py --strict` | 断链 rc=0；API 文档声明符号严格核对 rc=0（不带 `--strict` 时只出报告恒 rc=0） |

交付标准（团队约定）：真实代码修复 + 视觉截图 + smoke 断言 + 定向 pytest 回归（公共底座改动/发版前改跑全量）；
性能类另附 cProfile 前/后证据。标准链路 = 本地 mock 自测 → Linux 真机回归 → 生产端到端。

## 4. 提交前检查清单

按顺序执行，任一项不过不提交（与 AGENTS.md §4 同步）：

1. `python tools/check_refs.py --all` → rc=0（新断链必须修，不许加白名单）。
2. 定向 `pytest tests/test_<相关模块>.py -q`（全依赖解释器）→ 同解释器下无新增失败；只有公共底座改动、跨模块重构、发版前或用户要求时才跑全量 `pytest tests/ -q`（条件同 AGENTS.md §4 第 2 条）。跑测试前后比对 `config/*.json` 与 `database/*.db` 内容哈希无测试写入（注意本机常驻 `main.py` 可能自写配置，须用内容哈希与来源甄别）。
3. `python -m compileall -q tools design tests` → rc=0。
4. `git status --porcelain -uall` → 无预期外新文件；临时产物都在 `tools/_scratch/`。
5. 新增文档已挂 `docs/README.md`；新增脚本符合前缀与目录判据。
6. 目录结构变了 → 同步根 `README.md`「项目结构」段。
7. 改了 `docs/API.md` 登记的公开接口 → 跑 `python tools/api_doc_audit.py --strict`（要求 rc=0）。
8. 没碰 AGENTS.md §3.1 禁改文件（以 AGENTS.md §3.1 实时清单为准，含 config/、*.db、frpc*、build/dist、autowork_with_table.py 等）。

Git 纪律：AI 不代用户 commit/push/reset；移动已入库文件用 `git mv` 并同步修 dirname 层数与全仓引用。

## 5. 发版流程

1. **打构建**：`python build_exe.py`（双产物：`dist/AutoWork/` onedir + `dist/aftersale.exe` onefile）。
   首次发布更新包前必须重新 build（updater bat/vbs 随包）。
2. **本地仿真**：`tools/update_sim/sim_publish_and_client.py` 等跑通 zip → updater → 换位 → 重启 → 回执全链路。
3. **发布更新包**：`AFT_SSH_PASS=... python tools/deploy/publish_update.py`
   （latest.json `.tmp`+mv 原子切换，保留 3 版；更新源 `update_base_url`，默认 `http://49.235.34.253/update`）。
4. **Web 端发布**：见 [DEPLOYMENT.md](DEPLOYMENT.md) §3（v1/v2 并行整包 / 后端重启）。
5. 发版后在 [CHANGELOG.md](CHANGELOG.md) 补阶段条目；版本号 BASE 提升时改 `core/version.py`。

## 6. 故障与取证

- SSH 连接失败 → 远程页/会话窗口「故障取证」一键生成诊断包（球桌/设备/会话/连接日志 + 诊断命令输出），可选 AI 分析。
- 连接日志落 `logs/autowork_conn.log`（2MB 轮转）；frp 日志可在首页工作台排除显示。
- 生产服务器只读侦察用 `tools/deploy/prod_ssh.py`，确认现状后再动写操作。

## 7. API.md 审计基线（`tools/api_doc_audit.py`）

审计对比 `docs/API.md` 与各模块 AST，输出 `deleted` / `undocumented` / `missing_modules` /
`no_source` 四类 JSON。**默认是报告模式（rc=0）**；加 `--strict` 后只要 `deleted` 或
`no_source` 非空即返回 **rc=1**，这两项可直接作为提交前门禁。

**2026-12-29 工具修正口径**（旧版「35 符号 deleted 全是常量盲区」「undocumented/missing_modules 为 0」
的快照已作废）：
- `deleted` 只统计**显式声明**（表格首列的 `` `func(...)` `` 签名 + `#### 类` 标题里的类名）；
  正文段落与表格说明列里的 `` `xxx()` `` 视为交叉引用，只用于核销 `undocumented`，不参与 `deleted`。
  这样 Qt 方法（`viewport()`）、SQL 函数（`CAST(`）与回调参数不再被误报为本模块已删接口。
- AST 符号覆盖顶层函数/类、模块常量赋值、`__getattr__` 内声明的字符串常量名、导入名（含函数内
  延迟 import）、类方法与 Signal 类属性、以及跨文件 Mixin/基类继承来的方法。
- 非模块的 `##`/`###` 标题（如 `### api_credentials 子结构…`、`### REST API…`）会立即结束上一个
  模块的符号收集作用域，不再需要保留假模块名来避免串号（`no_source` 因此可真实归零）。
- `missing_modules` 递归枚举六个运行层的**全部子包** `.py` 文件（跳过 `__init__.py` 包壳与 `_archive`）。

**当前基线快照（2026-12-29 实测）**：

| 类别 | 数量 | 解读与门禁规则 |
| --- | --- | --- |
| `deleted` | **0** | 显式声明的接口在对应模块 AST（含继承/导入/常量）中都存在。**门禁项**：`--strict` 要求保持 0；代码删除/改名后必须同步更新 `API.md` 对应行。 |
| `no_source` | **0** | 所有模块小节标题都对应真实文件或真实包目录。**门禁项**：`--strict` 要求保持 0。 |
| `undocumented` | 110 符号 / 27 模块 | 模块里公开顶层函数/类未在其文档小节正文中提及，属**存量文档补充积压**（非门禁项；补文档时同步减少，新增公开接口建议顺手登记）。 |
| `missing_modules` | 97 个模块 | 尚未在 `API.md` 建模块小节的源码 `.py` 文件（含全部子包的真实计数，旧「0」只是漏扫子包造成的假象）。属**存量文档积压**，逐步补登记，不作一次性硬清零。 |

