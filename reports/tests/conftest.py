"""Shared setup for the reports tests.

The report scripts live one folder up (reports/), which is not a Python package.
This file adds that folder to the import path so the tests can import them by name.
All test data is synthetic: fixtures/summary_metrics_synthetic.json holds made-up numbers.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPORTS_DIR = Path(__file__).resolve().parents[1]
FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "summary_metrics_synthetic.json"

if str(REPORTS_DIR) not in sys.path:
    sys.path.insert(0, str(REPORTS_DIR))


@pytest.fixture
def fixture_metrics() -> dict[str, Any]:
    """A fresh copy of the synthetic summary (safe to change inside a test)."""
    return copy.deepcopy(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))


@pytest.fixture
def fixture_path() -> Path:
    """Path to the synthetic summary JSON on disk."""
    return FIXTURE_PATH
