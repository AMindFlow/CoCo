"""Independent Test Oracle for CoCo v0.3.0 WP4 (Issue #6): COCO-BETA-R91 & COCO-BETA-R92.

Derived strictly from `docs/specs/spike/static-hci-design-assets.md` and public
`controller.design_references` and `pyproject.toml` packaging contracts.

EXPECTED_RED before WP4 implementation. Exercises real static asset files, real
`jsonschema==4.26.0` schema checks, real mutated asset directories on disk, real
offline `wheel` + `sdist` builds (zero network calls), and real isolated `venv`
non-repo imports (`cwd=tmp_path`).

No production files, docs, or existing test files are modified.

AC Coverage Map:
1. COCO-BETA-R91.1 (`controller/data/design_references/*`, `controller/design_references.py`):
   - All 6 static files exist (`manifest.json`, `schema.json`, `hci_philosophies.json`,
     `aesthetic_profiles.json`, `reference_catalogue.json`, `CHANGELOG.md`).
   - `manifest.json` metadata, `schema.json` valid under `jsonschema==4.26.0`,
     and `CHANGELOG.md` revision record.
   - Public exports: `DESIGN_ASSET_REVISION`, `HCI_PHILOSOPHY_PERSPECTIVES`,
     `HCI_DESIGN_PHILOSOPHY_METADATA`, `load_design_asset_manifest`,
     `load_design_assets`, `validate_design_assets_schema` (honoring `asset_dir`).
   - Negative mutations via `validate_design_assets_schema(asset_dir=tmp_dir)`
     raising `DeliveryError` with `code == "DESIGN_ASSET_INVALID"`: missing files,
     malformed JSON, schema violations, missing/unknown archetypes or profiles,
     non-empty `"none"` guidance, duplicate philosophy `id`, blank `guidance`,
     forbidden demo terms, hardcoded recipes, M16 opt-out phrases, and
     `"Linear"` / `"Vercel"` in `reference_catalogue.json["workbench"]`.
2. COCO-BETA-R91.2 (`pyproject.toml`, offline `wheel` + `sdist`, isolated `venv`):
   - `pyproject.toml` preserves `"controller.console_static"`, `"controller.skills"`,
     `"adapters"` and declares `"controller"` static design asset package-data.
   - Offline `wheel` (`.whl`) and `sdist` (`.tar.gz`) both bundle all 6 static
     design assets byte-for-byte (and retain existing package-data).
   - Fresh isolated `venv` installation imported from `cwd=tmp_path` loads
     `controller.design_references` from `package_site` (outside repo) and matches
     in-repo revision, manifest, schema validation, 13 philosophies, and summaries.
3. COCO-BETA-R92.1 (13 pure philosophies, enriched exemplars, anti-overfitting / M16 opt-out):
   - Frozen backward-compatible constants (`DESIGN_CATALOGUE_VERSION == 1`,
     `DESIGN_PHILOSOPHY_VERSION == 1`, 8-tuple `LAYOUT_ARCHETYPES`, 5-tuple
     `DESIGN_PHILOSOPHY_PROFILES`, `DESIGN_PHILOSOPHY_GUIDANCE["none"] == ""`).
   - Exact 13 philosophy keys (7 existing + 6 new), rich metadata, all 7 canonical
     perspectives covered, and pure-philosophy topic coverage.
   - All 8 archetypes have `2 <= len(exemplars) <= 4` named exemplars with
     non-empty `borrow` & `adapt_or_reject`; `"Linear"` / `"Vercel"` strictly absent
     from `DESIGN_REFERENCE_CATALOGUE["workbench"]`.
   - Zero demo overfitting terms, zero `"900px"`, zero M20 hardcoded UI recipes,
     and zero M16 `forbidden_builtin_aesthetic_re` matches across philosophies,
     catalogue, `"none"`, `"editorial_craft"`, `"neutral_utility"`, and custom
     `design_guidance`.
4. COCO-BETA-R92.2 (Progressive filtering & backward compatibility):
   - `render_design_catalogue_summary` signature preserves positional
     `(design_profile="auto", design_guidance=None)` and adds keyword-only
     `archetypes=None` and `perspectives=None`.
   - Unfiltered summaries satisfy `200 <= len <= 12000`, `len(none) < len(auto)`,
     `len(none) < len(tactile_glass)`, and 5 distinct profile outputs.
   - `archetypes=[...]` deduplicates preserving order, renders only requested
     archetypes, and shrinks output; `perspectives=[...]` renders only matching
     philosophies and shrinks output; combined filtering shrinks output further.
   - Invalid `archetypes` / `perspectives` inputs (`""`, bare `str`, `[]`, `()`,
     unknown tags, non-strings) raise `DeliveryError` with `code == "INPUT_INVALID"`
     (also `isinstance(..., ValueError)`).
"""

from __future__ import annotations

from datetime import date
from fnmatch import fnmatch
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile

import jsonschema
import pytest

import controller.design_references as design_references
from controller.errors import DeliveryError


REPO_ROOT = Path(__file__).resolve().parent.parent
ASSET_DIR = REPO_ROOT / "controller" / "data" / "design_references"

EXPECTED_ASSET_FILES = (
    "manifest.json",
    "schema.json",
    "hci_philosophies.json",
    "aesthetic_profiles.json",
    "reference_catalogue.json",
    "CHANGELOG.md",
)

EXPECTED_MANIFEST_FILE_MAP = {
    "schema": "schema.json",
    "hci_philosophies": "hci_philosophies.json",
    "aesthetic_profiles": "aesthetic_profiles.json",
    "reference_catalogue": "reference_catalogue.json",
    "changelog": "CHANGELOG.md",
}

EXPECTED_PERSPECTIVES = (
    "spatial_hierarchy",
    "interaction_ergonomics",
    "typography_and_color",
    "accessibility_and_motion",
    "responsive_and_mobile",
    "feedback_and_resilience",
    "data_and_analytical_density",
)

EXPECTED_LAYOUT_ARCHETYPES = (
    "workbench",
    "master_detail",
    "data_table",
    "conversational",
    "canvas_inspector",
    "wizard_flow",
    "dashboard_grid",
    "settings_form",
)

EXPECTED_DESIGN_PROFILES = (
    "auto",
    "tactile_glass",
    "editorial_craft",
    "neutral_utility",
    "none",
)

EXISTING_7_PHILOSOPHY_IDS = (
    "canvas_first_progressive_disclosure",
    "navigation_return_continuity",
    "cognitive_load_hicks_law",
    "action_proximity_fitts_law",
    "gestalt_rhythm",
    "recognition_over_recall",
    "perceived_responsiveness",
)

NEW_6_PHILOSOPHY_IDS = (
    "information_architecture_typographic_hierarchy",
    "semantic_color_and_contrast",
    "accessibility_focus_and_motion",
    "mobile_touch_and_viewport_ergonomics",
    "error_prevention_forgiveness_and_empty_states",
    "data_density_and_analytical_legibility",
)

EXPECTED_13_PHILOSOPHY_IDS = EXISTING_7_PHILOSOPHY_IDS + NEW_6_PHILOSOPHY_IDS

FORBIDDEN_DEMO_TERMS = (
    "Reconcile",
    "CSV",
    "PromptLab",
    "Reconcile Lite",
    "AI Chatbox",
    "chatbox",
    "oMLX",
    "Arena",
    "Release Inspector",
    "ResourceHub",
    "TriageDesk",
)

FORBIDDEN_HARDCODED_UI_RECIPES = (
    "never render visible native radio/checkbox circles",
    "at most 2 visible border nesting levels",
    "monospace typography for code/data payloads",
    "single focal primary CTA comfortably above the desktop 900px fold",
)

FORBIDDEN_BUILTIN_AESTHETIC_RE = re.compile(
    r"(?i)(tactile\s+materials|translucen|liquid\s+glass|warmth,\s+or\s+lighting"
    r"|sterile\s+gray|surface\s+craft,\s+materials|custom-styled\s+controls"
    r"|2\s+visible\s+border|monospace\s+typography)"
)

EXPECTED_MATURE_DESIGN_SYSTEMS = (
    "Apple HIG",
    "Material 3",
    "Stripe",
    "VS Code",
    "Figma",
    "Notion",
    "Airtable",
    "GitHub Primer",
    "Shopify Polaris",
    "Refactoring UI",
    "WCAG 2.2",
    "Raycast",
    "ChatGPT",
)


# ---------------------------------------------------------------------------
# Independent WP4 Oracle helpers (zero reliance on unpinned internals)
# ---------------------------------------------------------------------------


def _load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _copy_asset_dir(tmp_path: Path, case_name: str) -> Path:
    assert ASSET_DIR.is_dir(), f"Expected static design asset directory at {ASSET_DIR}"
    dest = tmp_path / case_name
    shutil.copytree(ASSET_DIR, dest)
    return dest


def _philosophy_list_ref(doc) -> list[dict]:
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict):
        for val in doc.values():
            if isinstance(val, list) and val and isinstance(val[0], dict) and "id" in val[0]:
                return val
    raise AssertionError(f"Unexpected hci_philosophies.json structure: {type(doc).__name__}")


def _profile_map_ref(doc) -> dict:
    if isinstance(doc, dict):
        if "none" in doc:
            return doc
        for val in doc.values():
            if isinstance(val, dict) and "none" in val:
                return val
    raise AssertionError(f"Unexpected aesthetic_profiles.json structure: {type(doc).__name__}")


def _catalogue_map_ref(doc) -> dict:
    if isinstance(doc, dict):
        if "workbench" in doc:
            return doc
        for val in doc.values():
            if isinstance(val, dict) and "workbench" in val:
                return val
    raise AssertionError(f"Unexpected reference_catalogue.json structure: {type(doc).__name__}")


def _set_profile_guidance(profiles_map: dict, profile_name: str, guidance: str) -> None:
    current = profiles_map[profile_name]
    if isinstance(current, dict) and "guidance" in current:
        current["guidance"] = guidance
    else:
        profiles_map[profile_name] = guidance


def _append_profile_guidance(profiles_map: dict, profile_name: str, suffix: str) -> None:
    current = profiles_map[profile_name]
    if isinstance(current, dict) and "guidance" in current:
        current["guidance"] = f"{current['guidance']} {suffix}"
    else:
        profiles_map[profile_name] = f"{current} {suffix}"


def _assert_invalid_asset(case_dir: Path, label: str) -> DeliveryError:
    assert hasattr(design_references, "validate_design_assets_schema"), (
        "controller.design_references.validate_design_assets_schema is missing"
    )
    with pytest.raises(DeliveryError) as exc_info:
        design_references.validate_design_assets_schema(asset_dir=case_dir)
    err = exc_info.value
    assert err.code == "DESIGN_ASSET_INVALID", (label, err.as_dict())
    return err


def _assert_no_demo_or_recipe_leaks(text: str, label: str) -> None:
    for term in FORBIDDEN_DEMO_TERMS:
        assert not re.search(re.escape(term), text, re.IGNORECASE), (
            f"Forbidden demo overfitting term {term!r} found in {label}"
        )
    assert not re.search(r"900px", text, re.IGNORECASE), (
        f"Forbidden hardcoded pixel fold '900px' found in {label}"
    )
    for recipe in FORBIDDEN_HARDCODED_UI_RECIPES:
        assert not re.search(re.escape(recipe), text, re.IGNORECASE), (
            f"Forbidden hardcoded UI recipe {recipe!r} found in {label}"
        )


def _copy_clean_package_source(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for filename in ("pyproject.toml", "README.md", "mcp_facade.py"):
        shutil.copy2(REPO_ROOT / filename, dest / filename)
    for dirname in ("controller", "cli", "adapters", "skills"):
        shutil.copytree(
            REPO_ROOT / dirname,
            dest / dirname,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info", "build", "dist"),
        )
    return dest


def _find_offline_build_python() -> Path:
    base_python = Path(sys.base_prefix) / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    candidates = [Path(sys.executable)]
    if base_python != Path(sys.executable):
        candidates.append(base_python)
    for candidate in candidates:
        probe = subprocess.run(
            [str(candidate), "-c", "import pip, setuptools"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if probe.returncode == 0:
            return candidate
    raise AssertionError("An offline Python interpreter with pip and setuptools is required for packaging checks")


# =============================================================================
# COCO-BETA-R91.1: Static Asset Files, Manifest, Schema & Strict Validation
# =============================================================================


def test_r91_1_static_asset_files_manifest_schema_and_public_metadata(tmp_path):
    assert ASSET_DIR.is_dir(), f"Missing static design assets directory: {ASSET_DIR}"
    for filename in EXPECTED_ASSET_FILES:
        file_path = ASSET_DIR / filename
        assert file_path.is_file(), f"Missing required static design asset file: {file_path}"
        assert file_path.stat().st_size > 0, f"Static design asset file is empty: {file_path}"

    # 1) `manifest.json` structural & semantic contract.
    manifest = _load_json(ASSET_DIR / "manifest.json")
    assert isinstance(manifest, dict), manifest
    assert type(manifest.get("schema_version")) is int and manifest["schema_version"] == 1, manifest
    assert type(manifest.get("catalogue_version")) is int and manifest["catalogue_version"] == 1, manifest
    assert type(manifest.get("philosophy_version")) is int and manifest["philosophy_version"] == 1, manifest
    asset_revision = manifest.get("asset_revision")
    assert isinstance(asset_revision, str) and asset_revision.strip() == asset_revision and asset_revision, manifest
    updated_at = manifest.get("updated_at")
    assert isinstance(updated_at, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", updated_at), manifest
    date.fromisoformat(updated_at)  # Must be a valid calendar date.
    files_map = manifest.get("files")
    assert isinstance(files_map, dict), manifest
    for key, expected_name in EXPECTED_MANIFEST_FILE_MAP.items():
        assert files_map.get(key) == expected_name, (key, files_map)
        assert (ASSET_DIR / expected_name).is_file(), expected_name

    # 2) `schema.json` is valid under `jsonschema==4.26.0` and covers all 4 JSON assets.
    schema_doc = _load_json(ASSET_DIR / "schema.json")
    assert isinstance(schema_doc, dict), schema_doc
    subschemas = (
        schema_doc.get("$defs")
        or schema_doc.get("definitions")
        or schema_doc.get("properties")
        or schema_doc
    )
    assert isinstance(subschemas, dict), schema_doc
    for section in ("manifest", "hci_philosophies", "aesthetic_profiles", "reference_catalogue"):
        assert section in subschemas and isinstance(subschemas[section], dict), (section, sorted(subschemas))
    if "$defs" in schema_doc or "definitions" in schema_doc or "$schema" in schema_doc:
        jsonschema.validators.validator_for(schema_doc).check_schema(schema_doc)
    else:
        for section in ("manifest", "hci_philosophies", "aesthetic_profiles", "reference_catalogue"):
            jsonschema.validators.validator_for(subschemas[section]).check_schema(subschemas[section])

    # 3) `CHANGELOG.md` records current revision and non-trivial governance documentation.
    changelog_text = (ASSET_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
    assert asset_revision in changelog_text, f"CHANGELOG.md must record current asset_revision {asset_revision!r}"
    assert len(changelog_text.strip()) >= 80, "CHANGELOG.md must document update workflow and self-check rules"

    # 4) Public exports and loaders on `controller.design_references`.
    assert getattr(design_references, "DESIGN_ASSET_REVISION", None) == asset_revision
    assert isinstance(design_references.DESIGN_ASSET_REVISION, str) and design_references.DESIGN_ASSET_REVISION

    perspectives = getattr(design_references, "HCI_PHILOSOPHY_PERSPECTIVES", None)
    assert perspectives == EXPECTED_PERSPECTIVES, perspectives

    metadata = getattr(design_references, "HCI_DESIGN_PHILOSOPHY_METADATA", None)
    assert isinstance(metadata, dict), metadata
    assert list(metadata.keys()) == list(design_references.HCI_DESIGN_PHILOSOPHIES.keys()), (
        list(metadata.keys()),
        list(design_references.HCI_DESIGN_PHILOSOPHIES.keys()),
    )
    assert len(metadata) == 13, len(metadata)
    for pid, meta in metadata.items():
        assert isinstance(meta, dict), (pid, meta)
        assert meta.get("id") == pid, (pid, meta)
        assert isinstance(meta.get("title"), str) and meta["title"].strip(), (pid, meta)
        p_tags = meta.get("perspectives")
        assert isinstance(p_tags, (list, tuple)) and len(p_tags) >= 1, (pid, meta)
        assert all(isinstance(tag, str) and tag in EXPECTED_PERSPECTIVES for tag in p_tags), (pid, p_tags)
        assert len(set(p_tags)) == len(p_tags), f"Duplicate perspective tags in {pid}: {p_tags}"
        sources = meta.get("sources")
        assert isinstance(sources, (list, tuple)) and len(sources) >= 1, (pid, meta)
        assert all(isinstance(src, str) and src.strip() for src in sources), (pid, sources)
        guidance = meta.get("guidance")
        assert isinstance(guidance, str) and guidance.strip(), (pid, meta)
        assert design_references.HCI_DESIGN_PHILOSOPHIES[pid] == guidance, (pid, meta)

    loaded_manifest = design_references.load_design_asset_manifest()
    assert loaded_manifest == manifest
    assert design_references.load_design_asset_manifest(asset_dir=ASSET_DIR) == manifest

    loaded_assets = design_references.load_design_assets()
    assert isinstance(loaded_assets, dict) and loaded_assets
    assert design_references.load_design_assets(asset_dir=ASSET_DIR) == loaded_assets

    validated = design_references.validate_design_assets_schema()
    assert isinstance(validated, dict) and validated
    assert design_references.validate_design_assets_schema(asset_dir=ASSET_DIR) == validated

    # 5) Explicit `asset_dir` is actually read from disk (no stale cache bypass or global mutation).
    custom_dir = _copy_asset_dir(tmp_path, "custom-valid-assets")
    custom_manifest = _load_json(custom_dir / "manifest.json")
    custom_manifest["asset_revision"] = "2099.01.9"
    _write_json(custom_dir / "manifest.json", custom_manifest)
    with (custom_dir / "CHANGELOG.md").open("a", encoding="utf-8") as fh:
        fh.write("\n## 2099.01.9\n- Isolated test revision fixture.\n")
    custom_cat = _load_json(custom_dir / "reference_catalogue.json")
    cat_map = _catalogue_map_ref(custom_cat)
    first_ex_key = next(iter(cat_map["workbench"]["exemplars"]))
    cat_map["workbench"]["exemplars"][first_ex_key]["borrow"] += " (SENTINEL_CUSTOM_ASSET_DIR)"
    _write_json(custom_dir / "reference_catalogue.json", custom_cat)

    assert design_references.load_design_asset_manifest(asset_dir=custom_dir)["asset_revision"] == "2099.01.9"
    custom_loaded = design_references.load_design_assets(asset_dir=custom_dir)
    assert "SENTINEL_CUSTOM_ASSET_DIR" in json.dumps(custom_loaded, ensure_ascii=False)
    custom_validated = design_references.validate_design_assets_schema(asset_dir=custom_dir)
    assert isinstance(custom_validated, dict) and custom_validated

    # Module globals stay completely unmodified by reading custom `asset_dir`.
    assert design_references.DESIGN_ASSET_REVISION == asset_revision
    assert "SENTINEL_CUSTOM_ASSET_DIR" not in json.dumps(
        design_references.DESIGN_REFERENCE_CATALOGUE, ensure_ascii=False
    )


def test_r91_1_validate_design_assets_schema_rejects_missing_and_malformed_files(tmp_path):
    # Missing directory.
    _assert_invalid_asset(tmp_path / "nonexistent-asset-dir", "missing_asset_dir")

    # Missing each of the 6 required files one at a time.
    for missing_file in EXPECTED_ASSET_FILES:
        case_dir = _copy_asset_dir(tmp_path, f"missing-{missing_file.replace('.', '_')}")
        (case_dir / missing_file).unlink()
        _assert_invalid_asset(case_dir, f"missing:{missing_file}")

    # Malformed JSON in each JSON asset file.
    for json_file in (
        "manifest.json",
        "schema.json",
        "hci_philosophies.json",
        "aesthetic_profiles.json",
        "reference_catalogue.json",
    ):
        case_dir = _copy_asset_dir(tmp_path, f"malformed-{json_file.replace('.', '_')}")
        (case_dir / json_file).write_text("{ malformed json ::: [\n", encoding="utf-8")
        _assert_invalid_asset(case_dir, f"malformed:{json_file}")


def test_r91_1_validate_design_assets_schema_rejects_schema_and_integrity_violations(tmp_path):
    # 1) Manifest schema_version / catalogue_version / philosophy_version / updated_at / asset_revision violations.
    manifest_mutations = [
        ("wrong_schema_version_int", lambda m: m.__setitem__("schema_version", 2)),
        ("wrong_schema_version_str", lambda m: m.__setitem__("schema_version", "1")),
        ("wrong_catalogue_version", lambda m: m.__setitem__("catalogue_version", 2)),
        ("wrong_philosophy_version", lambda m: m.__setitem__("philosophy_version", 2)),
        ("bad_updated_at_format", lambda m: m.__setitem__("updated_at", "2026/12/01")),
        ("blank_asset_revision", lambda m: m.__setitem__("asset_revision", "   ")),
    ]
    for label, mutate in manifest_mutations:
        case_dir = _copy_asset_dir(tmp_path, f"manifest-{label}")
        doc = _load_json(case_dir / "manifest.json")
        mutate(doc)
        _write_json(case_dir / "manifest.json", doc)
        _assert_invalid_asset(case_dir, label)

    # 2) `hci_philosophies.json` schema, perspective, duplicate ID, and blank guidance violations.
    def _mutate_philosophies(label: str, mutator) -> None:
        case_dir = _copy_asset_dir(tmp_path, f"phil-{label}")
        doc = _load_json(case_dir / "hci_philosophies.json")
        items = _philosophy_list_ref(doc)
        mutator(items)
        _write_json(case_dir / "hci_philosophies.json", doc)
        _assert_invalid_asset(case_dir, label)

    _mutate_philosophies("empty_sources", lambda items: items[0].__setitem__("sources", []))
    _mutate_philosophies("blank_source_entry", lambda items: items[0].__setitem__("sources", ["   "]))
    _mutate_philosophies("empty_perspectives", lambda items: items[0].__setitem__("perspectives", []))
    _mutate_philosophies(
        "unknown_perspective",
        lambda items: items[0].__setitem__("perspectives", ["nonexistent_perspective_tag"]),
    )
    _mutate_philosophies("missing_title", lambda items: items[0].pop("title"))
    _mutate_philosophies("blank_title", lambda items: items[0].__setitem__("title", "  "))
    _mutate_philosophies("duplicate_id", lambda items: items[1].__setitem__("id", items[0]["id"]))
    _mutate_philosophies("empty_guidance", lambda items: items[0].__setitem__("guidance", ""))
    _mutate_philosophies("whitespace_guidance", lambda items: items[0].__setitem__("guidance", "   \n\t  "))

    # 3) `aesthetic_profiles.json` missing/unknown profile, non-empty `"none"`, blank non-`"none"`.
    def _mutate_profiles(label: str, mutator) -> None:
        case_dir = _copy_asset_dir(tmp_path, f"prof-{label}")
        doc = _load_json(case_dir / "aesthetic_profiles.json")
        profiles = _profile_map_ref(doc)
        mutator(profiles)
        _write_json(case_dir / "aesthetic_profiles.json", doc)
        _assert_invalid_asset(case_dir, label)

    _mutate_profiles("missing_profile", lambda p: p.pop("editorial_craft"))
    _mutate_profiles(
        "unknown_profile",
        lambda p: p.__setitem__("cyberpunk_neon", "Use geometric contrast and deliberate whitespace."),
    )
    _mutate_profiles(
        "non_empty_none_profile",
        lambda p: _set_profile_guidance(p, "none", "Unexpected guidance injected into none profile."),
    )
    _mutate_profiles(
        "blank_non_none_profile",
        lambda p: _set_profile_guidance(p, "editorial_craft", "   "),
    )

    # 4) `reference_catalogue.json` missing/unknown archetype, invalid perspective tag, blank exemplar fields.
    def _mutate_catalogue(label: str, mutator) -> None:
        case_dir = _copy_asset_dir(tmp_path, f"cat-{label}")
        doc = _load_json(case_dir / "reference_catalogue.json")
        catalogue = _catalogue_map_ref(doc)
        mutator(catalogue)
        _write_json(case_dir / "reference_catalogue.json", doc)
        _assert_invalid_asset(case_dir, label)

    _mutate_catalogue("missing_archetype", lambda c: c.pop("settings_form"))
    _mutate_catalogue("unknown_archetype", lambda c: c.__setitem__("kanban_board", dict(c["workbench"])))
    _mutate_catalogue(
        "unknown_archetype_perspective",
        lambda c: c["workbench"].__setitem__("perspectives", ["unknown_perspective_tag"]),
    )
    _mutate_catalogue(
        "blank_spatial_balance",
        lambda c: c["workbench"].__setitem__("spatial_balance", "   "),
    )

    def _blank_exemplar_borrow(c: dict) -> None:
        ex_name = next(iter(c["data_table"]["exemplars"]))
        c["data_table"]["exemplars"][ex_name]["borrow"] = "   "

    _mutate_catalogue("blank_exemplar_borrow", _blank_exemplar_borrow)


def test_r91_1_validate_design_assets_schema_rejects_forbidden_terms_recipes_optout_and_workbench_bias(tmp_path):
    # 1) Forbidden demo terms, hardcoded recipes, and M16 opt-out phrases injected into `hci_philosophies.json`.
    philosophy_injections = [
        ("demo_release_inspector", "Avoid designing specifically for Release Inspector panes."),
        ("demo_reconcile", "Do not overfit workflows to Reconcile runs."),
        ("demo_promptlab", "Never mirror PromptLab screen structure."),
        ("recipe_900px", "Keep key actions above the 900px viewport cutoff."),
        ("recipe_native_radio", "never render visible native radio/checkbox circles inside option chips."),
        ("recipe_border_nesting", "Enforce at most 2 visible border nesting levels per card."),
        ("optout_liquid_glass", "Adopt liquid glass surfaces across primary containers."),
        ("optout_translucent", "Use translucent layering for panel grouping."),
        ("optout_monospace", "Prefer monospace typography for dense secondary labels."),
    ]
    for label, phrase in philosophy_injections:
        case_dir = _copy_asset_dir(tmp_path, f"phil-forbid-{label}")
        doc = _load_json(case_dir / "hci_philosophies.json")
        items = _philosophy_list_ref(doc)
        items[0]["guidance"] = f"{items[0]['guidance']} {phrase}"
        _write_json(case_dir / "hci_philosophies.json", doc)
        _assert_invalid_asset(case_dir, f"hci_philosophies:{label}")

    # 2) Forbidden demo terms, hardcoded recipes, and M16 opt-out phrases injected into `reference_catalogue.json`.
    catalogue_injections = [
        ("demo_release_inspector", "Built around Release Inspector triage flow."),
        ("demo_reconcile", "Optimized for Reconcile diff reviews."),
        ("demo_csv", "Tailored to CSV spreadsheet previews."),
        ("recipe_900px", "Keep primary summary above 900px fold."),
        ("recipe_native_radio", "never render visible native radio/checkbox circles."),
        ("optout_liquid_glass", "Apply liquid glass backdrops to split panes."),
        ("optout_translucent", "Layer translucent chrome behind list rows."),
        ("optout_monospace", "Render IDs with monospace typography throughout."),
    ]
    for label, phrase in catalogue_injections:
        case_dir = _copy_asset_dir(tmp_path, f"cat-forbid-{label}")
        doc = _load_json(case_dir / "reference_catalogue.json")
        catalogue = _catalogue_map_ref(doc)
        catalogue["data_table"]["spatial_balance"] = f"{catalogue['data_table']['spatial_balance']} {phrase}"
        _write_json(case_dir / "reference_catalogue.json", doc)
        _assert_invalid_asset(case_dir, f"reference_catalogue:{label}")

    # 3) M16 opt-out phrase injected into neutral / editorial profiles (`editorial_craft` / `neutral_utility`).
    for profile_name in ("editorial_craft", "neutral_utility"):
        case_dir = _copy_asset_dir(tmp_path, f"prof-optout-{profile_name}")
        doc = _load_json(case_dir / "aesthetic_profiles.json")
        profiles = _profile_map_ref(doc)
        _append_profile_guidance(profiles, profile_name, "Blend liquid glass panels into headers.")
        _write_json(case_dir / "aesthetic_profiles.json", doc)
        _assert_invalid_asset(case_dir, f"aesthetic_profiles:{profile_name}:liquid_glass")

    # 4) `"Linear"` and `"Vercel"` strictly forbidden in `reference_catalogue.json["workbench"]`
    #    (replace an existing exemplar so exemplar count stays within 2..4 and isolates the brand ban).
    for banned_brand in ("Linear", "Vercel"):
        case_dir_key = _copy_asset_dir(tmp_path, f"wb-exemplar-{banned_brand.lower()}")
        doc = _load_json(case_dir_key / "reference_catalogue.json")
        catalogue = _catalogue_map_ref(doc)
        wb_exemplars = catalogue["workbench"]["exemplars"]
        last_key = list(wb_exemplars.keys())[-1]
        del wb_exemplars[last_key]
        wb_exemplars[banned_brand] = {
            "borrow": "Clean spatial grouping and keyboard navigation",
            "adapt_or_reject": "Keep scope proportional to local workflow needs",
        }
        _write_json(case_dir_key / "reference_catalogue.json", doc)
        _assert_invalid_asset(case_dir_key, f"workbench_exemplar:{banned_brand}")

        case_dir_text = _copy_asset_dir(tmp_path, f"wb-balance-{banned_brand.lower()}")
        doc_t = _load_json(case_dir_text / "reference_catalogue.json")
        cat_t = _catalogue_map_ref(doc_t)
        cat_t["workbench"]["spatial_balance"] = (
            f"{cat_t['workbench']['spatial_balance']} Inspired by {banned_brand}."
        )
        _write_json(case_dir_text / "reference_catalogue.json", doc_t)
        _assert_invalid_asset(case_dir_text, f"workbench_spatial_balance:{banned_brand}")


# =============================================================================
# COCO-BETA-R91.2: Packaging (`wheel` + `sdist`) & Isolated Non-Repo Import
# =============================================================================


def test_r91_2_pyproject_package_data_preserves_existing_and_declares_design_assets():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_data = pyproject["tool"]["setuptools"]["package-data"]

    # Existing package-data declarations MUST be preserved verbatim.
    assert pkg_data.get("controller.console_static") == ["*.html", "*.css", "*.js"], pkg_data
    assert pkg_data.get("controller.skills") == ["*.md", "roles/*.md", "procedures/*.md"], pkg_data
    assert pkg_data.get("adapters") == ["codex-review-v1.schema.json", "codex-review-v1.prompt.md"], pkg_data

    # New `"controller"` static design asset globs MUST cover all 6 files under `data/design_references/`.
    controller_globs = pkg_data.get("controller")
    assert isinstance(controller_globs, list) and controller_globs, pkg_data
    for filename in EXPECTED_ASSET_FILES:
        rel_asset = f"data/design_references/{filename}"
        assert any(fnmatch(rel_asset, pattern) for pattern in controller_globs), (
            f"pyproject.toml [tool.setuptools.package-data].controller={controller_globs!r} "
            f"does not match {rel_asset!r}"
        )


def test_r91_2_offline_wheel_sdist_packaging_and_isolated_non_repo_import(tmp_path):
    assert ASSET_DIR.is_dir(), f"Missing static design assets directory: {ASSET_DIR}"
    repo_asset_bytes = {
        filename: (ASSET_DIR / filename).read_bytes()
        for filename in EXPECTED_ASSET_FILES
    }

    build_python = _find_offline_build_python()

    # Build wheel and sdist from separate clean copies (no `.git`, no cross-contamination, zero network).
    wheel_src = _copy_clean_package_source(tmp_path / "src-wheel")
    sdist_src = _copy_clean_package_source(tmp_path / "src-sdist")
    wheel_dir = tmp_path / "wheelhouse"
    sdist_dir = tmp_path / "sdist"
    wheel_dir.mkdir()
    sdist_dir.mkdir()

    wheel_proc = subprocess.run(
        [
            str(build_python),
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(wheel_dir),
            str(wheel_src),
        ],
        cwd=wheel_src,
        capture_output=True,
        text=True,
        check=False,
    )
    assert wheel_proc.returncode == 0, f"Offline pip wheel failed:\nSTDOUT:\n{wheel_proc.stdout}\nSTDERR:\n{wheel_proc.stderr}"
    wheels = list(wheel_dir.glob("*.whl"))
    assert len(wheels) == 1, wheels
    wheel_path = wheels[0]

    sdist_proc = subprocess.run(
        [
            str(build_python),
            "-c",
            "import sys; from setuptools import build_meta; print(build_meta.build_sdist(sys.argv[1]))",
            str(sdist_dir),
        ],
        cwd=sdist_src,
        capture_output=True,
        text=True,
        check=False,
    )
    assert sdist_proc.returncode == 0, f"Offline build_sdist failed:\nSTDOUT:\n{sdist_proc.stdout}\nSTDERR:\n{sdist_proc.stderr}"
    sdists = list(sdist_dir.glob("*.tar.gz"))
    assert len(sdists) == 1, sdists
    sdist_path = sdists[0]

    # 1) Inspect `.whl` archive for all 6 design asset files + preserved package-data.
    with zipfile.ZipFile(wheel_path, "r") as zf:
        wheel_names = set(zf.namelist())
        for filename, expected_bytes in repo_asset_bytes.items():
            member = f"controller/data/design_references/{filename}"
            assert member in wheel_names, f"Missing {member!r} in wheel {wheel_path.name}"
            assert zf.read(member) == expected_bytes, f"Wheel byte mismatch for {member!r}"
        for preserved_member in (
            "controller/console_static/index.html",
            "controller/skills/SKILL.md",
            "adapters/codex-review-v1.schema.json",
        ):
            assert preserved_member in wheel_names, f"Preserved package-data missing from wheel: {preserved_member!r}"

    # 2) Inspect `.tar.gz` sdist archive for all 6 design asset files.
    with tarfile.open(sdist_path, "r:gz") as tf:
        sdist_members = {m.name: m for m in tf.getmembers() if m.isfile()}
        for filename, expected_bytes in repo_asset_bytes.items():
            suffix = f"/controller/data/design_references/{filename}"
            matches = [name for name in sdist_members if name.endswith(suffix)]
            assert len(matches) == 1, f"Expected exactly 1 sdist entry ending with {suffix!r}, got {matches}"
            extracted = tf.extractfile(sdist_members[matches[0]])
            assert extracted is not None and extracted.read() == expected_bytes, (
                f"sdist byte mismatch for {matches[0]!r}"
            )

    # 3) Install built wheel into fresh isolated `venv` and import from outside the repository.
    venv_dir = tmp_path / "isolated-venv"
    subprocess.run([str(build_python), "-m", "venv", str(venv_dir)], check=True)
    venv_python = venv_dir / "bin" / "python"
    install_proc = subprocess.run(
        [
            str(venv_python),
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-build-isolation",
            str(wheel_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, (
        f"Isolated wheel install failed:\nSTDOUT:\n{install_proc.stdout}\nSTDERR:\n{install_proc.stderr}"
    )

    package_site = subprocess.run(
        [str(venv_python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    dependency_site = subprocess.run(
        [sys.executable, "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    outside_cwd = tmp_path / "outside-repo-cwd"
    outside_cwd.mkdir()
    child_env = os.environ.copy()
    child_env["PYTHONPATH"] = os.pathsep.join((package_site, dependency_site))

    probe_script = (
        "import json\n"
        "from pathlib import Path\n"
        "import controller.design_references as dr\n"
        "validated = dr.validate_design_assets_schema()\n"
        "assert isinstance(validated, dict) and validated, validated\n"
        "payload = {\n"
        "    'module_file': str(Path(dr.__file__).resolve()),\n"
        "    'revision': dr.DESIGN_ASSET_REVISION,\n"
        "    'manifest': dr.load_design_asset_manifest(),\n"
        "    'validated': validated,\n"
        "    'philosophy_count': len(dr.HCI_DESIGN_PHILOSOPHIES),\n"
        "    'philosophies': dr.HCI_DESIGN_PHILOSOPHIES,\n"
        "    'metadata': dr.HCI_DESIGN_PHILOSOPHY_METADATA,\n"
        "    'summary_auto': dr.render_design_catalogue_summary(),\n"
        "    'summary_none': dr.render_design_catalogue_summary('none'),\n"
        "    'summary_filtered': dr.render_design_catalogue_summary(\n"
        "        archetypes=['data_table'], perspectives=['accessibility_and_motion']\n"
        "    ),\n"
        "}\n"
        "print(json.dumps(payload, ensure_ascii=False, default=str))\n"
    )
    isolated_proc = subprocess.run(
        [str(venv_python), "-c", probe_script],
        cwd=outside_cwd,
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert isolated_proc.returncode == 0, (
        f"Isolated import failed:\nSTDOUT:\n{isolated_proc.stdout}\nSTDERR:\n{isolated_proc.stderr}"
    )
    isolated = json.loads(isolated_proc.stdout)

    packaged_mod_path = Path(isolated["module_file"]).resolve()
    package_site_path = Path(package_site).resolve()
    assert packaged_mod_path.is_relative_to(package_site_path), (packaged_mod_path, package_site_path)
    assert not packaged_mod_path.is_relative_to(REPO_ROOT.resolve()), (packaged_mod_path, REPO_ROOT)

    def _roundtrip(value):
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))

    def _normalize_validated(report: dict, expected_root: Path) -> dict:
        normalized = {}
        for key, val in report.items():
            if key in {"asset_dir", "source_dir", "path", "directory"} and isinstance(val, str):
                resolved = Path(val).resolve()
                assert resolved.is_relative_to(expected_root), (key, resolved, expected_root)
                continue
            normalized[key] = val
        return normalized

    assert isolated["revision"] == design_references.DESIGN_ASSET_REVISION
    assert isolated["manifest"] == _roundtrip(design_references.load_design_asset_manifest())
    assert _normalize_validated(isolated["validated"], package_site_path) == _normalize_validated(
        _roundtrip(design_references.validate_design_assets_schema()),
        REPO_ROOT.resolve(),
    )
    assert isolated["philosophy_count"] == 13
    assert isolated["philosophies"] == _roundtrip(design_references.HCI_DESIGN_PHILOSOPHIES)
    assert isolated["metadata"] == _roundtrip(design_references.HCI_DESIGN_PHILOSOPHY_METADATA)
    assert isolated["summary_auto"] == design_references.render_design_catalogue_summary()
    assert isolated["summary_none"] == design_references.render_design_catalogue_summary("none")
    assert isolated["summary_filtered"] == design_references.render_design_catalogue_summary(
        archetypes=["data_table"], perspectives=["accessibility_and_motion"]
    )

    # 4) Lazy-import guard: importing & rendering `controller.design_references` MUST NOT require `jsonschema`
    #    or `referencing` at module import time (macOS `launchd` spawns `runner.py` before pipe-delivered PYTHONPATH).
    lazy_probe = (
        "import sys\n"
        "sys.modules['jsonschema'] = None\n"
        "sys.modules['referencing'] = None\n"
        "import controller.design_references as dr\n"
        "out = dr.render_design_catalogue_summary()\n"
        "assert len(dr.HCI_DESIGN_PHILOSOPHIES) == 13 and len(out) >= 200\n"
        "print('LAZY_IMPORT_OK')\n"
    )
    lazy_env = os.environ.copy()
    lazy_env["PYTHONPATH"] = package_site
    lazy_proc = subprocess.run(
        [str(venv_python), "-c", lazy_probe],
        cwd=outside_cwd,
        env=lazy_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert lazy_proc.returncode == 0 and "LAZY_IMPORT_OK" in lazy_proc.stdout, (
        f"Lazy import failed without jsonschema/referencing:\nSTDOUT:\n{lazy_proc.stdout}\nSTDERR:\n{lazy_proc.stderr}"
    )


# =============================================================================
# COCO-BETA-R92.1: 13 Pure Philosophies, Enriched Exemplars & Isolation
# =============================================================================


def test_r92_1_thirteen_pure_philosophies_enriched_exemplars_and_anti_overfitting_isolation():
    # 1) Frozen backward-compatible constants.
    assert design_references.DESIGN_CATALOGUE_VERSION == 1
    assert design_references.DESIGN_PHILOSOPHY_VERSION == 1
    assert design_references.LAYOUT_ARCHETYPES == EXPECTED_LAYOUT_ARCHETYPES
    assert design_references.DESIGN_PHILOSOPHY_PROFILES == EXPECTED_DESIGN_PROFILES
    assert set(design_references.DESIGN_PHILOSOPHY_GUIDANCE.keys()) == set(EXPECTED_DESIGN_PROFILES)
    assert design_references.DESIGN_PHILOSOPHY_GUIDANCE["none"] == ""
    for profile in EXPECTED_DESIGN_PROFILES:
        if profile != "none":
            assert (
                isinstance(design_references.DESIGN_PHILOSOPHY_GUIDANCE[profile], str)
                and design_references.DESIGN_PHILOSOPHY_GUIDANCE[profile].strip()
            ), profile

    # 2) Exact 13 pure-philosophy dimensions (7 existing + 6 new) & complete perspective coverage.
    philosophies = design_references.HCI_DESIGN_PHILOSOPHIES
    metadata = getattr(design_references, "HCI_DESIGN_PHILOSOPHY_METADATA", None)
    assert isinstance(metadata, dict), metadata
    assert len(philosophies) == 13, (len(philosophies), list(philosophies))
    assert set(philosophies.keys()) == set(EXPECTED_13_PHILOSOPHY_IDS), (
        set(philosophies.keys()) ^ set(EXPECTED_13_PHILOSOPHY_IDS)
    )
    assert list(metadata.keys()) == list(philosophies.keys())

    covered_perspectives: set[str] = set()
    for pid, guidance in philosophies.items():
        assert isinstance(guidance, str) and len(guidance.strip()) >= 40, (pid, guidance)
        meta = metadata[pid]
        assert meta["id"] == pid
        assert isinstance(meta["title"], str) and len(meta["title"].strip()) >= 3, (pid, meta)
        assert meta["guidance"] == guidance
        assert isinstance(meta["perspectives"], (list, tuple)) and meta["perspectives"], (pid, meta)
        assert set(meta["perspectives"]) <= set(EXPECTED_PERSPECTIVES), (pid, meta["perspectives"])
        assert isinstance(meta["sources"], (list, tuple)) and meta["sources"], (pid, meta)
        assert all(isinstance(s, str) and s.strip() for s in meta["sources"]), (pid, meta["sources"])
        covered_perspectives.update(meta["perspectives"])

    assert covered_perspectives == set(EXPECTED_PERSPECTIVES), (
        f"All 7 canonical perspectives must be covered across the 13 philosophies; missing="
        f"{set(EXPECTED_PERSPECTIVES) - covered_perspectives}"
    )

    # Concept-level pure-philosophy topic checks for the 6 new dimensions (unordered; from frozen spec R92.1).
    new_dimension_concepts: dict[str, tuple[str, ...]] = {
        "information_architecture_typographic_hierarchy": (
            r"(?i)(typograph|type\s+scale|hierarchy|rhythm|measure|line[- ]?length|scan)",
        ),
        "semantic_color_and_contrast": (
            r"(?i)(semantic|color|contrast)",
            r"(?i)(contrast|non[- ]?color|color\s+alone|redundan|icon|label|shape|pattern|role)",
        ),
        "accessibility_focus_and_motion": (
            r"(?i)(keyboard|focus)",
            r"(?i)(motion|landmark|aria|reduced[- ]?motion|prefers-reduced-motion|accessible)",
        ),
        "mobile_touch_and_viewport_ergonomics": (
            r"(?i)(touch|tap|thumb)",
            r"(?i)(viewport|narrow|mobile|overflow|reflow|safe[- ]?area|spacing|reach)",
        ),
        "error_prevention_forgiveness_and_empty_states": (
            r"(?i)(error|constraint|validat|undo|confirm|forgiv|revers)",
            r"(?i)(empty\s+state|empty[- ]state|actionable|guidance|confirm|undo)",
        ),
        "data_density_and_analytical_legibility": (
            r"(?i)(data[- ]?ink|densit|tabular|numeric|align|drill[- ]?down|analyt|legib)",
        ),
    }
    for pid, concept_patterns in new_dimension_concepts.items():
        text = philosophies[pid]
        for pattern in concept_patterns:
            assert re.search(pattern, text), f"New dimension {pid!r} lacks expected HCI concept ({pattern}): {text}"

    # Existing core invariants remain intact (unordered concept pairs).
    assert re.search(r"(?i)(canvas|primary)", philosophies["canvas_first_progressive_disclosure"])
    assert re.search(r"(?i)(secondary|modal|drawer|popover|disclosure)", philosophies["canvas_first_progressive_disclosure"])
    assert re.search(r"(?i)(return|origin|back)", philosophies["navigation_return_continuity"])
    assert re.search(r"(?i)(source|prior|context)", philosophies["navigation_return_continuity"])
    assert re.search(r"(?i)(responsiveness|doherty)", philosophies["perceived_responsiveness"])
    assert re.search(r"(?i)(loading|placeholder|async|frame)", philosophies["perceived_responsiveness"])

    # 3) All 8 layout archetypes have 2..4 rich named exemplars; Linear/Vercel strictly absent from workbench.
    catalogue = design_references.DESIGN_REFERENCE_CATALOGUE
    assert tuple(catalogue.keys()) == EXPECTED_LAYOUT_ARCHETYPES, tuple(catalogue.keys())
    for archetype in EXPECTED_LAYOUT_ARCHETYPES:
        entry = catalogue[archetype]
        assert isinstance(entry, dict), (archetype, entry)
        assert isinstance(entry.get("spatial_balance"), str) and entry["spatial_balance"].strip(), (archetype, entry)
        if "perspectives" in entry:
            assert isinstance(entry["perspectives"], (list, tuple)), (archetype, entry["perspectives"])
            assert set(entry["perspectives"]) <= set(EXPECTED_PERSPECTIVES), (archetype, entry["perspectives"])
        exemplars = entry.get("exemplars")
        assert isinstance(exemplars, dict), (archetype, exemplars)
        assert 2 <= len(exemplars) <= 4, f"{archetype} must define 2..4 exemplars, got {len(exemplars)}: {list(exemplars)}"
        for ex_name, ex_val in exemplars.items():
            assert isinstance(ex_name, str) and ex_name.strip(), (archetype, ex_name)
            assert isinstance(ex_val, dict), (archetype, ex_name, ex_val)
            assert isinstance(ex_val.get("borrow"), str) and ex_val["borrow"].strip(), (archetype, ex_name, ex_val)
            assert isinstance(ex_val.get("adapt_or_reject"), str) and ex_val["adapt_or_reject"].strip(), (
                archetype,
                ex_name,
                ex_val,
            )

    workbench_serialized = json.dumps(catalogue["workbench"], ensure_ascii=False)
    assert not re.search(r"(?i)\blinear\b", workbench_serialized), workbench_serialized
    assert not re.search(r"(?i)\bvercel\b", workbench_serialized), workbench_serialized

    full_catalogue_text = json.dumps(catalogue, ensure_ascii=False)
    matched_systems = [sys_name for sys_name in EXPECTED_MATURE_DESIGN_SYSTEMS if sys_name in full_catalogue_text]
    assert len(matched_systems) >= 8, f"Expected >= 8 mature authority design systems, got {matched_systems}"

    # 4) Anti-overfitting, anti-hardcoded-recipes & M16 opt-out isolation.
    philosophies_blob = json.dumps(philosophies, ensure_ascii=False)
    metadata_blob = json.dumps(metadata, ensure_ascii=False)
    guidance_blob = json.dumps(design_references.DESIGN_PHILOSOPHY_GUIDANCE, ensure_ascii=False)

    for label, blob in (
        ("HCI_DESIGN_PHILOSOPHIES", philosophies_blob),
        ("HCI_DESIGN_PHILOSOPHY_METADATA", metadata_blob),
        ("DESIGN_REFERENCE_CATALOGUE", full_catalogue_text),
        ("DESIGN_PHILOSOPHY_GUIDANCE", guidance_blob),
    ):
        _assert_no_demo_or_recipe_leaks(blob, label)

    custom_guidance = "Custom flat mono guidance"
    summary_none = design_references.render_design_catalogue_summary("none")
    summary_editorial = design_references.render_design_catalogue_summary("editorial_craft")
    summary_utility = design_references.render_design_catalogue_summary("neutral_utility")
    summary_custom = design_references.render_design_catalogue_summary("auto", custom_guidance)
    assert custom_guidance in summary_custom

    for profile in EXPECTED_DESIGN_PROFILES:
        _assert_no_demo_or_recipe_leaks(
            design_references.render_design_catalogue_summary(profile),
            f"render_design_catalogue_summary({profile!r})",
        )
    _assert_no_demo_or_recipe_leaks(summary_custom, "render_design_catalogue_summary('auto', custom)")

    # M16 opt-out regex MUST NOT match philosophies, catalogue, non-tactile profiles, or custom-guidance summary.
    for label, text in (
        ("HCI_DESIGN_PHILOSOPHIES", philosophies_blob),
        ("HCI_DESIGN_PHILOSOPHY_METADATA", metadata_blob),
        ("DESIGN_REFERENCE_CATALOGUE", full_catalogue_text),
        ("DESIGN_PHILOSOPHY_GUIDANCE['editorial_craft']", design_references.DESIGN_PHILOSOPHY_GUIDANCE["editorial_craft"]),
        ("DESIGN_PHILOSOPHY_GUIDANCE['neutral_utility']", design_references.DESIGN_PHILOSOPHY_GUIDANCE["neutral_utility"]),
        ("DESIGN_PHILOSOPHY_GUIDANCE['none']", design_references.DESIGN_PHILOSOPHY_GUIDANCE["none"]),
        ("render_design_catalogue_summary('none')", summary_none),
        ("render_design_catalogue_summary('editorial_craft')", summary_editorial),
        ("render_design_catalogue_summary('neutral_utility')", summary_utility),
        ("render_design_catalogue_summary('auto', custom)", summary_custom),
    ):
        match = FORBIDDEN_BUILTIN_AESTHETIC_RE.search(text)
        assert not match, f"M16 opt-out phrase {match.group(0)!r} leaked into {label}"


# =============================================================================
# COCO-BETA-R92.2: Progressive Filtering & Backward Compatibility
# =============================================================================


def test_r92_2_progressive_filtering_order_preservation_and_backward_compatibility():
    render_fn = design_references.render_design_catalogue_summary
    sig = inspect.signature(render_fn)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == ["design_profile", "design_guidance", "archetypes", "perspectives"], sig

    p_profile, p_guidance, p_archetypes, p_perspectives = params
    assert p_profile.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD and p_profile.default == "auto"
    assert p_guidance.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD and p_guidance.default is None
    assert p_archetypes.kind is inspect.Parameter.KEYWORD_ONLY and p_archetypes.default is None
    assert p_perspectives.kind is inspect.Parameter.KEYWORD_ONLY and p_perspectives.default is None

    # Positional backward compatibility.
    unfiltered_default = render_fn()
    assert render_fn("auto") == unfiltered_default
    assert render_fn("auto", None) == unfiltered_default
    assert render_fn("auto", None, archetypes=None, perspectives=None) == unfiltered_default

    # Unfiltered 5 profiles: bounded length, relative ordering, mutual distinctness, full content.
    summaries = {profile: render_fn(profile) for profile in EXPECTED_DESIGN_PROFILES}
    for profile, text in summaries.items():
        assert 200 <= len(text) <= 12000, (profile, len(text))
        for archetype in EXPECTED_LAYOUT_ARCHETYPES:
            assert re.search(rf"(?m)^-\s*{re.escape(archetype)}\b", text), (profile, archetype)
        for pid, guidance in design_references.HCI_DESIGN_PHILOSOPHIES.items():
            assert guidance in text, (profile, pid)

    assert len(summaries["none"]) < len(summaries["auto"]), (len(summaries["none"]), len(summaries["auto"]))
    assert len(summaries["none"]) < len(summaries["tactile_glass"]), (
        len(summaries["none"]),
        len(summaries["tactile_glass"]),
    )
    assert len(set(summaries.values())) == 5, "All 5 design profiles must produce distinct summaries"

    # 1) Archetype filtering: deduplication preserving order, exclusive inclusion, shorter output.
    arch_dedup = render_fn(archetypes=["data_table", "dashboard_grid", "data_table"])
    arch_pair = render_fn(archetypes=["data_table", "dashboard_grid"])
    assert arch_dedup == arch_pair, "Duplicate archetypes must deduplicate preserving first-seen order"
    assert len(arch_dedup) < len(unfiltered_default), (len(arch_dedup), len(unfiltered_default))

    dt_match = re.search(r"(?m)^-\s*data_table\b", arch_dedup)
    dg_match = re.search(r"(?m)^-\s*dashboard_grid\b", arch_dedup)
    assert dt_match is not None and dg_match is not None, arch_dedup
    assert dt_match.start() < dg_match.start(), "Requested archetype order (data_table before dashboard_grid) not preserved"
    assert len(re.findall(r"(?m)^-\s*data_table\b", arch_dedup)) == 1

    # Reversed caller order reverses rendered archetype order.
    arch_reversed = render_fn(archetypes=["dashboard_grid", "data_table"])
    dg_rev = re.search(r"(?m)^-\s*dashboard_grid\b", arch_reversed)
    dt_rev = re.search(r"(?m)^-\s*data_table\b", arch_reversed)
    assert dg_rev is not None and dt_rev is not None and dg_rev.start() < dt_rev.start()

    omitted_archetypes = set(EXPECTED_LAYOUT_ARCHETYPES) - {"data_table", "dashboard_grid"}
    for omitted in omitted_archetypes:
        assert not re.search(rf"(?m)^-\s*{re.escape(omitted)}\b", arch_dedup), (omitted, arch_dedup)
        assert design_references.DESIGN_REFERENCE_CATALOGUE[omitted]["spatial_balance"] not in arch_dedup, omitted

    # All 13 philosophies remain when `perspectives=None`.
    for pid, guidance in design_references.HCI_DESIGN_PHILOSOPHIES.items():
        assert guidance in arch_dedup, (pid, "Expected all philosophies when perspectives=None")

    # Tuple sequence works identically to list.
    assert render_fn(archetypes=("workbench",)) == render_fn(archetypes=["workbench"])

    # 2) Perspective filtering: matching philosophies only, non-matching omitted, shorter output.
    requested_perspectives = ["accessibility_and_motion", "responsive_and_mobile"]
    persp_filtered = render_fn(perspectives=requested_perspectives)
    persp_dedup = render_fn(
        perspectives=["accessibility_and_motion", "responsive_and_mobile", "accessibility_and_motion"]
    )
    assert persp_dedup == persp_filtered
    assert len(persp_filtered) < len(unfiltered_default), (len(persp_filtered), len(unfiltered_default))

    requested_set = set(requested_perspectives)
    expected_included = [
        pid
        for pid, meta in design_references.HCI_DESIGN_PHILOSOPHY_METADATA.items()
        if set(meta["perspectives"]) & requested_set
    ]
    expected_excluded = [
        pid
        for pid, meta in design_references.HCI_DESIGN_PHILOSOPHY_METADATA.items()
        if not (set(meta["perspectives"]) & requested_set)
    ]
    assert "accessibility_focus_and_motion" in expected_included
    assert "mobile_touch_and_viewport_ergonomics" in expected_included
    assert len(expected_excluded) >= 1, "Perspective filter must exclude unrelated philosophies"

    for pid in expected_included:
        assert design_references.HCI_DESIGN_PHILOSOPHIES[pid] in persp_filtered, (pid, persp_filtered)
    for pid in expected_excluded:
        assert design_references.HCI_DESIGN_PHILOSOPHIES[pid] not in persp_filtered, (pid, persp_filtered)

    # All 8 archetypes remain when `archetypes=None`.
    for archetype in EXPECTED_LAYOUT_ARCHETYPES:
        assert re.search(rf"(?m)^-\s*{re.escape(archetype)}\b", persp_filtered), archetype

    # Tuple sequence works identically to list.
    assert render_fn(perspectives=("spatial_hierarchy",)) == render_fn(perspectives=["spatial_hierarchy"])

    # 3) Combined `archetypes` + `perspectives` filtering shrinks output further & respects opt-out profiles.
    combined = render_fn(
        archetypes=["data_table", "dashboard_grid"],
        perspectives=requested_perspectives,
    )
    assert len(combined) < len(arch_pair), (len(combined), len(arch_pair))
    assert len(combined) < len(persp_filtered), (len(combined), len(persp_filtered))
    assert re.search(r"(?m)^-\s*data_table\b", combined)
    assert re.search(r"(?m)^-\s*dashboard_grid\b", combined)
    for omitted in omitted_archetypes:
        assert not re.search(rf"(?m)^-\s*{re.escape(omitted)}\b", combined)
    for pid in expected_included:
        assert design_references.HCI_DESIGN_PHILOSOPHIES[pid] in combined
    for pid in expected_excluded:
        assert design_references.HCI_DESIGN_PHILOSOPHIES[pid] not in combined

    combined_none = render_fn(
        "none",
        archetypes=["data_table"],
        perspectives=["data_and_analytical_density"],
    )
    assert not FORBIDDEN_BUILTIN_AESTHETIC_RE.search(combined_none), combined_none

    combined_custom = render_fn(
        "auto",
        "Custom flat mono guidance",
        archetypes=["data_table"],
        perspectives=["data_and_analytical_density"],
    )
    assert "Custom flat mono guidance" in combined_custom
    assert not FORBIDDEN_BUILTIN_AESTHETIC_RE.search(combined_custom), combined_custom

    # 4) User-supplied custom `design_guidance` with legitimate domain terms (e.g. CSV / 900px) is accepted verbatim,
    #    and full-selection filters retain full output length without error.
    domain_guidance = "Keep CSV column headers legible and cap reading column at 900px."
    for prof in ("auto", "none"):
        rendered_domain = render_fn(prof, domain_guidance)
        assert domain_guidance in rendered_domain, (prof, rendered_domain)

    full_arch = render_fn(archetypes=list(EXPECTED_LAYOUT_ARCHETYPES))
    full_persp = render_fn(perspectives=list(EXPECTED_PERSPECTIVES))
    assert len(full_arch) == len(unfiltered_default), (len(full_arch), len(unfiltered_default))
    assert len(full_persp) == len(unfiltered_default), (len(full_persp), len(unfiltered_default))


@pytest.mark.parametrize(
    ("label", "kwargs"),
    [
        ("archetypes_empty_str", {"archetypes": ""}),
        ("archetypes_bare_str", {"archetypes": "workbench"}),
        ("archetypes_empty_list", {"archetypes": []}),
        ("archetypes_empty_tuple", {"archetypes": ()}),
        ("archetypes_unknown", {"archetypes": ["unknown_arch"]}),
        ("archetypes_mixed_unknown", {"archetypes": ["workbench", "unknown_arch"]}),
        ("archetypes_blank_item", {"archetypes": [""]}),
        ("archetypes_non_str_item", {"archetypes": [123]}),
        ("archetypes_int", {"archetypes": 123}),
        ("archetypes_bytes", {"archetypes": b"workbench"}),
        ("perspectives_empty_str", {"perspectives": ""}),
        ("perspectives_bare_str", {"perspectives": "spatial_hierarchy"}),
        ("perspectives_empty_list", {"perspectives": []}),
        ("perspectives_empty_tuple", {"perspectives": ()}),
        ("perspectives_unknown", {"perspectives": ["unknown_tag"]}),
        ("perspectives_mixed_unknown", {"perspectives": ["spatial_hierarchy", "unknown_tag"]}),
        ("perspectives_blank_item", {"perspectives": [""]}),
        ("perspectives_non_str_item", {"perspectives": [123]}),
        ("perspectives_int", {"perspectives": 123}),
        ("perspectives_bytes", {"perspectives": b"spatial_hierarchy"}),
        ("invalid_design_profile", {"design_profile": "cyberpunk_neon"}),
        ("blank_design_guidance", {"design_guidance": "   "}),
    ],
)
def test_r92_2_progressive_filtering_rejects_invalid_inputs(label, kwargs):
    with pytest.raises(DeliveryError) as exc_info:
        design_references.render_design_catalogue_summary(**kwargs)
    err = exc_info.value
    assert isinstance(err, ValueError), (label, type(err))
    assert err.code == "INPUT_INVALID", (label, err.as_dict())
