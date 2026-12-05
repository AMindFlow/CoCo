---
summary: 定义可复用文档模板的占位符规范、活跃模板边界及历史模板兼容规则。
read_when:
  - 新增或修改 docs/templates 下的可复用文档模板
  - 从模板实例化维度规格或跨会话交接文档
---

# AGENTS.md

## 适用范围

本目录存放面向人类与代理的可复用文档模板。当前 `managit` 活跃模板为：

- [规格模板](spec.md)：用于新建 `docs/specs/spike/<维度>.md`（实例化时移除顶部 frontmatter 与使用说明注释）。
- [交接模板](handoff.md)：用于初始化或重建 `docs/.agent/handoff.md` 及 `docs/.agent/handoffs/<branch-or-workpack>.md`。

`decisions.md`、`design.md`、`tasks.md` 为迁移前的历史切片模板，仅作历史兼容保留，新工作不再按四文件切片目录新建规格。

## 规则

- 模板保持通用与项目无关，使用尖括号占位符（如 `<维度>`、`<branch-name>`）标明需填充项。
- 严禁在模板中写入本机绝对路径、凭据、私有端点或特定机器默认值。
- 模板自身保留用于发现的 YAML frontmatter；实例化为 `docs/specs/{spike,official,superseded}/<维度>.md` 时按 [规格目录规则](../specs/AGENTS.md) 移除 frontmatter。
- 新规格默认创建在 `docs/specs/spike/` 下，除非用户明确指定其他生命周期目录。
