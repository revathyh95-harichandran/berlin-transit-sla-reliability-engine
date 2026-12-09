"""Build the charts and the executive PowerPoint deck from reports/summary_metrics.json.

What this script does (plain English):
  It is a print shop. The numbers arrive as one small JSON file from the export step, and
  this script draws five charts and lays out an 11-slide deck. It never talks to Snowflake,
  so it runs offline on any laptop and can be re-run as often as needed.

Design choices:
  * Every number on a slide or chart comes from the JSON. Nothing is typed in by hand.
  * Colours come from the Okabe-Ito palette, which stays readable for people with
    red-green colour blindness (the common kind).
  * Days with thin or partial collector coverage are hatched and labelled, so nobody
    mistakes a half-collected day for a full one.

How to run it (PowerShell, from the project folder):
  .venv\\Scripts\\python.exe reports\\build_report.py
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import textwrap
from datetime import date, datetime
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # draw to files only, no windows pop up

import matplotlib.image as mpimg  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.util import Inches, Pt  # noqa: E402

REPORTS_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT = REPORTS_DIR / "summary_metrics.json"
DEFAULT_CHARTS_DIR = REPORTS_DIR / "charts"
DEFAULT_DECK = REPORTS_DIR / "executive_briefing.pptx"

# Okabe-Ito colour-blind-safe palette.
COLOUR_HIGH = "#0072B2"      # blue: high-confidence days, on-time share
COLOUR_BREACH = "#D55E00"    # vermillion: late departures
COLOUR_PARTIAL = "#D6E9F5"   # pale blue: partial coverage (hatched)
COLOUR_THIN = "#E0E0E0"      # pale grey: thin coverage (hatched)
COLOUR_WEEKEND = "#E69F00"   # orange: weekend or holiday
COLOUR_NEUTRAL = "#7F7F7F"   # grey: unknown or secondary information
COLOUR_TEXT = "#1F2A44"     # dark navy for titles on slides

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

REQUIRED_KEYS = (
    "metadata",
    "high_confidence_totals",
    "daily",
    "by_hour",
    "peak_vs_off_peak",
    "top_lines",
    "by_mode",
    "by_bezirk",
    "by_weather",
)


class ReportInputError(Exception):
    """A clear, user-facing problem with the input file."""


# -----------------------------------------------------------------------------
# Loading and small formatting helpers
# -----------------------------------------------------------------------------
def load_metrics(path: Path) -> dict[str, Any]:
    """Read the summary JSON and check that every section is present."""
    if not path.exists():
        raise ReportInputError(
            f"Input file not found: {path}. Run reports/export_summary.py first, or pass --input."
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = [key for key in REQUIRED_KEYS if key not in data]
    if missing:
        raise ReportInputError(f"The input file is missing these sections: {missing}")
    if not data["daily"]:
        raise ReportInputError("The input file has no daily rows, so there is nothing to chart.")
    return data


def day_label(iso_day: str) -> str:
    """'2026-12-03' -> '3 Dec'. Written by hand so the output does not depend on the computer's language settings."""
    value = date.fromisoformat(iso_day)
    return f"{value.day} {MONTHS[value.month - 1]}"


def window_label(start_iso: str, end_iso: str) -> str:
    """Make a short window label, for example '3 to 5 Dec' or '28 Nov to 1 Dec'."""
    start = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    if start.month == end.month:
        return f"{start.day} to {end.day} {MONTHS[end.month - 1]}"
    return f"{start.day} {MONTHS[start.month - 1]} to {end.day} {MONTHS[end.month - 1]}"


def pct(value: float | None, digits: int = 1) -> str:
    """Format a percentage for text, for example 7.5 -> '7.5 %'. Missing values become 'n/a'."""
    if value is None:
        return "n/a"
    return f"{value:.{digits}f} %"


def count(value: int | None) -> str:
    """Format a whole number with thousands separators, for example 12345 -> '12,345'."""
    if value is None:
        return "n/a"
    return f"{value:,}"


def style_for_confidence(confidence: str) -> dict[str, Any]:
    """Pick the bar style for one day, based on its confidence label."""
    if confidence == "high":
        return {"face": COLOUR_HIGH, "edge": COLOUR_HIGH, "hatch": None}
    if confidence == "thin":
        return {"face": COLOUR_THIN, "edge": COLOUR_NEUTRAL, "hatch": "xx"}
    return {"face": COLOUR_PARTIAL, "edge": COLOUR_HIGH, "hatch": "//"}


def confidence_legend() -> list[Patch]:
    """The legend that explains the three confidence styles."""
    return [
        Patch(facecolor=COLOUR_HIGH, edgecolor=COLOUR_HIGH, label="High confidence (core window)"),
        Patch(facecolor=COLOUR_PARTIAL, edgecolor=COLOUR_HIGH, hatch="//", label="Partial coverage"),
        Patch(facecolor=COLOUR_THIN, edgecolor=COLOUR_NEUTRAL, hatch="xx", label="Thin coverage (below 30 %)"),
    ]


def add_headline(fig: plt.Figure, headline: str, subtitle: str = "") -> float:
    """Write the finding as a wrapped headline (and an optional grey subtitle) above the chart.

    The headline is wrapped so long sentences never run off the edge of the picture.
    Returns the fraction of the picture height that the headline area uses, so the
    chart itself can be laid out below it.
    """
    lines = textwrap.wrap(headline, width=95)
    fig.text(0.01, 0.985, "\n".join(lines), ha="left", va="top", fontsize=13,
             fontweight="bold", color=COLOUR_TEXT)
    used = 0.035 * len(lines) + 0.03
    if subtitle:
        subtitle_lines = textwrap.wrap(subtitle, width=150)
        fig.text(0.01, 0.985 - used, "\n".join(subtitle_lines), ha="left", va="top",
                 fontsize=9.5, color=COLOUR_NEUTRAL)
        used += 0.035 * len(subtitle_lines) + 0.02
    return 1.0 - used - 0.01


def save_figure(fig: plt.Figure, path: Path, top: float | None = None) -> Path:
    """Save one chart as PNG and free the memory again.

    'top' leaves room for a headline written with add_headline. Without it the whole
    figure is used.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout(rect=(0, 0, 1, top) if top is not None else None)
    fig.savefig(path, dpi=150, facecolor="white")
    plt.close(fig)
    return path


# -----------------------------------------------------------------------------
# Charts (matplotlib, one PNG each)
# -----------------------------------------------------------------------------
def chart_on_time_by_day(metrics: dict[str, Any], path: Path) -> Path:
    """Chart (a): on-time share per day (top) and collector slot coverage per day (bottom)."""
    days = metrics["daily"]
    totals = metrics["high_confidence_totals"]
    window = window_label(metrics["metadata"]["high_confidence_window"]["start"],
                          metrics["metadata"]["high_confidence_window"]["end"])

    fig, (ax_top, ax_bottom) = plt.subplots(
        2, 1, figsize=(12, 8.5), sharex=True, gridspec_kw={"height_ratios": [3, 1.6]}
    )
    for index, day in enumerate(days):
        style = style_for_confidence(day["confidence"])
        on_time = day["on_time_pct"] or 0.0
        ax_top.bar(index, on_time, color=style["face"], edgecolor=style["edge"], hatch=style["hatch"], linewidth=0.8)
        ax_top.text(index, min(on_time + 1.5, 103), pct(day["on_time_pct"]) if day["on_time_pct"] is not None
                    else "no live data", ha="center", va="bottom", fontsize=8)

        coverage = day["slot_coverage_pct"] or 0.0
        ax_bottom.bar(index, coverage, color=style["face"], edgecolor=style["edge"], hatch=style["hatch"], linewidth=0.8)
        ax_bottom.text(index, coverage + 2, pct(day["slot_coverage_pct"], 0), ha="center", va="bottom", fontsize=8)

    # Tick labels are turned at an angle so that each one can carry its coverage status in full.
    labels = []
    for day in days:
        if day.get("is_partial_day"):
            # The day was still running at export time, so its coverage is measured against the slots so far.
            labels.append(f"{day_label(day['date'])} - in progress")
        elif day["confidence"] == "partial":
            labels.append(f"{day_label(day['date'])} - partial coverage")
        elif day["confidence"] == "thin":
            labels.append(f"{day_label(day['date'])} - thin coverage")
        else:
            labels.append(day_label(day["date"]))
    ax_bottom.set_xticks(range(len(days)))
    ax_bottom.set_xticklabels(labels, fontsize=8, rotation=35, ha="right")

    ax_top.set_ylim(0, 110)
    ax_top.set_ylabel("On-time share of rated departures (%)")
    ax_top.grid(axis="y", alpha=0.3)
    ax_top.spines[["top", "right"]].set_visible(False)
    ax_top.legend(handles=confidence_legend(), loc="upper right", fontsize=8, frameon=False, ncol=3)

    ax_bottom.set_ylim(0, 115)
    ax_bottom.set_ylabel("Slot coverage (%)")
    ax_bottom.grid(axis="y", alpha=0.3)
    ax_bottom.spines[["top", "right"]].set_visible(False)
    ax_bottom.set_xlabel("Berlin date (a 'slot' is one 15-minute window that the collector answered)")

    top = add_headline(
        fig,
        f"On-time share was {pct(totals['on_time_pct'])} on the high-confidence days ({window}); "
        "hatched days had partial or thin collector coverage",
    )
    return save_figure(fig, path, top=top)


def chart_top_lines(metrics: dict[str, Any], path: Path) -> Path:
    """Chart (b): the 15 lines with the highest breach rate, with a minimum sample size."""
    lines = metrics["top_lines"]
    rules = metrics["metadata"]["line_ranking"]
    window = window_label(metrics["metadata"]["high_confidence_window"]["start"],
                          metrics["metadata"]["high_confidence_window"]["end"])

    fig, ax = plt.subplots(figsize=(11, 7))
    if lines:
        # Reverse so that rank 1 sits at the top of the chart.
        ordered = list(reversed(lines))
        labels = [f"{line['line_name']} ({line['mode_label']})" for line in ordered]
        rates = [line["breach_rate_pct"] for line in ordered]
        bars = ax.barh(range(len(ordered)), rates, color=COLOUR_BREACH)
        for bar, line in zip(bars, ordered):
            ax.text(bar.get_width() + 0.4, bar.get_y() + bar.get_height() / 2,
                    f"{pct(line['breach_rate_pct'])}  (n = {count(line['rated_departures'])} rated)",
                    va="center", fontsize=9)
        ax.set_yticks(range(len(ordered)))
        ax.set_yticklabels(labels, fontsize=9)
        ax.set_xlim(0, max(rates) * 1.45 if max(rates) > 0 else 10)
        top = lines[0]
        headline = (f"Line {top['line_name']} ({top['mode_label']}) breached the 5-minute SLA most often: "
                    f"{pct(top['breach_rate_pct'])} of rated departures")
    else:
        headline = "No line reached the minimum sample size in the high-confidence window"

    ax.set_xlabel("SLA breach rate (% of rated departures more than 5 minutes late)")
    ax.grid(axis="x", alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)
    top = add_headline(
        fig, headline,
        f"Top {rules['top_n']} lines by breach rate, {window}. Only lines with at least "
        f"{count(rules['min_rated_departures'])} rated departures are ranked.",
    )
    return save_figure(fig, path, top=top)


def chart_by_hour(metrics: dict[str, Any], path: Path) -> Path:
    """Chart (c): breach rate by hour of day, weekday versus weekend, with peak hours marked."""
    hours = range(24)
    days_by_type = metrics["metadata"]["high_confidence_days_by_day_type"]
    series_specs = [
        ("weekday", "Weekday", COLOUR_HIGH, "-"),
        ("weekend_or_holiday", "Weekend or holiday", COLOUR_WEEKEND, "--"),
    ]

    fig, ax = plt.subplots(figsize=(11, 6.5))
    peak_summary: dict[str, tuple[int, float]] = {}
    for day_type, label, colour, linestyle in series_specs:
        entries = {row["hour_of_day"]: row for row in metrics["by_hour"] if row["day_type"] == day_type}
        rates = [entries[h]["breach_rate_pct"] if h in entries and entries[h]["breach_rate_pct"] is not None
                 else math.nan for h in hours]
        days_in_window = days_by_type.get(day_type, 0)
        ax.plot(list(hours), rates, color=colour, linestyle=linestyle, linewidth=2,
                label=f"{label} ({days_in_window} day{'s' if days_in_window != 1 else ''} in window)")
        for h in hours:
            entry = entries.get(h)
            if entry is None or entry["breach_rate_pct"] is None:
                continue
            if entry["is_peak_hour"]:
                ax.scatter(h, entry["breach_rate_pct"], s=70, color=colour, zorder=3)
            else:
                ax.scatter(h, entry["breach_rate_pct"], s=30, facecolor="white", edgecolor=colour, zorder=3)
        valid = [(h, entries[h]["breach_rate_pct"]) for h in hours
                 if h in entries and entries[h]["breach_rate_pct"] is not None]
        if valid:
            peak_hour, peak_rate = max(valid, key=lambda item: item[1])
            peak_summary[day_type] = (peak_hour, peak_rate)

    weekday_peak = {row["is_peak_hour"]: row for row in metrics["peak_vs_off_peak"] if row["day_type"] == "weekday"}
    peak_line = ""
    if True in weekday_peak and False in weekday_peak:
        peak_line = (f"Weekday peak hours: {pct(weekday_peak[True]['breach_rate_pct'])} breach rate, "
                     f"off-peak hours: {pct(weekday_peak[False]['breach_rate_pct'])}.")

    if "weekday" in peak_summary:
        hour, rate = peak_summary["weekday"]
        headline = f"Weekday breach rate is highest at {hour:02d}:00 ({pct(rate)})"
    else:
        headline = "Breach rate by hour of day"

    ax.set_xticks(range(0, 24, 2))
    ax.set_xticklabels([f"{h:02d}" for h in range(0, 24, 2)])
    ax.set_xlabel("Hour of day (Berlin time)")
    ax.set_ylabel("SLA breach rate (%)")
    ax.set_ylim(bottom=0)
    ax.grid(alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(loc="upper left", fontsize=9, frameon=False)
    top = add_headline(
        fig, headline,
        "Filled marker = peak hour, meaning one of the busiest 25 % of hours by scheduled departures for that "
        f"day type (busy is not the same as late). {peak_line}",
    )
    return save_figure(fig, path, top=top)


def chart_by_bezirk(metrics: dict[str, Any], path: Path) -> Path:
    """Chart (d): breach rate per Berlin district (Bezirk), highest first."""
    rows = [row for row in metrics["by_bezirk"] if row["breach_rate_pct"] is not None]
    rows.sort(key=lambda row: row["breach_rate_pct"], reverse=True)
    window = window_label(metrics["metadata"]["high_confidence_window"]["start"],
                          metrics["metadata"]["high_confidence_window"]["end"])

    fig, ax = plt.subplots(figsize=(11, 7))
    ordered = list(reversed(rows))
    colours = [COLOUR_NEUTRAL if row["bezirk_name"] == "Unknown" else COLOUR_BREACH for row in ordered]
    bars = ax.barh(range(len(ordered)), [row["breach_rate_pct"] for row in ordered], color=colours)
    for bar, row in zip(bars, ordered):
        ax.text(bar.get_width() + 0.15, bar.get_y() + bar.get_height() / 2,
                f"{pct(row['breach_rate_pct'])}  (n = {count(row['rated_departures'])} rated)",
                va="center", fontsize=9)
    ax.set_yticks(range(len(ordered)))
    ax.set_yticklabels([row["bezirk_name"] for row in ordered], fontsize=9)
    if rows:
        top_rate = max(row["breach_rate_pct"] for row in rows)
        ax.set_xlim(0, top_rate * 1.45 if top_rate > 0 else 10)
        headline = (f"{rows[0]['bezirk_name']} has the highest breach rate ({pct(rows[0]['breach_rate_pct'])}); "
                    f"{rows[-1]['bezirk_name']} the lowest ({pct(rows[-1]['breach_rate_pct'])})")
    else:
        headline = "No district has rated departures in the high-confidence window"
    ax.set_xlabel("SLA breach rate (%)")
    ax.grid(axis="x", alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)
    grey_note = " Grey = stop outside every district outline." if any(
        row["bezirk_name"] == "Unknown" for row in rows) else ""
    top = add_headline(fig, headline, f"Breach rate by district of the stop, {window}.{grey_note}")
    return save_figure(fig, path, top=top)


def chart_weather(metrics: dict[str, Any], path: Path) -> Path:
    """Chart (e): breach rate by weather condition, always labelled low confidence."""
    rows = metrics["by_weather"]
    labels = [row["weather_condition"].capitalize() for row in rows]
    rates = [row["breach_rate_pct"] or 0.0 for row in rows]

    fig, ax = plt.subplots(figsize=(11, 6.5))
    bars = ax.bar(range(len(rows)), rates, color=COLOUR_PARTIAL, edgecolor=COLOUR_NEUTRAL, hatch="//")
    for bar, row in zip(bars, rows):
        note = pct(row["breach_rate_pct"]) if row["breach_rate_pct"] is not None else "no rated departures"
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.5,
                f"{note}\nn = {count(row['scheduled_departures'])} departures\n"
                f"({pct(row['share_of_scheduled_pct'], 1)} of all)", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(range(len(rows)))
    ax.set_xticklabels(labels)
    clear = next((row for row in rows if row["weather_condition"] == "clear"), None)
    clear_share = clear["share_of_scheduled_pct"] if clear else None
    if clear_share is not None and clear_share >= 99.95:
        headline = ("Weather is low confidence: every departure in the window fell in a clear hour, "
                    "so rain and snow cannot be compared at all")
    elif clear_share is not None:
        headline = (f"Weather is low confidence: {pct(clear_share, 0)} of departures happened in clear hours, "
                    "so rain and snow cannot be compared reliably")
    else:
        headline = "Weather is low confidence: too few rain or snow hours to compare reliably"
    ax.text(0.99, 0.95, "LOW CONFIDENCE", transform=ax.transAxes, ha="right", va="top", fontsize=11,
            fontweight="bold", color=COLOUR_BREACH,
            bbox={"boxstyle": "round,pad=0.4", "facecolor": "white", "edgecolor": COLOUR_BREACH})
    ax.set_ylabel("SLA breach rate (%)")
    ax.set_ylim(0, max(rates + [5.0]) * 1.6)
    ax.grid(axis="y", alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)
    top = add_headline(fig, headline, "Each bar: breach rate for hours with that weather. Counts are printed on the bars "
                                      "so thin groups are visible.")
    return save_figure(fig, path, top=top)


def build_charts(metrics: dict[str, Any], charts_dir: Path) -> dict[str, Path]:
    """Create all five charts with fixed file names."""
    return {
        "on_time_by_day": chart_on_time_by_day(metrics, charts_dir / "01_on_time_and_coverage_by_day.png"),
        "top_lines": chart_top_lines(metrics, charts_dir / "02_top_lines_breach_rate.png"),
        "by_hour": chart_by_hour(metrics, charts_dir / "03_breach_rate_by_hour_weekday_weekend.png"),
        "by_bezirk": chart_by_bezirk(metrics, charts_dir / "04_breach_rate_by_bezirk.png"),
        "by_weather": chart_weather(metrics, charts_dir / "05_weather_breach_rate_low_confidence.png"),
    }


# -----------------------------------------------------------------------------
# PowerPoint deck (python-pptx, 16:9)
# -----------------------------------------------------------------------------
def rgb(hex_colour: str) -> RGBColor:
    """Turn '#1F2A44' into a colour object python-pptx understands."""
    hex_colour = hex_colour.lstrip("#")
    return RGBColor(int(hex_colour[0:2], 16), int(hex_colour[2:4], 16), int(hex_colour[4:6], 16))


def add_text(slide, text: str, left, top, width, height, size: int = 18, bold: bool = False,
             colour: str = COLOUR_TEXT, align=PP_ALIGN.LEFT):
    """Add a text box with one or more lines."""
    box = slide.shapes.add_textbox(left, top, width, height)
    frame = box.text_frame
    frame.word_wrap = True
    for index, line in enumerate(text.split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = line
        paragraph.alignment = align
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = rgb(colour)
    return box


def add_bullets(slide, bullets: list[str], left, top, width, height, size: int = 18):
    """Add a bulleted text box. Each bullet is one short plain-English sentence."""
    box = slide.shapes.add_textbox(left, top, width, height)
    frame = box.text_frame
    frame.word_wrap = True
    bullets = [item for item in bullets if item]  # skip blank items, so no empty bullet appears
    for index, item in enumerate(bullets):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = f"•  {item}"
        paragraph.font.size = Pt(size)
        paragraph.font.color.rgb = rgb(COLOUR_TEXT)
        paragraph.space_after = Pt(10)
    return box


def new_slide(prs: Presentation, title: str, notes: str):
    """Create a blank slide with a title and speaker notes."""
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_text(slide, title, Inches(0.6), Inches(0.35), Inches(12.1), Inches(0.9), size=28, bold=True)
    slide.notes_slide.notes_text_frame.text = notes
    return slide


def add_footer(slide, text: str) -> None:
    """Small grey source line at the bottom of a slide."""
    add_text(slide, text, Inches(0.6), Inches(6.95), Inches(12.1), Inches(0.4), size=10, colour=COLOUR_NEUTRAL)


def add_table(slide, header: list[str], rows: list[list[str]], left, top, width, col_widths: list[float]):
    """Add a simple table with a header row."""
    shape = slide.shapes.add_table(len(rows) + 1, len(header), left, top, width, Inches(0.4) * (len(rows) + 1))
    table = shape.table
    for col_index, col_width in enumerate(col_widths):
        table.columns[col_index].width = Inches(col_width)
    for col_index, text in enumerate(header):
        cell = table.cell(0, col_index)
        cell.text = text
        cell.text_frame.paragraphs[0].font.bold = True
        cell.text_frame.paragraphs[0].font.size = Pt(14)
    for row_index, values in enumerate(rows, start=1):
        for col_index, text in enumerate(values):
            cell = table.cell(row_index, col_index)
            cell.text = text
            cell.text_frame.paragraphs[0].font.size = Pt(13)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    return shape


def add_chart_slide(prs: Presentation, title: str, notes: str, image: Path, side_bullets: list[str],
                    footer: str):
    """A slide with one chart on the left and three short bullets on the right."""
    slide = new_slide(prs, title, notes)
    # Keep the picture above the footer line (6.95 in). Work out the width from the picture's shape.
    pixel_height, pixel_width = mpimg.imread(str(image)).shape[:2]
    aspect = pixel_width / pixel_height
    width_in = 8.4
    if width_in / aspect > 5.4:
        width_in = 5.4 * aspect
    slide.shapes.add_picture(str(image), Inches(0.5), Inches(1.35), width=Inches(width_in))
    add_bullets(slide, side_bullets, Inches(9.1), Inches(1.5), Inches(3.9), Inches(5.0), size=15)
    add_footer(slide, footer)
    return slide


def add_flow_box(slide, text: str, left: float, top: float, width: float, colour: str) -> None:
    """One box in the architecture flow."""
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(1.1))
    shape.fill.solid()
    shape.fill.fore_color.rgb = rgb(colour)
    shape.line.fill.background()
    frame = shape.text_frame
    frame.word_wrap = True
    frame.text = text
    for paragraph in frame.paragraphs:
        paragraph.alignment = PP_ALIGN.CENTER
        paragraph.font.size = Pt(12)
        paragraph.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        paragraph.font.bold = True


def range_text(values: list[float]) -> str:
    """Describe a list of percentages as one value ('97 %') or a range ('95 to 98 %')."""
    if not values:
        return "n/a"
    low, high = round(min(values)), round(max(values))
    if low == high:
        return f"{low} %"
    return f"{low} to {high} %"


def build_deck(metrics: dict[str, Any], charts: dict[str, Path], deck_path: Path) -> int:
    """Lay out the 11 slides. Returns the number of slides written."""
    meta = metrics["metadata"]
    totals = metrics["high_confidence_totals"]
    daily = metrics["daily"]
    hc_window = window_label(meta["high_confidence_window"]["start"], meta["high_confidence_window"]["end"])
    data_window = window_label(meta["data_window"]["start"], meta["data_window"]["end"])
    source_footer = (f"Source: PROD.MARTS, real data only. Export {meta['export_timestamp_utc']}. "
                     f"High-confidence window = {hc_window} 2026.")

    high_days = [day for day in daily if day["confidence"] == "high"]
    coverage_range = range_text([day["slot_coverage_pct"] for day in high_days if day["slot_coverage_pct"] is not None])
    thin_days = [day for day in daily if day["confidence"] == "thin"]
    thin_range = range_text([day["slot_coverage_pct"] for day in thin_days if day["slot_coverage_pct"] is not None])

    top_lines = metrics["top_lines"]
    bezirke = [row for row in metrics["by_bezirk"] if row["breach_rate_pct"] is not None]
    worst_bezirk = max(bezirke, key=lambda row: row["breach_rate_pct"]) if bezirke else None
    best_bezirk = min(bezirke, key=lambda row: row["breach_rate_pct"]) if bezirke else None
    weather = {row["weather_condition"]: row for row in metrics["by_weather"]}
    clear_share = weather.get("clear", {}).get("share_of_scheduled_pct")

    peak_map = {(row["day_type"], row["is_peak_hour"]): row for row in metrics["peak_vs_off_peak"]}
    weekday_peak = peak_map.get(("weekday", True))
    weekday_off = peak_map.get(("weekday", False))
    weekend_days = meta["high_confidence_days_by_day_type"].get("weekend_or_holiday", 0)

    # The three weekday hours with the highest breach rate, whether or not they are flagged as peak hours.
    weekday_hours = [row for row in metrics["by_hour"]
                     if row["day_type"] == "weekday" and row["breach_rate_pct"] is not None]
    top_weekday_hours = sorted(weekday_hours, key=lambda row: row["breach_rate_pct"], reverse=True)[:3]
    peak_hour_text = ", ".join(f"{row['hour_of_day']:02d}:00" for row in top_weekday_hours) or "n/a"

    no_realtime_pct = (round(100.0 * totals["no_realtime_departures"] / totals["scheduled_departures"], 1)
                       if totals["scheduled_departures"] else None)

    prs = Presentation()
    # Replace the template's default document properties (author, description) with this project's own.
    prs.core_properties.author = "Revathy Harichandran"
    prs.core_properties.last_modified_by = "Revathy Harichandran"
    prs.core_properties.comments = ""
    prs.core_properties.title = "Berlin Transit SLA Reliability - Executive Briefing"
    # Stamp the deck with the export time, so rebuilding from the same JSON gives the same file dates.
    export_time = datetime.strptime(meta["export_timestamp_utc"], "%Y-%m-%dT%H:%M:%SZ")
    prs.core_properties.created = export_time
    prs.core_properties.modified = export_time
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # 1. Title
    slide = new_slide(prs, "", "Opening slide. The title is set in the text box below.")
    add_text(slide, "Berlin Transit SLA Reliability", Inches(0.8), Inches(2.3), Inches(11.5), Inches(1.2),
             size=44, bold=True)
    add_text(slide, "Where, when and why do trains, trams and buses miss the 5-minute promise?",
             Inches(0.8), Inches(3.5), Inches(11.5), Inches(0.8), size=22, colour=COLOUR_HIGH)
    add_text(slide, f"Executive briefing  |  Real departures {data_window} 2026  |  "
             f"Core window {hc_window} 2026",
             Inches(0.8), Inches(4.5), Inches(11.5), Inches(0.6), size=16, colour=COLOUR_NEUTRAL)
    slide.notes_slide.notes_text_frame.text = (
        "This briefing answers three questions: where, when and why departures run late. "
        "It uses only real public timetable and weather data collected in Berlin, and it "
        f"focuses on {hc_window} because collection was most complete on those days."
    )

    # 2. Executive summary
    summary_bullets = [
        f"In the high-confidence window I counted {count(totals['scheduled_departures'])} scheduled departures "
        "across S-Bahn, U-Bahn, tram and bus.",
        f"{pct(totals['on_time_pct'])} of rated departures were on time (no more than 5 minutes late). "
        f"{pct(totals['breach_rate_pct'])} were SLA breaches.",
        f"Cancelled: {pct(totals['cancelled_pct'])}. No live delay value: {pct(no_realtime_pct)}. "
        "Neither counts as a breach.",
        (f"Worst line: {top_lines[0]['line_name']} ({top_lines[0]['mode_label']}) at "
         f"{pct(top_lines[0]['breach_rate_pct'])}." if top_lines else "No line met the minimum sample size."),
        (f"Worst district: {worst_bezirk['bezirk_name']} at {pct(worst_bezirk['breach_rate_pct'])}."
         if worst_bezirk else "No district has enough data."),
        (f"Weekday peak hours breach {pct(weekday_peak['breach_rate_pct'])} versus "
         f"{pct(weekday_off['breach_rate_pct'])} in off-peak hours." if weekday_peak and weekday_off
         else "Peak-hour comparison not available."),
        (f"Weather is low confidence: {pct(clear_share, 0)} of departures happened in clear hours, so I cannot yet "
         "say how rain or snow change delays." if clear_share is not None else
         "Weather is low confidence, so I cannot yet say how rain or snow change delays."),
    ]
    slide = new_slide(prs, "Executive summary", (
        "Headline numbers for the high-confidence core. A breach means more than 5 minutes late. "
        "Rated departures are the ones with a live delay value and no cancellation. "
        "Weather is shown, but I do not draw conclusions from it yet."))
    add_bullets(slide, summary_bullets, Inches(0.6), Inches(1.4), Inches(12.1), Inches(5.4), size=18)
    add_footer(slide, source_footer)

    # 3. KPI scorecard
    kpi_rows = [
        ["Scheduled departures", count(totals["scheduled_departures"]), "Every planned departure the collector saw"],
        ["On-time share", pct(totals["on_time_pct"]), "Rated departures no more than 5 minutes late"],
        ["SLA breach rate", pct(totals["breach_rate_pct"]), "More than 5 minutes late, out of rated departures"],
        ["Cancelled", pct(totals["cancelled_pct"]), "Marked cancelled by the operator, kept out of the breach rate"],
        ["No live delay value", pct(no_realtime_pct), "Timetable only, no live data, kept out of the breach rate"],
        ["Average delay (rated)", (f"{totals['avg_delay_minutes']:.2f} min"
                                   if totals.get("avg_delay_minutes") is not None else "n/a"),
         "Average minutes late across rated departures"],
        ["Slot coverage, core days", coverage_range, "Share of 15-minute slots with at least one answer"],
    ]
    slide = new_slide(prs, "KPI scorecard (high-confidence window)", (
        "One line per headline number. Each row is a count or rate from the export. "
        "Slot coverage is the share of 15-minute windows in which the collector got an answer."))
    add_table(slide, ["KPI", "Value", "What it means"], kpi_rows, Inches(0.6), Inches(1.4), Inches(12.1),
              [3.2, 2.2, 6.7])
    add_footer(slide, source_footer)

    # 4-8. Root-cause charts
    add_chart_slide(
        prs, "Root cause 1: on-time share and coverage by day",
        "Each bar is one Berlin day. Solid blue days are the high-confidence core. Hatched days had gaps in "
        "collection, so their numbers are less reliable. The grey bars underneath show how complete each day was.",
        charts["on_time_by_day"],
        [f"Core days ({hc_window}): on-time {pct(totals['on_time_pct'])}, slot coverage {coverage_range}.",
         f"Thin days ({thin_range} slot coverage) are too incomplete to support any conclusion.",
         "Partial days are hatched: read them as a rough guide.",
         (f"{day_label(daily[-1]['date'])} was still running at export: {daily[-1]['slots_collected']} of "
          f"{daily[-1]['slots_expected']} slots so far, so its {pct(daily[-1]['slot_coverage_pct'], 0)} is "
          "measured against those slots only." if daily[-1].get("is_partial_day") else "")],
        source_footer)

    add_chart_slide(
        prs, "Root cause 2: breach rate by line (top 15)",
        "Lines are ranked by breach rate. A line needs at least a minimum number of rated departures, so a small "
        "line with a few unlucky trips cannot top the list.",
        charts["top_lines"],
        [f"Top line: {top_lines[0]['line_name']} ({top_lines[0]['mode_label']}) at "
         f"{pct(top_lines[0]['breach_rate_pct'])}." if top_lines else "No line met the sample rule.",
         f"Ranking needs at least {count(meta['line_ranking']['min_rated_departures'])} rated departures.",
         "Check the line detail page in the Power BI report for each line."],
        source_footer)

    add_chart_slide(
        prs, "Root cause 3: breach rate by hour of day",
        "Peak hours are data-driven: they are the busiest 25 % of hours for each day type. Filled markers show "
        "peak hours. The weekend line is based on one day, so treat it with care.",
        charts["by_hour"],
        [(f"Busiest (peak) weekday hours {pct(weekday_peak['breach_rate_pct'])} vs quieter hours "
          f"{pct(weekday_off['breach_rate_pct'])}." if weekday_peak and weekday_off else
          "Peak comparison not available."),
         f"Worst weekday hours by breach rate: {peak_hour_text}. Peak is about volume, not lateness.",
         f"Weekend or holiday: {weekend_days} day in the window, so the weekend pattern is not yet proven."],
        source_footer)

    add_chart_slide(
        prs, "Root cause 4: breach rate by district",
        "The district is the one the stop sits in, found by testing its GPS point against the official district "
        "outlines. Stops outside every outline are grey.",
        charts["by_bezirk"],
        [(f"Highest: {worst_bezirk['bezirk_name']} at {pct(worst_bezirk['breach_rate_pct'])}."
          if worst_bezirk else "No district data."),
         (f"Lowest: {best_bezirk['bezirk_name']} at {pct(best_bezirk['breach_rate_pct'])}."
          if best_bezirk else ""),
         "Stations were polled, not every stop, so this is a sample rather than a census."],
        source_footer)

    add_chart_slide(
        prs, "Root cause 5: weather (low confidence)",
        "Weather comes from hourly Berlin weather data. When nearly every departure falls in a clear hour, the rain "
        "and snow groups are too small to compare fairly. The chart is kept to show what is still missing.",
        charts["by_weather"],
        [("LOW CONFIDENCE: every departure in the window happened in a clear hour."
          if clear_share is not None and clear_share >= 99.95
          else "LOW CONFIDENCE: most departures happened in clear hours."),
         f"Clear hours: {pct(clear_share, 0)} of departures." if clear_share is not None else
         "Clear-hour share not available.",
         "Next step: collect more rainy and snowy days before drawing conclusions."],
        source_footer)

    # 9. Data quality and governance
    slide = new_slide(prs, "Data quality and GDPR governance", (
        "Data quality means: did the collector run, were the rows valid, and did the tests pass before anyone saw "
        "the numbers. Governance means: who can read what, where the data lives, and how identifiers are protected. "
        "The trip and vehicle IDs are hashed, and a Snowflake masking policy is attached to those two columns, so the "
        "reporting login, which holds only the reader role, sees masked values. A person who also has an admin role "
        "active in the same session would still see the hashes, so access to admin roles stays small."))
    add_text(slide, "Data quality", Inches(0.6), Inches(1.3), Inches(6.0), Inches(0.5), size=20, bold=True,
             colour=COLOUR_HIGH)
    add_bullets(slide, [
        "The collector asks the timetable API once every 15 minutes per station. Each day has 96 slots.",
        f"Core days reached {coverage_range} slot coverage. Thin days reached only {thin_range}.",
        "Circuit breaker: the dbt tests run before the Power BI refresh. A failing test stops the refresh, "
        "like a fuse box that cuts power before damage spreads.",
        "Self-healing mart: a day whose totals drift from the fact table is rebuilt on the next run.",
    ], Inches(0.6), Inches(1.85), Inches(6.0), Inches(4.9), size=13)
    add_text(slide, "GDPR and security", Inches(6.9), Inches(1.3), Inches(6.0), Inches(0.5), size=20, bold=True,
             colour=COLOUR_HIGH)
    add_bullets(slide, [
        "No personal data: timetables, delays and weather only, no passengers or staff.",
        "Trip and vehicle IDs are SHA-256 hashed with a secret salt. A hash is a fingerprint: the same ID always "
        "gives the same code, and the ID cannot be read back. A masking policy is attached to both hashed columns, "
        "so the reporting login (reader role only) sees ***MASKED*** instead.",
        "EU region: Snowflake on AWS eu-central-1 (Frankfurt). The laptop copy stays on my machine.",
        "Access by role: the reporting login can only read the Gold layer, like a library card for one reading room. "
        "Row-level security shows each district manager only their district.",
        "Retention: the laptop copy keeps a 14-day rolling window; production keeps the full history.",
    ], Inches(6.9), Inches(1.85), Inches(6.0), Inches(4.9), size=13)
    add_footer(slide, "Sources: ADR-002, ADR-001, infra/rbac_masking.sql, infra/bi_reader_login.sql")

    # 10. Business recommendations (every number comes from the export)
    recommendations = [
        (f"Start the reliability review with the top three lines: "
         f"{', '.join(row['line_name'] for row in top_lines[:3]) or 'not enough data yet'}."),
        f"Test extra timetable buffer or vehicles in the weekday hours with the highest breach rate ({peak_hour_text}).",
        (f"Ask the operator to review {worst_bezirk['bezirk_name']}, the district with the highest breach rate. "
         "Each district is judged from only two polled stations, so confirm on the ground first."
         if worst_bezirk else "Review district performance once more districts have data."),
        "Treat weather as a hypothesis until rainy and snowy days are collected at a fair sample size.",
        "Show every daily figure with its coverage label, so partial days are never read as complete.",
    ]
    slide = new_slide(prs, "Business recommendations", (
        "Each recommendation points to a number in the report. The first two are operational. The last two protect "
        "the quality of future decisions."))
    add_bullets(slide, recommendations, Inches(0.6), Inches(1.4), Inches(12.1), Inches(5.3), size=18)
    add_footer(slide, source_footer)

    # 11. Architecture and next steps
    slide = new_slide(prs, "Architecture and next steps", (
        "The flow runs left to right: APIs, collectors, raw storage, two dbt layers with tests, then the report. "
        "Next steps are about keeping the numbers current and keeping the explanation honest."))
    flow = [
        ("VBB / BVG and Open-Meteo APIs", COLOUR_NEUTRAL),
        ("Python collectors (dlt)", COLOUR_HIGH),
        ("Snowflake RAW", COLOUR_HIGH),
        ("dbt Silver + Gold, with tests", COLOUR_HIGH),
        ("Power BI (Import Mode, RLS)", COLOUR_BREACH),
    ]
    box_width = 2.2
    gap = 0.3
    for index, (text, colour) in enumerate(flow):
        left = 0.6 + index * (box_width + gap)
        add_flow_box(slide, text, left, 1.5, box_width, colour)
    add_bullets(slide, [
        "Next: refresh the Power BI import after each full run, and keep a dated copy of the .pbix file.",
        "Next: collect a second window to confirm the weekend pattern and the rain and snow effects.",
        "Scheduling: GitHub Actions ran the real collections. The Airflow DAG is written and validated in CI "
        "but is not yet the live scheduler.",
    ], Inches(0.6), Inches(3.2), Inches(12.1), Inches(3.4), size=18)
    add_footer(slide, source_footer)

    deck_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(deck_path))
    return len(prs.slides)


# -----------------------------------------------------------------------------
# Command line
# -----------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Read the optional command-line settings."""
    parser = argparse.ArgumentParser(description="Build charts and the executive deck from the summary JSON (offline).")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT,
                        help="Summary JSON from export_summary.py (default: reports/summary_metrics.json)")
    parser.add_argument("--charts-dir", type=Path, default=DEFAULT_CHARTS_DIR,
                        help="Folder for the PNG charts (default: reports/charts)")
    parser.add_argument("--deck", type=Path, default=DEFAULT_DECK,
                        help="Output PowerPoint file (default: reports/executive_briefing.pptx)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Build everything. Returns 0 on success and 2 on an input problem."""
    args = parse_args(argv)
    try:
        metrics = load_metrics(args.input)
    except ReportInputError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    charts = build_charts(metrics, args.charts_dir)
    slide_count = build_deck(metrics, charts, args.deck)
    print(f"Wrote {len(charts)} charts to {args.charts_dir} and a {slide_count}-slide deck to {args.deck}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
