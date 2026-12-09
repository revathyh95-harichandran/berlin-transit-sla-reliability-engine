"""Tests for reports/build_report.py: charts, deck structure, speaker notes and numbers coming from the JSON.

The tests use the synthetic fixture, so they never need Snowflake and always give the same result.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pptx import Presentation

import build_report as report

EXPECTED_CHARTS = [
    "01_on_time_and_coverage_by_day.png",
    "02_top_lines_breach_rate.png",
    "03_breach_rate_by_hour_weekday_weekend.png",
    "04_breach_rate_by_bezirk.png",
    "05_weather_breach_rate_low_confidence.png",
]
EXPECTED_SLIDE_COUNT = 11
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def deck_text(deck_path: Path) -> str:
    """All visible text in the deck (text boxes and table cells), joined into one string."""
    presentation = Presentation(str(deck_path))
    parts: list[str] = []
    for slide in presentation.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        parts.append(cell.text)
    return "\n".join(parts)


def test_builds_five_charts_and_an_eleven_slide_deck(tmp_path: Path, fixture_path: Path) -> None:
    """A full run writes the five PNG charts and a deck with the expected number of slides."""
    charts_dir = tmp_path / "charts"
    deck_path = tmp_path / "deck.pptx"

    exit_code = report.main(["--input", str(fixture_path), "--charts-dir", str(charts_dir), "--deck", str(deck_path)])

    assert exit_code == 0
    assert sorted(path.name for path in charts_dir.glob("*.png")) == sorted(EXPECTED_CHARTS)
    for name in EXPECTED_CHARTS:
        content = (charts_dir / name).read_bytes()
        assert content.startswith(PNG_SIGNATURE), f"{name} is not a PNG file"
        assert len(content) > 10_000, f"{name} looks empty"

    presentation = Presentation(str(deck_path))
    assert len(presentation.slides) == EXPECTED_SLIDE_COUNT
    assert presentation.slide_width > presentation.slide_height, "deck should be 16:9 landscape"


def test_every_slide_has_speaker_notes(tmp_path: Path, fixture_path: Path) -> None:
    """Each slide carries a short plain-English note for the presenter."""
    deck_path = tmp_path / "deck.pptx"
    report.main(["--input", str(fixture_path), "--charts-dir", str(tmp_path / "charts"), "--deck", str(deck_path)])

    presentation = Presentation(str(deck_path))
    for index, slide in enumerate(presentation.slides, start=1):
        notes = slide.notes_slide.notes_text_frame.text.strip() if slide.has_notes_slide else ""
        assert notes, f"slide {index} has no speaker notes"


def test_numbers_on_the_slides_come_from_the_json(tmp_path: Path, fixture_metrics: dict) -> None:
    """Change a line name and the headline rate in the input, and the deck must show the new values."""
    fixture_metrics["top_lines"][0]["line_name"] = "ZZ-TEST-LINE"
    fixture_metrics["high_confidence_totals"]["breach_rate_pct"] = 12.34
    input_path = tmp_path / "metrics.json"
    input_path.write_text(json.dumps(fixture_metrics, ensure_ascii=False), encoding="utf-8")
    deck_path = tmp_path / "deck.pptx"

    report.main(["--input", str(input_path), "--charts-dir", str(tmp_path / "charts"), "--deck", str(deck_path)])

    text = deck_text(deck_path)
    assert "ZZ-TEST-LINE" in text
    assert "12.3 %" in text


def test_missing_input_gives_error_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A missing input file stops the build with exit code 2 and a pointer to the export step."""
    exit_code = report.main(["--input", str(tmp_path / "does_not_exist.json"),
                             "--charts-dir", str(tmp_path / "charts"), "--deck", str(tmp_path / "deck.pptx")])
    assert exit_code == 2
    assert "export_summary.py" in capsys.readouterr().err


def test_small_formatting_helpers() -> None:
    """Dates become short English labels, and missing values show as n/a, never as a crash."""
    assert report.day_label("2026-11-24") == "24 Nov"
    assert report.window_label("2026-12-03", "2026-12-05") == "3 to 5 Dec"
    assert report.window_label("2026-11-28", "2026-12-01") == "28 Nov to 1 Dec"
    assert report.pct(None) == "n/a"
    assert report.pct(7.456) == "7.5 %"
    assert report.count(None) == "n/a"
    assert report.count(12345) == "12,345"
