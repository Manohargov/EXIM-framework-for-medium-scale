"""Colour themes for the console.

The app's voice is a clean enterprise dashboard: light neutral surfaces, a
single restrained accent and sans-serif type. This module keeps that grammar
and swaps the paint — six palettes, each with four distinct hues plus the
neutral surfaces. The variables are consumed by the base stylesheet in
``app.py``.

Every theme is a flat mapping of CSS custom properties, so switching is one
``<style>`` block: no widget rebuild, no rerun of the domain system, and the
poster renderer keeps its own branded palette (a shared image is the shop's
identity, not the operator's console skin).

Contrast is a test, not a hope: ``tests/test_theme.py`` measures body text and
muted text against each background.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_THEME = "obsidian"
DEFAULT_CONTRAST = "soft"
CONTRASTS: dict[str, str] = {"soft": "Soft", "crisp": "Crisp"}

# Three skins keep the frosted-glass treatment; the rest are flat/normal.
# The split is a look, not a palette change: each theme still carries four hues.
GLASS_THEMES: frozenset[str] = frozenset({"obsidian", "sapphire", "emerald"})


def is_glass(key: str | None) -> bool:
    """Whether a theme uses the frosted-glass material (unknown keys default)."""
    return (key or "").strip().lower() in GLASS_THEMES


@dataclass(frozen=True)
class Theme:
    """One palette, expressed as the CSS variables the base stylesheet reads."""

    key: str
    label: str
    blurb: str
    ink: str            # page background
    surface: str        # cards, forms, image frames
    panel: str          # sidebar, fixed chrome
    field: str          # inputs and selects
    glow: str           # top-of-page radial highlight
    ivory: str          # primary text
    muted: str          # secondary text
    dim: str            # tertiary text
    faint: str          # labels, hints
    soft: str           # quiet body copy
    gold: str           # accent
    gold_bright: str    # accent hover
    gold_rgb: str       # accent as "r,g,b" for alpha variants
    on_accent: str      # text drawn on the accent
    accent_2: str       # second hue, used alongside the accent
    accent_3: str       # third hue
    accent_4: str       # fourth hue
    line: str           # hairlines
    tint_soft: str      # faint surface wash
    tint_mid: str
    tint_strong: str

    @property
    def style_label(self) -> str:
        """Short picker hint for the material used by this skin."""
        return "Glass" if self.key in GLASS_THEMES else "Flat"

    def variables(self) -> str:
        """The ``:root`` block, one variable per line for readability."""
        names = (
            ("ink", "ink"), ("surface", "surface"), ("panel", "panel"), ("field", "field"),
            ("glow", "glow"), ("ivory", "ivory"), ("muted", "muted"), ("dim", "dim"),
            ("faint", "faint"), ("soft", "soft"), ("gold", "gold"),
            ("gold-bright", "gold_bright"), ("gold-rgb", "gold_rgb"),
            ("accent-2", "accent_2"), ("accent-3", "accent_3"),
            ("accent-4", "accent_4"),
            ("on-accent", "on_accent"), ("line", "line"), ("tint-soft", "tint_soft"),
            ("tint-mid", "tint_mid"), ("tint-strong", "tint_strong"),
        )
        body = "".join(
            f"        --msm-{css_name}:{getattr(self, attr)};\n" for css_name, attr in names
        )
        if self.key in GLASS_THEMES:
            body += (
                "        --msm-app-bg:\n"
                "          radial-gradient(760px 540px at 4% -8%,\n"
                "            color-mix(in srgb, var(--msm-accent-2) 9%, transparent), transparent 64%),\n"
                "          radial-gradient(880px 640px at 106% 4%,\n"
                "            color-mix(in srgb, var(--msm-accent-4) 8%, transparent), transparent 66%),\n"
                "          radial-gradient(720px 560px at 52% 114%,\n"
                "            color-mix(in srgb, var(--msm-accent-3) 7%, transparent), transparent 68%),\n"
                "          radial-gradient(1100px 520px at 12% -12%, var(--msm-glow) 0%, var(--msm-ink) 58%)\n"
                "          fixed, var(--msm-ink);\n"
                "        --msm-glass:color-mix(in srgb, var(--msm-surface) 88%, transparent);\n"
                "        --msm-glass-strong:color-mix(in srgb, var(--msm-surface) 96%, transparent);\n"
                "        --msm-glass-soft:color-mix(in srgb, var(--msm-ivory) 3%, transparent);\n"
                "        --msm-glass-hi:color-mix(in srgb, var(--msm-ivory) 5%, transparent);\n"
                "        --msm-glass-border:color-mix(in srgb, var(--msm-ivory) 10%, transparent);\n"
                "        --msm-blur:blur(12px);\n"
                "        --msm-blur-strong:blur(16px);\n"
                "        --msm-blur-mid:blur(8px);\n"
                "        --msm-blur-soft:blur(6px);\n"
                "        --msm-blur-hair:blur(4px);\n"
                "        --msm-shadow:0 6px 20px rgba(15,23,42,.08);\n"
            )
        else:
            body += (
                "        --msm-app-bg:var(--msm-ink);\n"
                "        --msm-glass:var(--msm-surface);\n"
                "        --msm-glass-strong:var(--msm-panel);\n"
                "        --msm-glass-soft:var(--msm-surface);\n"
                "        --msm-glass-hi:transparent;\n"
                "        --msm-glass-border:var(--msm-line);\n"
                "        --msm-blur:none;\n"
                "        --msm-blur-strong:none;\n"
                "        --msm-blur-mid:none;\n"
                "        --msm-blur-soft:none;\n"
                "        --msm-blur-hair:none;\n"
                "        --msm-shadow:0 1px 3px rgba(15,23,42,.07);\n"
            )
        return "      :root {\n" + body + "      }\n"

    def accents(self) -> tuple[str, str, str, str]:
        """The four hues that make this theme multi-colour, in display order."""
        return (self.gold, self.accent_2, self.accent_3, self.accent_4)

    def css(self) -> str:
        """Ready-to-inject ``<style>`` block for this theme."""
        return (
            "<style>\n"
            + self.variables()
            + """      [data-testid="stAppViewContainer"] {
        background: var(--msm-app-bg);
        background-attachment: fixed;
        color: var(--msm-ivory);
      }
      [data-testid="stSidebar"] {background: var(--msm-panel);}
      [data-baseweb="select"] > div, [data-baseweb="input"] > div,
      [data-testid="stNumberInput"] [data-baseweb="input"],
      [data-testid="stTextArea"] textarea, [data-testid="stTextInput"] input,
      [data-testid="stFileUploaderDropzone"] {
        background: var(--msm-field) !important;
        border-color: var(--msm-line) !important;
      }
      [data-testid="stTextInput"] input, [data-testid="stNumberInput"] input,
      [data-testid="stTextArea"] textarea, [data-baseweb="select"] div,
      [data-baseweb="select"] svg, [data-testid="stWidgetLabel"] p {
        color: var(--msm-ivory) !important;
      }
      [data-baseweb="menu"] {background: var(--msm-surface) !important;}
      [data-baseweb="menu"] li {color: var(--msm-ivory) !important;}
      [data-baseweb="tag"] {
        background: rgba(var(--msm-gold-rgb), .18) !important;
        color: var(--msm-ivory) !important;
      }
      [data-testid="stExpander"] summary, [data-testid="stExpander"] p {
        color: var(--msm-ivory);
      }
    </style>
"""
        )


# Light enterprise palettes. The neutral surfaces are shared; each skin swaps a
# restrained accent and a barely-there page tint, so switching themes never
# changes the density or rhythm of the console.
THEMES: dict[str, Theme] = {
    "obsidian": Theme(
        key="obsidian",
        label="Slate & Blue",
        blurb="Clean slate canvas, confident blue accent.",
        ink="#f6f8fb", surface="#ffffff", panel="#ffffff", field="#ffffff",
        glow="#eef2ff", ivory="#0f172a", muted="#475569", dim="#64748b",
        faint="#6b7688", soft="#334155", gold="#1e40af", gold_bright="#2563eb",
        gold_rgb="30,64,175", on_accent="#ffffff",
        accent_2="#0f766e", accent_3="#b45309", accent_4="#6d28d9",
        line="rgba(15,23,42,.10)", tint_soft="rgba(15,23,42,.02)",
        tint_mid="rgba(15,23,42,.035)", tint_strong="rgba(15,23,42,.05)",
    ),
    "sapphire": Theme(
        key="sapphire",
        label="Sapphire Blue",
        blurb="Cool neutral canvas with an indigo accent.",
        ink="#f6f8fb", surface="#ffffff", panel="#ffffff", field="#ffffff",
        glow="#eef4ff", ivory="#0f172a", muted="#475569", dim="#64748b",
        faint="#6b7688", soft="#334155", gold="#1e3a8a", gold_bright="#2563eb",
        gold_rgb="30,58,138", on_accent="#ffffff",
        accent_2="#0369a1", accent_3="#7c3aed", accent_4="#b45309",
        line="rgba(15,23,42,.10)", tint_soft="rgba(15,23,42,.02)",
        tint_mid="rgba(15,23,42,.035)", tint_strong="rgba(15,23,42,.05)",
    ),
    "emerald": Theme(
        key="emerald",
        label="Emerald Ledger",
        blurb="Neutral canvas with a deep green accent.",
        ink="#f6f8fb", surface="#ffffff", panel="#ffffff", field="#ffffff",
        glow="#ecfdf5", ivory="#0f172a", muted="#475569", dim="#64748b",
        faint="#6b7688", soft="#334155", gold="#065f46", gold_bright="#047857",
        gold_rgb="6,95,70", on_accent="#ffffff",
        accent_2="#1d4ed8", accent_3="#b45309", accent_4="#6d28d9",
        line="rgba(15,23,42,.10)", tint_soft="rgba(15,23,42,.02)",
        tint_mid="rgba(15,23,42,.035)", tint_strong="rgba(15,23,42,.05)",
    ),
    "terracotta": Theme(
        key="terracotta",
        label="Terracotta Atelier",
        blurb="Warm neutral canvas, burnt-orange accent.",
        ink="#f8f7f5", surface="#ffffff", panel="#ffffff", field="#ffffff",
        glow="#fff7ed", ivory="#1c1917", muted="#57534e", dim="#78716c",
        faint="#7c756e", soft="#44403c", gold="#9a3412", gold_bright="#c2410c",
        gold_rgb="154,52,18", on_accent="#ffffff",
        accent_2="#0f766e", accent_3="#1e40af", accent_4="#7c3aed",
        line="rgba(28,25,23,.10)", tint_soft="rgba(28,25,23,.02)",
        tint_mid="rgba(28,25,23,.035)", tint_strong="rgba(28,25,23,.05)",
    ),
    "rose": Theme(
        key="rose",
        label="Rose Quartz",
        blurb="Neutral canvas with a raspberry accent.",
        ink="#faf7f9", surface="#ffffff", panel="#ffffff", field="#ffffff",
        glow="#fff1f5", ivory="#1c1917", muted="#57534e", dim="#78716c",
        faint="#7c756e", soft="#44403c", gold="#9d174d", gold_bright="#be185d",
        gold_rgb="157,23,77", on_accent="#ffffff",
        accent_2="#6d28d9", accent_3="#0f766e", accent_4="#b45309",
        line="rgba(28,25,23,.10)", tint_soft="rgba(28,25,23,.02)",
        tint_mid="rgba(28,25,23,.035)", tint_strong="rgba(28,25,23,.05)",
    ),
    "graphite": Theme(
        key="graphite",
        label="Graphite & Silver",
        blurb="Neutral canvas with a quiet slate accent.",
        ink="#f7f8fa", surface="#ffffff", panel="#ffffff", field="#ffffff",
        glow="#f1f5f9", ivory="#0f172a", muted="#475569", dim="#64748b",
        faint="#6b7688", soft="#334155", gold="#334155", gold_bright="#475569",
        gold_rgb="51,65,85", on_accent="#ffffff",
        accent_2="#1e40af", accent_3="#0f766e", accent_4="#b45309",
        line="rgba(15,23,42,.10)", tint_soft="rgba(15,23,42,.02)",
        tint_mid="rgba(15,23,42,.035)", tint_strong="rgba(15,23,42,.05)",
    ),
}


def names() -> tuple[str, ...]:
    """Theme keys in display order."""
    return tuple(THEMES)


def labels() -> dict[str, str]:
    return {key: theme.label for key, theme in THEMES.items()}


def get(key: str | None) -> Theme:
    """Theme by key, falling back to the default for unknown or empty input."""
    return THEMES.get((key or "").strip().lower(), THEMES[DEFAULT_THEME])


def css(key: str | None) -> str:
    """CSS for one theme (unknown keys resolve to the default)."""
    return get(key).css()


def contrasts() -> dict[str, str]:
    """The two contrast levels offered by the picker."""
    return dict(CONTRASTS)


def get_contrast(level: str | None) -> str:
    """Contrast key, falling back to the soft/medium default."""
    value = (level or "").strip().lower()
    return value if value in CONTRASTS else DEFAULT_CONTRAST


def contrast_css(key: str | None, level: str | None) -> str:
    """Extra overrides for the crisp level; soft is the theme's own tuning."""
    if get_contrast(level) != "crisp":
        return ""
    palette = get(key)

    def lift(colour: str) -> str:
        return f"color-mix(in srgb, {colour} 52%, {palette.ivory})"

    return (
        "<style>\n      :root {\n"
        f"        --msm-muted:{lift(palette.muted)};\n"
        f"        --msm-dim:{lift(palette.dim)};\n"
        f"        --msm-faint:{lift(palette.faint)};\n"
        f"        --msm-line:color-mix(in srgb, {palette.ivory} 26%, transparent);\n"
        f"        --msm-tint-soft:color-mix(in srgb, {palette.ivory} 6%, transparent);\n"
        f"        --msm-tint-mid:color-mix(in srgb, {palette.ivory} 9%, transparent);\n"
        f"        --msm-tint-strong:color-mix(in srgb, {palette.ivory} 12%, transparent);\n"
        "      }\n</style>\n"
    )


def swatch(key: str) -> str:
    """Four accent dots, the visual signature of a multi-colour theme."""
    return "".join(
        f"<span class='msm-swatch' style='background:{colour};"
        f"border-color:{colour}'></span>"
        for colour in get(key).accents()
    )


__all__ = [
    "CONTRASTS",
    "DEFAULT_CONTRAST",
    "DEFAULT_THEME",
    "GLASS_THEMES",
    "THEMES",
    "Theme",
    "contrast_css",
    "contrasts",
    "css",
    "get",
    "get_contrast",
    "is_glass",
    "labels",
    "names",
    "swatch",
]
