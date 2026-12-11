---
summary: 定义 CoCo M17（Beta 14，COCO-BETA-R60～R63）冻结规格：一等 agy_exec 多 Harness 适配器与非阻塞分离式异步唤醒、三处微摩擦清零、前后端提示词渐进式解耦与 pytest-xdist 并行回归加速。
read_when:
  - 设计、实现、复核或验收 M17（Beta 14）agy_exec 适配器、跨 Harness 约束匹配、分离式异步唤醒、Playwright 缓存透传、ui_probe.wait_ms、单步 analysis 租约归还、前后端提示词解耦或 pytest-xdist 并行回归
  - 核对 COCO-BETA-R60 至 COCO-BETA-R63 契约与防过拟合边界
---

# 多 Harness 协作、分离式异步唤醒与并行回归（multi-harness-wakeup-and-xdist 维度）

本维度基于 2026-12-08 A/B #7（`Release Inspector`）全量取证、剩余微摩擦分析以及人类对多 Harness 协作（如 GPT 负责后端与测试、`agy` Hydrogen 负责前端并验证异步唤醒）、前后端规范渐进式解耦及全量 `pytest` 24 分钟回归提速的授权，定义 **M17 / Beta 14（`COCO-BETA-R60`～`R63`）** 冻结规格。所有能力严格保持 **100% 领域与技术栈无关**。

## COCO-BETA-R60 一等 `agy_exec` 适配器、跨 Harness 约束匹配与分离式异步唤醒

- **要求（`adapters/cli_harnesses.py`、`adapters/wakeup_harnesses.py`、`controller/intent.py`、`controller/resources.py`、`cli/main.py`）**：
  1. **一等 `agy_exec` CLI 适配器（`adapters/cli_harnesses.py`、`controller/intent.py`）**：
     - 将 `"agy_exec"` 注册进 `ADAPTERS`、`_ADAPTER_BY_HARNESS`（`"agy"` / `"agy_exec"` 均映射到 `"agy_exec"`）、`_DEFAULT_FAMILY_BY_ADAPTER`（`"agy_exec": "agy"`）、`_DEFAULT_BINARY_BY_ADAPTER`（`"agy_exec": "agy"`）及 `controller/intent.py` `_lease_family` 别名表（`"agy_exec": "agy"`）。
     - **保持 M5 探活兼容**：`probe_harness("agy")` 与 `probe_harness("agy_exec")` 仅执行 `[str(executable), "--version"]`（严禁调用 `agy --help`，既满足 M5 `all(line == ["--version"])` 冻结断言，又避免探活拉起语言服务）；安装可用时返回 `"adapter": "agy_exec"`、`"family": resolved_family`、`"installed": True`、`"version": version`（`1.5.*` 记为 `version_status="verified"` 且 `allowed_deliver_to=["local", "pr", "release"]`，其余版本为 `"unverified_version"` 且 `["local"]`）。
     - 实现 `_run_agy_exec` 并接入 `resolve_cli_invocation` 与 `main()`：
       - 支持模型别名归一化（`"hydrogen"` / `"agy-hydrogen"` → `"gemini-4-hydrogen"`）及 `--effort` 归一化（`agy` 支持 `low|medium|high|xhigh|max`，将 `"ultra"` 映射为 `"xhigh"`）；
       - 严格将全部参数（`--model`、`--effort`、`--output-format json`、`--disable-slash-commands`、只读分析态 `--mode plan --sandbox` 或可写工作树态 `--dangerously-skip-permissions --sandbox`、可选 `PreviewBridge` `--add-dir <bridge_path>`）置于 `-p <prompt>` 之前；
       - 为 `agy_exec` 的前端 UI `develop/change` 任务自动挂载宿主侧 `PreviewBridge`（`COCO_PREVIEW_BRIDGE_DIR`），支持沙箱内 `coco-ui-mock-preview` 真浏览器自测；
       - 解析 `agy --output-format json` 输出（`status == "SUCCESS"` 时提取 `response`，非零退出或错误状态按 `_classify_failure` 分类并写 `outcome_path`），经 `_detect_outputs` 采集 Git/对象产出写入 `result_path`。
  2. **跨 Harness 别名与模型族约束匹配（`controller/resources.py`）**：
     - 在 `ResourceManager.candidates` 约束筛选中支持规范 Harness 别名等价匹配（`{"codex", "codex_exec"}`、`{"agy", "agy_exec"}`、`{"dsh", "dsh_headless"}`、`{"stdio", "stdio_file"}`），以及 `agy` 基础模型名/简写对带 effort 后缀模型 ID 的匹配（如约束 `"gemini-4-hydrogen"` 或 `"hydrogen"` 可匹配 `"gemini-4-hydrogen-high"`/`"gemini-4-hydrogen-xhigh"`/`"gemini-4-hydrogen-medium"`/`"gemini-4-hydrogen-low"`；显式指定后缀时精确匹配对应后缀或无后缀基名）。
  3. **分离式异步唤醒与 `remote: "auto"` 自动解析（`adapters/wakeup_harnesses.py`、`cli/main.py`）**：
     - `_SessionWakeup._run` 改为使用 `subprocess.Popen(..., start_new_session=True)` 启动唤醒进程，将 `stdout`/`stderr` 重定向至立即 unlink 的临时文件（避免父进程分离后触发 `SIGPIPE`），写入并关闭 `stdin` 后仅作短宽限观察（如 `2.5s`）：
       - 宽限内退出 `0`（如快速 mock CLI）直接返回 `{"delivered": True, "status": "DELIVERED"}`；
       - 宽限内非零退出且命中忙态模式（覆盖 `busy` / `already running` / `in progress` / `active turn`）时按 `(0.5, 1.5, 3.0, 5.0)` 退避重试，否则返回 `FAILED`；
       - 超过宽限仍在运行（真实恢复的 Turn 2 已接受提示并持续执行）时，关闭父端文件句柄、不终止子进程，立即返回 `{"delivered": True, "status": "DELIVERED", "detached": True, "pid": proc.pid}`，杜绝 30 秒误杀与 Turn 2 调用 `daemon.stop` 时的 `inflight` 死锁。
     - `cli/main.py` 在 `wave.start` / `wave.advance` 预处理 `codex` 回调时，支持 `"remote": "auto"`（且当 `"session_id": "auto"` 自动解析 `CODEX_THREAD_ID` 且省略 `"remote"` 时亦自动探测）：优先读取 `CODEX_REMOTE`，否则检查 `$CODEX_HOME/app-server-control/app-server-control.sock`（默认 `~/.codex/...`；目录须非符号链接且同 UID，socket 文件允许同 UID 符号链接指向同 UID 存活 Unix socket，采用无侵入 `SOCK_DGRAM` `connect_ex` 探测）并自动填入 `unix://...`；保持 `adapters/wakeup_harnesses.py` 自身纯洁，不在省略 `remote` 时擅自注入 `--remote`。
     - **真实宿主唤醒与混合波次挂接加固（M17.1 / `1440bc7`）**：`_SessionWakeup` 识别 Codex Desktop 持锁 `already has an active writer` 并在退避重试耗尽后自动回退一次 `codex exec fork --skip-git-repo-check`，失败回执仅返回分类 `reason` 码（`ACTIVE_WRITER_CONFLICT`/`SESSION_BUSY`/`WAKEUP_EXIT_NONZERO`/`WAKEUP_EXEC_FAILED`）且不落原始 stderr；`wave.start` 自动挂接同波次在飞 `cli_sandbox` 尝试（`watched_attempt_ids`），`session.yield` 接受 `RUNNING` `wave_job_id` 并与混合 `wave.acquire(execution_mode="auto")`（原生 `spawn_agent` + `agy_exec` 并发）闭环对齐。
- **验收标准**：`probe_harness("agy")` 仅调 `["--version"]` 且返回 `adapter="agy_exec"`；`_run_agy_exec` 参数顺序与 JSON 产出解析、只读 `--mode plan` 与可写 `PreviewBridge` 均通过独立测试；`resources.candidates` 别名与模型族匹配通过；`_SessionWakeup` 慢速 4 秒模拟唤醒子进程不超时不被杀且不阻塞 `daemon.stop`，忙态/持锁 `fork` 回退、`cli/main.py` `remote: "auto"`（含同 UID 符号链接 socket）与 `wave.start` 挂接 `session.yield` 均通过验证。
- **来源**：2026-12-08 用户授权多 Harness（`agy` Hydrogen 前端 + GPT 后端）与异步唤醒实战测试；状态 `approved / complete`（候选 `0439983` + `1440bc7`）。

## COCO-BETA-R61 清零 A/B #7 暴露的三处工程微摩擦

- **要求（`controller/local_verification.py`、`controller/core.py`、`controller/command_contracts.py`）**：
  1. **只读透传宿主 Playwright 浏览器缓存（`controller/local_verification.py`）**：
     - `_run_in_directory` 保持 `HOME=str(scratch)` 写隔离不变，同时按顺序探测 `os.environ.get("PLAYWRIGHT_BROWSERS_PATH")`、真实宿主 `~/Library/Caches/ms-playwright`（macOS）与 `~/.cache/ms-playwright`（Linux）；若命中已存在目录，只读透传为测试子进程 `env["PLAYWRIGHT_BROWSERS_PATH"]`。
  2. **`ui_probe` 契约暴露 `wait_ms`（`controller/local_verification.py`）**：
     - `_ui_probe_settings` 新增可选整数 `wait_ms`（`0 <= wait_ms <= 15000`，拒绝 `bool`/非整数/越界并报 `INPUT_INVALID` + `field_path: "/ui_probe/wait_ms"`）；提供时 `_run_ui_probe` 向 `coco-ui-probe` 透传 `["--wait-ms", str(settings["wait_ms"])]`。
  3. **原生租约 `analysis` 任务单步 `lease.release`（`controller/core.py`、`controller/command_contracts.py`）**：
     - `lease.release` 的 `releases[]` 条目新增可选互斥字段 `analysis_content`（非空字符串）与 `object_ref`（已有对象摘要），仅允许在 `task["kind"] == "analysis"` 且 `outcome == "SUCCEEDED"` 的 `native_lease` 尝试上使用（用于 `change`/`verification` 任务或非 `SUCCEEDED` 报 `INPUT_INVALID`）。
     - 传入 `analysis_content` 时在单次 `lease.release` 内自动写入对象存储、构造合规 `RESULT` manifest、采纳 `task_submit_result` 并归还槽位，在对应 `released` 回执条目返回 `output_object_ref`。
- **验收标准**：隔离 `HOME` 下正确透传已有 Playwright 缓存目录且不回退写脏宿主 `HOME`；`ui_probe.wait_ms` 合法透传与非法值拒绝均通过；`t-oracle` 经 `wave.acquire` → 单次 `lease.release(analysis_content=...)` → `oracle.apply_decomposition` 全通，且对 `change`/`verification` 任务传 `analysis_content` 明确报错。
- **来源**：2026-12-08 A/B #7 实测取证与用户认可优化项；状态 `approved / complete`（候选 `0439983`）。

## COCO-BETA-R62 前后端提示词渐进式解耦与技能手册瘦身

- **要求（`adapters/cli_harnesses.py`、`skills/SKILL.md`、`skills/roles/leader.md`、`README.md`）**：
  1. **纯后端任务跳过前端 UI 提示与无用 `PreviewBridge`（`adapters/cli_harnesses.py`）**：
     - 新增 `_is_pure_backend_develop_task(context)`：当 `owned_paths` 非空、不含任何前端目录段（`public`/`web`/`frontend`/`ui`/`client`/`views`/`templates`/`static`/`styles`/`components`/`pages`/`dist`）或前端后缀（`.html`/`.css`/`.jsx`/`.tsx`/`.vue`/`.svelte`）、每条路径首段（或 `src/` 下次段）均属后端/核心目录（`server`/`backend`/`api`/`db`/`database`/`migrations`/`cli`/`scripts`/`lib`/`core`/`engine`/`models`/`services`/`storage`）且无 `retry_context.ui_probe_feedback` 时判定为纯后端任务。
     - 纯后端 `develop/change` 任务跳过启动 `PreviewBridge`，且 `_build_prompt` 注入精炼的后端/服务端工程契约指引（聚焦服务端不变量、持久化与并发一致性、契约保真），不再注入 20 行 Web UI / `coco-ui-mock-preview` / `390x844` 段落；UI 任务仍保持完整前端指引，并在指引中说明优先读取目标仓 `docs/.agent/conventions/frontend.md`（若存在）及按已确认基线范围选择 `viewports`（如基线明确排除移动端适配则仅探测桌面视口）。
  2. **技能手册前缀瘦身与新能力对齐（`skills/SKILL.md`、`skills/roles/leader.md`、`README.md`）**：
     - 在完整保留 M11–M16 全部既有测试锚点与防过拟合纪律的前提下，精简 `skills/SKILL.md` 与 `skills/roles/leader.md` 冗余重复段落（目标合计缩减 ≥ 30% 字节），并补充 `agy_exec` 多 Harness 配置、`wave.start` 分离式异步唤醒（`session_id: "auto"`、`remote: "auto"`）、单步 `lease.release(..., analysis_content=...)` 及 `ui_probe.wait_ms` 说明。
- **验收标准**：纯后端 `owned_paths=["server"]` 的 `_build_prompt` 不含 `coco-ui-mock-preview` / `390x844` 且不启动 `PreviewBridge`；UI `owned_paths=["public"]` 保持全部 M14–M16 既有提示断言通过；M11–M16 全部技能文档测试通过且 `skills/SKILL.md` + `skills/roles/leader.md` 体积明显缩减、零 Demo 过拟合词。
- **来源**：2026-12-08 用户渐进式阅读意见与外层前缀降本分析；状态 `approved / complete`（候选 `0439983` + `1440bc7`）。

## COCO-BETA-R63 `pytest-xdist` 并行全量回归加速

- **要求（`pyproject.toml`、`requirements.lock`、受影响测试隔离点）**：
  - 在 `pyproject.toml` `[project.optional-dependencies].test` 与 `requirements.lock` 固定加入 `pytest-xdist==3.8.0`（及依赖 `execnet==2.1.2`）并安装至本地 `.venv`。
  - 修复全量 `pytest -n auto -q -p no:cacheprovider` 并行运行下暴露的任何跨进程共享临时路径、端口或缓存竞态，确保全量回归在多核下稳定 0 失败通过并显著快于单进程 23m40s 基线。
- **验收标准**：`pyproject.toml` 与 `requirements.lock` 包含精确锁版本；`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider` 全量 0 失败通过。
- **来源**：2026-12-08 用户询问并确认全量回归提速；状态 `approved / complete`（候选 `0439983`，`pytest -n auto` 全量 1,170 passed 用时 2m44s，提速 8.63x）。
