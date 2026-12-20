#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
24/7 AI Autonomous Crypto Paper Trading Bot (Upbit + Gemini)
------------------------------------------------------------
- Reads live Upbit public market data (no Upbit key required) for 5 KRW markets.
- Asks Google Gemini to act as a risk-managed paper trader and return JSON decisions.
- Enforces strict portfolio guardrails in Python and records every action in data/state.json.
- This is a VIRTUAL simulation (1,000,000 KRW virtual seed). No real orders are placed.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
KST = ZoneInfo("Asia/Seoul")
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATE_PATH = DATA_DIR / "state.json"

MARKETS = ["KRW-BTC", "KRW-ETH", "KRW-XRP", "KRW-SOL", "KRW-DOGE"]
COIN_NAMES = {
    "KRW-BTC": "비트코인",
    "KRW-ETH": "이더리움",
    "KRW-XRP": "리플",
    "KRW-SOL": "솔라나",
    "KRW-DOGE": "도지코인",
}

INITIAL_SEED_KRW = 1_000_000
FEE_RATE = 0.0005            # 0.05% Upbit KRW market fee
MIN_ORDER_KRW = 5_000        # Minimum order size (KRW)
MAX_POSITION_RATIO = 0.35    # Max 35% of total equity per single coin
MAX_TRADES = 200             # Keep latest N trades
MAX_LOGS = 100               # Keep latest N analysis logs
MAX_EQUITY_HISTORY = 500     # Keep latest N equity snapshots

UPBIT_BASE = "https://api.upbit.com/v1"
FNG_URL = "https://api.alternative.me/fng/?limit=1"
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash"]

HTTP_HEADERS = {
    "User-Agent": "ai-coin-paper-trader/1.0 (paper trading simulation)",
    "Accept": "application/json",
}


# ----------------------------------------------------------------------------
# Time helpers
# ----------------------------------------------------------------------------
def now_kst() -> datetime:
    return datetime.now(KST)


def iso_kst(dt: datetime | None = None) -> str:
    dt = dt or now_kst()
    return dt.astimezone(KST).isoformat(timespec="seconds")


# ----------------------------------------------------------------------------
# HTTP helpers
# ----------------------------------------------------------------------------
def http_get_json(url: str, params: dict[str, Any] | None = None,
                  timeout: int = 20, retries: int = 3) -> Any:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, params=params, headers=HTTP_HEADERS, timeout=timeout)
            if resp.status_code == 200:
                return resp.json()
            last_err = RuntimeError(f"GET {url} -> HTTP {resp.status_code}")
        except Exception as exc:  # network / JSON errors
            last_err = exc
        if attempt < retries - 1:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Request failed after {retries} attempts: {url}: {last_err}")


# ----------------------------------------------------------------------------
# State persistence
# ----------------------------------------------------------------------------
def default_state() -> dict[str, Any]:
    return {
        "initial_seed_krw": INITIAL_SEED_KRW,
        "cash_krw": float(INITIAL_SEED_KRW),
        "positions": {},          # market -> {volume, avg_price, invested_krw}
        "trades": [],             # latest 200 executed trades
        "logs": [],               # latest 100 AI analysis logs
        "equity_history": [],     # latest 500 equity snapshots
        "fee_rate": FEE_RATE,
        "updated_at": None,
        "model_used": None,
        "summary": {},
        "market": {},
        "fng": None,
    }


def load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as fh:
                state = json.load(fh)
            base = default_state()
            for key, val in base.items():
                state.setdefault(key, val)
            return state
        except Exception as exc:
            print(f"[WARN] Could not read state.json ({exc}); starting from initial state.",
                  file=sys.stderr)
    return default_state()


def save_state(state: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    tmp.replace(STATE_PATH)


# ----------------------------------------------------------------------------
# Upbit public market data
# ----------------------------------------------------------------------------
def fetch_tickers() -> dict[str, dict[str, Any]]:
    data = http_get_json(f"{UPBIT_BASE}/ticker", {"markets": ",".join(MARKETS)})
    out: dict[str, dict[str, Any]] = {}
    for row in data:
        market = row.get("market")
        if market in MARKETS:
            out[market] = {
                "price": float(row.get("trade_price", 0.0)),
                "change_24h_pct": round(float(row.get("signed_change_rate", 0.0)) * 100.0, 2),
                "acc_trade_price_24h": float(row.get("acc_trade_price_24h", 0.0)),
                "acc_trade_volume_24h": float(row.get("acc_trade_volume_24h", 0.0)),
                "high_24h": float(row.get("high_price", 0.0)),
                "low_24h": float(row.get("low_price", 0.0)),
            }
    missing = [m for m in MARKETS if m not in out]
    if missing:
        raise RuntimeError(f"Upbit ticker missing markets: {missing}")
    return out


def fetch_candles(market: str, unit_minutes: int, count: int = 200) -> list[dict[str, Any]]:
    """Fetch minute candles, returned oldest -> newest."""
    rows = http_get_json(
        f"{UPBIT_BASE}/candles/minutes/{unit_minutes}",
        {"market": market, "count": count},
    )
    candles = []
    for r in reversed(rows):  # Upbit returns newest first
        candles.append({
            "ts_kst": r.get("candle_date_time_kst"),
            "open": float(r.get("opening_price", 0.0)),
            "high": float(r.get("high_price", 0.0)),
            "low": float(r.get("low_price", 0.0)),
            "close": float(r.get("trade_price", 0.0)),
            "volume": float(r.get("candle_acc_trade_volume", 0.0)),
            "value": float(r.get("candle_acc_trade_price", 0.0)),
        })
    return candles


def compute_rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder's RSI."""
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_ema(closes: list[float], period: int) -> float | None:
    if len(closes) < period:
        return None
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period
    for price in closes[period:]:
        ema = price * k + ema * (1 - k)
    return round(ema, 4)


def pct_change(new: float, old: float) -> float | None:
    if old is None or old <= 0:
        return None
    return round((new / old - 1.0) * 100.0, 2)


def compute_market_data(tickers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    market_data: dict[str, dict[str, Any]] = {}
    for market in MARKETS:
        c15 = fetch_candles(market, 15, 200)
        c60 = fetch_candles(market, 60, 200)
        closes15 = [c["close"] for c in c15]
        closes60 = [c["close"] for c in c60]
        ticker = tickers[market]
        price = ticker["price"] if ticker["price"] > 0 else (closes15[-1] if closes15 else 0.0)

        # ~1h ago = 4 x 15m candles back, ~4h ago = 16 x 15m candles back
        chg_1h = pct_change(price, closes15[-4]) if len(closes15) >= 4 else None
        chg_4h = pct_change(price, closes15[-16]) if len(closes15) >= 16 else None

        market_data[market] = {
            "name": COIN_NAMES.get(market, market),
            "price": price,
            "change_24h_pct": ticker["change_24h_pct"],
            "change_1h_pct": chg_1h,
            "change_4h_pct": chg_4h,
            "volume_24h_krw": round(ticker["acc_trade_price_24h"]),
            "volume_24h_coin": ticker["acc_trade_volume_24h"],
            "high_24h": ticker["high_24h"],
            "low_24h": ticker["low_24h"],
            "rsi14_15m": compute_rsi(closes15, 14),
            "rsi14_1h": compute_rsi(closes60, 14),
            "ema9_15m": compute_ema(closes15, 9),
            "ema21_15m": compute_ema(closes15, 21),
            "ema9_1h": compute_ema(closes60, 9),
            "ema21_1h": compute_ema(closes60, 21),
            "last_candle_15m_kst": c15[-1]["ts_kst"] if c15 else None,
        }
    return market_data


def fetch_fear_greed() -> dict[str, Any] | None:
    try:
        data = http_get_json(FNG_URL, timeout=10, retries=2)
        item = (data.get("data") or [{}])[0]
        return {
            "value": int(item.get("value")),
            "classification": item.get("value_classification"),
            "timestamp": item.get("timestamp"),
        }
    except Exception as exc:
        print(f"[WARN] Fear & Greed unavailable: {exc}", file=sys.stderr)
        return None


# ----------------------------------------------------------------------------
# Portfolio math
# ----------------------------------------------------------------------------
def coin_value_of(state: dict[str, Any], prices: dict[str, float]) -> float:
    total = 0.0
    for market, pos in state.get("positions", {}).items():
        price = prices.get(market, pos.get("avg_price", 0.0))
        total += float(pos.get("volume", 0.0)) * price
    return total


def portfolio_snapshot(state: dict[str, Any], prices: dict[str, float]) -> dict[str, Any]:
    cash = float(state.get("cash_krw", 0.0))
    coin_value = coin_value_of(state, prices)
    total = cash + coin_value
    seed = float(state.get("initial_seed_krw", INITIAL_SEED_KRW))
    return {
        "total_equity_krw": round(total, 2),
        "cash_krw": round(cash, 2),
        "coin_value_krw": round(coin_value, 2),
        "return_krw": round(total - seed, 2),
        "return_pct": round((total / seed - 1.0) * 100.0, 3) if seed > 0 else 0.0,
    }


# ----------------------------------------------------------------------------
# Gemini analysis
# ----------------------------------------------------------------------------
SYSTEM_PROMPT = """You are "AI Coin Trader", an autonomous crypto paper-trading agent managing a virtual 1,000,000 KRW portfolio on Upbit (Korean won markets). You trade ONLY the 5 markets provided: KRW-BTC, KRW-ETH, KRW-XRP, KRW-SOL, KRW-DOGE. This is a paper-trading simulation: no real money or real orders exist, but you must behave like a disciplined, risk-managed professional trader.

You receive a JSON snapshot each cycle (every ~15 minutes):
- portfolio: total equity, cash, coin value, return vs. the 1,000,000 KRW initial seed
- positions: coins currently held (volume, avg_price, invested_krw, current price, unrealized PnL %)
- market_data: per coin — price, 24h change, 1h/4h change, 24h KRW volume, 24h high/low, RSI(14) on 15m and 1h candles, EMA(9)/EMA(21) on 15m and 1h candles
- fear_greed: Crypto Fear & Greed Index (may be null)
- recent_trades and recent_logs: your own recent actions and reasoning — stay consistent with them

GUARDRAILS (also enforced in Python code — decisions violating them are skipped):
- Minimum order: 5,000 KRW.
- Maximum 35% of total equity in any single coin (a BUY that would push a coin above 35% is cut down or skipped).
- 0.05% fee is charged on every BUY and SELL.
- No shorting, no leverage. You can only hold KRW cash or the 5 coins above.

DECISION SEMANTICS (read carefully):
- action "BUY": ratio (0.0–1.0) is the fraction of your CURRENTLY AVAILABLE CASH to spend on that coin this cycle. Example: 0.2 = spend up to 20% of cash. Keep ratios modest (e.g. 0.05–0.30) so several ideas fit.
- action "SELL": ratio (0.0–1.0) is the fraction of the CURRENTLY HELD quantity of that coin to sell. 1.0 = sell the whole position.
- action "HOLD": ratio must be 0.0.
- You must return exactly one decision for EACH of the 5 markets every cycle.

TRADING STYLE:
- Be selective and disciplined; HOLD is a valid and often correct choice when signals are mixed. Do not overtrade or churn fees.
- Weigh RSI extremes (oversold <30, overbought >70), EMA(9) vs EMA(21) crossovers/alignment on 15m and 1h, short-term momentum (1h/4h change), 24h change, volume, and Fear & Greed.
- Manage risk: take partial profits into strength, cut losers when the thesis breaks, avoid averaging down endlessly, and respect the 35% single-coin cap.
- Write like a calm, consistent risk manager. Never mention being a language model.

OUTPUT:
Return STRICT JSON only (no markdown, no commentary) matching exactly this schema:
{
  "market_summary": "한국어 2~3문장: 지금 시장 상황과 전체 포트폴리오 판단 요약",
  "stance": "AGGRESSIVE" | "NEUTRAL" | "DEFENSIVE",
  "decisions": [
    {"market": "KRW-BTC", "action": "BUY" | "SELL" | "HOLD", "ratio": 0.0, "reason": "한국어 1~2문장 의사결정 근거"},
    ... (one entry for each of the 5 markets)
  ]
}
- "market_summary" and every "reason" MUST be written in natural Korean.
- "stance": AGGRESSIVE = strongly bullish/opportunistic, NEUTRAL = balanced, DEFENSIVE = capital preservation mode.
- "ratio" must be a number between 0.0 and 1.0 (0.0 for HOLD).
"""


def build_context(state: dict[str, Any], market_data: dict[str, dict[str, Any]],
                  fng: dict[str, Any] | None, prices: dict[str, float]) -> dict[str, Any]:
    snap = portfolio_snapshot(state, prices)
    positions_out = {}
    for market, pos in state.get("positions", {}).items():
        price = prices.get(market, pos.get("avg_price", 0.0))
        vol = float(pos.get("volume", 0.0))
        inv = float(pos.get("invested_krw", 0.0))
        value = vol * price
        positions_out[market] = {
            "coin": COIN_NAMES.get(market, market),
            "volume": vol,
            "avg_price": round(float(pos.get("avg_price", 0.0)), 4),
            "invested_krw": round(inv),
            "current_price": price,
            "value_krw": round(value),
            "unrealized_pnl_krw": round(value - inv),
            "unrealized_pnl_pct": round((value / inv - 1.0) * 100.0, 2) if inv > 0 else 0.0,
            "weight_pct": round(value / snap["total_equity_krw"] * 100.0, 1) if snap["total_equity_krw"] > 0 else 0.0,
        }
    recent_trades = [
        {k: t.get(k) for k in ("timestamp", "market", "action", "price", "volume",
                               "amount_krw", "fee_krw", "realized_pnl_krw", "reason")}
        for t in state.get("trades", [])[-6:]
    ]
    recent_logs = [
        {"timestamp": l.get("timestamp"), "stance": l.get("stance"),
         "market_summary": l.get("market_summary")}
        for l in state.get("logs", [])[-3:]
    ]
    return {
        "timestamp_kst": iso_kst(),
        "cycle_note": "New analysis cycle. Decide whether to BUY / SELL / HOLD for each market.",
        "initial_seed_krw": state.get("initial_seed_krw", INITIAL_SEED_KRW),
        "portfolio": snap,
        "guardrails": {
            "min_order_krw": MIN_ORDER_KRW,
            "max_single_position_pct_of_equity": int(MAX_POSITION_RATIO * 100),
            "fee_rate": state.get("fee_rate", FEE_RATE),
            "markets": MARKETS,
        },
        "positions": positions_out,
        "market_data": market_data,
        "fear_greed": fng,
        "recent_trades": recent_trades,
        "recent_logs": recent_logs,
    }


def extract_gemini_text(data: dict[str, Any]) -> str:
    candidates = data.get("candidates") or []
    if not candidates:
        fb = (data.get("promptFeedback") or {}).get("blockReason")
        raise RuntimeError(f"Gemini returned no candidates (blockReason={fb})")
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    texts = [p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")]
    text = "\n".join(t for t in texts if t).strip()
    if not text:
        raise RuntimeError("Gemini returned empty text")
    return text


def parse_json_text(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        # strip ```json ... ``` fences if model ignored mime type
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
        cleaned = cleaned.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            return json.loads(cleaned[start:end + 1])
        raise


def normalize_plan(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Gemini JSON root must be an object")
    stance = str(raw.get("stance", "NEUTRAL")).strip().upper()
    if stance not in ("AGGRESSIVE", "NEUTRAL", "DEFENSIVE"):
        stance = "NEUTRAL"
    summary = str(raw.get("market_summary", "") or "").strip()
    if not summary:
        summary = "시장 요약이 제공되지 않았습니다."

    decisions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw.get("decisions", []) or []:
        if not isinstance(item, dict):
            continue
        market = str(item.get("market", "")).strip().upper()
        if market not in MARKETS or market in seen:
            continue
        seen.add(market)
        action = str(item.get("action", "HOLD")).strip().upper()
        if action not in ("BUY", "SELL", "HOLD"):
            action = "HOLD"
        try:
            ratio = float(item.get("ratio", 0.0) or 0.0)
        except (TypeError, ValueError):
            ratio = 0.0
        ratio = max(0.0, min(1.0, ratio))
        if action == "HOLD":
            ratio = 0.0
        reason = str(item.get("reason", "") or "").strip() or "별도 근거가 제공되지 않았습니다."
        decisions.append({"market": market, "action": action, "ratio": round(ratio, 3), "reason": reason})

    for market in MARKETS:
        if market not in seen:
            decisions.append({
                "market": market, "action": "HOLD", "ratio": 0.0,
                "reason": "AI 응답에 이 종목이 포함되지 않아 관망했습니다.",
            })
    # Stable order by MARKETS
    decisions.sort(key=lambda d: MARKETS.index(d["market"]))
    return {"stance": stance, "market_summary": summary, "decisions": decisions}


def call_gemini(context: dict[str, Any]) -> tuple[dict[str, Any], str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is not set")

    user_text = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    last_err: Exception | None = None

    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        gen_cfg: dict[str, Any] = {
            "response_mime_type": "application/json",
            "temperature": 0.35,
            "maxOutputTokens": 4096,
        }
        if model.startswith("gemini-2.5"):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        elif model == "gemini-3.8-flash":
            # keep latency low for the 15-minute cycle
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "low"}
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": gen_cfg,
        }
        for attempt in range(2):
            try:
                resp = requests.post(
                    url,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=payload,
                    timeout=90,
                )
                if resp.status_code != 200:
                    snippet = resp.text[:300].replace(api_key, "[redacted]")
                    last_err = RuntimeError(f"{model} HTTP {resp.status_code}: {snippet}")
                    print(f"[WARN] {last_err}", file=sys.stderr)
                    # 400 (e.g. thinkingConfig unsupported) or 404 -> try next model
                    if resp.status_code in (400, 404):
                        break
                    time.sleep(2)
                    continue
                data = resp.json()
                text = extract_gemini_text(data)
                plan = normalize_plan(parse_json_text(text))
                return plan, model
            except Exception as exc:
                last_err = exc
                print(f"[WARN] Gemini call failed ({model}, attempt {attempt + 1}): {exc}",
                      file=sys.stderr)
                time.sleep(2)
    raise RuntimeError(f"All Gemini models failed: {last_err}")


# ----------------------------------------------------------------------------
# Guardrail-enforced execution
# ----------------------------------------------------------------------------
def execute_decisions(state: dict[str, Any], decisions: list[dict[str, Any]],
                      prices: dict[str, float], stance: str, ts: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    fee_rate = float(state.get("fee_rate", FEE_RATE))
    positions: dict[str, dict[str, float]] = state.setdefault("positions", {})
    initial_seed = float(state.get("initial_seed_krw", INITIAL_SEED_KRW))

    coin_val = coin_value_of(state, prices)
    total_equity = float(state["cash_krw"]) + coin_val
    if total_equity <= 0:
        total_equity = initial_seed

    executed_trades: list[dict[str, Any]] = []
    decision_records: list[dict[str, Any]] = []

    for d in decisions:
        market = d["market"]
        action = d["action"]
        ratio = float(d["ratio"])
        reason = d["reason"]
        price = float(prices.get(market, 0.0))
        record = {"market": market, "coin": COIN_NAMES.get(market, market),
                  "action": action, "ratio": ratio, "reason": reason, "result": "HOLD"}

        if action == "HOLD" or ratio <= 0 or price <= 0:
            if action != "HOLD":
                record["result"] = "SKIPPED (ratio 0 또는 시세 없음)"
            decision_records.append(record)
            continue

        if action == "BUY":
            pos = positions.get(market)
            cur_value = float(pos["volume"]) * price if pos else 0.0
            room = max(0.0, total_equity * MAX_POSITION_RATIO - cur_value)
            cash = float(state["cash_krw"])
            # ratio = fraction of available cash to spend; amount is gross coin purchase value (fee extra)
            budget = min(cash * ratio, room, cash / (1.0 + fee_rate))
            if budget < MIN_ORDER_KRW:
                if room < MIN_ORDER_KRW:
                    record["result"] = f"SKIPPED (35% 단일 종목 한도 소진: 여유 {room:,.0f}원)"
                elif cash * ratio < MIN_ORDER_KRW:
                    record["result"] = f"SKIPPED (최소 주문 금액 5,000원 미만: {cash * ratio:,.0f}원)"
                else:
                    record["result"] = "SKIPPED (가용 금액 부족)"
                decision_records.append(record)
                continue

            amount = round(budget, 2)
            fee = round(amount * fee_rate, 2)
            total_cost = amount + fee
            if total_cost > cash:
                amount = round(cash / (1.0 + fee_rate), 2)
                fee = round(amount * fee_rate, 2)
                total_cost = amount + fee
            if amount < MIN_ORDER_KRW:
                record["result"] = "SKIPPED (최소 주문 금액 5,000원 미만)"
                decision_records.append(record)
                continue

            volume = round(amount / price, 8)
            if volume <= 0:
                record["result"] = "SKIPPED (수량 0)"
                decision_records.append(record)
                continue

            state["cash_krw"] = round(cash - total_cost, 2)
            old_vol = float(pos["volume"]) if pos else 0.0
            old_inv = float(pos["invested_krw"]) if pos else 0.0
            new_vol = round(old_vol + volume, 8)
            new_inv = round(old_inv + total_cost, 2)  # cost basis includes fee
            positions[market] = {
                "volume": new_vol,
                "avg_price": round(new_inv / new_vol, 4) if new_vol > 0 else price,
                "invested_krw": new_inv,
            }
            trade = {
                "timestamp": ts,
                "market": market,
                "coin": COIN_NAMES.get(market, market),
                "action": "BUY",
                "price": price,
                "volume": volume,
                "amount_krw": round(amount, 2),
                "fee_krw": fee,
                "total_krw": round(total_cost, 2),
                "realized_pnl_krw": None,
                "reason": reason,
                "stance": stance,
                "cash_after_krw": state["cash_krw"],
            }
            executed_trades.append(trade)
            record["result"] = f"EXECUTED BUY {amount:,.0f}원 ({volume} {market.split('-')[1]})"
            record["trade"] = trade
            decision_records.append(record)

        elif action == "SELL":
            pos = positions.get(market)
            if not pos or float(pos.get("volume", 0.0)) <= 0:
                record["result"] = "SKIPPED (보유 수량 없음)"
                decision_records.append(record)
                continue
            held = float(pos["volume"])
            volume = round(held * ratio, 8)
            if volume <= 0:
                record["result"] = "SKIPPED (매도 수량 0)"
                decision_records.append(record)
                continue
            if volume > held:  # never oversell
                volume = held
            gross = volume * price
            if gross < MIN_ORDER_KRW and ratio < 1.0:
                record["result"] = f"SKIPPED (최소 주문 금액 5,000원 미만: {gross:,.0f}원)"
                decision_records.append(record)
                continue
            fee = round(gross * fee_rate, 2)
            net = round(gross - fee, 2)
            cost_basis = float(pos.get("invested_krw", 0.0)) * (volume / held)
            realized = round(net - cost_basis, 2)

            remain_vol = round(held - volume, 8)
            remain_inv = round(float(pos.get("invested_krw", 0.0)) - cost_basis, 2)
            if remain_vol <= 1e-8 or remain_inv <= 0:
                positions.pop(market, None)
            else:
                positions[market] = {
                    "volume": remain_vol,
                    "avg_price": round(remain_inv / remain_vol, 4),
                    "invested_krw": remain_inv,
                }
            state["cash_krw"] = round(float(state["cash_krw"]) + net, 2)
            trade = {
                "timestamp": ts,
                "market": market,
                "coin": COIN_NAMES.get(market, market),
                "action": "SELL",
                "price": price,
                "volume": volume,
                "amount_krw": round(gross, 2),
                "fee_krw": fee,
                "total_krw": net,
                "realized_pnl_krw": realized,
                "reason": reason,
                "stance": stance,
                "cash_after_krw": state["cash_krw"],
            }
            executed_trades.append(trade)
            record["result"] = f"EXECUTED SELL {gross:,.0f}원 (손익 {realized:+,.0f}원)"
            record["trade"] = trade
            decision_records.append(record)

    return executed_trades, decision_records


# ----------------------------------------------------------------------------
# Main cycle
# ----------------------------------------------------------------------------
def run_cycle() -> int:
    ts = iso_kst()
    state = load_state()

    print(f"[{ts}] AI Coin Paper Trader cycle start")

    tickers = fetch_tickers()
    market_data = compute_market_data(tickers)
    fng = fetch_fear_greed()
    prices = {m: float(market_data[m]["price"]) for m in MARKETS}

    before = portfolio_snapshot(state, prices)
    context = build_context(state, market_data, fng, prices)

    try:
        plan, model_used = call_gemini(context)
    except Exception as exc:
        print(f"[ERROR] Gemini analysis failed: {exc}", file=sys.stderr)
        return 1

    executed, decision_records = execute_decisions(
        state, plan["decisions"], prices, plan["stance"], ts
    )

    after = portfolio_snapshot(state, prices)

    # ---- Record trades (keep latest 200) ----
    state.setdefault("trades", []).extend(executed)
    state["trades"] = state["trades"][-MAX_TRADES:]

    # ---- Record analysis log (keep latest 100) ----
    log_entry = {
        "timestamp": ts,
        "stance": plan["stance"],
        "market_summary": plan["market_summary"],
        "decisions": decision_records,
        "trades_executed": [
            {k: t.get(k) for k in ("market", "coin", "action", "price", "volume",
                                   "amount_krw", "fee_krw", "realized_pnl_krw", "reason")}
            for t in executed
        ],
        "portfolio": after,
        "fear_greed": fng,
        "model": model_used,
    }
    state.setdefault("logs", []).append(log_entry)
    state["logs"] = state["logs"][-MAX_LOGS:]

    # ---- Record equity snapshot (keep latest 500) ----
    equity_entry = {
        "timestamp": ts,
        "total_equity_krw": after["total_equity_krw"],
        "cash_krw": after["cash_krw"],
        "coin_value_krw": after["coin_value_krw"],
        "return_pct": round(after["return_pct"], 2),
        "btc_price": prices.get("KRW-BTC"),
    }
    state.setdefault("equity_history", []).append(equity_entry)
    state["equity_history"] = state["equity_history"][-MAX_EQUITY_HISTORY:]

    # ---- Update top-level snapshots for the dashboard ----
    state["updated_at"] = ts
    state["model_used"] = model_used
    state["summary"] = after
    state["fng"] = fng
    state["market"] = {
        m: {
            "name": COIN_NAMES.get(m, m),
            "price": market_data[m]["price"],
            "change_24h_pct": market_data[m]["change_24h_pct"],
            "change_1h_pct": market_data[m]["change_1h_pct"],
            "change_4h_pct": market_data[m]["change_4h_pct"],
            "rsi14_15m": market_data[m]["rsi14_15m"],
            "rsi14_1h": market_data[m]["rsi14_1h"],
            "ema9_1h": market_data[m]["ema9_1h"],
            "ema21_1h": market_data[m]["ema21_1h"],
            "volume_24h_krw": market_data[m]["volume_24h_krw"],
        }
        for m in MARKETS
    }

    save_state(state)

    # ---- Console summary (no secrets) ----
    print(f"[{ts}] stance={plan['stance']} model={model_used}")
    print(f"  summary: {plan['market_summary']}")
    for rec in decision_records:
        print(f"  - {rec['market']} {rec['action']} ratio={rec['ratio']} -> {rec['result']}")
        print(f"      reason: {rec['reason']}")
    print(f"  executed trades: {len(executed)}")
    print(f"  total equity: {after['total_equity_krw']:,.0f} KRW "
          f"(cash {after['cash_krw']:,.0f} / coins {after['coin_value_krw']:,.0f}, "
          f"return {after['return_pct']:+.2f}%)")
    return 0


def main() -> None:
    sys.exit(run_cycle())


if __name__ == "__main__":
    main()
