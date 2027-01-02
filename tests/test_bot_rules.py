#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit / integration tests for the live-rule package patch of bot.py.

All tests run on an isolated temporary data/ directory — the real
data/state.json (live paper portfolio) is NEVER touched.
Run:  python -m unittest tests.test_bot_rules -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bot  # noqa: E402


class BotRuleTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        self._orig = (bot.DATA_DIR, bot.STATE_PATH, bot.LESSONS_PATH)
        bot.DATA_DIR = self.tmpdir
        bot.STATE_PATH = self.tmpdir / "state.json"
        bot.LESSONS_PATH = self.tmpdir / "lessons.json"
        self.now = datetime(2027, 1, 2, 9, 0, 0, tzinfo=bot.KST)
        self.ts = bot.iso_kst(self.now)
        self.state = bot.default_state()

    def tearDown(self):
        bot.DATA_DIR, bot.STATE_PATH, bot.LESSONS_PATH = self._orig
        self.tmp.cleanup()

    # ---- helpers ----
    def put_position(self, key, symbol, volume, avg_krw, price_krw=None, invested=None):
        ex, pair = bot.split_key(key)
        inv = float(invested if invested is not None else volume * avg_krw)
        self.state["positions"][key] = {
            "exchange": ex, "pair": pair, "symbol": symbol, "name": symbol,
            "quote": "USDT" if ex == "MEXC" else "KRW",
            "volume": float(volume),
            "avg_price": float(avg_krw),
            "avg_price_krw": float(inv / volume) if volume else float(avg_krw),
            "invested_krw": inv,
            "cost_native": inv,
            "last_price_krw": float(price_krw if price_krw is not None else avg_krw),
            "last_price_native": float(price_krw if price_krw is not None else avg_krw),
        }
        return self.state["positions"][key]

    def md(self, key, price_krw, price_native=None, stale=False, symbol=None):
        ex, pair = bot.split_key(key)
        sym = symbol or bot.pair_symbol(ex, pair)
        return {
            "exchange": ex, "pair": pair, "symbol": sym, "name": sym,
            "quote": "USDT" if ex == "MEXC" else "KRW",
            "price": float(price_krw), "price_krw": float(price_krw),
            "price_native": float(price_native if price_native is not None else price_krw),
            "stale": bool(stale), "is_meme": bot.is_meme_symbol(sym),
        }

    def scan_item(self, exchange, pair, symbol, price_krw, change_24h_pct=0.0, volume_krw=5e8):
        return {
            "exchange": exchange, "pair": pair, "symbol": symbol, "name": symbol,
            "quote": "USDT" if exchange == "MEXC" else "KRW",
            "price_native": float(price_krw), "price_krw": float(price_krw),
            "change_24h_pct": float(change_24h_pct),
            "volume_24h_native": float(volume_krw), "volume_24h_krw": float(volume_krw),
            "high_native": float(price_krw), "low_native": float(price_krw),
            "is_meme": bot.is_meme_symbol(symbol),
        }


class TestMinOrderSplitFix(BotRuleTestBase):
    def test_partial_sell_below_min_upgrades_to_full_exit(self):
        # 보유 평가액 6,000원 — 절반(3,000원)은 최소 주문 5,000원 미만 → 전액 청산 전환
        self.state["cash_krw"] = 0.0
        self.put_position("UPBIT:KRW-DOGE", "DOGE", volume=600.0, avg_krw=10.0, price_krw=10.0, invested=6000.0)
        decisions = [{"market": "UPBIT:KRW-DOGE", "action": "SELL", "ratio": 0.5, "reason": "부분 익절"}]
        executed, records = bot.execute_decisions(
            self.state, decisions, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 10.0)},
            "AGGRESSIVE", self.ts, None, ["BABYDOGE", "1MBABYDOGE"], now=self.now,
        )
        self.assertEqual(len(executed), 1)
        trade = executed[0]
        self.assertEqual(trade["volume"], 600.0)            # 전량 청산으로 전환
        self.assertEqual(trade["amount_krw"], 6000.0)
        self.assertNotIn("UPBIT:KRW-DOGE", self.state["positions"])
        self.assertIn("전액 청산 전환", records[0]["result"])
        self.assertGreater(self.state["cash_krw"], 5900.0)

    def test_dust_below_min_is_marked_and_not_retried_forever(self):
        self.state["cash_krw"] = 0.0
        self.put_position("UPBIT:KRW-DOGE", "DOGE", volume=300.0, avg_krw=10.0, price_krw=10.0, invested=3000.0)
        decisions = [{"market": "UPBIT:KRW-DOGE", "action": "SELL", "ratio": 1.0, "reason": "전량 매도 시도"}]
        executed, records = bot.execute_decisions(
            self.state, decisions, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 10.0)},
            "AGGRESSIVE", self.ts, None, None, now=self.now,
        )
        self.assertEqual(executed, [])
        self.assertIn("dust", records[0]["result"])
        pos = self.state["positions"]["UPBIT:KRW-DOGE"]
        self.assertTrue(pos.get("dust"))
        self.assertTrue(pos.get("dust_at"))
        # 두 번째 시도도 조용한 스킵이 아니라 dust 사유로 명확히 기록
        executed2, records2 = bot.execute_decisions(
            self.state, decisions, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 10.0)},
            "AGGRESSIVE", self.ts, None, None, now=self.now,
        )
        self.assertEqual(executed2, [])
        self.assertIn("dust", records2[0]["result"])
        self.assertFalse(bot.LESSONS_PATH.exists())  # 매도 체결이 없으므로 오답노트 없음

        # 가격이 회복돼 최소 주문 이상이 되면 dust 해제 후 정상 매도
        executed3, records3 = bot.execute_decisions(
            self.state, decisions, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 20.0)},
            "AGGRESSIVE", bot.iso_kst(self.now + timedelta(minutes=5)), None, None,
            now=self.now + timedelta(minutes=5),
        )
        self.assertEqual(len(executed3), 1)
        self.assertNotIn("UPBIT:KRW-DOGE", self.state["positions"])


class TestTrailingStop(BotRuleTestBase):
    def test_trailing_stop_triggers_after_arm(self):
        # 일반(legacy) 포지션: avg 100, 고점 103(+3% 도달 → 무장), 이후 고점 대비 -2% 이탈
        self.put_position("UPBIT:KRW-BTC", "BTC", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        md1 = {"UPBIT:KRW-BTC": self.md("UPBIT:KRW-BTC", 103.0)}
        trades1 = bot.apply_rule_exits(self.state, md1, self.ts, None, None, now=self.now)
        self.assertEqual(trades1, [])
        self.assertAlmostEqual(self.state["positions"]["UPBIT:KRW-BTC"]["peak_price_krw"], 103.0, places=4)

        md2 = {"UPBIT:KRW-BTC": self.md("UPBIT:KRW-BTC", 101.5)}  # -1.46% (미발동)
        trades2 = bot.apply_rule_exits(self.state, md2, bot.iso_kst(self.now + timedelta(minutes=5)), None, None,
                                       now=self.now + timedelta(minutes=5))
        self.assertEqual(trades2, [])
        self.assertAlmostEqual(self.state["positions"]["UPBIT:KRW-BTC"]["peak_price_krw"], 103.0, places=4)

        md3 = {"UPBIT:KRW-BTC": self.md("UPBIT:KRW-BTC", 100.9)}  # -2.04% → 트레일링 스탑
        trades3 = bot.apply_rule_exits(self.state, md3, bot.iso_kst(self.now + timedelta(minutes=10)), None, None,
                                       now=self.now + timedelta(minutes=10))
        self.assertEqual(len(trades3), 1)
        t = trades3[0]
        self.assertEqual(t["rule"], "trailing_stop")
        self.assertEqual(t["exit_type"], "트레일링 스탑")
        self.assertNotIn("UPBIT:KRW-BTC", self.state["positions"])
        self.assertGreater(t["realized_pnl_krw"], 0)
        self.assertIn("트레일링 스탑", t["reason"])

        # 오답노트 기록 확인
        lessons = bot.load_lessons()["lessons"]
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]["exit_type"], "트레일링 스탑")
        self.assertIn("트레일링 스탑", lessons[0]["lesson"])

    def test_trailing_stop_not_armed_below_3pct_peak(self):
        self.put_position("UPBIT:KRW-BTC", "BTC", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        md1 = {"UPBIT:KRW-BTC": self.md("UPBIT:KRW-BTC", 102.0)}  # 고점 +2% (< +3% → 무장 안 됨)
        self.assertEqual(bot.apply_rule_exits(self.state, md1, self.ts, None, None, now=self.now), [])
        md2 = {"UPBIT:KRW-BTC": self.md("UPBIT:KRW-BTC", 99.0)}   # 고점 대비 -2.94%지만 무장 전 → 미발동
        self.assertEqual(bot.apply_rule_exits(self.state, md2, bot.iso_kst(self.now + timedelta(minutes=5)),
                                              None, None, now=self.now + timedelta(minutes=5)), [])
        self.assertIn("UPBIT:KRW-BTC", self.state["positions"])

    def test_meme_trailing_stop_and_persisted_peak(self):
        self.put_position("UPBIT:KRW-DOGE", "DOGE", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        md1 = {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 105.0)}  # +5% → 무장, 밈 익절(+12%) 미달
        self.assertEqual(bot.apply_rule_exits(self.state, md1, self.ts, None, None, now=self.now), [])
        self.state["positions"]["UPBIT:KRW-DOGE"]["peak_price_krw"] = 105.0  # 상태 파일에 고점 저장됨
        md2 = {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 102.8)}  # 고점 대비 -2.1%
        trades = bot.apply_rule_exits(self.state, md2, bot.iso_kst(self.now + timedelta(minutes=5)), None, None,
                                      now=self.now + timedelta(minutes=5))
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["rule"], "trailing_stop")


class TestStopLossCooldown(BotRuleTestBase):
    def test_stop_loss_sets_6h_cooldown_blocks_buy_then_expires(self):
        # 밈 포지션 -11% → 룰 손절(-10%) → DOGE 6시간 쿨다운
        self.put_position("UPBIT:KRW-DOGE", "DOGE", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        self.state["cash_krw"] = 50000.0
        md = {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 89.0)}
        trades = bot.apply_rule_exits(self.state, md, self.ts, None, None, now=self.now)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["rule"], "stop_loss")
        self.assertEqual(trades[0]["exit_type"], "손절")
        cd = bot.active_cooldown(self.state, "DOGE", self.now)
        self.assertIsNotNone(cd)
        self.assertAlmostEqual((bot.parse_iso_kst(cd["until"]) - self.now).total_seconds(), 6 * 3600, delta=2)

        # 1시간 뒤 신규 BUY → 차단 + 사유 로그
        later = self.now + timedelta(hours=1)
        buy = [{"market": "UPBIT:KRW-DOGE", "action": "BUY", "ratio": 0.5, "reason": "반등 매수"}]
        executed, records = bot.execute_decisions(
            self.state, buy, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 90.0)},
            "AGGRESSIVE", bot.iso_kst(later), None, None, now=later,
        )
        self.assertEqual(executed, [])
        self.assertIn("손절 쿨다운", records[0]["result"])
        self.assertIn("DOGE", records[0]["result"])

        # 쿨다운 중 신규 진입 후보에서도 제외
        scan = [self.scan_item("UPBIT", "KRW-DOGE", "DOGE", 90.0, 0.0, 5e8)]
        targets = bot.select_targets(self.state, scan, [], 1358.0, "ok", None, now=later)
        self.assertEqual([t["key"] for t in targets if "DOGE" in t["key"]], [])

        # 6시간 경과 후 → 쿨다운 자동 해제, BUY 허용
        after6h = self.now + timedelta(hours=6, seconds=1)
        self.assertIsNone(bot.active_cooldown(self.state, "DOGE", after6h))
        targets_after = bot.select_targets(self.state, scan, [], 1358.0, "ok", None, now=after6h)
        self.assertIn("UPBIT:KRW-DOGE", [t["key"] for t in targets_after])
        executed2, records2 = bot.execute_decisions(
            self.state, buy, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 90.0)},
            "AGGRESSIVE", bot.iso_kst(after6h), None, None, now=after6h,
        )
        self.assertEqual(len(executed2), 1)
        self.assertNotIn("SKIPPED", records2[0]["result"])

    def test_profit_take_does_not_trigger_cooldown(self):
        self.put_position("UPBIT:KRW-DOGE", "DOGE", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        md = {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 113.0)}  # +13% → 룰 익절(+12%)
        trades = bot.apply_rule_exits(self.state, md, self.ts, None, None, now=self.now)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["rule"], "take_profit")
        self.assertIsNone(bot.active_cooldown(self.state, "DOGE", self.now))


class TestDailyCircuitBreaker(BotRuleTestBase):
    def test_minus_5pct_blocks_new_buys_but_allows_defensive_sells_and_resets_next_day(self):
        self.state["cash_krw"] = 100000.0
        self.put_position("UPBIT:KRW-SOL", "SOL", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        d = bot.update_daily_risk(self.state, 100000.0, self.now)
        self.assertFalse(d["tripped"])
        self.assertEqual(d["date"], "2027-01-02")

        # -5% 이하 → 발동
        d = bot.update_daily_risk(self.state, 95000.0 - 1.0, self.now + timedelta(hours=1))
        self.assertTrue(d["tripped"])
        self.assertTrue(bot.circuit_breaker_active(self.state, self.now + timedelta(hours=1)))

        # 신규 BUY 차단
        buy = [{"market": "UPBIT:KRW-DOGE", "action": "BUY", "ratio": 0.5, "reason": "신규 매수"}]
        executed, records = bot.execute_decisions(
            self.state, buy, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 10.0)},
            "AGGRESSIVE", self.ts, None, None, now=self.now + timedelta(hours=1),
        )
        self.assertEqual(executed, [])
        self.assertIn("서킷브레이커", records[0]["result"])
        self.assertIn("신규 매수 중단", records[0]["result"])

        # 방어 매도(손절/익절)는 정상 허용
        sell = [{"market": "UPBIT:KRW-SOL", "action": "SELL", "ratio": 1.0, "reason": "방어 매도"}]
        executed2, records2 = bot.execute_decisions(
            self.state, sell, {"UPBIT:KRW-SOL": self.md("UPBIT:KRW-SOL", 100.0)},
            "DEFENSIVE", self.ts, None, None, now=self.now + timedelta(hours=1),
        )
        self.assertEqual(len(executed2), 1)
        self.assertIn("EXECUTED SELL", records2[0]["result"])

        # KST 자정이 지나면 자동 해제 + 새 날 시작 자산으로 기준 리셋
        next_day = datetime(2027, 1, 3, 0, 5, 0, tzinfo=bot.KST)
        self.assertFalse(bot.circuit_breaker_active(self.state, next_day))
        d2 = bot.update_daily_risk(self.state, 94800.0, next_day)
        self.assertEqual(d2["date"], "2027-01-03")
        self.assertFalse(d2["tripped"])
        executed3, records3 = bot.execute_decisions(
            self.state, buy, {"UPBIT:KRW-DOGE": self.md("UPBIT:KRW-DOGE", 10.0)},
            "AGGRESSIVE", bot.iso_kst(next_day), None, None, now=next_day,
        )
        self.assertEqual(len(executed3), 1)


class TestLessons(BotRuleTestBase):
    def test_lessons_saved_pruned_to_15_and_injected_into_context(self):
        self.state["cash_krw"] = 100000.0
        for i in range(18):
            key = f"UPBIT:KRW-COIN{i}"
            sym = f"COIN{i}"
            self.put_position(key, sym, volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
            decisions = [{"market": key, "action": "SELL", "ratio": 1.0, "reason": "테스트 익절"}]
            executed, _ = bot.execute_decisions(
                self.state, decisions, {key: self.md(key, 110.0, symbol=sym)},
                "AGGRESSIVE", self.ts, None, None, now=self.now + timedelta(seconds=i),
            )
            self.assertEqual(len(executed), 1)
        data = bot.load_lessons()
        self.assertEqual(data["max"], bot.LESSON_MAX)
        self.assertEqual(len(data["lessons"]), bot.LESSON_MAX)  # 18건 → 최근 15건 유지
        self.assertEqual(data["lessons"][-1]["symbol"], "COIN17")
        self.assertEqual(data["lessons"][-1]["exit_type"], "익절")
        self.assertIn("익절", data["lessons"][-1]["lesson"])
        saved = json.loads(bot.LESSONS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["lessons"]), bot.LESSON_MAX)

        # 손절 매도는 손절 교훈으로 기록
        self.put_position("UPBIT:KRW-SOL", "SOL", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        executed, _ = bot.execute_decisions(
            self.state, [{"market": "UPBIT:KRW-SOL", "action": "SELL", "ratio": 1.0, "reason": "손절"}],
            {"UPBIT:KRW-SOL": self.md("UPBIT:KRW-SOL", 90.0)},
            "DEFENSIVE", self.ts, None, None, now=self.now + timedelta(minutes=1),
        )
        self.assertEqual(len(executed), 1)
        self.assertEqual(bot.load_lessons()["lessons"][-1]["exit_type"], "손절")

        # Gemini 프롬프트 context 에 최근 오답노트 주입
        ctx = bot.build_context(self.state, {"UPBIT:KRW-SOL": self.md("UPBIT:KRW-SOL", 90.0)},
                                None, {"UPBIT:KRW-SOL": 90.0}, None, "unavailable",
                                ["BABYDOGE", "1MBABYDOGE"], now=self.now)
        self.assertIsInstance(ctx["lessons"], list)
        self.assertGreater(len(ctx["lessons"]), 0)
        self.assertLessEqual(len(ctx["lessons"]), bot.LESSON_PROMPT_COUNT)
        self.assertIn("오답노트", ctx["lessons_summary"])
        self.assertTrue(any("손절" in line for line in ctx["lessons"]))
        self.assertIn("trailing_stop", ctx["guardrails"])
        self.assertIn("circuit_breaker", ctx["guardrails"])

        # state.json 미러만으로도 오답노트가 유지된다 (GitHub Actions 는 state.json 만 커밋함)
        bot.save_state(self.state)
        if bot.LESSONS_PATH.exists():
            bot.LESSONS_PATH.unlink()
        reloaded = bot.load_state()
        self.assertGreater(len(reloaded["lessons"]), 0)
        ctx2 = bot.build_context(reloaded, {"UPBIT:KRW-SOL": self.md("UPBIT:KRW-SOL", 90.0)},
                                 None, {"UPBIT:KRW-SOL": 90.0}, None, "unavailable",
                                 ["BABYDOGE", "1MBABYDOGE"], now=self.now)
        self.assertGreater(len(ctx2["lessons"]), 0)
        self.assertIn("오답노트", ctx2["lessons_summary"])


class TestProtectedCoins(BotRuleTestBase):
    def test_babydoge_is_never_sold_even_on_crash_or_trailing_trigger(self):
        self.put_position("UPBIT:KRW-BABYDOGE", "BABYDOGE", volume=1000000.0, avg_krw=1.0, price_krw=1.0,
                          invested=1000000.0)
        self.state["positions"]["UPBIT:KRW-BABYDOGE"]["peak_price_krw"] = 1.5
        md = {"UPBIT:KRW-BABYDOGE": self.md("UPBIT:KRW-BABYDOGE", 0.5)}  # -50% 폭락
        trades = bot.apply_rule_exits(self.state, md, self.ts, ["BABYDOGE", "1MBABYDOGE"], None, now=self.now)
        self.assertEqual(trades, [])
        self.assertIn("UPBIT:KRW-BABYDOGE", self.state["positions"])

        decisions = [{"market": "UPBIT:KRW-BABYDOGE", "action": "SELL", "ratio": 1.0, "reason": "매도 시도"}]
        executed, records = bot.execute_decisions(
            self.state, decisions, md, "AGGRESSIVE", self.ts, None, ["BABYDOGE", "1MBABYDOGE"], now=self.now,
        )
        self.assertEqual(executed, [])
        self.assertIn("보호 종목", records[0]["result"])
        self.assertIn("UPBIT:KRW-BABYDOGE", self.state["positions"])

        # execute_sell 직접 호출도 보호 종목은 거부
        trade, msg = bot.execute_sell(
            self.state, "UPBIT:KRW-BABYDOGE", md["UPBIT:KRW-BABYDOGE"], 1.0, self.ts, "직접 매도", "RULE",
            None, now=self.now, protected=["BABYDOGE"],
        )
        self.assertIsNone(trade)
        self.assertIn("보호 종목", msg)

        # 스캔 후보에서도 제외
        scan = [self.scan_item("UPBIT", "KRW-BABYDOGE", "BABYDOGE", 0.5, -50.0, 5e8)]
        targets = bot.select_targets(self.state, scan, [], 1358.0, "ok", ["BABYDOGE", "1MBABYDOGE"], now=self.now)
        self.assertNotIn("UPBIT:KRW-BABYDOGE", [t["key"] for t in targets])

    def test_default_protected_config_contains_babydoge(self):
        self.assertIn("BABYDOGE", bot.default_state()["config"]["protected_coins"])
        self.assertIn("1MBABYDOGE", bot.default_state()["config"]["protected_coins"])
        self.assertIn("BABYDOGE", bot.DEFAULT_PROTECTED_COINS)


class TestWatchGate(BotRuleTestBase):
    def test_should_call_ai_gate_logic(self):
        ok, why = bot.should_call_ai(1000.0, None)
        self.assertTrue(ok)
        self.assertIn("첫", why)

        # 5분 경과, 이벤트 없음 → 대기
        ok, why = bot.should_call_ai(1300.0, 1000.0, cooldown_sec=1800, min_gap_sec=120)
        self.assertFalse(ok)
        self.assertIn("무료 룰", why)

        # 보유 상태 변경 → 호출
        ok, why = bot.should_call_ai(1300.0, 1000.0, held_changed=True, cooldown_sec=1800, min_gap_sec=120)
        self.assertTrue(ok)
        self.assertIn("보유 상태 변경", why)

        # 급등락 → 호출, 단 최소 간격 미달이면 대기
        ok, why = bot.should_call_ai(1300.0, 1000.0, surge_new=True, cooldown_sec=1800, min_gap_sec=120)
        self.assertTrue(ok)
        self.assertIn("급등락", why)
        ok, _ = bot.should_call_ai(1060.0, 1000.0, surge_new=True, cooldown_sec=1800, min_gap_sec=120)
        self.assertFalse(ok)

        # 정기 간격 도래 → 호출
        ok, why = bot.should_call_ai(2801.0, 1000.0, cooldown_sec=1800, min_gap_sec=120)
        self.assertTrue(ok)
        self.assertIn("정기", why)

        # 환경변수로 간격 조절
        with mock.patch.dict("os.environ", {"WATCH_AI_COOLDOWN_SEC": "600"}):
            ok, why = bot.should_call_ai(1700.0, 1000.0)
            self.assertTrue(ok)
            self.assertIn("정기", why)

    def test_detect_watch_triggers_surge_and_new_meme(self):
        self.state["scanner"] = {"evaluated": []}
        self.state["watch"]["last_prices"] = {}
        scan = [
            self.scan_item("UPBIT", "KRW-DOGE", "DOGE", 100.0, 9.5, 5e8),   # 24h +9.5% 급등 + 신규 밈 후보
            self.scan_item("UPBIT", "KRW-BTC", "BTC", 1000.0, 0.5, 5e11),  # 조용함
        ]
        trig = bot.detect_watch_triggers(self.state, scan, [], None, now=self.now)
        self.assertTrue(trig["surge"])
        self.assertIn("surge_up:UPBIT:KRW-DOGE", trig["detail"])
        self.assertIn("newmeme:UPBIT:KRW-DOGE", trig["detail"])

        # 같은 시그니처가 이미 처리됐고 가격도 그대로면 새 급등락 아님(게이트에서 대기)
        self.state["watch"]["last_surge_sig"] = trig["signature"]
        self.state["watch"]["last_prices"] = {"UPBIT:KRW-DOGE": 100.0}
        trig2 = bot.detect_watch_triggers(self.state, scan, [], None, now=self.now + timedelta(seconds=300))
        self.assertEqual(trig2["signature"], trig["signature"])  # 시그니처 동일 → edge-trigger 로 1회만

        # 직전 틱 대비 급변(3% 이상) 감지
        self.state["watch"]["last_prices"] = {"UPBIT:KRW-BTC": 1000.0}
        scan3 = [self.scan_item("UPBIT", "KRW-BTC", "BTC", 1035.0, 0.5, 5e11)]
        self.state["scanner"] = {"evaluated": [{"key": "UPBIT:KRW-BTC"}, {"key": "UPBIT:KRW-DOGE"}]}
        trig3 = bot.detect_watch_triggers(self.state, scan3, [], None, now=self.now + timedelta(seconds=300))
        self.assertIn("move_up:UPBIT:KRW-BTC", trig3["detail"])

    def test_watch_once_rule_exit_and_ai_gate_cycle(self):
        # 보유 포지션: 트레일링 스탑 발동 직전 상태
        self.put_position("UPBIT:KRW-SOL", "SOL", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        self.state["cash_krw"] = 90000.0
        self.state["positions"]["UPBIT:KRW-SOL"]["peak_price_krw"] = 104.0  # +4% 고점 → 무장
        bot.save_state(self.state)

        calls = []

        def fake_run_cycle(now=None):
            calls.append(now)
            return 0

        def upbit_scan_at(sol_price, doge_chg=0.0):
            return [
                self.scan_item("UPBIT", "KRW-SOL", "SOL", sol_price, 0.0, 6e8),
                self.scan_item("UPBIT", "KRW-DOGE", "DOGE", 100.0, doge_chg, 5e8),
            ]

        with mock.patch.object(bot, "run_cycle", side_effect=fake_run_cycle):
            # tick1 (09:00): 첫 틱 → 룰 발동 없음(고점 대비 -1%), AI 첫 호출
            r1 = bot.watch_once(now=self.now, do_ai=True,
                                upbit_scan=upbit_scan_at(103.0), mexc_scan=[], usdt_krw=1358.0)
            self.assertTrue(r1["ai_called"])
            self.assertIn("첫", r1["ai_reason"])
            self.assertEqual(len(calls), 1)

            # tick2 (09:05): SOL 101.0 → 고점 104 대비 -2.88% → 트레일링 스탑 룰 매도 + 보유 상태 변경으로 AI 호출
            t2 = self.now + timedelta(seconds=300)
            r2 = bot.watch_once(now=t2, do_ai=True,
                                upbit_scan=upbit_scan_at(101.0), mexc_scan=[], usdt_krw=1358.0)
            self.assertEqual(len(r2["rule_trades"]), 1)
            self.assertEqual(r2["rule_trades"][0]["rule"], "trailing_stop")
            self.assertTrue(r2["ai_called"])
            self.assertIn("보유 상태 변경", r2["ai_reason"])
            self.assertEqual(len(calls), 2)
            st = bot.load_state()
            self.assertNotIn("UPBIT:KRW-SOL", st["positions"])
            self.assertEqual(st["trades"][-1]["rule"], "trailing_stop")
            self.assertEqual(bot.load_lessons()["lessons"][-1]["exit_type"], "트레일링 스탑")

            # tick3 (09:10): 특별한 이벤트 없음 → 무료 룰 감시만, Gemini 미호출
            t3 = self.now + timedelta(seconds=600)
            r3 = bot.watch_once(now=t3, do_ai=True,
                                upbit_scan=upbit_scan_at(101.0), mexc_scan=[], usdt_krw=1358.0)
            self.assertFalse(r3["ai_called"])
            self.assertEqual(len(calls), 2)

            # tick4 (09:36): 정기 간격(1800초) 도래 — 마지막 AI 호출(09:05)로부터 1860초 → Gemini 호출
            t4 = self.now + timedelta(seconds=2160)
            r4 = bot.watch_once(now=t4, do_ai=True,
                                upbit_scan=upbit_scan_at(101.0), mexc_scan=[], usdt_krw=1358.0)
            self.assertTrue(r4["ai_called"])
            self.assertIn("정기", r4["ai_reason"])
            self.assertEqual(len(calls), 3)

            # tick5 (09:41): DOGE 24h +9% 급등 → 급등락 트리거로 Gemini 호출 (직전 틱 대비 동일 시그니처 아님)
            t5 = self.now + timedelta(seconds=2460)
            r5 = bot.watch_once(now=t5, do_ai=True,
                                upbit_scan=upbit_scan_at(101.0, doge_chg=9.0), mexc_scan=[], usdt_krw=1358.0)
            self.assertTrue(r5["ai_called"])
            self.assertIn("급등락", r5["ai_reason"])
            self.assertEqual(len(calls), 4)


class TestRunCycleIntegration(BotRuleTestBase):
    def test_default_run_cycle_single_shot_with_mocks(self):
        bot.save_state(self.state)
        scan = [self.scan_item("UPBIT", "KRW-DOGE", "DOGE", 100.0, 1.0, 5e8)]
        entry = {
            "exchange": "UPBIT", "pair": "KRW-DOGE", "symbol": "DOGE", "name": "도지코인",
            "quote": "KRW", "price": 100.0, "price_native": 100.0, "price_krw": 100.0,
            "usdt_krw": None, "change_24h_pct": 1.0, "change_1h_pct": 0.5, "change_4h_pct": 0.1,
            "volume_24h_krw": 5e8, "volume_24h_native": 5e8, "high_24h": 105.0, "low_24h": 95.0,
            "high_24h_native": 105.0, "low_24h_native": 95.0, "rsi14_15m": 30.0, "rsi14_1h": 40.0,
            "ema9_15m": 100.0, "ema21_15m": 101.0, "ema9_1h": 100.0, "ema21_1h": 100.0,
            "last_candle_15m_kst": self.ts, "stale": False, "is_meme": True,
        }
        plan = {
            "stance": "AGGRESSIVE", "market_summary": "테스트 사이클",
            "decisions": [{"market": "UPBIT:KRW-DOGE", "action": "BUY", "ratio": 0.5, "reason": "테스트 매수"}],
        }
        with mock.patch.object(bot, "scan_upbit", return_value=scan), \
             mock.patch.object(bot, "fetch_upbit_market_names", return_value={"KRW-DOGE": "도지코인"}), \
             mock.patch.object(bot, "fetch_usdt_krw", return_value=1358.0), \
             mock.patch.object(bot, "scan_mexc", return_value=[]), \
             mock.patch.object(bot, "evaluate_candidate", return_value=entry), \
             mock.patch.object(bot, "fetch_fear_greed", return_value=None), \
             mock.patch.object(bot, "call_gemini", return_value=(plan, "mock-model")):
            rc = bot.run_cycle(now=self.now)
        self.assertEqual(rc, 0)
        st = bot.load_state()
        self.assertEqual(len(st["trades"]), 1)
        self.assertEqual(st["trades"][0]["action"], "BUY")
        self.assertIn("UPBIT:KRW-DOGE", st["positions"])
        self.assertEqual(st["risk"]["daily"]["date"], "2027-01-02")
        self.assertEqual(st["risk"]["daily"]["day_start_equity_krw"], 100000.0)
        self.assertFalse(st["watch"].get("ticks"))  # 기본 실행은 1회 사이클 후 종료 (watch 상태 건드리지 않음)

    def test_run_cycle_rule_exit_persists_even_if_gemini_fails(self):
        # 트레일링 스탑 발동 상태로 시작, Gemini 는 503 실패
        self.put_position("UPBIT:KRW-DOGE", "DOGE", volume=100.0, avg_krw=100.0, price_krw=100.0, invested=10000.0)
        self.state["positions"]["UPBIT:KRW-DOGE"]["peak_price_krw"] = 104.0
        self.state["cash_krw"] = 90000.0
        bot.save_state(self.state)
        scan = [self.scan_item("UPBIT", "KRW-DOGE", "DOGE", 101.0, 1.0, 5e8)]
        entry = {
            "exchange": "UPBIT", "pair": "KRW-DOGE", "symbol": "DOGE", "name": "도지코인",
            "quote": "KRW", "price": 101.0, "price_native": 101.0, "price_krw": 101.0,
            "usdt_krw": None, "change_24h_pct": 1.0, "change_1h_pct": 0.5, "change_4h_pct": 0.1,
            "volume_24h_krw": 5e8, "volume_24h_native": 5e8, "high_24h": 105.0, "low_24h": 95.0,
            "high_24h_native": 105.0, "low_24h_native": 95.0, "rsi14_15m": 30.0, "rsi14_1h": 40.0,
            "ema9_15m": 100.0, "ema21_15m": 101.0, "ema9_1h": 100.0, "ema21_1h": 100.0,
            "last_candle_15m_kst": self.ts, "stale": False, "is_meme": True,
        }
        with mock.patch.object(bot, "scan_upbit", return_value=scan), \
             mock.patch.object(bot, "fetch_upbit_market_names", return_value={"KRW-DOGE": "도지코인"}), \
             mock.patch.object(bot, "fetch_usdt_krw", return_value=1358.0), \
             mock.patch.object(bot, "scan_mexc", return_value=[]), \
             mock.patch.object(bot, "evaluate_candidate", return_value=entry), \
             mock.patch.object(bot, "fetch_fear_greed", return_value=None), \
             mock.patch.object(bot, "call_gemini", side_effect=RuntimeError("Gemini 503")):
            rc = bot.run_cycle(now=self.now)
        self.assertEqual(rc, 1)
        st = bot.load_state()
        self.assertNotIn("UPBIT:KRW-DOGE", st["positions"])
        self.assertEqual(len(st["trades"]), 1)
        self.assertEqual(st["trades"][0]["rule"], "trailing_stop")
        self.assertEqual(bot.load_lessons()["lessons"][-1]["exit_type"], "트레일링 스탑")


if __name__ == "__main__":
    unittest.main(verbosity=2)
