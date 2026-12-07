---
summary: 保存 feature/controller-v1 分支在 M11（Beta 8 低摩擦协调与概率质量保证循环）技术完成、双向异家审查收敛、全量回归通过及 A/B #2 实测对照的跨会话交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 Beta 8 交付成果、A/B #2 对照结果、规划下一轮效率优化或进行人工 verified 签收
  - 核对 M11 候选 7d6909e 的 14 项独立契约、8 项加固回归、全量 1,036 passed 实测与双向异家只读复核回执
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：代码候选 `7d6909e`（规格 `373e563` → 独立 Oracle `756ff3a` → 双轨并行集成 `a641733` → 双向异家审查加固 `5c73bdd` / `ddabd46` / `e3f3370` / `85e188a` / `7d6909e`）
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[low-friction-qa-loop.md](../../specs/spike/low-friction-qa-loop.md)、[brief-idempotency-and-oracle-preview.md](../../specs/spike/brief-idempotency-and-oracle-preview.md)、[controller.md](../../specs/spike/controller.md)
- **Checkpoint 来源**：手工提炼（M11 / Beta 8 技术完成与 A/B #2 对照试验收口）
- **更新时间**：`2026-12-07 19:30`

## 即时接手

- **已完成进展（G0～M11 `COCO-BETA-R1`～`R38` 全部达成 `approved / complete`）**：
  - **M11 / Beta 8（`COCO-BETA-R34`～`R38`）**：最终代码候选 **`7d6909e`**。
    - **独立契约 Oracle（14 项）+ 审查加固回归（8 项）**：`tests/test_m11_r34_r38_low_friction_qa_loop_contract.py`（未改冻结基线）与 `tests/test_m11_hardening_regression.py` 全部通过。
    - **双向独立异家只读交叉审查收敛**：`gemini-4-neon-high` 审 Codex Track A（检出含 Node `t.test` 子测试 `<testsuite>` 识别、非 daemon `include_brief` 与唤醒上限、`oracle.bind` 覆盖/运行态保护等全部收口）；`gpt-6-astra (medium)` 审 Track B（私有缓存目录与防符号链接、原生 base64 data-URI `defer` 调度、metrics fail-closed、JS 词法扫描与自动发现 skipped 闭环）至 **`7d6909e`** 终审 **`PASS`**（0 findings）。
    - **全量回归与洁净室包**：`.venv/bin/python -m pytest -q -p no:cacheprovider` 实测 **`1036 passed, 13 skipped, 52 subtests passed in 1014.77s`**（0 失败）；非可编辑试用包 `/tmp/coco-trial-bundle-v8` 洁净室自检全绿（6 个入口、防嵌套默认开启、`coco-ui-probe` 桌面/移动端与原生 `defer`、`project.wait` 及零残留停机）。
  - **A/B #2 对照试验（升级版 Demo「AI 角色工坊与多会话工作台」，`gpt-6.2-sol` `ultra`，双向一致 7 项需求）**：
    - **CoCo Beta 8 组**（`ab2-studio-coco`，`f10ecef`，https://ab2-studio-coco.amusingglobe2.chatgpt.site ）：耗时 `30m00s`、5 会话（3 个 `codex_exec` Worker 零嵌套派生）、236 API 调用、总计 `19.55M` Token（未缓存输入 `444.5K`、输出 `111.5K`）；较 Beta 7 总 Token 下降 **44.8%**（`35.43M → 19.55M`）、会话数下降 **64%**（`14 → 5`）；原生 `node_test` 跑完 18 项独立测试；`coco-ui-probe` 实测桌面/移动端空态与使用态均 0 溢出/0 报错；首版线上代理 `502` 后经 `oracle.bind` 热修仅耗时 **`64.6s` / `0.30M` Token**（较 Beta 7 快 ~6 倍）；0 进程残留。
    - **`managit` 组**（`ab2-studio-managit`，`94e9a26`，https://ab2-studio-managit.amusingglobe2.chatgpt.site ）：耗时 `9m55s`、5 会话（外层并行拉起 `state`/`frontend`/`server`/`verification` 4 个原生子代理）、168 API 调用、总计 `10.62M` Token（未缓存输入 `345.1K`、输出 `69.3K`）；10 项测试 + Chromium 验收通过，`managit check` 0 错误。
  - **A/B #2 暴露的下阶段关键效率根因（供 Beta 9 决策）**：
    1. **串行单一大 `t-dev` 瓶颈**：`t-test`（7m10s）后仅派 1 个巨型 `t-dev`（14m20s、40.2K 输出）串行写全栈，而 `managit` 将 `state`/`frontend`/`server` 三路并行压缩至 7m06s；CoCo 自身支持多 Develop 并行 disjoint `owned_paths` 共享同一冻结 Oracle，但技能未引导拆分。
    2. **Codex `exec_command` 60s PTY 截断放大外层 Token**：即使 `project.wait` 阻塞 600s，Codex `exec_command` 每 60s 返回 PTY 超时，迫使外层 `ultra` 模型做 14+ 次 `write_stdin` 续等（外层 `wait` 共 45 次，约占外层 `14.02M` 输入的 ~60%）；需推进通过 MCP 长阻塞或异步回调避免 60s PTY 重入。
    3. **本地 `candidate.freeze` 摩擦**：本地 `local_only` 模式下 `candidate.freeze` 仍校验数字 GitHub `repository_id`，导致外层 5 次重试并手工写本地标签替代。
    4. **外层重复建独立 QA 子代理**：外层又另起 1 个 `verification_design` 子代理（38 API、2.56M Token）重复运行 `coco-ui-probe`。
- **下一步直接动作**：
  1. 由人类项目负责人实际体验两套私有托管站点，确认效果差异与下一步方向（直接推进 Beta 9 解决上述 4 项瓶颈以实现时间/Token 反超 `managit`，或对 M0–M11 执行 `verified` 与 `main` 合并拍板）。
- **验证入口**：
  - 文档治理检查：`managit check --root .`（0 错误，5 历史长基线软告警）
  - 全量测试套件：`.venv/bin/python -m pytest -q -p no:cacheprovider`（`1036 passed, 13 skipped, 52 subtests passed`，0 失败）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
