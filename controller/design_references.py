"""Static HCI principles and named references for adapting layouts to a workflow."""

from collections.abc import Iterator, Sequence
from importlib.resources import files
from importlib.resources.abc import Traversable
import json
from pathlib import Path
import re

from .errors import DeliveryError

DESIGN_CATALOGUE_VERSION = 1
DESIGN_PHILOSOPHY_VERSION = 1
DESIGN_PHILOSOPHY_PROFILES = ("auto", "tactile_glass", "editorial_craft", "neutral_utility", "none")
LAYOUT_ARCHETYPES = (
    "workbench", "master_detail", "data_table", "conversational", "canvas_inspector", "wizard_flow", "dashboard_grid", "settings_form",
)

_ASSET_FILES = {
    "manifest": "manifest.json",
    "schema": "schema.json",
    "hci_philosophies": "hci_philosophies.json",
    "aesthetic_profiles": "aesthetic_profiles.json",
    "reference_catalogue": "reference_catalogue.json",
    "changelog": "CHANGELOG.md",
}
_SCHEMA_SECTIONS = ("manifest", "hci_philosophies", "aesthetic_profiles", "reference_catalogue")
_FORBIDDEN_CONTENT = re.compile(
    r"reconcile|csv|promptlab|chatbox|omlx|arena|release inspector|resourcehub|triagedesk|900px"
    r"|never render visible native radio/checkbox circles|at most 2 visible border nesting levels"
    r"|monospace typography for code/data payloads",
    re.IGNORECASE,
)
_FORBIDDEN_BUILTIN_AESTHETIC = re.compile(
    r"tactile\s+materials|translucen|liquid\s+glass|warmth,\s+or\s+lighting|sterile\s+gray"
    r"|surface\s+craft,\s+materials|custom-styled\s+controls|2\s+visible\s+border|monospace\s+typography",
    re.IGNORECASE,
)
_FORBIDDEN_WORKBENCH_REFERENCE = re.compile(r"linear|vercel", re.IGNORECASE)


def _asset_root(asset_dir: Path | str | None) -> Traversable:
    if asset_dir is not None:
        return Path(asset_dir)
    try:
        root = files("controller").joinpath("data", "design_references")
        if root.is_dir():
            return root
    except (ImportError, OSError):
        pass
    return Path(__file__).resolve().parent / "data" / "design_references"


def _asset_error(filename: str, reason: str) -> DeliveryError:
    return DeliveryError("DESIGN_ASSET_INVALID", f"{filename}: {reason}", details={"file": filename})


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON value {value!r}")


def _read_asset(root: Traversable, filename: str):
    try:
        content = root.joinpath(filename).read_text(encoding="utf-8")
        if filename.endswith(".json"):
            return json.loads(content, object_pairs_hook=_unique_object, parse_constant=_reject_json_constant)
        return content
    except (OSError, ValueError, RecursionError) as exc:
        raise _asset_error(filename, str(exc)) from exc


def load_design_asset_manifest(asset_dir: Path | str | None = None) -> dict:
    """Read the manifest from the package or the explicitly selected directory."""
    manifest = _read_asset(_asset_root(asset_dir), "manifest.json")
    if not isinstance(manifest, dict):
        raise _asset_error("manifest.json", "expected a JSON object")
    return manifest


def load_design_assets(asset_dir: Path | str | None = None) -> dict:
    """Read a fresh bundle of parsed JSON assets and the changelog text."""
    root = _asset_root(asset_dir)
    return {section: _read_asset(root, filename) for section, filename in _ASSET_FILES.items()}


def _check_schema(assets: dict, schema: dict) -> None:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError, ValidationError
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    definitions = schema.get("$defs") if isinstance(schema, dict) else None
    if not isinstance(definitions, dict) or any(
        not isinstance(definitions.get(section), dict) for section in _SCHEMA_SECTIONS
    ):
        raise _asset_error("schema.json", "expected definitions for all four JSON asset documents")
    try:
        Draft202012Validator.check_schema(schema)
    except (SchemaError, re.error) as exc:
        raise _asset_error("schema.json", str(exc)) from exc

    for section in _SCHEMA_SECTIONS:
        validator = Draft202012Validator(
            {"$defs": definitions, "$ref": f"#/$defs/{section}"},
            format_checker=Draft202012Validator.FORMAT_CHECKER,
            registry=Registry(),  # The asset schema only needs local references.
        )
        try:
            validator.validate(assets[section])
        except ValidationError as exc:
            raise _asset_error(_ASSET_FILES[section], f"{exc.json_path}: {exc.message}") from exc
        except (Unresolvable, re.error, RecursionError) as exc:
            raise _asset_error("schema.json", str(exc)) from exc


def _asset_strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _asset_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _asset_strings(item)


def _check_asset_content(section: str, value: object, forbidden: re.Pattern[str]) -> None:
    for string in _asset_strings(value):
        match = forbidden.search(" ".join(string.split()))
        if match:
            raise _asset_error(_ASSET_FILES[section], f"forbidden design content {match[0]!r}")


def validate_design_assets_schema(asset_dir: Path | str | None = None) -> dict:
    """Check asset structure, frozen identifiers, and built-in content boundaries."""
    assets = load_design_assets(asset_dir)
    _check_schema(assets, assets["schema"])
    if assets["schema"] != _BUNDLED_SCHEMA:
        # A supplied schema can add constraints while the bundled contract still applies.
        _check_schema(assets, _BUNDLED_SCHEMA)

    manifest = assets["manifest"]
    versions = ("schema_version", "catalogue_version", "philosophy_version")
    if any(type(manifest[name]) is not int for name in versions):
        raise _asset_error("manifest.json", "versions must be integers")
    if not assets["changelog"].strip():
        raise _asset_error("CHANGELOG.md", "expected a non-blank changelog")

    philosophies = assets["hci_philosophies"]
    profiles = assets["aesthetic_profiles"]
    catalogue = assets["reference_catalogue"]
    definitions = _BUNDLED_SCHEMA["$defs"]
    if [item["id"] for item in philosophies] != definitions["philosophy_id"]["enum"]:
        raise _asset_error("hci_philosophies.json", "expected each canonical philosophy ID in order")
    covered = {tag for item in philosophies for tag in item["perspectives"]}
    if covered != set(HCI_PHILOSOPHY_PERSPECTIVES):
        raise _asset_error("hci_philosophies.json", "expected coverage of all canonical perspectives")
    if tuple(profiles) != DESIGN_PHILOSOPHY_PROFILES:
        raise _asset_error("aesthetic_profiles.json", "expected profiles in canonical order")
    if tuple(catalogue) != LAYOUT_ARCHETYPES:
        raise _asset_error("reference_catalogue.json", "expected archetypes in canonical order")

    for section, value in assets.items():
        _check_asset_content(section, value, _FORBIDDEN_CONTENT)
    for section in ("manifest", "schema", "hci_philosophies", "reference_catalogue", "changelog"):
        _check_asset_content(section, assets[section], _FORBIDDEN_BUILTIN_AESTHETIC)
    for profile in ("editorial_craft", "neutral_utility"):
        _check_asset_content("aesthetic_profiles", profiles[profile], _FORBIDDEN_BUILTIN_AESTHETIC)
    _check_asset_content("reference_catalogue", catalogue["workbench"], _FORBIDDEN_WORKBENCH_REFERENCE)

    return {
        "asset_revision": manifest["asset_revision"],
        "schema_version": manifest["schema_version"],
        "catalogue_version": manifest["catalogue_version"],
        "philosophy_version": manifest["philosophy_version"],
        "updated_at": manifest["updated_at"],
        "archetype_count": len(catalogue),
        "philosophy_count": len(philosophies),
        "profile_count": len(profiles),
        "perspective_count": len(covered),
    }


_bundled_assets = load_design_assets()
_BUNDLED_SCHEMA = _bundled_assets["schema"]
DESIGN_ASSET_REVISION = _bundled_assets["manifest"]["asset_revision"]
HCI_PHILOSOPHY_PERSPECTIVES = tuple(_BUNDLED_SCHEMA["$defs"]["perspective"]["enum"])
HCI_DESIGN_PHILOSOPHY_METADATA = {item["id"]: item for item in _bundled_assets["hci_philosophies"]}
HCI_DESIGN_PHILOSOPHIES = {key: item["guidance"] for key, item in HCI_DESIGN_PHILOSOPHY_METADATA.items()}
DESIGN_PHILOSOPHY_GUIDANCE = _bundled_assets["aesthetic_profiles"]
DESIGN_REFERENCE_CATALOGUE = _bundled_assets["reference_catalogue"]
del _bundled_assets


def validate_design_preferences(values, prefix=""):
    if "design_profile" in values and values["design_profile"] not in DESIGN_PHILOSOPHY_PROFILES:
        raise DeliveryError("INPUT_INVALID", "Use a supported design_profile",
                            details={"field_path": f"{prefix}/design_profile"})
    if "design_guidance" in values and (not isinstance(values["design_guidance"], str)
                                       or not values["design_guidance"].strip()):
        raise DeliveryError("INPUT_INVALID", "design_guidance must be a non-blank string",
                            details={"field_path": f"{prefix}/design_guidance"})
    return {field: values[field] for field in ("design_profile", "design_guidance") if field in values}


def _resolve_filter(
    name: str, values: Sequence[str] | None, allowed: tuple[str, ...],
) -> tuple[str, ...]:
    if values is None:
        return allowed
    if (
        isinstance(values, (str, bytes)) or not isinstance(values, Sequence) or not values
        or any(not isinstance(value, str) or value not in allowed for value in values)
    ):
        raise DeliveryError(
            "INPUT_INVALID", f"{name} must be a non-empty sequence of supported names",
            details={"field_path": f"/{name}"},
        )
    return tuple(dict.fromkeys(values))


def render_design_catalogue_summary(
    design_profile: str = "auto",
    design_guidance: str | None = None,
    *,
    archetypes: Sequence[str] | None = None,
    perspectives: Sequence[str] | None = None,
) -> str:
    """Render layout references and HCI guidance for the requested scope."""
    preferences = {"design_profile": design_profile}
    if design_guidance is not None:
        preferences["design_guidance"] = design_guidance
    validate_design_preferences(preferences)
    if design_guidance is not None and _FORBIDDEN_CONTENT.search(" ".join(design_guidance.split())):
        raise DeliveryError(
            "INPUT_INVALID", "design_guidance contains a forbidden demo term or fixed UI recipe",
            details={"field_path": "/design_guidance"},
        )

    requested_archetypes = _resolve_filter("archetypes", archetypes, LAYOUT_ARCHETYPES)
    requested_perspectives = _resolve_filter("perspectives", perspectives, HCI_PHILOSOPHY_PERSPECTIVES)
    philosophy_ids = tuple(HCI_DESIGN_PHILOSOPHIES)
    if perspectives is not None:
        philosophy_ids = tuple(dict.fromkeys(
            key
            for perspective in requested_perspectives
            for key, item in HCI_DESIGN_PHILOSOPHY_METADATA.items()
            if perspective in item["perspectives"]
        ))

    lines = [
        f"Design reference catalogue v{DESIGN_CATALOGUE_VERSION} "
        "(use these exemplars and design systems to inspire creative, requirement-grounded solutions "
        "tailored to the user's domain and workflow rather than mechanically copying fixed templates)"
    ]
    for archetype in requested_archetypes:
        entry = DESIGN_REFERENCE_CATALOGUE[archetype]
        lines.append(f"- {archetype} — {entry['spatial_balance']}")
        for name, exemplar in entry["exemplars"].items():
            lines.append(f"  {name} — Borrow: {exemplar['borrow']}. Adapt/Reject: {exemplar['adapt_or_reject']}.")
    lines.append(
        "HCI design philosophies (proactively draw on established HCI laws and mature design literature — "
        "Apple HIG, Material 3, Norman, Nielsen, Tufte, Refactoring UI — for superior browsing and interaction ergonomics):"
    )
    for key in philosophy_ids:
        lines.append(f"- {HCI_DESIGN_PHILOSOPHIES[key]}")
    guidance = DESIGN_PHILOSOPHY_GUIDANCE[design_profile] if design_guidance is None else design_guidance
    if guidance:
        lines.extend((f"Design philosophy v{DESIGN_PHILOSOPHY_VERSION} ({design_profile})", guidance))
    return "\n".join(lines)
