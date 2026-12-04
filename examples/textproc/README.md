---
summary: 用临时 textproc 仓库通过 CoCo 组合 Test 与 Develop 提交并观察 Tier 1 本地结单。
read_when:
  - 首次试用 verification.local
  - 用 codex_exec 运行 textproc 的 Develop 任务
---

# Textproc 本地交付试用

在已安装 CoCo 和 pytest 的同一个 Python 环境中，从 CoCo 仓库根目录运行：

```sh
python -m pip install -e '.[test]'
python examples/textproc/run_local_demo.py
```

脚本创建临时 Git 仓库及私有 Controller 状态目录，并在 stderr 打印路径。默认由脚本分别生成 Test 和 Develop 提交。Controller 登记已审 26 项用例 Oracle，在隔离仓库中组合提交并实际运行 pytest。预期输出包含 `PASSED`、`completed_local`、26 条通过用例、`combined_tree` 和 `evidence_ref`。`test` 与 `impl` 进入 `DONE`，本地后续任务 `summary` 进入 `READY`，需要远端证据的 `remote` 保持 `PLANNED`。

使用已配置认证的 Codex CLI 和包含 R7 `codex_exec` 的 CoCo 构建，可以通过临时 `deliveryd` 启动真实 Develop attempt（先经 `harness.probe` 自检版本能力，macOS Seatbelt 下由 R6 `runner_commit` 自动代提交合规改动）。命令会发起一次真实模型调用：

```sh
python examples/textproc/run_local_demo.py --codex --model gpt-6-astra --effort medium
```

如需读取完整证据，用打印出的临时目录替换下方的 `<目录>`，用运行结果中的 `evidence_ref` 替换 `<证据引用>`。

```sh
deliveryctl --home "<目录>/state" daemon.start --resources "<目录>/resources.json"
deliveryctl --home "<目录>/state" object.get --payload '{"scope_id":"textproc","object_ref":"<证据引用>"}'
deliveryctl --home "<目录>/state" daemon.stop
```

验收定义见 [COCO-BETA-R4](../../docs/specs/spike/controller.md#coco-beta-r4-本地独立组合验证与本地结单终点tier-1-completed_local)。
