"""Named references for choosing and adapting a layout to the user's workflow."""

from .errors import DeliveryError

DESIGN_CATALOGUE_VERSION = 1
DESIGN_PHILOSOPHY_VERSION = 1
DESIGN_PHILOSOPHY_PROFILES = ("auto", "tactile_glass", "editorial_craft", "neutral_utility", "none")
HCI_DESIGN_PHILOSOPHIES = {
    "canvas_first_progressive_disclosure": (
        "Canvas-first & action-tiering progressive disclosure: reserve primary canvas space for information browsing, "
        "scanning, and reading. Keep frequent direct actions immediately operable at the primary layer, while placing "
        "infrequent create, edit, or configure flows in on-demand secondary layers (button-triggered modals, drawers, "
        "or popovers) instead of permanent inline forms squeezing data views—tier naturally by workflow frequency "
        "rather than forcing a rigid template."
    ),
    "navigation_return_continuity": (
        "Return-to-Origin navigation continuity: when a detail or sub-view is reachable from multiple originating "
        "views (such as a list, board, or overview), the back action must return users directly to the source view "
        "they entered from with prior filter and browsing context preserved rather than hardcoding a fixed page."
    ),
    "cognitive_load_hicks_law": (
        "Cognitive load & Hick's Law: minimize simultaneous choices per view, group secondary operations behind "
        "clear disclosure triggers, and keep primary scanning paths uncluttered."
    ),
    "action_proximity_fitts_law": (
        "Action proximity & Fitts's Law: give frequent actions generous target area and position controls close to "
        "the data, selection, or workflow endpoint they act upon to minimize pointer travel and scroll-back."
    ),
    "gestalt_rhythm": (
        "Gestalt grouping, whitespace & visual rhythm: convey hierarchy through proximity, alignment, figure-ground "
        "contrast, and deliberate whitespace rather than heavy nested borders."
    ),
    "recognition_over_recall": (
        "Recognition over recall & immediate state feedback: keep active filters, selection state, defaults, "
        "validation, and progress visible in context so users recognize state at a glance instead of memorizing it."
    ),
    "perceived_responsiveness": (
        "Perceived responsiveness & Doherty Threshold: on view switches, filter changes, or remote refreshes, "
        "immediately render the target view frame with clear loading placeholder or state feedback instead of "
        "freezing the prior canvas until every async request resolves; avoid duplicate or unnecessary serial "
        "fetches so both local and network-delayed hosted experiences stay fluid and responsive."
    ),
}
DESIGN_PHILOSOPHY_GUIDANCE = {
    "auto": (
        "Draw on physical objects for materiality, tactile depth and layered translucency. Use intentional light, "
        "material contrast and typographic rhythm to establish hierarchy. Match art direction to the product and its "
        "domain. Use gradients and branded headers where they express identity or clarify the experience."
    ),
    "tactile_glass": (
        "Draw on Apple Liquid Glass and the restrained elegance of physical objects. Layer translucent materials "
        "with subtle specular edge highlights and depth shadows. Use tactile affordances and generous breathing "
        "room while preserving contrast and legibility."
    ),
    "editorial_craft": (
        "Use warm paper and ink tones, expressive typographic pacing, a distinctive branded header, and "
        "high-contrast content regions that support the reading sequence."
    ),
    "neutral_utility": (
        "Use a low-saturation palette and compact, consistent controls. Keep dense information scannable through "
        "alignment, legible typography and clear action priority."
    ),
    "none": "",
}
LAYOUT_ARCHETYPES = (
    "workbench", "master_detail", "data_table", "conversational", "canvas_inspector",
    "wizard_flow", "dashboard_grid", "settings_form",
)

DESIGN_REFERENCE_CATALOGUE = {
    "workbench": {
        "spatial_balance": "Align peer inputs and keep the primary action near them. Give growing output room below.",
        "exemplars": {
            "VS Code": {"borrow": "Keep editing and its live output in adjacent regions", "adapt_or_reject": "Collapse panes that are inactive"},
            "Material 3": {"borrow": "Keep related operations in local action groups", "adapt_or_reject": "Move groups with their content on narrow screens"},
            "Refactoring UI": {"borrow": "Group with spacing and contrast", "adapt_or_reject": "Avoid outlines on every nested group"},
        },
    },
    "master_detail": {
        "spatial_balance": (
            "Size the index for scanning and reserve reading width for detail. Preserve selection and Return-to-Origin "
            "continuity across multi-entry and narrow stacked views."
        ),
        "exemplars": {
            "Apple HIG": {"borrow": "Selection continuity across split and stacked views", "adapt_or_reject": "Avoid a squeezed permanent split"},
            "Notion": {"borrow": "Readable detail with editing tools in context", "adapt_or_reject": "Omit workspace layers unrelated to the current item"},
        },
    },
    "data_table": {
        "spatial_balance": (
            "Adopt a canvas-first layout devoting primary viewport space to scannable headers, aligned cells, visible "
            "filter state, and frequent direct row actions; place infrequent create, edit, or configure forms in "
            "on-demand modals or drawers rather than permanent inline forms squeezing the table."
        ),
        "exemplars": {
            "Airtable": {
                "borrow": "Canvas-first browsing with clear active views, column types, and modal/drawer record editors",
                "adapt_or_reject": "Avoid permanent inline creation forms or exposing every editing tool at once",
            },
            "GitHub Primer": {
                "borrow": "Compact toolbar with trigger button for transient creation modals and clear bulk-action state",
                "adapt_or_reject": "Keep essential actions visible outside overflow menus without cluttering the data canvas",
            },
        },
    },
    "conversational": {
        "spatial_balance": "Give the chronological exchange a readable measure and reserve space for the input without covering content.",
        "exemplars": {
            "ChatGPT": {"borrow": "A clear composer and legible status near the relevant turn", "adapt_or_reject": "Omit history navigation when the flow has a single thread"},
            "WCAG 2.2": {"borrow": "Logical focus order and accessible status", "adapt_or_reject": "Avoid moving focus on each incoming update"},
        },
    },
    "canvas_inspector": {
        "spatial_balance": "Give the canvas the flexible area, pin a narrow inspector to selection and collapse inactive tools first.",
        "exemplars": {
            "Figma": {"borrow": "Selection-driven property groups", "adapt_or_reject": "Omit empty inspector groups until relevant"},
            "VS Code": {"borrow": "Independent, collapsible working regions", "adapt_or_reject": "Expose essential commands without relying on shortcuts"},
        },
    },
    "wizard_flow": {
        "spatial_balance": "Use one readable column, one decision per step and a consistent back and continue area.",
        "exemplars": {
            "Material 3": {"borrow": "Consistent navigation and prominent current state", "adapt_or_reject": "Avoid ornamental step chrome on short flows"},
            "Shopify Polaris": {"borrow": "Actionable inline validation and progress feedback", "adapt_or_reject": "Avoid splitting tightly coupled fields across steps"},
        },
    },
    "dashboard_grid": {
        "spatial_balance": (
            "Keep the primary canvas dedicated to scannable decision modules and aligned metric baselines; tuck "
            "infrequent configuration, filter builders, or creation flows into transient drawers, modals, or popovers."
        ),
        "exemplars": {
            "Stripe Dashboard": {
                "borrow": "Canvas-first metric grid with aligned date ranges and transient drawers for secondary setup",
                "adapt_or_reject": "Avoid charts without a decision or permanent forms competing with summary modules",
            },
            "Refactoring UI": {"borrow": "Use type weight and whitespace for hierarchy", "adapt_or_reject": "Avoid identical emphasis on every tile"},
        },
    },
    "settings_form": {
        "spatial_balance": "Group controls by user intent and keep labels, help, validation and the save state close to the affected fields.",
        "exemplars": {
            "Raycast": {"borrow": "Scannable categories and consistent control alignment", "adapt_or_reject": "Avoid dense shortcut rows for infrequent settings"},
            "Apple HIG": {"borrow": "Familiar controls for persistent preferences", "adapt_or_reject": "Avoid switches for one-time operations"},
        },
    },
}


def validate_design_preferences(values, prefix=""):
    if "design_profile" in values and values["design_profile"] not in DESIGN_PHILOSOPHY_PROFILES:
        raise DeliveryError("INPUT_INVALID", "Use a supported design_profile",
                            details={"field_path": f"{prefix}/design_profile"})
    if "design_guidance" in values and (not isinstance(values["design_guidance"], str)
                                       or not values["design_guidance"].strip()):
        raise DeliveryError("INPUT_INVALID", "design_guidance must be a non-blank string",
                            details={"field_path": f"{prefix}/design_guidance"})
    return {field: values[field] for field in ("design_profile", "design_guidance") if field in values}


def render_design_catalogue_summary(design_profile: str = "auto", design_guidance: str | None = None) -> str:
    """Render the catalogue for prompts without duplicating its guidance."""
    preferences = {"design_profile": design_profile}
    if design_guidance is not None:
        preferences["design_guidance"] = design_guidance
    validate_design_preferences(preferences)
    lines = [
        f"Design reference catalogue v{DESIGN_CATALOGUE_VERSION} "
        "(use these exemplars and design systems to inspire creative, requirement-grounded solutions "
        "tailored to the user's domain and workflow rather than mechanically copying fixed templates)"
    ]
    for archetype in LAYOUT_ARCHETYPES:
        entry = DESIGN_REFERENCE_CATALOGUE[archetype]
        lines.append(f"- {archetype} — {entry['spatial_balance']}")
        for name, exemplar in entry["exemplars"].items():
            lines.append(f"  {name} — Borrow: {exemplar['borrow']}. Adapt/Reject: {exemplar['adapt_or_reject']}.")
    lines.append(
        "HCI design philosophies (proactively draw on established HCI laws and mature design literature — "
        "Apple HIG, Material 3, Norman, Nielsen, Tufte, Refactoring UI — for superior browsing and interaction ergonomics):"
    )
    for principle in HCI_DESIGN_PHILOSOPHIES.values():
        lines.append(f"- {principle}")
    guidance = DESIGN_PHILOSOPHY_GUIDANCE[design_profile] if design_guidance is None else design_guidance
    if guidance:
        lines.extend((f"Design philosophy v{DESIGN_PHILOSOPHY_VERSION} ({design_profile})", guidance))
    return "\n".join(lines)
