"""Tests for deterministic daily KRW currency annotations."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline import fx_annotate


RATES = {
    "THB": 43.2,
    "USD": 1450.0,
    "CNY": 200.0,
    "JPY": 9.5,
    "EUR": 1520.0,
    "GBP": 1820.0,
    "SGD": 1070.0,
}


class FxAnnotateTests(unittest.TestCase):
    def test_annotates_major_currencies(self):
        self.assertEqual(
            fx_annotate.annotate_krw("피해액은 1억 바트 규모다.", rates=RATES),
            "피해액은 1억 바트(약 한화 43억 2,000만 원) 규모다.",
        )
        self.assertEqual(
            fx_annotate.annotate_krw("가격은 100달러로 책정됐다.", rates=RATES),
            "가격은 100달러(약 한화 14만 원)로 책정됐다.",
        )
        self.assertEqual(
            fx_annotate.annotate_krw("예산 500만 위안을 투입한다.", rates=RATES),
            "예산 500만 위안(약 한화 10억 원)을 투입한다.",
        )
        self.assertEqual(
            fx_annotate.annotate_krw("입장료는 1,000엔이다.", rates=RATES),
            "입장료는 1,000엔(약 한화 9,500원)이다.",
        )

    def test_qualified_dollar_before_bare_dollar(self):
        self.assertEqual(
            fx_annotate.annotate_krw("벌금은 100 싱가포르 달러다.", rates=RATES),
            "벌금은 100 싱가포르 달러(약 한화 11만 원)다.",
        )

    def test_skips_when_already_annotated(self):
        already = "1억 바트(약 한화 43억 2,000만 원) 규모다."
        self.assertEqual(fx_annotate.annotate_krw(already, rates=RATES), already)
        legacy = "1억 바트 (약 42억 원) 규모다."
        self.assertEqual(fx_annotate.annotate_krw(legacy, rates=RATES), legacy)

    def test_skips_unrelated_words_and_krw(self):
        text = "엔진은 300마력이고 가격은 500만 원이다."
        self.assertEqual(fx_annotate.annotate_krw(text, rates=RATES), text)

    def test_handles_compound_korean_amounts(self):
        out = fx_annotate.annotate_krw("총 1억 5,000만 바트를 지원했다.", rates=RATES)
        self.assertEqual(out, "총 1억 5,000만 바트(약 한화 64억 8,000만 원)를 지원했다.")

    def test_disk_cache_reused_without_network(self):
        previous = fx_annotate._MEMORY_CACHE
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "fx.json"
            cache.write_text(
                json.dumps({"date": fx_annotate._today_utc(), "krw_per_unit": {"THB": 40.0}}),
                encoding="utf-8",
            )
            try:
                with patch.dict(os.environ, {"FX_RATES_CACHE_FILE": str(cache)}):
                    fx_annotate._MEMORY_CACHE = None
                    with patch.object(fx_annotate, "_fetch_live_rates") as fetch:
                        rates = fx_annotate.get_daily_rates(allow_network=True)
                        fetch.assert_not_called()
            finally:
                fx_annotate._MEMORY_CACHE = previous
            self.assertEqual(rates["THB"], 40.0)

    def test_skips_pound_when_used_as_weight_but_keeps_currency(self):
        weight_text = (
            "야후 스포츠가 발표한 계체량 수치에 따르면 메이웨더는 149.9파운드, "
            "매티 플로이드는 176.4파운드를 기록했다. 이 체중 차이는 화제가 됐다."
        )
        self.assertEqual(
            fx_annotate.annotate_krw(weight_text, rates={"GBP": 1700.0}),
            "야후 스포츠가 발표한 계체량 수치에 따르면 메이웨더는 149.9파운드(약 68.0kg), "
            "매티 플로이드는 176.4파운드(약 80.0kg)를 기록했다. 이 체중 차이는 화제가 됐다.",
        )
        already_kg = "계체량에서 149.9파운드(약 68.0kg)를 기록했다."
        self.assertEqual(fx_annotate.annotate_krw(already_kg, rates={"GBP": 1700.0}), already_kg)
        currency_text = "이적료는 500만 파운드다."
        self.assertEqual(
            fx_annotate.annotate_krw(currency_text, rates={"GBP": 1700.0}),
            "이적료는 500만 파운드(약 한화 85억 원)다.",
        )


if __name__ == "__main__":
    unittest.main()
