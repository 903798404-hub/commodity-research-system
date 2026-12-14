from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "03_src"))
sys.path.insert(0, str(ROOT / "05_apps"))

from streamlit_app import (  # noqa: E402
    COMMODITY_PRESELECTIONS,
    resolve_commodity_preselection,
)


def test_preselection_accepts_only_named_aliases() -> None:
    assert resolve_commodity_preselection("豆油") == "soybean_oil"
    assert resolve_commodity_preselection("Y") == "soybean_oil"
    assert resolve_commodity_preselection("palm_oil") == "palm_oil"
    assert resolve_commodity_preselection("arbitrary-contract") is None
    assert resolve_commodity_preselection(None) is None


def test_each_alias_has_bounded_page_context() -> None:
    required = {"domain", "scope", "instrument", "basis"}
    assert set(COMMODITY_PRESELECTIONS) == {
        "soybean_meal", "soybean_oil", "rapeseed", "rapeseed_meal",
        "rapeseed_oil", "palm_oil", "sugar",
    }
    for context in COMMODITY_PRESELECTIONS.values():
        assert required <= set(context)
        assert context["domain"] in {"soybean", "rapeseed", "palm", "sugar"}
