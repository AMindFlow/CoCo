---
summary: 面向首次接入 CoCo 的 Agent 与人类项目负责人的分步安装、MCP/Skill/Daemon 配置、人工 GitHub 基线引导与合规开发交付手册。
read_when:
  - 未接入 CoCo 的 Agent 需要按步骤安装 CoCo 运行时、Skills、MCP Server 与本地 Daemon
  - Agent 需要引导人类完成必须人工操作的 GitHub 认证、分支保护或 Merge Queue 配置
  - 首次了解 CoCo 的角色架构、Subagents 资源控制台及合规交付闭环
---

# CoCo · 本地多 Agent 软件交付协调工具

CoCo（当前 `v0.3.0`）是本地多 Agent 软件交付协调工具，由角色 Skill、独立本地控制器（SQLite Controller + 受控 Runner）、CLI/MCP 接口、仓库纳管的 13 维静态 HCI 设计哲学/参考库与多 Harness 适配器（`codex_exec`、`codex_app_server`、`agy_exec`、`dsh_headless`）组成。Leader 负责需求拆解与协调交付；Controller 负责持久状态、并发容量控制、受限参数化外部 Harness 代派发（`harness.dispatch`）、独立视觉审美复核槽位（`visual_review` / `review.evaluate_visual`）、独立 Test/Develop 隔离验证、防滞后异步唤醒与崩溃恢复。

> **给未接入 CoCo 的 Agent**：请严格按以下 **步骤 1～5** 依次执行并核对每步回执；涉及真实 GitHub 账号与保护规则的操作（步骤 4）须交由人类确认执行，完成后即可按 **步骤 6** 开展合规交付。

## 前置环境

- **必需**：Python `>= 3.12`、`git`、`uv`（或 `pip`），以及至少一个本机已登录的编码宿主 CLI（如 `codex` 或 `agy`）。
- **可选（仅 GitHub 远端交付模式需要）**：已安装 `gh` CLI；纯本地交付完全不依赖 GitHub 或外部网络。

## 步骤 1：安装 CoCo 运行时与 8 个 CLI 入口

在 CoCo 仓库根目录（或解压后的发行包目录）执行非编辑安装并验证 8 个命令全部可用：

```bash
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python .
# 若使用 pip：python3 -m venv .venv && .venv/bin/pip install .
export PATH="$PWD/.venv/bin:$PATH"
for cmd in deliveryd deliveryctl delivery-mcp coco-console coco-ui-probe coco-ui-mock-preview coco-architect coco-github-setup; do
  command -v "$cmd" || { echo "MISSING: $cmd"; exit 1; }
done
```

## 步骤 2：安装 CoCo 角色 Skills 到宿主目录

将仓库内 `skills/`（含 `SKILL.md`、`common.md`、`roles/*.md`、`procedures/*.md`）复制到对应宿主的 Skill 目录，使后续会话自动加载 CoCo 规则：

```bash
# Codex / 通用 Agent Skills 目录
mkdir -p "$HOME/.agents/skills" && rm -rf "$HOME/.agents/skills/coco-delivery"
cp -R ./skills "$HOME/.agents/skills/coco-delivery"
# 若使用 Antigravity (agy)，同步写入：
mkdir -p "$HOME/.gemini/antigravity-cli/skills" && rm -rf "$HOME/.gemini/antigravity-cli/skills/coco-delivery"
cp -R ./skills "$HOME/.gemini/antigravity-cli/skills/coco-delivery"
test -f "$HOME/.agents/skills/coco-delivery/SKILL.md" && echo "SKILLS_READY"
```

## 步骤 3：初始化安全 `COCO_HOME`、资源池与 Daemon（`deliveryd`）

- **macOS 路径安全**：请勿把 `COCO_HOME` 放在 `~/Documents`、`~/Desktop`、`~/Downloads` 等 TCC 受保护目录（CoCo 默认前置拦截）；推荐使用 `$HOME/.agent/delivery` 或 `/tmp/...`。如确需使用受保护目录，须先在系统授权后通过 `home.paths.update` 或 `coco-console` 路径管理面板加入白名单。
- 初始化状态目录、写入 Subagents 资源池（支持 `codex_exec` 与 `agy_exec` 混合及 `xhigh` 档位）并启动守护进程、完成本机真实探活：

```bash
export COCO_HOME="$HOME/.agent/delivery"
mkdir -p "$COCO_HOME" && chmod 700 "$COCO_HOME"
cat > "$COCO_HOME/resources.json" <<'EOF'
{
  "schemaVersion": 1,
  "groups": {
    "local": {
      "maxConcurrent": 4,
      "pool": {
        "test": [
          {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"},
          {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}
        ],
        "develop": [
          {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"},
          {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
          {"model": "gemini-4-hydrogen-high", "effort": "high", "harness": "agy_exec"}
        ]
      }
    }
  }
}
EOF
deliveryd --home "$COCO_HOME" --resources "$COCO_HOME/resources.json" &
sleep 1
deliveryctl --home "$COCO_HOME" --compact daemon.health
deliveryctl --home "$COCO_HOME" --compact resources.bootstrap_local --payload '{"scope_id":"authority","request_id":"boot-1"}'
```

- **目检与微调 Subagents 配置（可选）**：运行 `coco-console --home "$COCO_HOME" --host 127.0.0.1 --port 8765`，打开终端输出的一次性回环链接 `http://127.0.0.1:8765/auth?ticket=...`，可在网页查看/开关模型档位、配置独立 `visual_review` 审美复核槽位、Dry-Run 预览并原子调整并发与宿主预留、零占额预演路由及管理 `COCO_HOME` 额外可用路径（浏览器加 `?demo=1` 支持离线预览）。

## 步骤 4：配置 MCP Server（`delivery-mcp`）

`delivery-mcp` 采用严格作用域认证：省略 `COCO_TOKEN` 时仅允许 `initialize` 握手，所有 `tools/call` 均 fail-closed 返回 `AUTH_REQUIRED`。先注册目标项目并签发项目级 Leader Token（注：`project.register` 为一次性登记；若计划启用**步骤 5 远端 GitHub 模式**，请直接采用下方“远端模式变体”，传十进制数字字符串 `repository_id` 与 `policy.github`，或另用独立 `scope_id`）：

```bash
# 纯本地模式注册：
deliveryctl --home "$COCO_HOME" --compact project.register \
  --payload '{"scope_id":"my-project","request_id":"reg-1","expected_absent":true,"repository_id":"my-project","name":"My Project","target_branch":"main","workspace":"/abs/path/to/target-repo"}'
# 远端 GitHub 模式注册（默认 tier3 / L1_merge_queue；经人类批准降级 Tier 2 时在 policy.github 加 "delivery_tier":"tier2_standard_pr","merge_policy":"L2_pr_merge"）：
# --payload '{"scope_id":"my-project","request_id":"reg-1","expected_absent":true,"repository_id":"123456","name":"My Project","target_branch":"main","workspace":"/abs/path/to/target-repo","policy":{"github":{"review_actor":"<actor>","review_policy_revision":"v1","pre_review_checks":{"test":["<ci>"],"develop":["<ci>"]}}}}'
deliveryctl --home "$COCO_HOME" --compact credential.issue \
  --payload '{"scope_id":"my-project","request_id":"mint-leader-1","role":"leader","identity":"my-project-leader"}'
```

将返回的 `<issued_token>` 与**绝对路径** `.venv/bin/delivery-mcp` 填入宿主 MCP 配置（避免宿主未继承临时 shell `PATH`；`--home` 优先级高于 `COCO_HOME` 环境变量）：

- **Codex CLI**：`codex mcp add coco-delivery --env COCO_TOKEN=<issued_token> -- /abs/path/to/CoCo/.venv/bin/delivery-mcp --home "$COCO_HOME"`
- **通用 MCP JSON**（如 Antigravity / Claude MCP 配置）：
  ```json
  {"mcpServers":{"coco-delivery":{"command":"/abs/path/to/CoCo/.venv/bin/delivery-mcp","args":["--home","/Users/<you>/.agent/delivery"],"env":{"COCO_TOKEN":"<issued_token>"}}}}
  ```

验证接入：调用 `delivery_command_list`（`names_only: true`）与 `delivery_project_status`（`project_id: "my-project"`），均须返回非错误结果（无 `isError` / `AUTH_REQUIRED`）且包含命令清单与匹配的项目状态才算接入成功。

## 步骤 5：Agent 引导人类完成必须人工操作的 GitHub 配置（远端模式可选）

> 若仅需本地验证与冻结候选，跳过本步直接进入步骤 6。若目标项目需启用 GitHub PR、CI、Review 或 Merge Queue，**严禁 Agent 自行伪造凭据或越权改写保护规则**，请按下列顺序引导人类操作：

1. **人类完成认证与单仓 App 配置**：请人类在终端运行 `gh auth login`，按下列 `setup.github_apps` 生成的四角色清单注册/安装单仓 GitHub App 并写入私密 `$COCO_HOME/github-apps.json`（凭据留于系统/私密存储，不进仓库或日志；确认项目已在步骤 4 以十进制数字字符串如 `"repository_id":"123456"` 及 `policy.github` 完成登记，区别于 `github-apps.json` 内的整数 ID）：
   ```bash
   deliveryctl --home "$COCO_HOME" --compact setup.github_apps \
     --payload '{"scope_id":"authority","names":{"leader":"coco-leader","test":"coco-test","develop":"coco-develop","integrate":"coco-integrate"},"homepage":"https://github.com/<owner>/<repo>","redirect_url":"http://127.0.0.1:8787/callback"}'
   ```
2. **Agent 执行只读探查与基线预演（零写操作）**：
   ```bash
   coco-github-setup --repo <owner/repo> --check "<ci_check_name>=<app_id>" --tier tier3 --gate-app <integrate_app_id> --dry-run
   # 若步骤 4 已按人类批准登记 delivery_tier="tier2_standard_pr"，改传 --tier tier2（省略 --gate-app）
   deliveryctl --home "$COCO_HOME" --compact github.capabilities --payload '{"scope_id":"my-project"}'
   ```
3. **Agent 向人类呈现必须人工完成的清单**：
   - 审阅预演 diff 后，由人类在终端亲手执行 `coco-github-setup --repo <owner/repo> ... --apply` 应用分支保护（未启用 Merge Queue 且拟降级 Tier 2 时须人类显式授权）。
   - 在 GitHub 侧配置必需 CI workflow（响应 `pull_request` 与 `merge_group`）及 `@codex review` 触发身份与平台审阅提示词。
   - 明确硬门禁：Agent 交付最高到 `complete`；标记 `verified`、合入 `main` 与正式 Release 始终由人类拍板。
4. **接入复验（异步作业 + 真实 PR 门禁说明）**：人类完成后，Agent 发起带 `verify_github: true` 的 `doctor` 作业，并以返回的 `job_id` 查询 `job.status` 核对 `authority.home`、`github.app`、`github.target_branch`（`VERIFIED`）与 `github.pr_policy`（`CONFIGURED`）；注：`github.remote_gates` 在 `doctor` 中会保持 `UNVERIFIED`，分支保护与精确 head CI/Review 须在真实 PR 上通过 `verification.prepare` / `verification.observe` 实测闭环：
   ```bash
   deliveryctl --home "$COCO_HOME" --compact doctor --payload '{"scope_id":"my-project","request_id":"doc-1","verify_github":true}'
   deliveryctl --home "$COCO_HOME" --compact job.status --payload '{"scope_id":"my-project","job_id":"<returned_job_id>"}'
   ```

## 步骤 6：接入完成后的合规开发闭环（2 波次）

接入就绪后，Agent 按 [skills/SKILL.md](skills/SKILL.md) 与 [skills/roles/leader.md](skills/roles/leader.md) 开展合规开发：

1. **波次 1（基线与只读 Oracle 拆解）**：执行 `baseline.confirm`（保留用户原语）→ `plan.commit`（默认 `delivery_mode: "quality"`，快速原型设 `"prototype"`；支持 `design_profile` 与自定义 `design_guidance`）→ `run.start`。只读 `t-oracle` 产出 `coco-workpacks` v1（含锁定用户语言的 `ui_locale` 与 `design_brief`、`"behavior"`/`"craft"` `design_decisions` 与精简 `verification_plan`）；原生分析任务通过 `lease.release` 传 `analysis_content` 归还槽位，再经 `oracle.apply_decomposition`（修订传 `amendment_reason`）冻结 `oracle-v1`。
2. **波次 2（混合并行 / 异步唤醒 / 托管验证）**：
   - 同家族 + 异家族并行首选 `wave.acquire`（后台启动 `agy_exec`/`dsh_headless` `cli_sandbox` 并领出 `native_lease` 槽位，同回合拉起原生 `spawn_agent`，通过 `agy_exec` `stream-json` 与 `dsh_headless` 暴露 `live_progress`，完成后 `lease.release`）；异步等待优先 `wave.start`（记录单调 `start_cursor`）挂 `codex`/`agy`/`dsh` 回调（Codex Desktop `remote: "auto"` 无本地控制端点时平滑回退 `codex queue` 原位唤醒，优于 `file_signal`；交互式 `agy`/`dsh` TUI 在线守候使用 `wave.start(..., notify_on: "none")` + `project.wait(wait_for: "wave_terminal", wave_job_id)`；支持 `notify_on`: `all`/`failed_only`/`none` 与已消费过期抑制 `suppressed_stale`），**挂回调后若无并发工作须立即让出 turn**；外部只读调用统一用受限白名单接口 `harness.dispatch`/`harness.status`；同步模式可用 `wave.advance` 或 `project.wait(wait_for: "verification_terminal")`。
   - `verification.local` 自动隔离并只读透传 `NODE_PATH`（仅纳管离线确定性测试，部署后在线冒烟须分目录隔离）；Web UI 优先启用托管 `ui_probe.server`、`wait_ms`、`ui_probe.views`（配 `click_text` 直检视图/弹窗态与 `H4_HIDDEN_ATTR_OVERRIDDEN` 等硬门禁），免在托管验证外重复编写手工浏览器 E2E 脚本；UI Worker 本地冒烟用 `coco-ui-mock-preview`。
3. **独立视觉审美复核、冻结候选与后置部署**：含 `design_brief` 截图配 `visual_review` 槽位时优先由 `review.evaluate_visual` 异家只读独立审美复核（内置阻断缺陷 vs 建议性 `PASS` 严重度标尺与跨轮 `polish_history` 收敛防震荡）并绑定作者/审阅溯源回执（未配置则经 `verification.screenshots` 看图并以 `review.record_visual` 登记），执行 `verification.materialize_local` 与 `candidate.freeze_local` 冻结候选后再展开外部部署或远端 PR 晋升；结束后执行 `daemon.stop`。

## 文档与研发入口

- **角色与首跑命令**：[skills/SKILL.md](skills/SKILL.md)、[skills/roles/leader.md](skills/roles/leader.md)、[本地运行说明](docs/project/Local_Runtime.md)
- **项目现状、路线图与交接**：[当前状态](docs/project/current-state.md)、[项目路线图](docs/project/roadmap.md)、[跨会话交接](docs/.agent/handoff.md)（特性分支见 `docs/.agent/handoffs/`）
- **多 Harness 笔记与治理规范**：[Codex 宿主笔记](docs/workflow/codex-harness-notes.md)、[需求总览](docs/requirements/overview.md)、[AGENTS.md](AGENTS.md)
