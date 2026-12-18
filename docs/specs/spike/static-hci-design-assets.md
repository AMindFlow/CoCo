# 静态 HCI 设计哲学与权威参考资产规格（`COCO-BETA-R91`～`R92` / Issue #6）

## 背景与目标

当前 CoCo 的 HCI 设计哲学、审美档位指引与布局原型权威样例直接内联在 `controller/design_references.py` 源码常量中，难以定期演进、审阅变更或按场景渐进筛选；同时现有 7 项通用交互哲学尚未覆盖信息架构与排版节奏、语义色彩与对比度、键盘焦点与动效无障碍、移动触控人体工学、防错与空态引导、以及分析型数据密度等高频通用维度。

本规格冻结 `v0.3.0` Issue #6 对应能力：将 HCI 设计哲学与权威参考抽离为仓库纳管、带 Schema 校验与版本修订记录的静态内容资产并随 `coco-delivery` 稳定打包；在不破坏既有 M14–M21 兼容性与“纯哲学激发世界知识、零硬编码处方、零示例过拟合”硬红线的前提下，扩充至 13 项通用哲学维度、丰富 8 类布局原型参考样例并支持按原型/视角渐进过滤。

---

## `COCO-BETA-R91`：仓库纳管静态设计资产、双模加载、随包分发与 Schema 校验

1. **静态资产目录与文件契约（`controller/data/design_references/`）**：
   - `manifest.json`：声明资产元信息与清单：
     - `schema_version: 1`
     - `asset_revision`（非空字符串，如 `"2026.12.1"`）
     - `catalogue_version: 1`、`philosophy_version: 1`
     - `updated_at`（ISO 日期 `YYYY-MM-DD`）
     - `files`：显式映射 `schema`（`schema.json`）、`hci_philosophies`（`hci_philosophies.json`）、`aesthetic_profiles`（`aesthetic_profiles.json`）、`reference_catalogue`（`reference_catalogue.json`）、`changelog`（`CHANGELOG.md`）。
   - `schema.json`：标准 JSON Schema（兼容 `jsonschema==4.26.0`），分别定义 `manifest`、`hci_philosophies`、`aesthetic_profiles`、`reference_catalogue` 的结构与非空约束。
   - `hci_philosophies.json`：有序条目列表，每条含 `id`、`title`、`perspectives`（非空列表，取值限定于 7 个规范视角标签：`spatial_hierarchy`、`interaction_ergonomics`、`typography_and_color`、`accessibility_and_motion`、`responsive_and_mobile`、`feedback_and_resilience`、`data_and_analytical_density`）、`sources`（非空列表，成熟 HCI 定律/权威文献名称）与 `guidance`（简洁纯哲学引导文案）。
   - `aesthetic_profiles.json`：按序映射 5 个冻结档位 `("auto", "tactile_glass", "editorial_craft", "neutral_utility", "none")`，其中 `"none"` 必须为 `""`。
   - `reference_catalogue.json`：按序映射 8 个冻结布局原型 `("workbench", "master_detail", "data_table", "conversational", "canvas_inspector", "wizard_flow", "dashboard_grid", "settings_form")`，每项含 `spatial_balance`、`perspectives`（可选规范标签列表）与 `exemplars`（命名参考对象映射到 `{"borrow": str, "adapt_or_reject": str}`）。
   - `CHANGELOG.md`：记录静态资产周期性更新流程、当前修订说明（`2026.12.1`）与防过拟合/防硬编码自检清单。
2. **随包分发与双模只读加载**：
   - `pyproject.toml` 的 `[tool.setuptools.package-data]` 新增 `"controller" = ["data/design_references/*.json", "data/design_references/*.md"]`，同时**完整保留**既有 `"controller.console_static"`、`"controller.skills"` 与 `"adapters"` 三项配置。
   - `coco-delivery` 构建出的 `wheel` 与 `sdist` 均须包含 `controller/data/design_references/` 全部 6 个资产文件。
   - `controller/design_references.py` 默认通过 `importlib.resources.files("controller").joinpath("data", "design_references")` 读取，并保留 `Path(__file__).resolve().parent / "data" / "design_references"` 回退；在可编辑安装与隔离虚拟环境非仓库目录（如 `cwd=/tmp`）导入时行为一致。
3. **公开元信息与校验接口（`controller.design_references`）**：
   - `DESIGN_ASSET_REVISION: str`（源自 `manifest.json["asset_revision"]`）
   - `HCI_PHILOSOPHY_PERSPECTIVES: tuple[str, ...]`（上述 7 个规范视角元组）
   - `HCI_DESIGN_PHILOSOPHY_METADATA: dict[str, dict]`（按哲学 `id` 暴露 `{id, title, perspectives, sources, guidance}`，同时保持 `HCI_DESIGN_PHILOSOPHIES: dict[str, str]` 向后兼容为 `{id: guidance}`）
   - `load_design_asset_manifest(asset_dir: Path | None = None) -> dict`
   - `load_design_assets(asset_dir: Path | None = None) -> dict`
   - `validate_design_assets_schema(asset_dir: Path | None = None) -> dict`：按 `schema.json` 校验 `manifest` 与全部 JSON 文件，核验 8 原型/5 档位完整性、视角标签合法性、无重复 ID，并强制执行反处方/反过拟合检查（见 R92）；任何缺文件、非法 JSON、Schema 违规、空白文案、重复/未知键或禁用词命中均抛出 `DeliveryError("DESIGN_ASSET_INVALID", ...)`。

---

## `COCO-BETA-R92`：扩充 13 项纯 HCI 哲学维度、丰富参考样例与渐进式按需过滤

1. **13 项纯 HCI 哲学维度（保留既有 7 项 + 新增 6 项）**：
   - 完整保留既有 7 项 ID 与既有核心语义断言：`canvas_first_progressive_disclosure`、`navigation_return_continuity`、`cognitive_load_hicks_law`、`action_proximity_fitts_law`、`gestalt_rhythm`、`recognition_over_recall`、`perceived_responsiveness`。
   - 新增 6 项通用纯哲学维度：
     1. `information_architecture_typographic_hierarchy`：字阶、行宽、节奏与扫读层次（Bringhurst / Refactoring UI）。
     2. `semantic_color_and_contrast`：语义色角色分工、感知对比度与非纯色冗余提示（WCAG 2.2 / Apple HIG / Material 3）。
     3. `accessibility_focus_and_motion`：键盘焦点顺序与可见焦点环、语义地标及 `prefers-reduced-motion` 有意动效（WCAG 2.2 / WAI-ARIA）。
     4. `mobile_touch_and_viewport_ergonomics`：触控目标尺寸与间距、拇指可达区、安全区与窄屏无横向溢出重排（Apple HIG / Steven Hoober）。
     5. `error_prevention_forgiveness_and_empty_states`：约束防错与就地校验、与影响面匹配的撤销/确认机制、可行动空态引导（Norman / Nielsen）。
     6. `data_density_and_analytical_legibility`：数据墨水比、表格数字对齐与渐进式下钻（Tufte / Few）。
2. **权威参考样例扩充与冻结边界**：
   - 8 类 `LAYOUT_ARCHETYPES` 每类配置 2～4 个成熟命名参考（保留 `VS Code`、`Material 3`、`Refactoring UI`、`Apple HIG`、`Notion`、`Airtable`、`GitHub Primer`、`ChatGPT`、`WCAG 2.2`、`Figma`、`Shopify Polaris`、`Stripe Dashboard`、`Raycast` 等权威覆盖，可补充如 `Linear` 于非 `workbench` 场景如 `data_table` 之外的成熟系统如 `Carbon Design System`、`Fluent 2`、`Radix`、`Observable`、`gov.uk Design System` 等）。
   - **冻结不变量**：`"Linear"` 与 `"Vercel"` 严禁出现在 `DESIGN_REFERENCE_CATALOGUE["workbench"]` 中；`DESIGN_CATALOGUE_VERSION == 1`、`DESIGN_PHILOSOPHY_VERSION == 1`、`LAYOUT_ARCHETYPES` 精确 8 元组与 `DESIGN_PHILOSOPHY_PROFILES` 精确 5 元组保持不变。
3. **纯哲学红线与 M16 Opt-out 隔离**：
   - 全部仓库纳管的静态资产与内置渲染摘要严禁包含任何历史 Demo 过拟合词（`Reconcile`、`CSV`、`PromptLab`、`Reconcile Lite`、`AI Chatbox`、`chatbox`、`oMLX`、`Arena`、`Release Inspector`、`ResourceHub`、`TriageDesk`）、像素折线硬编码 `"900px"` 或 M20 禁用的硬编码 UI 微处方（该禁令仅约束内置静态资产与默认渲染文本，不限制终端用户在 `design_guidance` 中自由传入自身领域词）。
   - `hci_philosophies.json`、`reference_catalogue.json`、`editorial_craft`、`neutral_utility` 与摘要固定头尾文案**严禁**命中 M16 Opt-out 正则 `(?i)(tactile\s+materials|translucen|liquid\s+glass|warmth,\s+or\s+lighting|sterile\s+gray|surface\s+craft,\s+materials|custom-styled\s+controls|2\s+visible\s+border|monospace\s+typography)`，确保 `design_profile="none"` 与自定义 `design_guidance` 零污染。
   - 全量渲染 `render_design_catalogue_summary(design_profile=p)` 在 5 个档位均须满足 `200 <= len <= 12000`（目标 6,500～9,500 字符），且 `len(none) < len(auto)`、`len(none) < len(tactile_glass)`、5 档位输出两两不同。
4. **渐进式按需过滤参数**：
   - `render_design_catalogue_summary(design_profile: str = "auto", design_guidance: str | None = None, *, archetypes: Sequence[str] | None = None, perspectives: Sequence[str] | None = None) -> str`：
     - 保持位置参数 `(design_profile, design_guidance)` 100% 向后兼容；
     - `archetypes` / `perspectives` 为 `None` 时输出全量 8 原型 + 13 哲学；
     - 传入非空合法序列时按调用顺序去重并仅渲染对应原型和/或命中至少一个请求视角的哲学条目（当实际缩窄原型或哲学集合时结果长度严格短于全量渲染；全选全部 8 个原型或全量覆盖视角时合法保留全部条目）；
     - 传入空集合、裸 `str`（如 `archetypes="workbench"`）或未知名称时抛出 `DeliveryError("INPUT_INVALID", ...)`。

---

## 验收与门禁

- 独立红测 Oracle：`tests/test_v030_r91_r92_static_hci_design_assets_contract.py` 覆盖静态文件契约、损坏资产负例、wheel/sdist 打包与隔离 `/tmp` 导入、13 哲学维度与反处方/反过拟合、以及渐进过滤正负例。
- 回归不破坏全部既有 M14–M21 设计哲学与 `test_macos_runner_contract.py` 打包契约；`managit check --root .` 保持 0 错误；完成双向异家只读复核（0 P0/P1/P2）。
