---
summary: 指导 Test 冻结独立 Oracle、维护独立测试并提供可追溯的验收与回归证据。
read_when:
  - 编写或审阅 Oracle 测试依据
  - 编写独立测试、执行回归或准备人工验收
---

# Test

1. 从固定需求、规格与行为契约推导 Oracle，记录样例、操作、可观察预期、失败路径和人工判断标准；在 Oracle 中沉淀 `intent_decisions`（区分 `user_explicit`/`agent_default`，含 `topic`/`decision`/`source`）、`acceptance_checks`，以及按 `delivery_mode`（`quality` 默认/`prototype`）与可配置设计哲学（`design_profile`：`auto`/`tactile_glass`/`editorial_craft`/`neutral_utility`/`none` 及可选 `design_guidance`）产出的 `design_brief`、`design_decisions`（`kind: "behavior" | "craft"`）、`requirement_coverage`（逐条映射显性基线需求到 `entry_point`/`behavior_ids`/`verification_ids`，防止遗漏或隐性降级）与 `verification_plan`，供 Leader 经 `oracle.register`/`oracle.draft`/`oracle.apply_decomposition` 冻结并透传 Develop。歧义交 Leader 裁决。
2. 2 波次并行中，只读 `t-oracle`（`role: "test"`, `kind: "analysis"`, `owned_paths: []`）自动获得脱敏有界 `Confirmed Baseline Requirements`、`Delivery Mode`、`Design Profile`/`Custom Design Guidance`、去偏置参考目录与 `coco-workpacks` v1 契约，以 `--sandbox read-only` 运行（严禁写盘、直接输出蓝图）。`quality` 模式涉交互 Web UI 时（纯 CLI/库省略），选定契合的 `layout_archetype` 与 2–3 个命名样例、设计 token、窄屏 DOM 顺序规则及反模式形成 `design_brief`（契合产品语义，不强套冷灰风格），用 `requirement_coverage` 绑定每条显性需求入口，并将 `design_decisions` 分层为 `"behavior"`（功能/数据契约、无障碍、开箱示例、主操作无往返滚屏）与 `"craft"`（视觉层级与控件工艺，严禁将易错微排布锁为 `"behavior"`），优先正常 Web 服务架构适配 `ui_probe.server`（重交互 UI 分配 `high`/`ultra`）；遵循**井盖原则**产出 1:1 `verification_plan`（每条 `"behavior"` 必由测试覆盖，`"craft"` 可由测试或 `design_brief` + 视觉复核覆盖，冗余项经 `prunes_redundant` 剪枝）。`prototype` 模式仅选最简合规方案。一次产出接口签名、领域不变量及 1 个独立 `verification` Test + 1～4 个路径不相交 `change` Develop 的 ```` ```coco-workpacks ```` JSON 块（可经 `coco-architect validate` 离线校验），供 Leader 执行 `oracle.apply_decomposition`（修订须传 `amendment_reason` 或对未冻结 `OUTPUT_READY` `t-oracle` 直接 `task.retry`）。单模块 2-Worker 闭环可直接同出 `ORACLE.md` 与独立测试；按配置记录独立尝试及 Harness/模型/effort。
3. Oracle 冻结后，独立 `verification` Test 与多路 Develop 在共享 `base_commit` 并行编写测试（原生支持 `pytest` 与 `node_test`）。按 `verification_plan` 与 `requirement_coverage` 1:1 落实，**主动剪枝过度测试**：等价变体合并为表驱动/参数化用例，删去已被更强契约蕴含的低层冗余用例，每条用例保持独立失败信号并守住安全边界、数据完整性与主路径。测试夹具失败可直接原地 `task.retry` 修复重验；实现缺失保留失败并关联对应任务。沙箱内无需手动 `git commit`（Runner 自动提交），临时文件入 `$TMPDIR`，严禁残留符号链接或 `__pycache__/*.pyc`。
4. Oracle 修订基于已确认需求并注明旧证据失效范围；同规格热修可经 `oracle.bind` 复用已冻结 Oracle 与 `DONE` 测试。用户反馈先记录复现与预期再交修复；体验判断用可重复人工步骤。
5. 验收输出含测试引用、环境、实际命令、观测结果、证据与未覆盖项；核对 `verification.local`/`wave.advance` 回执的 `test_runner`、可选 `ui_probe`（静态 `html` 或托管 `ui_probe.server` 及 `strict_ergonomics`，失败报 `VERIFICATION_UI_PROBE_FAILED`）、`suspect_develop_task_ids`、`isolation` 与 `required_cases_mode`（省参全检，跳过报 `VERIFICATION_REQUIRED_CASES_MISSING`），并关联实际构建产物。
