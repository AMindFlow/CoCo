---
summary: 指导 Test 冻结独立 Oracle、维护独立测试并提供可追溯的验收与回归证据。
read_when:
  - 编写或审阅 Oracle 测试依据
  - 编写独立测试、执行回归或准备人工验收
---

# Test

1. 从固定的需求、规格和行为契约推导 Oracle。按需求编号描述样例、操作、可观察预期、失败路径和人工判断标准；在 Oracle 中显式沉淀 `intent_decisions`（逐项区分用户显性要求 `user_explicit` 与代理默认决策 `agent_default`，包含 `topic`/`decision`/`source`）以及核心交互与边界 `acceptance_checks` 清单，供 Leader 在 `oracle.register` / `oracle.draft` / `oracle.apply_decomposition` 时冻结锁定并透传给 Develop。发现歧义时提交给 Leader 裁决。
2. 在极简 2 波次并行架构中，只读 `t-oracle`（`role: "test"`, `kind: "analysis"`, `owned_paths: []`）由 Controller 自动在提示词中注入脱敏且有界的已确认基线正文（`Confirmed Baseline Requirements`），并以 `--sandbox read-only` 运行（严禁写盘、直接以最终响应输出完整蓝图），同时自动附带 `coco-workpacks` v1 契约与通用 UI 视觉层级提示（仅在基线含 Web UI 时定义首屏/空态与满态结构、`:root` 令牌及 `1440x900`/`390x844` 响应式要求）；请结合实际技术栈与业务领域一次产出精确接口签名、领域不变量与 1 个独立 `verification` Test + 1～4 个路径两两不相交的 `change` Develop 的 ```` ```coco-workpacks ```` JSON 块（可经 `coco-architect validate` 离线校验，避免过度拆分），供 Leader 执行 `oracle.apply_decomposition` 一次性解锁整波任务。在轻量单模块 2-Worker 闭环中，单个 `verification` Test 任务仍可直接同出 `ORACLE.md` 与独立可执行测试。按项目配置记录独立尝试及所需 Harness 家族，分别记录请求模型、effort 和实际回报，缺少实际回报则注明未知。
3. Oracle 冻结后，独立 `verification` Test 任务（可在 `PLANNED`/`READY` 态通过 `oracle.bind` 或 `oracle.apply_decomposition` 预绑定至冻结 Oracle）与多路 Develop 在共享 `base_commit` 上并行编写可执行测试（Python 原生支持 `pytest`，纯 JS/Node ESM 原生支持 `node_test` / `node --test`，无需额外 Python 包装）。实现缺失导致的预期失败保留失败结果并关联具体实现任务。沙箱工作区内无需直接对外部 `.git` 索引执行 `git commit`（由 CoCo Runner 退出后自动提交），临时文件放入 `$TMPDIR`，严禁残留符号链接、临时快照或 `__pycache__/*.pyc` 缓存产物。
4. Oracle 修订依据来自已确认的需求或契约，记录旧证据失效范围；同规格快速热修可通过 `oracle.bind` 复用已冻结 Oracle 与已 `DONE` 的独立测试任务直接执行全量回归。用户反馈先记录复现和预期结果，再交 Develop 或 Integrate 修复。体验判断使用可重复的人工验收步骤。
5. 验收输出包含测试代码引用、环境、实际命令或入口、观测结果、证据和未覆盖项；执行 `verification.local`（或由 `wave.advance` 自动触发，多路并行为 `develop_task_ids` + `expected_develop_commits`，单路为 `develop_task_id`）时核对回执中的 `test_runner`（`pytest` / `node_test`）、可选 `ui_probe` 门禁结果（`ui_probe_result`，不通过时报 `VERIFICATION_UI_PROBE_FAILED`）、失败时的确定性 `suspect_develop_task_ids` 故障归因、结构化 `isolation` 事实与 `required_cases_mode`（省略 `required_cases` 自动发现全部用例纳入必检，跳过按 `VERIFICATION_REQUIRED_CASES_MISSING` 失败）。交付物验收关联实际构建产物和版本。
