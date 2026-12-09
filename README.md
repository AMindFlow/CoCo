---
summary: 介绍 CoCo 的多 Agent 交付目标、当前实现状态及 v1.0 文档入口。
read_when:
  - 首次了解 CoCo 的用途和组件
  - 查找需求、系统设计或实施起点
---

# CoCo

CoCo 是本地多 Agent 软件交付协调工具。用户在受支持的 Harness 中启动 Leader，由 Leader 协调 Test、Integrate 和 Develop，利用隔离验证与 GitHub PR/CI/Review 流程交付可验收的候选版本。

CoCo 由角色 Skill、独立运行的本地 Controller、CLI/MCP 和 Harness 适配器组成。Leader 负责任务规划、协调和交付产物及报告。Controller 负责持久状态、资源调度、并发控制、确定性门禁与恢复。CLI 和 MCP 共用同一内核。

## 当前状态

当前开发版本已有本地 Controller、CLI/MCP（`deliveryd`、`deliveryctl`、`delivery-mcp`、`coco-console`、`coco-ui-probe`、`coco-ui-mock-preview`、`coco-architect`）、资源与规格模块、受控进程 Runner、一等 `codex_exec`/`agy_exec` 多 Harness 适配器（含 `xhigh` 跨 Harness 档位适配与 `agy_exec` `stream-json` 实时脱敏进度 `live_progress`）和四角色 Skill。本地交付提供技术栈与领域无关的**极简 2 波次自主并行交付**（同样适用于 Python CLI/库、纯本地数据/金融 Web 应用、静态工具及含服务端的多模块应用，亦兼容 2-Worker 精简闭环）、**双交付模式 `delivery_mode`**（默认 `quality` 基于去偏置跨体系样例、通用 HCI 设计哲学与可配置 `design_profile`：`auto`/`tactile_glass`/`editorial_craft`/`neutral_utility`/`none` 及自定义 `design_guidance` 产出高质感设计与体验，快速验证可选 `prototype`）与**零摩擦跨 Harness 异步波次和受管真浏览器自测闭环**：波次 1 的只读 `t-oracle` 自动注入脱敏且有界的已确认基线正文（`baseline_content`）、`delivery_mode`、`design_profile`/`design_guidance` 与去偏置设计参考目录、强制只读沙箱并附带 `coco-workpacks` v1 契约，支持结构化 `design_brief`、`design_decisions`（`"behavior"`/`"craft"` 分层）、`requirement_coverage`（显性需求到可发现用户入口与验证的完整映射）与 1:1 可追溯且主动剪枝冗余/过度测试的 `verification_plan`（行为/工艺井盖原则：每条 `"behavior"` 决策须被测试覆盖，`"craft"` 决策可由测试或 `design_brief` + 视觉复核门禁覆盖）；原生租约 `analysis` 任务支持在单次 `lease.release` 中直接传 `analysis_content`（或 `object_ref`）完成对象入库与槽位归还，经 `oracle.apply_decomposition`（支持传入 `amendment_reason` 可审计修订或直接原地 `task.retry` 未冻结 `OUTPUT_READY` `t-oracle`，及可选离线 `coco-architect --mode quality|prototype`）一次解锁并行任务；波次 2 既支持单调用阻塞 `wave.advance`（MCP `delivery_wave_advance`），也支持非阻塞分离式异步唤醒 `wave.start`/`wave.status`（内置可扩展 `codex`/`agy`/`file_signal` 终态回调唤醒，Codex 支持 `session_id: "auto"`、`remote: "auto"` 及 `delivery_mode`：`auto`/`resume`/`queue`，Desktop 持锁先走 `codex queue` 原位入队再兜底 `fork`，不阻塞 `daemon.stop`，实现零轮询交接）以及部分配额信号量租约 `wave.acquire`/`lease.release`/`lease.renew`/`wave.collect_and_verify`（支持跨 Harness 别名、模型族与 `xhigh`/`ultra`/`max` 档位适配、部分授额、单个失败任务提前归还配额并立刻重试或补派，以及同家族 `native_lease` vs 异家族 `cli_sandbox` 如 `agy_exec` 共享配额池路由），按 LPT 关键路径优先串联分层并发池（`maxConcurrent: 4`）、批量派发（`task.batch_dispatch`）、波次终态阻塞（`project.wait(wait_for="wave_terminal", include_brief=true)`）与多 Develop 隔离组合验证（`verification.local` 自动识别 `pytest`/`node_test` 并在保持 `HOME` 隔离的同时只读透传宿主 Playwright 浏览器缓存与工作区真实 `node_modules` 的 `NODE_PATH`，Web UI 项目支持静态 `ui_probe` 或隔离端口托管真服务 `ui_probe.server`、可选渲染等待 `wait_ms`、声明式多视图 `ui_probe.views`、客观 HCI 人体工学审计 `--strict-ergonomics` 与 `V1`～`V6` 视觉布局遥测，并清洗持久化多视口真实 PNG 截图）并返回阶段耗时 `timings`；纯后端开发工作包自动渐进式跳过前端 UI 提示与预览桥，UI Worker 按布局原型解绑画布优先指引并可直接通过 `coco-ui-mock-preview` 用真实浏览器与轻量 Mock 路由快速冒烟自测（`native_lease` 直连回环，`cli_sandbox` 沙箱内通过受管文件桥自动代跑，零沙箱放宽）；含 `design_brief` 的 UI 项目可通过只读 `verification.screenshots`（MCP `delivery_verification_screenshots`）看图并以 `review.record_visual`（MCP `delivery_review_record_visual`）登记绑定当前验证的双轴视觉复核结论（`ergonomics_passed`/`aesthetics_passed`），必要时发起有界 `task.retry(reopen_completed_local=true)` 携带 `Retry Visual Feedback` 原地打磨复验；验证失败输出确定性 `suspect_develop_task_ids` 并支持直接原地重试失败的独立 `independent_test` 与阶梯升档 `task.retry(escalate_effort=true)`，全员通过且视觉复核 `PASS` 后以 `verification.materialize_local`（省略 `output_dir` 默认安全导出至 `$COCO_HOME/deliveries/...`）与 `candidate.freeze_local` 冻结不可变本地候选；配套 `deliveryctl --compact`、`command.list` `names_only`、省参 `subagent.status`（含 `live_progress`）、默认防套娃 `codex_exec`（`--disable multi_agent`）、同规格热修 `oracle.bind`、独立 `coco-ui-probe --viewports 1440x900,390x844 --audit --strict-ergonomics` 与 `pytest-xdist` 并行回归加速。安装及公开命令见[本地运行](docs/project/Local_Runtime.md)与[本地首跑速查](skills/SKILL.md)。项目亦支持通过 `verification.prepare` 和 `verification.observe` 核验独立 Test 与 Develop PR 的组合结果，命令参数及未知推送的对账方式见[组合验证](docs/project/Local_Runtime.md#组合验证)。GitHub 工程闭环、迁移和真实端到端验收仍在实施，尚未达到 v1.0 完成定义。

## 开发入口

- **项目基线与跨会话续作**：先读[跨会话交接](docs/.agent/handoff.md)（特性分支见 `docs/.agent/handoffs/`）与[当前状态](docs/project/current-state.md)；长期范围见[项目概述](docs/project/overview.md)与[项目路线图](docs/project/roadmap.md)。
- **历史换宿主快照**：[2026-12-02 接续交接](docs/project/Continuation_Handoff.md)（归档源码、脱敏证据与历史停点）。
- **需求与规格入口**：[需求总览](docs/requirements/overview.md)、[规格目录规则](docs/specs/AGENTS.md)。
- **v1.0 设计基线**：[实现交接](docs/project/Implementation_Handoff.md)、[需求规格](docs/project/Multi_Agent_Delivery_Requirements.md)、[系统设计](docs/project/Multi_Agent_Delivery_Design.md)。
- **开发规则**：[AGENTS.md](AGENTS.md)（按 `managit` 治理基线路由 `docs/workflow/` 与 `docs/.agent/conventions/`）。
