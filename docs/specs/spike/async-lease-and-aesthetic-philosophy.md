---
summary: 定义 CoCo M16（Beta 13，COCO-BETA-R56～R59）冻结规格：去偏置可配置设计哲学与需求覆盖校验、可扩展异步波次回调唤醒（codex/agy）与部分配额信号量租约、五处状态机摩擦清零及沙箱内 Mock 数据 UI 自测闭环。
read_when:
  - 设计、实现、复核或验收 M16（Beta 13）设计哲学配置、异步波次唤醒、部分配额信号量租约、Oracle 修订、Test 原地重试或沙箱内 UI Mock 自测
  - 核对 COCO-BETA-R56 至 COCO-BETA-R59 契约与防过拟合边界
---

# 可配置设计哲学、异步唤醒信号量与零摩擦闭环（async-lease-and-aesthetic-philosophy 维度）

本维度基于 2026-12-08 人类对 A/B #6（CoCo Beta 12 vs `managit`）的体验裁定与联合 Codex 只读取证报告（确认四大系统性改进点：① 内置 `design_references.py` 隐含冷灰 SaaS 审美偏置且缺少需求覆盖核验，导致视觉辨识度略逊于 `managit` 且排行榜被隐藏/未排序；② 长阻塞 `wave.advance` 与宿主观察窗口错配造成 53 轮 / 604 万 Token 看守等待，且缺少“4 任务申请 3 剩余槽位”部分授额与提前分批归还机制；③ `T#44–48` Oracle 修订、`T#114` Test 夹具重试、`T#127` 视觉重开状态割裂、`T#38` `subagent.status` 与 `T#149` `materialize_local` 存在 5 处状态机与契约摩擦；④ 沙箱内 UI Worker 缺少受限 Mock 数据自测路径），定义 **M16 / Beta 13（`COCO-BETA-R56`～`R59`）** 冻结规格。所有能力严格保持 **100% 领域与技术栈无关**。

## COCO-BETA-R56 去偏置可配置设计哲学、双轴视觉复核与需求覆盖追溯

- **要求（`controller/design_references.py`、`controller/architect.py`、`controller/core.py`、`controller/command_contracts.py`、`controller/context.py`）**：
  1. **结构原型与可配置设计哲学解耦（`controller/design_references.py`）**：
     - 保留 `DESIGN_CATALOGUE_VERSION = 1`（向后兼容）并新增 `DESIGN_PHILOSOPHY_VERSION = 1`：8 类 `LAYOUT_ARCHETYPES`（`workbench`、`master_detail`、`data_table`、`conversational`、`canvas_inspector`、`wizard_flow`、`dashboard_grid`、`settings_form`）仅描述领域与风格中立的空间结构与交互人机工学，**移除 `workbench` 中写死 Linear/Vercel 单一冷灰 SaaS 风格与一刀切禁止头图/渐变/材质层次的偏置**（保留广泛跨体系结构参考如 Apple HIG / Stripe / Notion / Figma / VS Code / Raycast / Airtable / ChatGPT / Material 3 / GitHub Primer / Shopify Polaris / Refactoring UI / WCAG 2.2）。
     - 新增可选、可配置的设计哲学谱系 `DESIGN_PHILOSOPHY_PROFILES`（在 `project.register` `policy.design_profile` 或 `baseline.confirm` 配置，默认 `"auto"`，并支持自定义 `policy.design_guidance` 自由文本完全覆盖）：
       - `"auto"`：提炼跨流派通用设计哲学（实体质感与分层透光、精致材质对比与光影呼吸、清晰排版节奏与克制高雅、按产品语义自主选择调性，拒绝廉价堆砌但绝不禁用高质感品牌视觉与渐变材质）；
       - `"tactile_glass"`：以物理优雅器物与 Apple HIG / Liquid Glass 哲学为启发（通透层次、柔和边缘高光、触觉反馈、精致材质深度与留白优雅）；
       - `"editorial_craft"`：暖纸墨色、强排版叙事、鲜明品牌头图与高对比内容区；
       - `"neutral_utility"`：低饱和高密度极简工具风；
       - `"none"`：完全关闭内置美学哲学注入，仅保留用户/项目自带规范。
     - `render_design_catalogue_summary(design_profile="auto", design_guidance=None)` 按项目配置动态渲染；非法 `design_profile` 报 `INPUT_INVALID`。
  2. **需求覆盖追溯（`requirement_coverage`）与双轴视觉复核**：
     - `coco-workpacks` v1 新增可选 `requirement_coverage` 数组（每项为 `{requirement, entry_point, behavior_ids, verification_ids}`，省略时 100% 兼容 M0–M15）：校验引用 `behavior_ids` 属于 `design_decisions` 且 `verification_ids` 属于 `verification_plan`，防止原始显性需求（如排行榜、筛选、导出等）被静默降级为无入口或无排序断言的内部函数。
     - `review.record_visual` 新增可选布尔字段 `ergonomics_passed` 与 `aesthetics_passed`（省略时向后兼容）；若任一为 `false` 却提交 `verdict == "PASS"`，报 `INPUT_INVALID`，防止“布局过关”掩盖“美术平庸”。
- **验收标准**：`design_references.py` 默认输出不含 Linear/Vercel 单一风格偏置且支持全部 5 种 `design_profile` 与自定义 `design_guidance` 覆盖；非法 `design_profile`、`requirement_coverage` 悬空引用及 `aesthetics_passed=false` 搭配 `verdict="PASS"` 均报 `INPUT_INVALID`；历史项目零回归。
- **来源**：2026-12-08 用户意见 #1、#2、#7 与联合取证报告；状态 `approved / complete`（候选 `4a76892`，待人工 `verified`）。

## COCO-BETA-R57 可扩展异步波次唤醒（`codex`/`agy`）与部分配额信号量租约

- **要求（`adapters/wakeup_harnesses.py`、`controller/core.py`、`controller/intent.py`、`controller/daemon.py`、`controller/command_contracts.py`、`cli.py`、`mcp_facade.py`）**：
  1. **部分授额与分批归还信号量租约（`wave.acquire` / `lease.release` / `lease.renew` / `wave.collect_and_verify`）**：
     - **`wave.acquire`**（非阻塞、幂等、可与其他只读工具并行发起）：接收 `scope_id`、`request_id`、`config_groups`、可选 `task_ids`、`max_grants`、`execution_mode`（`"auto" | "native_lease" | "cli_sandbox"`）、`caller_harness`（如 `"codex"` / `"agy"`）、`lease_ttl_seconds`（默认 1800，范围 `30..7200`）。
       - **部分授额（满足需求 #8）**：当待派任务数超过剩余可用并发槽位（如申请 4 个仅剩 3 个）时，**不整批失败**，按 LPT 优先级原子授予剩余可用数（`granted` 含 3 项），并在 `deferred` 明确列出剩余待派任务（`reason: "CAPACITY_LIMITED"`）与 `quota: {requested, granted, deferred, remaining_slots}`。
       - **同家族原生 vs 异家族沙箱路由**：`execution_mode == "auto"` 时，若所选候选 `harness` 与 `caller_harness` 属于同一家族，返回 `execution_mode: "native_lease"`（已占并发槽位、预建隔离 worktree、写入 `0600` 职责隔离 `launch_prompt_path`、附 `native_launch_hint` 强制 `fork_turns: "none"` 等零历史参数，**不泄露兄弟 worktree 路径**）；若属于**异家族模型**或显式要求 `cli_sandbox`，自动返回 `execution_mode: "cli_sandbox"` 并在 daemon 后台非阻塞拉起受管沙箱子进程，共享同一信号量配额池。
     - **`lease.release`**（支持单条/分批提前归还）：接收 `scope_id`、`request_id`、`releases: [{attempt_id, outcome: "SUCCEEDED"|"FAILED"|"CANCELLED", summary?, auto_commit_worktree?}]`。
       - 允许在同批其他任务仍在运行时，对单个已完成或**已失败需立刻重试**的子代理提前归还额度；对 `native_lease` `SUCCEEDED` 任务执行受控工作树提交与 `owned_paths` / 主仓干净度硬验收；释放后立即归还对应槽位并返回最新 `available_slots` 与可立即补派的 `next_deferred_task_ids`。
     - **`lease.renew`** 续期租约；超期租约在下一次申请或状态检查时自动回收防死锁。
     - **`wave.collect_and_verify`** 一次性回收剩余/已提交产出、校验 `owned_paths` 与主仓干净度并触发组合 `verification.local`（含 `ui_probe`）返回紧凑简报与持久化截图。
  2. **可扩展异步波次作业与宿主回调唤醒层（`adapters/wakeup_harnesses.py`、`wave.start`、`wave.status`）**：
     - 新增可扩展唤醒适配器注册表 `adapters/wakeup_harnesses.py`（`WakeupAdapter` 协议与 `register_wakeup_adapter`），第一期内置合法文档入口适配器：
       - `codex`：通过标准输入调用 `codex exec resume [--remote <addr>] [--json] <session_id> -`（校验合法 `session_id` 与本地 `unix://` / loopback `ws://` 地址，零 argv 凭据，忙态有限退避重试）；
       - `agy`：通过文档入口 `agy --resume <conversation_id> --output-format json -p <message>`（并支持可选 `ANTIGRAVITY_LS_ADDRESS` 只读空闲探活，绝不向 SQLite/日志持久化 CSRF token）；
       - `file_signal`：本地结构化事件落盘钩子（供无网络单测与第三方自定义扩展）。
     - **`wave.start`**（与 `wave.advance(..., async_mode=true)` 等价）：立即返回持久化 `wave_job_id` 与初始授额/派发快照，由 `deliveryd` 后台异步监控（支持 `notify_on: "wave_terminal" | "any_terminal"`）与自动验证，终态时幂等触发一次已注册的 `callback` 唤醒主会话 Leader，使 Leader 可安全交出 turn 并在唤醒后零轮询继续；**`wave.status`** 只读查询作业状态与唤醒回执；`deliveryctl` 在 `session_id: "auto"` 时自动从调用环境读取 `CODEX_THREAD_ID` 或 `ANTIGRAVITY_CONVERSATION_ID`。
- **验收标准**：4 任务对 3 并发池场景下 `wave.acquire` 精准授予 3、延迟 1；单个失败或完成任务经 `lease.release` 立即归还 1 槽位并成功补派第 4 任务或重试失败任务；异家族自动走 `cli_sandbox` 而同家族走 `native_lease` 且隔离 prompt 互不泄露兄弟路径；租约过期自动回收；`wave.start` 立即返回并在后台完成后触发可插拔唤醒适配器（验证 `codex`、`agy` 命令行构造/校验与 `file_signal` 端到端唤醒回执及幂等不重发）。
- **来源**：2026-12-08 用户意见 #3、#8；状态 `approved / complete`（候选 `4a76892`，待人工 `verified`）。

## COCO-BETA-R58 五处状态机与契约摩擦清零（`T#44–48`、`T#114`、`T#127`、`T#38`、`T#149`）

- **要求（`controller/core.py`、`controller/command_contracts.py`、`controller/local_verification.py`、`controller/intent.py`）**：
  1. **`T#44–48` 可审计 Oracle 修订与分析任务重试**：
     - `oracle.apply_decomposition` 新增可选 `amendment_reason`（非空字符串）：当显式传入的 `workpacks` 与独立作者 `content_ref` 存在差异时，若提供 `amendment_reason`，允许冻结修订版 `workpacks`，同时不可变保留 `author_content_ref`、持久化 `amended_workpacks_ref`、`amendment_reason`、`amended_by` 与结构化变更摘要并记录 `oracle.amended` 事件；未提供 `amendment_reason` 时仍报 `INPUT_INVALID` 防止静默篡改。
     - 允许对尚未冻结的 `OUTPUT_READY` `analysis` 任务（如 `t-oracle`）直接调用 `task.retry(reason=...)` 让独立作者重跑修订。
  2. **`T#114` 独立 Test 夹具失败直接原地重试**：
     - 修复 `controller/core.py` `task_retry`：检查 `OUTPUT_READY` 任务关联的失败本地验证回执时，同时匹配 `develop_attempt_ids` **与 `test_attempt_id`**，使独立 `test` 任务在组合验证失败后可直接原地重试而无需走 `change.propose → decision.submit → change.apply`。
  3. **`T#127` 统一视觉打磨与失败重试语义**：
     - 对本地 Develop `change` 任务：若处于 `OUTPUT_READY` 且存在失败验证时传入 `reopen_completed_local=true`，自动平滑走失败验证重试路径而非 `STATE_CONFLICT`；若处于 `DONE/local` 且最新通过验证已有 `NEEDS_POLISH` 视觉评审时省略 `reopen_completed_local`，自动按重开路径受理。
  4. **`T#38` `subagent.status` 缺省当前 `attempt_id`**：
     - `subagent.status` 将 `attempt_id` 改为可选，仅传 `task_id` 时自动解析 `task["current_attempt_id"]`（无尝试记录时报 `NOT_FOUND`）。
  5. **`T#149` `verification.materialize_local` 默认安全目录**：
     - `verification.materialize_local` 将 `output_dir` 改为可选，省略时默认输出至 `<COCO_HOME>/deliveries/<scope_id>-<verification_id[:12]>`；传入非法 `COCO_HOME` 子目录时在 `recoverable_action` 中明确提示合法 `deliveries/...` 路径。
- **验收标准**：以上 5 处真实回归场景均有独立契约测试覆盖（含未传 `amendment_reason` 负例、独立 `test` 失败原地重试并保留原 worktree、`OUTPUT_READY` 传 `reopen_completed_local=true` 与 `DONE/local` + `NEEDS_POLISH` 省参重试、`subagent.status` 仅传 `task_id`、`materialize_local` 省 `output_dir`）。
- **来源**：2026-12-08 用户意见 #4、#5；状态 `approved / complete`（候选 `4a76892`，待人工 `verified`）。

## COCO-BETA-R59 保留沙箱下的受管真浏览器 Mock 数据 UI 自测与技能手册对齐

- **要求（`controller/ui_mock_preview.py`、`pyproject.toml`、`adapters/cli_harnesses.py`、`skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md`、`README.md`）**：
  1. **保留 `cli_sandbox` 的 `--sandbox workspace-write` 隔离**，不放宽为 `danger-full-access`，绝不向 Worker 暴露真实密钥、外网或兄弟 worktree。
  2. **受管真浏览器 Mock 数据 UI 自测通道（`controller/ui_mock_preview.py` / 入口 `coco-ui-mock-preview` + `cli_harnesses` 宿主侧文件桥）**：
     - **核心目标**：让 UI 子代理在开发阶段即可用**真实浏览器（`coco-ui-probe` WebKit/Chromium）+ 声明式 Mock 数据**独立自测真实渲染画面、交互状态、JS 控制台报错与双视口布局，不再把 UI 缺陷延后到波次集成阶段，也彻底杜绝手写 `render.swift` 等徒劳折腾。
     - **纯声明式隔离 Mock 服务（零任意代码执行、零外网、零凭据）**：
       - 在 `127.0.0.1:0` 临时回环端口上托管当前 worktree 内的静态文件（校验真实路径严格位于 worktree 内且无越界符号链接，完整支持原生 ESM `type="module"` 与相对资源加载）；
       - 通过可选 `--mock-routes <json>` 声明式映射 API 路径（如 `GET /api/models`、`POST /api/compare`、`GET /api/health` 返回自定义 JSON/状态码，按方法+路径匹配，仅允许本地回环调用），并支持可选 `--eval-js` 在真实浏览器内执行 Mock 数据导入/筛选/点击交互断言；
       - 调用真实 `coco-ui-probe` 对 `1440x900` 与 `390x844` 渲染并执行 `--audit --strict-ergonomics`，清洗 PNG 文本块后落盘，返回结构化 JSON（`passed`、`audit_issues`、`ergonomics_warnings`、`console_errors`、`visual_telemetry` 与可读双视口 PNG 截图路径 `screenshots`），供 UI 子代理当场 `view_image` 看图自查与精修。
     - **双运行模式无缝透明**：
       - **直连模式（`native_lease` 或宿主本地运行）**：`coco-ui-mock-preview` 直接在本地启动临时回环 Mock 服务并跑真浏览器探针返回截图与回执；
       - **沙箱文件桥模式（`cli_sandbox` / macOS Seatbelt `workspace-write`）**：`adapters/cli_harnesses.py` 在拉起 `codex exec --sandbox workspace-write` 时附加独立临时目录 `--add-dir <bridge_dir>` 并注入环境变量 `COCO_PREVIEW_BRIDGE_DIR=<bridge_dir>`，同时在**沙箱外的驱动进程内**启动受管预览桥监听线程；沙箱内 UI Worker 调用同一条 `coco-ui-mock-preview` 命令时自动走纯文件读写信箱（`requests/<id>.json` → 宿主侧沙箱外校验路径边界并执行真实回环 Mock 服务 + 真浏览器渲染 → 清洗 PNG 写入 `out/<id>/` 与 `responses/<id>.json`），Worker 全程零 Socket 越权却能直接看真浏览器双视口截图与 JS 报错！
       - 桥接安全硬约束：仅接受 worktree 内相对路径、禁止跨目录/越界符号链接、禁止从请求 JSON 执行任意 shell 命令、单次有界超时与单任务最大预览次数上限（默认 12 次），退出时强制清理临时回环服务与桥接目录。
  3. **提示词与技能手册对齐**：
     - `adapters/cli_harnesses.py` 在 `quality` UI 提示中明确告知 UI Worker：可直接调用 `coco-ui-mock-preview --entry <html_path> [--mock-routes <mock.json>] --viewports 1440x900,390x844 --audit --strict-ergonomics` 用**真实浏览器 + Mock 数据**自测界面与看图自修（沙箱内由受管预览桥自动代跑），无需也禁止手写 `render.swift`；同时严禁 Leader 将补充约束塞入目标仓根 `AGENTS.md`（必须走 `oracle.apply_decomposition(amendment_reason=...)` 或 `task.retry`）。
     - 同步更新 `skills/SKILL.md`、`skills/roles/{leader,test,develop,integrate}.md` 与 `README.md`，保持全部既有契约锚点与防过拟合纪律。
- **验收标准**：`coco-ui-mock-preview` 在直连模式与受管文件桥模式（`COCO_PREVIEW_BRIDGE_DIR`）下均通过真实回环 Mock API + 真实 `coco-ui-probe` 浏览器渲染，准确拦截 Mock 页面 JS 报错/布局问题与越界路径/符号链接逃逸，并对干净 Mock 页面产出有效双视口脱敏 PNG 与 `passed=True`；`_build_prompt`、`skills/*` 与 `README.md` 完整反映 R56–R59，全量回归与防过拟合审计通过，`managit check --root .` 0 错误。
- **来源**：2026-12-08 用户意见 #4、#6（明确允许沙箱 UI 子代理经受管桥用真实浏览器+Mock数据自测）、#7；状态 `approved / complete`（候选 `4a76892`，待人工 `verified`）。
