---
summary: 保存 feature/controller-v1 在 M21（Beta 18，候选 00afc96）代理透传、[hidden] 硬门禁与感知响应哲学落地后的交接状态。
read_when:
  - 在 feature/controller-v1 分支检视 M21（Beta 18）交付成果、双轨跨家族复核、全量回归与 A/B #12 准备状态
  - 核对 COCO-BETA-R79～R82 落地证据及 managit 感知响应哲学同步基线
---

# 跨会话交接文档

> 维护规范见 [交接与续作规范](../conventions/handoff.md)。已完成脱敏检查，不含密钥、凭据、大段终端日志或无关绝对路径。

## 基线信息

- **当前分支**：`feature/controller-v1`
- **关联工作提交**：M21（Beta 18）代码候选 `00afc96`（冻结 `COCO-BETA-R79`～`R82` 与 5 项独立红测 Oracle `cd52b3c` → Track A `gpt-6.2-sol high` + `gemini-4-neon-high` R2 `PASS` 与 Track B Gemini 4 + `gpt-6-astra medium` R2 `PASS` 双轨集成 `00afc96`）；`managit` 侧独立分支 `feature/frontend-conventions`（`2112a24` / `9153b29`）已重装至 `~/.local/bin/managit`
- **关联 Issue / PR / 规格**：[PR #1](https://github.com/AMindFlow/CoCo/pull/1)、[runner-proxy-hidden-dom-and-responsiveness.md](../../specs/spike/runner-proxy-hidden-dom-and-responsiveness.md)、[philosophy-reference-prompt-and-friction-reduction.md](../../specs/spike/philosophy-reference-prompt-and-friction-reduction.md)
- **Checkpoint 来源**：手工提炼（M21 Beta 18 代码与治理同步完成，准备 Beta 18 洁净室打包与 A/B #12 `Release Inspector` + OpenAI Sites 实测）
- **更新时间**：`2026-12-10 13:18`

## 即时接手

- **已完成进展（G0～M21 `COCO-BETA-R1`～`R82` 全部达成 `approved / complete`）**：
  - **M21（Beta 18，`00afc96`）**：
    - `R79` Runner 代理/CA 透传与 `agy_exec` 修复：`controller/daemon.py` 导出 20 键 `RUNNER_ENV_ALLOWLIST` 并同步 `adapters/cli_harnesses.py` `_SAFE_ENV_KEYS`（透传大小写代理、CA 证书与 `USER`/`LOGNAME`，严格保留 `_FORBIDDEN_CHILD_ENV` 过滤，离线探活 `_run_probe_cmd` 对大小写代理双黑洞隔离）；`_run_agy_exec` 对已带档位后缀的模型不再重复追加 `--effort`，非零退出时经含 `socks://` 与嵌 `@` 用户信息脱敏的 `_scrub_secret_text` 透出单行错误摘要（`<= 240` 字符）。
    - `R80` 通用 `[hidden]` CSS 级联暴露硬缺陷门禁：`controller/ui_probe.py` 新增 `H4_HIDDEN_ATTR_OVERRIDDEN` 硬门禁与 `visual_telemetry.hidden_overridden_count`，精准拦截 `.alert { display: flex }` / `.btn { display: inline-flex }` 覆盖 `[hidden]` 导致的空框体暴露，同时兼容关闭态 `display: none` 祖先、非视觉元数据标签与 HTML 标准 `hidden="until-found"`（`content-visibility: hidden`）。
    - `R81` 感知响应哲学：`controller/design_references.py` `HCI_DESIGN_PHILOSOPHIES` 新增 `perceived_responsiveness`（Doherty 阈值、即时框架与加载过渡、避免冗余串行等待），并在 `adapters/cli_harnesses.py` 纯哲学 UI 提示中对齐（零硬编码 UI 处方）。
    - `R82` 技能收敛：`skills/SKILL.md`、`skills/roles/leader.md` 与 `README.md` 纳入 `H4_HIDDEN_ATTR_OVERRIDDEN`、托管 `ui_probe.views`（`click_text`）优先于重复手工浏览器 E2E、以及 Codex Desktop 下优先 `wave.start` Codex `remote: "auto"` 回调（`SKILL.md + leader.md = 21,744 B <= 22,000 B`）。
    - **双轨跨家族审查与全量验证**：Track A（`fa0c787`，`gpt-6.2-sol high`）→ `gemini-4-neon-high` R2 **`PASS`**；Track B（`082e667`，Gemini 4）→ `gpt-6-astra medium` R2 **`PASS`**；全量并行回归 **`1,216 passed, 13 skipped, 52 subtests passed`（`3m31s`，0 失败）**。
  - **`managit` 同步（独立仓 `feature/frontend-conventions` `2112a24` / `9153b29`）**：双语 `frontend.md` 补齐 `Perceived Responsiveness / Doherty Threshold`（50 行 `< 60`），经 `cargo fmt`/`clippy`/`test`（13/13）与 `gpt-6-astra medium` R2 `PASS` 并重装 `~/.local/bin/managit`。
- **下一步**：
  1. 构建并洁净室自检 Beta 18 试用包 `/tmp/coco-trial-bundle-v18`（含实测带代理的 `agy_exec` 行为）；
  2. 执行 A/B #12（`Release Inspector · 发布候选体检台`，口语化首轮提示词 + 部署 OpenAI Sites）`managit` 臂无头对照实验，并向人类交付配套 CoCo Beta 18 臂提示词。
- **验证入口**：
  - 文档治理检查：`~/.local/bin/managit check --root .`（0 错误，历史长基线软告警单列）
  - 全量并行回归：`.venv/bin/python -m pytest -n auto -q -p no:cacheprovider`（`1,216 passed, 13 skipped`，约 `3m31s`）

## 未决风险与阻塞

- `main` 仍停留在初始化基线 `6e0c559`，尚无直推、合入 `main`、打标签或正式发布授权。
- `CoCo-demo-codex` PR #2 历史 `UNKNOWN` 推送维持冻结，严禁重推或清空 `UNKNOWN`。
- AC-010 结构化 Review 模式在真实平台确认前保持阻断；触发评论仅使用 `@codex review` 与操作标记。
