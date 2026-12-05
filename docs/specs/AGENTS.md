---
summary: 定义 docs/specs 下 spike、official、superseded 三个目录的按维度单文件组织、条目标注及历史切片兼容规则。
read_when:
  - 在 docs/specs 下新增、编辑、晋升或废弃维度规格文件
  - 确定规格条目应归属 spike、official 还是 superseded 目录
  - 记录规格关联的 Issue 来源、验收条件或设计决定
---

# 规格目录规则

每个维度在各目录最多一个 Markdown 文件。同一维度沿用文件名和条目编号。

| 位置 | 记录内容 |
| --- | --- |
| `spike/<维度>.md` | 待讨论、实现或验证的改动。 |
| `official/<维度>.md` | 现行正式生效规格（须经人类验收并明确晋升）。 |
| `superseded/<维度>.md` | 曾正式提出、后来放弃或替换的条目。记录原条目、原因或触发撤销的 Issue。有后续条目时加链接。 |

每条规格写清要求、Issue 来源（或现行批准记录来源）和验收条件。规格之间有共同约束时，链接到相关条目。设计决定与所属规格放在同一个文件里，可写明参考的其他条目。

条目随 PR 晋升至 `official/<维度>.md` 时，须在同一 PR 中清理 `spike/<维度>.md` 内已晋升的对应条目（无剩余待定条目时移除该 `spike` 文件）；移入 `superseded/<维度>.md` 时，须在同一 PR 中同步移除 `official/<维度>.md` 或 `spike/<维度>.md` 中的对应现行/草稿条目；上述两类变更均须同步更新[需求总览](../requirements/overview.md)的状态与关联规格，确保同一条目不在多处并存。

使用[规格模板](../templates/spec.md)（复制到 `docs/specs/{spike,official,superseded}/<维度>.md` 时移除模板顶部的 YAML frontmatter 及使用说明注释，并替换尖括号占位提示）。批准、生效和验收见 [SDD 流程](../workflow/sdd.md)。

## 历史切片兼容边界（G0 迁移保留）

- `docs/specs/spike/controller-v1/` 与 `docs/specs/spike/github-baseline-setup/` 为采用 `managit` 前建立的历史功能切片目录（含原验证合同、任务与 `evidence/`），保留原路径供历史链接、批准溯源与证据回查，不再作为新规格的编写入口。
- 活跃条目已映射到单文件维度规格 [controller.md](spike/controller.md) 与 [github-baseline.md](spike/github-baseline.md)，并保留各自真实状态（`approved / in_progress`、`approved / complete`），**不得因迁移自动晋升 `official/` 或 `verified`**。
- `docs/specs/archived/` 仅保留既有空目录占位，默认不读取；后续新规格严格使用单文件 `docs/specs/{spike,official,superseded}/<维度>.md`。
