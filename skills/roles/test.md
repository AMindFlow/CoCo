---
summary: 指导 Test 冻结独立 Oracle、维护独立测试并提供可追溯的验收与回归证据。
read_when:
  - 编写或审阅 Oracle 测试依据
  - 编写独立测试、执行回归或准备人工验收
---

# Test

1. 从固定的需求、规格和行为契约推导 Oracle。按需求编号描述样例、操作、可观察预期、失败路径和人工判断标准；在 Oracle 中显式沉淀 `intent_decisions`（逐项区分用户显性要求 `user_explicit` 与代理默认决策 `agent_default`，包含 `topic`/`decision`/`source`）以及核心交互与边界 `acceptance_checks` 清单，供 Leader 在 `oracle.register` / `oracle.draft` 时冻结锁定并透传给 Develop。发现歧义时提交给 Leader 裁决。
2. 在 Develop 实际开工前提交 Oracle 内容、有效规格摘要、author attempt 和执行证据供 Leader 审阅；在本地低摩擦 2-Worker 闭环中，单个 `verification` Test 任务可直接同出 `ORACLE.md` 与独立可执行测试。按项目配置记录独立尝试及所需 Harness 家族，分别记录请求模型、effort 和实际回报，缺少实际回报则注明未知。
3. Oracle 就绪后，在独立分支和 PR 编写可执行测试（Python 项目原生支持 `pytest`，纯 JavaScript/Node ESM 项目原生支持 `node_test` / `node --test`，无需再包一层 Python 适配脚本）。实现缺失导致的预期失败保留失败结果，关联具体实现任务。需要组合验证时固定 Test 与 Develop 的共享 `base_commit`（二轮演进优先沿用最新未并入 `PASSED` `develop_commit`，避免与绑定 Develop 任务基线错位），通过临时验证 ref、本地 `verification.local` 或 VerificationSet 关联证据。沙箱工作区内无需直接对外部 `.git` 索引执行 `git commit`（由 CoCo Runner 退出后自动提交），临时文件放入 `$TMPDIR`，严禁在工作区内残留符号链接、临时快照或 `__pycache__/*.pyc` 缓存产物。
4. Oracle 修订依据来自已确认的需求或契约，记录旧证据失效范围；同规格快速热修可通过 `oracle.bind` 复用已冻结 Oracle 与已 `DONE` 的独立测试任务直接执行全量回归。用户反馈先记录复现和预期结果，再交 Develop 或 Integrate 修复。体验判断使用可重复的人工验收步骤。
5. 验收输出包含测试代码引用、环境、实际命令或入口、观测结果、证据和未覆盖项；执行 `verification.local` 时核对回执中的 `test_runner`（`pytest` / `node_test`）、结构化 `isolation` 事实与 `required_cases_mode`（省略 `required_cases` 自动从 Test 变更的 `.py` AST 或 `.mjs`/`.js`/`.cjs` 静态 `test(...)`/`it(...)` 用例中发现全部测试纳入必检，跳过必检按 `VERIFICATION_REQUIRED_CASES_MISSING` 失败；显式指定 `required_cases` 仅收窄必检集合而不会跳过其余测试）。交付物验收关联实际构建产物和版本。
