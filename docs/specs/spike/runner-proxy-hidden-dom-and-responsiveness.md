---
summary: 定义 CoCo M21（Beta 18，COCO-BETA-R79～R82）冻结规格：Runner 代理/CA 环境变量安全透传与 agy_exec 档位去重、coco-ui-probe [hidden] 暴露硬缺陷门禁 H4_HIDDEN_ATTR_OVERRIDDEN、感知响应设计哲学补齐及技能收敛。
read_when:
  - 设计、实现、复核或验收 M21（Beta 18）daemon Runner 环境变量白名单、agy_exec 档位后缀去重与错误透出、ui_probe H4_HIDDEN_ATTR_OVERRIDDEN、perceived_responsiveness 哲学或技能收敛
  - 核对 COCO-BETA-R79 至 COCO-BETA-R82 验收标准与不变量
---

# 代理透传、`[hidden]` 硬门禁与感知响应哲学（runner-proxy-hidden-dom-and-responsiveness 维度）

本维度基于 2026-12-10 A/B #11（`ResourceHub`，简化口语化提示词）双臂取证审计与用户授权，定义 **M21 / Beta 18（`COCO-BETA-R79`～`R82`）** 冻结规格。所有能力严格保持 **100% 领域与技术栈无关**，严禁引入任何示例项目专有词。

---

## COCO-BETA-R79 Runner 网络代理/CA 环境变量安全透传、`agy_exec` 档位去重与错误摘要透出

- **要求（`controller/daemon.py`、`adapters/cli_harnesses.py`）**：
  1. **Runner 受控环境变量白名单（`controller/daemon.py`）**：
     - 定义模块级常量 `RUNNER_ENV_ALLOWLIST`（`frozenset[str]`），在保留既有基础项（`PATH`、`HOME`、`LANG`、`LC_ALL`、`TMPDIR`、`SYSTEMROOT`）的同时，安全透传标准网络代理、用户身份定位与 CA 证书路径变量：`HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY`、`http_proxy`、`https_proxy`、`all_proxy`、`no_proxy`、`USER`、`LOGNAME`、`SSL_CERT_FILE`、`SSL_CERT_DIR`、`REQUESTS_CA_BUNDLE`、`NODE_EXTRA_CA_CERTS`；
     - 在 `Daemon.launch_attempt` 构造托管 worker（`launchd` 与 POSIX 子进程）环境时严格按 `RUNNER_ENV_ALLOWLIST` 过滤，并同步在 `adapters/cli_harnesses.py` 的 `_SAFE_ENV_KEYS` / `_safe_env` 中保持同口径透传（确保下游 `agy`/`codex` 子进程真实收到代理/CA/用户变量，同时 `_run_probe_cmd` 屏蔽大小写代理变量保持离线探活隔离），**严禁**透传任何 API Key、Token 或无关密钥环境变量（如 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GEMINI_API_KEY`、`GITHUB_TOKEN`、`GH_TOKEN`、`AWS_SECRET_ACCESS_KEY` 等）；
     - 保持 `controller/git_push.py` 既有严格隔离环境不变。
  2. **`agy_exec` 档位后缀去重（`adapters/cli_harnesses.py`）**：
     - 在 `_run_agy_exec` 中，经 `_normalize_agy_effort` 与 `_align_agy_model_effort` 解析后：
       - 若 `normalized_model` 本身已携带有效档位后缀（匹配 `_AGY_MODEL_EFFORT_SUFFIX_RE`，如 `gemini-4-hydrogen-high`、`gemini-4-hydrogen-xhigh`、`claude-opus-5-5-high`），**禁止**同时追加 `--effort <normalized_effort>`，仅传 `--model <normalized_model>`；
       - 若 `normalized_model` 为无后缀的基础模型名（包括因目标档位与旧后缀不一致而被 `_align_agy_model_effort` 剥离后缀后的结果，如 `gemini-4-hydrogen` + `xhigh`），继续正常传递 `--model <normalized_model> --effort <normalized_effort>`，完全兼容既有 M17/M18 契约。
  3. **`agy_exec` 非零退出结构化错误透出（`adapters/cli_harnesses.py`）**：
     - 当 `_run_agy_exec` 以非零退出码结束时，优先从 `event`（`_extract_codex_error`）或 `completed.stderr` 提取首条非空错误行，经脱敏（复用 `_scrub_secret_text` / `redact_text`）并压成单行截断至 `<= 240` 字符后写入 `_write_outcome` 的 `reason`（格式 `agy_exec exited with status <rc>: <sanitized detail>`；无详情时退回 `agy_exec exited with status <rc>`），确保 `subagent.status` 直接呈现根因且不泄露凭据。
- **验收标准**：`RUNNER_ENV_ALLOWLIST` 透传代理/CA/用户变量且过滤所有密钥类环境变量（`_dispatch_attempt` 实测验证）；`_run_agy_exec` 传入 `gemini-4-hydrogen-high` + `high` 时命令行不含 `--effort`，传入 `gemini-4-hydrogen-high` + `xhigh` 时仍传 `--model gemini-4-hydrogen --effort xhigh`；非零退出时 `adapter-outcome.json` 的 `error` 包含脱敏后的具体错误摘要且不含明文密钥。

---

## COCO-BETA-R80 `coco-ui-probe` 通用 `[hidden]` CSS 级联暴露硬缺陷门禁（`H4_HIDDEN_ATTR_OVERRIDDEN`）

- **要求（`controller/ui_probe.py`）**：
  1. 在 `_COLLECT_METRICS_JS` 的确定性硬缺陷扫描段新增 **`H4_HIDDEN_ATTR_OVERRIDDEN`**（严格零反斜杠且通过 `node --check`）：
     - 扫描文档中所有带 `[hidden]` 属性的元素，排除非视觉元数据标签（`TEMPLATE`、`SCRIPT`、`STYLE`、`META`、`LINK`、`HEAD`、`TITLE`、`NOSCRIPT`、`DATALIST`、`OPTION`、`SOURCE`、`PARAM`）；
     - 若任一 `[hidden]` 元素的计算样式 `display !== 'none'` 且 `visibility !== 'hidden'` 且自身及祖先均无 `opacity: 0`，并且 `getBoundingClientRect()` 具备可见面积（`width > 0 && height > 0`），计入 `hiddenOverridden` 列表（收集选择器与总数）；
     - 只要 `hiddenOverridden.length > 0`，立即上报硬缺陷信号 **`H4_HIDDEN_ATTR_OVERRIDDEN`**（`severity: 'hard'`，导致 `audit_passed: false`），消息包含违例个数与首个违例元素选择器；
     - 在 `visual_telemetry` 始终透出整数 `hidden_overridden_count`（无违例为 `0`）。
  2. **零误报边界**：位于已正确隐藏祖先（如关闭状态的 `.modal-backdrop[hidden]` 且 `display: none`，导致内部后代 `[hidden]` 元素 `rect.width === 0 && rect.height === 0`）内的元素不得触发误报；正确应用 `[hidden] { display: none !important; }`（或无作者 `display` 覆盖）的页面必须 `hidden_overridden_count === 0` 且不触发 `H4_HIDDEN_ATTR_OVERRIDDEN`。
- **验收标准**：实时 WebKit `coco-ui-probe` 测验中，含 `.alert { display: flex }` 的空 `<div id="modal-error-box" class="alert" hidden></div>` 或含 `.btn { display: inline-flex }` 的 `<button hidden>` 精准触发 `H4_HIDDEN_ATTR_OVERRIDDEN` 且 `audit_passed === false`、`visual_telemetry.hidden_overridden_count >= 1`；补上 `[hidden] { display: none !important; }` 后或位于关闭态 `display: none` 弹窗内部时 `hidden_overridden_count === 0` 且不触发该缺陷。

---

## COCO-BETA-R81 感知响应与异步过渡哲学（`perceived_responsiveness`）

- **要求（`controller/design_references.py`、`adapters/cli_harnesses.py`）**：
  1. 在 `controller/design_references.py` 的 `HCI_DESIGN_PHILOSOPHIES` 新增 **`perceived_responsiveness`** 词条，清晰表达感知响应与 Doherty 阈值哲学：切换视图、筛选或触发远程刷新时，优先即时呈现新视角框架与清晰加载占位/状态反馈，绝不让旧画布僵死干等全部异步请求返回；避免同一交互触发重复或冗余串行拉取，确保本地与存在网络延迟的托管环境中操作均流畅跟手。
  2. 保持 100% 纯设计哲学定位（不强制具体骨架组件、CSS 写法或固定实现模板），并保留 M15/M16/M18/M20 全部兼容不变量（`DESIGN_CATALOGUE_VERSION == 1`、8 个原型、5 个 Profile、长度 `200..12000`、零 Demo 过拟合词）。
  3. 在 `adapters/cli_harnesses.py` 的 UI `develop` 提示词纯哲学引导语中简洁纳入感知响应与非阻塞过渡原则（仍严格零硬编码 UI 处方）。
- **验收标准**：`HCI_DESIGN_PHILOSOPHIES` 包含 `perceived_responsiveness`；`render_design_catalogue_summary` 涵盖感知响应/即时加载过渡与避免重复串行等待的理念且保持长度与零过拟合不变量；UI `develop` 提示词体现该哲学且不含任何被禁的硬编码 UI 处方。

---

## COCO-BETA-R82 Leader 技能收敛：托管多视图直检优先与 Codex 原位回调提醒

- **要求（`skills/SKILL.md`、`skills/roles/leader.md`、`README.md`）**：
  1. 在 `skills/SKILL.md`、`skills/roles/leader.md` 与 `README.md` 精炼补充两条来自 A/B #11 实证的低摩擦指引（严格维持 `skills/SKILL.md` + `skills/roles/leader.md <= 22,000` 字节且零 Demo 过拟合词）：
     - 界面验收优先利用 CoCo 托管 `verification.local` 的 `ui_probe.views`（含 `click_text` 打开关键视图与弹窗态直检 `H4_HIDDEN_ATTR_OVERRIDDEN` 等硬门禁），避免在托管验证之外再重复派生子代理编写大段手工浏览器 E2E 脚本；
     - Codex Desktop 下异步等待 `agy_exec` 优先使用 `wave.start(..., callback={"harness":"codex","session_id":...,"remote":"auto"})` 触发原位 `codex queue` 唤醒（若用 `file_signal` 其 `signal_path` 须位于 `COCO_HOME` 之外）。
- **验收标准**：`skills/SKILL.md + skills/roles/leader.md <= 22,000 B`、零 Demo 过拟合词、保留全部历史必需锚点，并明确包含 `H4_HIDDEN_ATTR_OVERRIDDEN` / 免重复手工浏览器 E2E 及 `wave.start` Codex 回调优先指引。
