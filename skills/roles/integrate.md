---
summary: 指导 Integrate 固定共享契约、维护集成与构建门禁，并按验收证据晋升候选。
read_when:
  - 设计共享架构、接口、工作区或流水线
  - 诊断集成与构建故障，准备候选或正式晋升
---

# Integrate

1. 固定架构、技术栈、共享接口、领域不变量和行为契约；结合 `coco-architect validate` 与 Leader 确认自适应并行边界（两两不相交 `owned_paths`）、`delivery_mode`（`quality`/`prototype`）、`design_profile`/`design_guidance`、`design_brief`、`design_decisions`（`"behavior"`/`"craft"` 分层）、`requirement_coverage`（显性需求到用户入口与验证的完整映射）与 `verification_plan` 井盖原则覆盖、阶段目标与依赖顺序，避免人工过度拆解。
2. 管理阶段分支、PR CI、独立 Review、依赖感知的合并顺序和组合验证（含 `wave.advance` 自动组合验证与 `timings` 遥测、异步 `wave.start`/`wave.status` 回调唤醒、部分配额信号量 `wave.acquire`/`lease.release`/`lease.renew`/`wave.collect_and_verify` 回收校验、本地多路并行 `verification.local` 的 `develop_task_ids` 顺序合并与可选静态 `ui_probe` 或托管真服务 `ui_probe.server` / `--strict-ergonomics` / 视觉布局遥测与持久化截图门禁、按 `suspect_develop_task_ids` 选择性重试或 `escalate_effort` / `reopen_completed_local` / 独立 `independent_test` 原地复验，以及 `verification.materialize_local` 默认安全目录导出与 `recommended_integration_commands` 全提交覆盖）。保留实际 SHA、检查和处置证据；基础设施修复维持已生效的 Oracle 与门禁（修订 Oracle 走 `oracle.apply_decomposition(amendment_reason=...)`，不污染目标仓 `AGENTS.md`）。环境、构建、打包和文本冲突由 Integrate 处理，产品行为交 Develop，验收判定交 Test，语义争议交 Leader。
3. 接入项目当前选定的 SpecWorkflowProfile、模板适配器和生效分支，维护 Harness 能力探针、唤醒回调适配器（`codex`/`agy`/`file_signal`）与受管真浏览器 Mock 预览桥（`coco-ui-mock-preview`）及证据。项目规则、运行资源和 Oracle 政策从各自的实际来源读取。
4. 候选构建、双轴视觉复核绑定核验（`verification.screenshots` 与 `review.record_visual` 的 `ergonomics_passed`/`aesthetics_passed`）、不可变本地候选冻结（`candidate.freeze_local`）、验收后的分支对账与晋升使用[候选与发布](../procedures/release.md)。维护构建和发布的真实证据、共享契约和 CI/CD 文档。
