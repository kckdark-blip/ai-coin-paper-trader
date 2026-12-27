#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
24/7 AI Autonomous Crypto Paper Trading Bot v2 — Upbit (KRW) + MEXC (USDT) + Gemini
------------------------------------------------------------------------------------
- Every ~15 minutes the bot scans the market on its own (no fixed coin list):
    * Upbit: top ~20 KRW markets ranked by 24h KRW trade value (acc_trade_price_24h)
    * MEXC : top ~15 USDT spot pairs ranked by 24h quote volume
    * Stablecoins / leveraged tokens are filtered out; EVERY coin currently held in
      `positions` is always included so open positions are never dropped.
- 🐸 밈코인 위주 초단타 회전 모드 (MEME_SCALP): the scanner FIRST picks meme-coin
  candidates (MEME_COINS pool, 24h trade value >= MEME_MIN_VOLUME_KRW) and fills the
  remaining evaluation slots with top-volume alts; the AI is prompted to prefer meme
  setups (+5~12% quick take-profit / -8~10% disciplined stop-loss / momentum-fade
  rotation) and to rotate legacy non-meme positions naturally instead of force-selling.
- Fetches 15m / 1h candles for the top candidates (meme-priority: up to 10 Upbit memes + 6 MEXC
  memes, then top-volume alts to fill 14 Upbit + 10 MEXC slots, + held)
  and computes RSI(14), EMA(9)/EMA(21), 1h / 4h momentum.
- Asks Google Gemini to manage a virtual 100,000 KRW portfolio across both exchanges.
  Position sizing is fully autonomous: from tiny probes up to 100% all-in ("몰빵").
- MEXC USDT prices and PnL are converted to KRW with the live Upbit KRW-USDT rate so
  the whole portfolio is accounted in a single KRW ledger.
- If MEXC returns HTTP 403/451 (geo-block) on a runner, the bot records
  mexc_status="unavailable" and keeps running on Upbit without crashing.
- Protected coins (state.json -> config.protected_coins, or the PROTECTED_COINS env var):
  coins the user ALREADY holds outside the bot. They are completely excluded from the
  scan, candidate list, AI decisions, BUY and SELL execution — the bot only ever manages
  its own 100,000 KRW seed and the positions the bot itself opened (`positions`).
- SPOT-ONLY (현물 전용): 100% 현물(Spot) 매매만 수행하며 마진·선물·레버리지·공매도 거래는
  절대 금지 (state.json -> config.spot_only = true, always forced).
  No margin, no futures, no leverage, no shorting.
- This is a VIRTUAL simulation. No real orders are ever placed.
"""

from __future__ import annotations

import json
import os
import re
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
VERSION = 2
KST = ZoneInfo("Asia/Seoul")
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATE_PATH = DATA_DIR / "state.json"

INITIAL_SEED_KRW = 100_000      # v2: 10만 원 시드
FEE_RATE = 0.0005               # 0.05% taker fee (Upbit KRW / MEXC USDT spot standard)
MIN_ORDER_KRW = 5_000           # Minimum order on Upbit (KRW)
MIN_ORDER_USDT = 5.0            # Minimum order on MEXC (~5 USDT)

# Coins the user already holds outside the bot: NEVER scanned, bought, sold or touched.
# Edit state.json -> config.protected_coins (e.g. ["BTC", "ETH"] or ["UPBIT:KRW-BTC"])
# or pass the PROTECTED_COINS env var as a comma-separated list.
DEFAULT_PROTECTED_COINS: list[str] = ["BABYDOGE", "1MBABYDOGE"]
PROTECTED_NOTE = ("사용자가 기존에 홀딩 중인 종목 — 봇은 이 코인들을 스캔·매수·매도·손절 대상에서 "
                  "완전히 제외하며 절대 건드리지 않습니다. 봇은 자기 시드와 자기가 연 포지션만 관리합니다.")

# Spot-only rule (현물 전용) — always enforced, never configurable off.
SPOT_ONLY_NOTE = "100% 현물(Spot) 매매만 수행하며 마진·선물·레버리지·공매도 거래는 절대 금지."
FORBIDDEN_TRADE_ACTIONS = {"SHORT", "LONG", "LEVERAGE", "MARGIN", "FUTURES", "PERP", "SWAP",
                           "OPEN_SHORT", "OPEN_LONG", "SHORT_SELL"}
FORBIDDEN_TRADE_FLAGS = {"short", "margin", "futures", "perp", "swap", "isolated", "cross"}

SCAN_UPBIT_TOP = 20             # Dashboard: show top 20 KRW markets by 24h trade value
SCAN_MEXC_TOP = 15              # Dashboard: show top 15 USDT pairs by 24h quote volume
EVAL_UPBIT_TOP = 14             # Upbit evaluation slots: meme-priority (up to 10) + top-volume alts to fill
EVAL_MEXC_TOP = 10              # MEXC evaluation slots: meme-priority (up to 6) + top-volume alts to fill
EVAL_UPBIT_MEME_TOP = 10        # 🐸 Meme candidates prioritised on Upbit
EVAL_MEXC_MEME_TOP = 6          # 🐸 Meme candidates prioritised on MEXC
MEME_MIN_VOLUME_KRW = 100_000_000   # 🐸 Meme candidate minimum 24h trade value (1억 원) — filters dust

# ----------------------------------------------------------------------------
# 🐸 밈코인 위주 초단타 회전 모드 (MEME_SCALP) — strategy text for state/config/dashboard
# ----------------------------------------------------------------------------
STRATEGY_MODE = "MEME_SCALP"
STRATEGY_NOTE = ("밈코인 위주 초단타 회전 모드 — 24h 거래대금 1억 원 이상 밈코인을 우선 후보로 편성해 "
                 "15분·1시간 단기 셋업으로 회전합니다. 빠른 익절(+5~12%)·규율 있는 손절(-8~10%), "
                 "모멘텀 둔화 시 즉시 교체. 기존 비밈코인 보유 포지션은 강제 청산하지 않고 자연스럽게 "
                 "익절·교체하며 밈코인 비중을 늘립니다. (현물 전용 · 보호 종목 절대 제외)")

# Meme-coin universe (base symbols, upper-case). Upbit KRW + MEXC USDT listed meme coins.
MEME_COINS: set[str] = {
    # Upbit KRW listed / majors
    "DOGE", "SHIB", "PEPE", "TRUMP", "NOT", "PENGU", "PUMP", "TOSHI", "MOODENG", "MEW", "SPX", "WIF",
    "MEME", "MEME2", "ANIME",
    # broader MEXC / global meme pool
    "BONK", "FLOKI", "POPCAT", "PNUT", "BRETT", "BOME", "NEIRO", "TURBO", "ACT", "MOG", "FARTCOIN",
    "GOAT", "DOGS", "MUBARAK", "BAN", "BANANAS31", "AI16Z", "PONKE", "WEN", "SLERF", "MYRO", "BILLY",
    "MICHI", "CHILLGUY", "GIGA", "WOJAK", "PIPPIN", "ZEREBRO", "ARC", "DEGEN", "HIGHER", "BASED", "RATS",
}
# User-held protected coins — NEVER part of the meme trading universe (hard excluded).
MEME_NEVER_TRADE: set[str] = {"BABYDOGE", "1MBABYDOGE"}

MAX_TRADES = 200                # Keep latest N trades
MAX_LOGS = 100                  # Keep latest N analysis logs
MAX_EQUITY_HISTORY = 500        # Keep latest N equity snapshots

UPBIT_BASE = "https://api.upbit.com/v1"
MEXC_BASE = "https://api.mexc.com/api/v3"
FNG_URL = "https://api.alternative.me/fng/?limit=1"
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]

HTTP_HEADERS = {
    "User-Agent": "ai-coin-paper-trader/2.0 (paper trading simulation)",
    "Accept": "application/json",
}

# Display-name fallbacks (Upbit's own Korean names take precedence when available)
COIN_NAMES = {
    "BTC": "비트코인", "ETH": "이더리움", "XRP": "리플", "SOL": "솔라나", "DOGE": "도지코인",
    "BNB": "바이낸스코인", "ADA": "에이다", "TRX": "트론", "LTC": "라이트코인", "BCH": "비트코인캐시",
    "XLM": "스텔라루멘", "LINK": "체인링크", "AVAX": "아발란체", "SUI": "수이", "NEAR": "니어",
    "UNI": "유니스왑", "ENA": "에테나", "PEPE": "페페", "WLD": "월드코인", "FET": "페치",
    "HYPE": "하이퍼리퀴드", "TAO": "비탈릭", "PUMP": "펌프펀", "INJ": "인젝티브", "GALA": "갈라",
    "SHIB": "시바이누", "NOT": "낫코인", "PENGU": "펏지펭귄", "TOSHI": "토시", "MEME2": "밈코인",
    "ANIME": "애니메코인", "BONK": "본크", "WIF": "도그위프햇", "FLOKI": "플로키", "WOJAK": "워작",
    "FIL": "파일코인", "HBAR": "헤데라", "TRUMP": "오피셜트럼프", "AERO": "에어로드롬", "STRK": "스타크넷",
    "ZRO": "레이어제로", "ETHFI": "이더파이", "XPL": "플라즈마", "LIT": "리트", "SC": "시아코인",
    "EGLD": "멀티버스X", "IQ": "아이큐", "WLFI": "월드리버티파이낸셜", "MMT": "모멘텀",
}

# Stablecoins / pegged assets that should never be traded as "coins"
STABLE_BASES = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD", "BUSD", "USDE", "USDD", "USDS", "PYUSD",
    "USDP", "GUSD", "FRAX", "UST", "USTC", "EUR", "EURC", "EURT", "AEUR", "RLUSD",
    "LUSD", "SUSD", "OUSD", "USD1", "USDJ", "USDX", "USDR", "USDF", "EUSD", "CRVUSD",
    "TGBP", "XSGD", "IDRT", "BIDR", "JPYC", "USAT", "XUSD", "USDG", "USDL", "USDM",
    "USDO", "DOLA", "MIM", "XAUT", "PAXG", "USDY", "BUCK", "TCUSD",
}
# Real coins whose ticker happens to end in "UP" / "DOWN"
LEVERAGED_NAMES_ALLOW = {"JUP", "SYRUP"}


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
            # Geo-block / forbidden / not found: retrying will not help
            if resp.status_code in (400, 401, 403, 404, 451):
                break
        except Exception as exc:  # network / JSON errors
            last_err = exc
        if attempt < retries - 1:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Request failed: {url}: {last_err}")


# ----------------------------------------------------------------------------
# Key helpers  (positions & markets are keyed "UPBIT:KRW-BTC", "MEXC:BTCUSDT")
# ----------------------------------------------------------------------------
def make_key(exchange: str, pair: str) -> str:
    return f"{exchange}:{pair}"


def split_key(key: str) -> tuple[str, str]:
    if ":" in key:
        ex, _, pair = key.partition(":")
        return ex.upper(), pair
    return "UPBIT", key


# ----------------------------------------------------------------------------
# Protected coins (user's existing holdings — the bot must never touch them)
# ----------------------------------------------------------------------------
def get_protected_coins(state: dict[str, Any]) -> list[str]:
    """Protected entries from state.json -> config.protected_coins (+ PROTECTED_COINS env)."""
    cfg = state.get("config") or {}
    coins = cfg.get("protected_coins") or []
    if isinstance(coins, str):
        coins = [c.strip() for c in coins.split(",") if c.strip()]
    raw: list[Any] = list(coins) if isinstance(coins, list) else []
    env_val = os.environ.get("PROTECTED_COINS", "")
    if env_val:
        raw.extend(c.strip() for c in env_val.split(",") if c.strip())
    out: list[str] = []
    seen: set[str] = set()
    for c in raw:
        if not isinstance(c, str):
            continue
        norm = c.strip().upper()
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _protected_entry(entry: str) -> tuple[str, str | None, str]:
    """Parse a protected entry into (kind, exchange, value).

    - 'UPBIT:KRW-BTC' -> ('pair', 'UPBIT', 'KRW-BTC')
    - 'KRW-BTC'       -> ('pair', 'UPBIT', 'KRW-BTC')
    - 'BTCUSDT'       -> ('pair', 'MEXC', 'BTCUSDT')
    - 'BTC'           -> ('symbol', None, 'BTC')  (blocks the coin on EVERY exchange)
    """
    u = entry.strip().upper()
    if ":" in u:
        ex, _, pair = u.partition(":")
        return "pair", ex, pair
    if "-" in u:
        return "pair", "UPBIT", u
    if u.endswith("USDT") and len(u) > 4:
        return "pair", "MEXC", u
    return "symbol", None, u


def is_protected(exchange: str, pair: str, symbol: str,
                 protected: list[str] | None) -> bool:
    if not protected:
        return False
    ex = (exchange or "").upper()
    pr = (pair or "").upper()
    sym = (symbol or "").upper()
    for entry in protected:
        kind, p_ex, val = _protected_entry(entry)
        if kind == "pair":
            if p_ex == ex and val == pr:
                return True
        elif kind == "symbol":
            if val == sym:
                return True
    return False


def pair_symbol(exchange: str, pair: str) -> str:
    pr = (pair or "").upper()
    if exchange == "UPBIT" and "-" in pr:
        return pr.split("-", 1)[1]
    if exchange == "MEXC" and pr.endswith("USDT") and len(pr) > 4:
        return pr[:-4]
    return pr


def is_meme_symbol(symbol: str) -> bool:
    """True if the base symbol belongs to the 🐸 meme-coin universe.

    Protected user-held coins (BABYDOGE / 1MBABYDOGE) are NEVER meme candidates —
    even if someone adds them to MEME_COINS later.
    """
    sym = (symbol or "").upper().strip()
    if not sym or sym in MEME_NEVER_TRADE:
        return False
    return sym in MEME_COINS


def is_stable_or_leveraged(base: str) -> bool:
    b = (base or "").upper().strip()
    if not b:
        return True
    if b in STABLE_BASES:
        return True
    if b.startswith("USD") or b.endswith("USD"):
        return True
    if re.search(r"(2L|2S|3L|3S|5L|5S)$", b):
        return True
    if re.search(r"(UP|DOWN)$", b) and b not in LEVERAGED_NAMES_ALLOW:
        return True
    return False


# ----------------------------------------------------------------------------
# State persistence
# ----------------------------------------------------------------------------
def default_state() -> dict[str, Any]:
    return {
        "version": VERSION,
        "initial_seed_krw": INITIAL_SEED_KRW,
        "cash_krw": float(INITIAL_SEED_KRW),
        "positions": {},          # "UPBIT:KRW-BTC" -> {volume, avg_price, ...}
        "trades": [],             # latest 200 executed trades
        "logs": [],               # latest 100 AI analysis logs
        "equity_history": [],     # latest 500 equity snapshots
        "fee_rate": FEE_RATE,
        "updated_at": None,
        "model_used": None,
        "summary": {},
        "market": {},             # unified key -> last evaluated market snapshot
        "scanner": {},            # last scan result (top lists + evaluated candidates)
        "usdt_krw": None,         # live KRW-USDT rate from Upbit
        "mexc_status": None,      # "ok" | "unavailable"
        "exchange_status": {},
        "fng": None,
        "config": {
            "spot_only": True,                                 # 💎 현물 전용 — 마진·선물·레버리지·공매도 절대 금지
            "spot_only_note": SPOT_ONLY_NOTE,
            "protected_coins": list(DEFAULT_PROTECTED_COINS),  # 사용자 기존 홀딩 — 봇 절대 개입 금지
            "protected_note": PROTECTED_NOTE,
            "strategy_mode": STRATEGY_MODE,                    # 🐸 밈코인 위주 초단타 회전 모드
            "strategy_note": STRATEGY_NOTE,
        },
    }


def load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as fh:
                state = json.load(fh)
            if int(state.get("version", 1)) != VERSION:
                # v1 -> v2: fresh 100,000 KRW restart (v2 resets the ledger cleanly)
                print(f"[INFO] Legacy state version {state.get('version', 1)} detected; "
                      f"starting fresh v2 state with {INITIAL_SEED_KRW:,} KRW seed.",
                      file=sys.stderr)
                return default_state()
            base = default_state()
            for key, val in base.items():
                state.setdefault(key, val)
            # Ensure the protection config always exists and is well-formed
            cfg = state.get("config")
            if not isinstance(cfg, dict):
                cfg = {}
                state["config"] = cfg
            coins = cfg.get("protected_coins")
            if isinstance(coins, str):
                coins = [c.strip() for c in coins.split(",") if c.strip()]
            if not isinstance(coins, list):
                coins = list(DEFAULT_PROTECTED_COINS)
            cfg["protected_coins"] = [str(c).strip() for c in coins if str(c).strip()]
            cfg.setdefault("protected_note", PROTECTED_NOTE)
            # 🐸 밈코인 위주 초단타 회전 모드 표시 (구 state.json 호환 — 없으면 채워 넣기만 함)
            cfg.setdefault("strategy_mode", STRATEGY_MODE)
            cfg.setdefault("strategy_note", STRATEGY_NOTE)
            # 💎 현물 전용 규칙은 항상 강제 — state.json 에 false 가 적혀 있어도 True 로 덮어쓴다
            cfg["spot_only"] = True
            cfg["spot_only_note"] = SPOT_ONLY_NOTE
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
# Market scanners
# ----------------------------------------------------------------------------
def scan_upbit(protected: list[str] | None = None) -> list[dict[str, Any]]:
    """All Upbit KRW markets, ranked by 24h KRW trade value, filtered (incl. protected)."""
    rows = http_get_json(f"{UPBIT_BASE}/ticker/all", {"quote_currencies": "KRW"}, timeout=25)
    items: list[dict[str, Any]] = []
    for r in rows or []:
        market = str(r.get("market", ""))
        if not market.startswith("KRW-"):
            continue
        base = market.split("-", 1)[1]
        if is_stable_or_leveraged(base):
            continue
        if is_protected("UPBIT", market, base, protected):
            continue
        try:
            price = float(r.get("trade_price") or 0.0)
            volume_krw = float(r.get("acc_trade_price_24h") or 0.0)
            chg = float(r.get("signed_change_rate") or 0.0) * 100.0
            high = float(r.get("high_price") or 0.0)
            low = float(r.get("low_price") or 0.0)
            vol_coin = float(r.get("acc_trade_volume_24h") or 0.0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or volume_krw <= 0:
            continue
        items.append({
            "exchange": "UPBIT",
            "pair": market,
            "symbol": base,
            "name": COIN_NAMES.get(base, base),
            "quote": "KRW",
            "price_native": price,
            "price_krw": price,
            "change_24h_pct": round(chg, 2),
            "volume_24h_native": volume_krw,
            "volume_24h_krw": round(volume_krw),
            "volume_24h_coin": vol_coin,
            "high_native": high,
            "low_native": low,
            "is_meme": is_meme_symbol(base),
        })
    items.sort(key=lambda x: x["volume_24h_krw"], reverse=True)
    return items


def build_upbit_item(row: dict[str, Any]) -> dict[str, Any] | None:
    """Build a scan item from a single Upbit /ticker row (held-coin fallback)."""
    market = str(row.get("market", ""))
    if not market.startswith("KRW-"):
        return None
    base = market.split("-", 1)[1]
    try:
        price = float(row.get("trade_price") or 0.0)
        volume_krw = float(row.get("acc_trade_price_24h") or 0.0)
        chg = float(row.get("signed_change_rate") or 0.0) * 100.0
        high = float(row.get("high_price") or 0.0)
        low = float(row.get("low_price") or 0.0)
        vol_coin = float(row.get("acc_trade_volume_24h") or 0.0)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    return {
        "exchange": "UPBIT", "pair": market, "symbol": base,
        "name": COIN_NAMES.get(base, base), "quote": "KRW",
        "price_native": price, "price_krw": price,
        "change_24h_pct": round(chg, 2),
        "volume_24h_native": volume_krw, "volume_24h_krw": round(volume_krw),
        "volume_24h_coin": vol_coin, "high_native": high, "low_native": low,
        "is_meme": is_meme_symbol(base),
    }


def fetch_upbit_market_names() -> dict[str, str]:
    try:
        rows = http_get_json(f"{UPBIT_BASE}/market/all", {"isDetails": "false"}, timeout=20)
        return {
            str(r.get("market")): (r.get("korean_name") or r.get("english_name") or str(r.get("market")))
            for r in rows or []
            if str(r.get("market", "")).startswith("KRW-")
        }
    except Exception as exc:
        print(f"[WARN] Upbit market names unavailable: {exc}", file=sys.stderr)
        return {}


def fetch_usdt_krw(state: dict[str, Any]) -> float | None:
    """Live KRW-USDT rate from Upbit (falls back to last stored rate)."""
    try:
        data = http_get_json(f"{UPBIT_BASE}/ticker", {"markets": "KRW-USDT"}, timeout=15)
        rate = float(data[0].get("trade_price", 0.0))
        if rate > 0:
            return round(rate, 2)
    except Exception as exc:
        print(f"[WARN] KRW-USDT rate unavailable: {exc}", file=sys.stderr)
    stored = state.get("usdt_krw")
    try:
        if stored and float(stored) > 0:
            return float(stored)
    except (TypeError, ValueError):
        pass
    return None


def krw_convert(native: float, rate: float) -> float:
    """Convert a native price to KRW with sensible precision (no float noise)."""
    v = float(native) * float(rate)
    if abs(v) >= 1:
        return round(v, 2)
    return round(v, 8)


def build_mexc_item(row: dict[str, Any], usdt_krw: float) -> dict[str, Any] | None:
    sym = str(row.get("symbol", "")).upper()
    if not sym.endswith("USDT") or sym == "USDT":
        return None
    base = sym[:-4]
    if is_stable_or_leveraged(base):
        return None
    try:
        price = float(row.get("lastPrice") or 0.0)
        quote_volume = float(row.get("quoteVolume") or 0.0)
        chg = float(row.get("priceChangePercent") or 0.0)
        high = float(row.get("highPrice") or 0.0)
        low = float(row.get("lowPrice") or 0.0)
    except (TypeError, ValueError):
        return None
    if price <= 0 or quote_volume <= 0:
        return None
    rate = float(usdt_krw)
    return {
        "exchange": "MEXC", "pair": sym, "symbol": base,
        "name": COIN_NAMES.get(base, base), "quote": "USDT",
        "price_native": price, "price_krw": krw_convert(price, rate),
        "change_24h_pct": round(chg, 2),
        "volume_24h_native": quote_volume,
        "volume_24h_krw": round(quote_volume * rate),
        "high_native": high, "low_native": low,
        "usdt_krw": rate,
        "is_meme": is_meme_symbol(base),
    }


def scan_mexc(usdt_krw: float, protected: list[str] | None = None) -> list[dict[str, Any]]:
    """All MEXC USDT spot pairs, ranked by 24h quote volume, filtered (incl. protected)."""
    rows = http_get_json(f"{MEXC_BASE}/ticker/24hr", timeout=30)
    items: list[dict[str, Any]] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        item = build_mexc_item(r, usdt_krw)
        if item and not is_protected("MEXC", item["pair"], item["symbol"], protected):
            items.append(item)
    items.sort(key=lambda x: x["volume_24h_native"], reverse=True)
    return items


def fetch_mexc_single_ticker(pair: str, usdt_krw: float) -> dict[str, Any] | None:
    try:
        row = http_get_json(f"{MEXC_BASE}/ticker/24hr", {"symbol": pair}, timeout=15, retries=2)
        if isinstance(row, list):
            row = row[0] if row else None
        if isinstance(row, dict):
            return build_mexc_item(row, usdt_krw)
    except Exception as exc:
        print(f"[WARN] MEXC single ticker {pair} failed: {exc}", file=sys.stderr)
    return None


def fetch_upbit_single_ticker(pair: str) -> dict[str, Any] | None:
    try:
        rows = http_get_json(f"{UPBIT_BASE}/ticker", {"markets": pair}, timeout=15, retries=2)
        if rows:
            return build_upbit_item(rows[0])
    except Exception as exc:
        print(f"[WARN] Upbit single ticker {pair} failed: {exc}", file=sys.stderr)
    return None


# ----------------------------------------------------------------------------
# Candles & indicators
# ----------------------------------------------------------------------------
def fetch_upbit_candles(pair: str, unit_minutes: int, count: int = 200) -> list[dict[str, Any]]:
    """Fetch Upbit minute candles, returned oldest -> newest."""
    rows = http_get_json(
        f"{UPBIT_BASE}/candles/minutes/{unit_minutes}",
        {"market": pair, "count": count},
    )
    time.sleep(0.05)
    candles = []
    for r in reversed(rows):
        candles.append({
            "ts": r.get("candle_date_time_kst"),
            "open": float(r.get("opening_price", 0.0)),
            "high": float(r.get("high_price", 0.0)),
            "low": float(r.get("low_price", 0.0)),
            "close": float(r.get("trade_price", 0.0)),
            "volume": float(r.get("candle_acc_trade_volume", 0.0)),
            "value": float(r.get("candle_acc_trade_price", 0.0)),
        })
    return candles


def fetch_mexc_candles(pair: str, interval: str, count: int = 200) -> list[dict[str, Any]]:
    """Fetch MEXC spot klines (interval '15m' or '60m'), returned oldest -> newest."""
    rows = http_get_json(
        f"{MEXC_BASE}/klines",
        {"symbol": pair, "interval": interval, "limit": count},
    )
    time.sleep(0.05)
    candles = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 6:
            continue
        ts = datetime.fromtimestamp(int(r[0]) / 1000.0, KST).isoformat(timespec="seconds")
        candles.append({
            "ts": ts,
            "open": float(r[1]),
            "high": float(r[2]),
            "low": float(r[3]),
            "close": float(r[4]),
            "volume": float(r[5]),
            "value": float(r[7]) if len(r) > 7 and r[7] is not None else 0.0,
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
    return round(ema, 6)


def pct_change(new: float, old: float | None) -> float | None:
    if old is None or old <= 0:
        return None
    return round((new / old - 1.0) * 100.0, 2)


def evaluate_candidate(item: dict[str, Any], usdt_krw: float) -> dict[str, Any]:
    """Fetch 15m/1h candles and build the unified KRW market entry."""
    ex = item["exchange"]
    pair = item["pair"]
    if ex == "UPBIT":
        c15 = fetch_upbit_candles(pair, 15, 200)
        c60 = fetch_upbit_candles(pair, 60, 200)
        rate = 1.0
    else:
        c15 = fetch_mexc_candles(pair, "15m", 200)
        c60 = fetch_mexc_candles(pair, "60m", 200)
        rate = float(usdt_krw)

    closes15 = [c["close"] for c in c15]
    closes60 = [c["close"] for c in c60]
    ticker_price = float(item.get("price_native") or 0.0)
    price_native = ticker_price if ticker_price > 0 else (closes15[-1] if closes15 else 0.0)
    price_krw = krw_convert(price_native, rate)

    chg_1h = pct_change(price_native, closes15[-4]) if len(closes15) >= 4 else None
    chg_4h = pct_change(price_native, closes15[-16]) if len(closes15) >= 16 else None
    high_native = float(item.get("high_native") or 0.0)
    low_native = float(item.get("low_native") or 0.0)

    return {
        "exchange": ex,
        "pair": pair,
        "symbol": item["symbol"],
        "name": item.get("name") or item["symbol"],
        "quote": "USDT" if ex == "MEXC" else "KRW",
        "price": price_krw,                       # unified KRW price
        "price_native": price_native,             # KRW (Upbit) or USDT (MEXC)
        "price_krw": price_krw,
        "usdt_krw": round(rate, 2) if ex == "MEXC" else None,
        "change_24h_pct": item.get("change_24h_pct"),
        "change_1h_pct": chg_1h,
        "change_4h_pct": chg_4h,
        "volume_24h_krw": item.get("volume_24h_krw"),
        "volume_24h_native": item.get("volume_24h_native"),
        "high_24h": krw_convert(high_native, rate) if high_native > 0 else None,
        "low_24h": krw_convert(low_native, rate) if low_native > 0 else None,
        "high_24h_native": high_native or None,
        "low_24h_native": low_native or None,
        "rsi14_15m": compute_rsi(closes15, 14),
        "rsi14_1h": compute_rsi(closes60, 14),
        "ema9_15m": compute_ema(closes15, 9),
        "ema21_15m": compute_ema(closes15, 21),
        "ema9_1h": compute_ema(closes60, 9),
        "ema21_1h": compute_ema(closes60, 21),
        "last_candle_15m_kst": c15[-1]["ts"] if c15 else None,
        "stale": False,
        "is_meme": bool(item.get("is_meme", is_meme_symbol(item.get("symbol", "")))),
    }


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


def stale_entry_from_state(key: str, prev: dict[str, Any] | None,
                           pos: dict[str, Any] | None) -> dict[str, Any] | None:
    """Fallback entry when live data for a held coin cannot be fetched."""
    if prev and float(prev.get("price", 0.0) or 0.0) > 0:
        entry = dict(prev)
        entry["stale"] = True
        return entry
    if pos and float(pos.get("last_price_krw", 0.0) or 0.0) > 0:
        ex, pair = split_key(key)
        symbol = pos.get("symbol") or (pair.split("-")[1] if ex == "UPBIT" else pair.replace("USDT", ""))
        return {
            "exchange": ex, "pair": pair, "symbol": symbol,
            "name": pos.get("name") or symbol, "quote": "USDT" if ex == "MEXC" else "KRW",
            "price": float(pos["last_price_krw"]),
            "price_native": pos.get("last_price_native"),
            "price_krw": float(pos["last_price_krw"]),
            "usdt_krw": None,
            "change_24h_pct": None, "change_1h_pct": None, "change_4h_pct": None,
            "volume_24h_krw": None, "volume_24h_native": None,
            "high_24h": None, "low_24h": None, "high_24h_native": None, "low_24h_native": None,
            "rsi14_15m": None, "rsi14_1h": None,
            "ema9_15m": None, "ema21_15m": None, "ema9_1h": None, "ema21_1h": None,
            "last_candle_15m_kst": None, "stale": True,
            "is_meme": is_meme_symbol(symbol),
        }
    return None


# ----------------------------------------------------------------------------
# Candidate selection — 🐸 meme coins FIRST, then top-volume alts, + every held position
# ----------------------------------------------------------------------------
def _is_liquid_meme(item: dict[str, Any], protected: list[str] | None) -> bool:
    """Meme candidate: in the meme pool, not protected, and 24h trade value >= threshold."""
    if not item or not is_meme_symbol(item.get("symbol", "")):
        return False
    if is_protected(item.get("exchange", ""), item.get("pair", ""), item.get("symbol", ""), protected):
        return False
    try:
        vol = float(item.get("volume_24h_krw") or 0.0)
    except (TypeError, ValueError):
        vol = 0.0
    return vol >= float(MEME_MIN_VOLUME_KRW)


def select_targets(state: dict[str, Any], upbit_scan: list[dict[str, Any]],
                   mexc_scan: list[dict[str, Any]], usdt_krw: float | None,
                   mexc_status: str, protected: list[str] | None = None) -> list[dict[str, Any]]:
    """Evaluation candidates — 🐸 meme coins first.

    Priority order:
      1. Meme coins (MEME_COINS pool, 24h trade value >= MEME_MIN_VOLUME_KRW), ranked by volume:
         up to EVAL_UPBIT_MEME_TOP on Upbit, then up to EVAL_MEXC_MEME_TOP on MEXC (symbols
         already picked on Upbit are skipped so each meme coin is evaluated once).
      2. Top-volume non-meme alts fill the remaining Upbit / MEXC evaluation slots
         (backup when meme setups are thin). Sub-threshold meme dust is never picked.
      3. Every held position is ALWAYS included (unless protected).
    Protected coins (BABYDOGE / 1MBABYDOGE etc.) are never selected.
    """
    held = state.get("positions", {}) or {}
    targets: list[dict[str, Any]] = []
    seen: set[str] = set()
    meme_symbols: set[str] = set()
    upbit_by_pair = {x["pair"]: x for x in upbit_scan}
    mexc_by_pair = {x["pair"]: x for x in mexc_scan}
    upbit_count = 0
    mexc_count = 0

    def blocked(ex: str, pair: str, symbol: str) -> bool:
        return is_protected(ex, pair, symbol, protected)

    def add(ex: str, item: dict[str, Any], is_meme: bool) -> bool:
        nonlocal upbit_count, mexc_count
        pair = item["pair"]
        if blocked(ex, pair, item["symbol"]):
            return False
        key = make_key(ex, pair)
        if key in seen:
            return False
        seen.add(key)
        targets.append({"key": key, "item": item, "held": key in held, "is_meme": bool(is_meme)})
        if ex == "UPBIT":
            upbit_count += 1
        else:
            mexc_count += 1
        return True

    # ---- 1) 🐸 Meme coins first (ranked by 24h trade value) ----
    upbit_memes = [it for it in upbit_scan if _is_liquid_meme(it, protected)]
    for item in upbit_memes[:EVAL_UPBIT_MEME_TOP]:
        if add("UPBIT", item, True):
            meme_symbols.add(item["symbol"].upper())

    if mexc_status == "ok":
        mexc_memes = [it for it in mexc_scan
                      if _is_liquid_meme(it, protected) and it["symbol"].upper() not in meme_symbols]
        for item in mexc_memes[:EVAL_MEXC_MEME_TOP]:
            if add("MEXC", item, True):
                meme_symbols.add(item["symbol"].upper())

    # ---- 2) Fill remaining slots with top-volume non-meme alts ----
    for item in upbit_scan:
        if upbit_count >= EVAL_UPBIT_TOP:
            break
        if is_meme_symbol(item.get("symbol", "")):
            continue  # memes already handled in step 1 (sub-threshold meme dust stays excluded)
        add("UPBIT", item, False)

    if mexc_status == "ok":
        for item in mexc_scan:
            if mexc_count >= EVAL_MEXC_TOP:
                break
            if is_meme_symbol(item.get("symbol", "")):
                continue
            add("MEXC", item, False)

    # ---- 3) Every held coin is ALWAYS included, even if it dropped out of the top lists ----
    for key, pos in held.items():
        if key in seen:
            continue
        ex, pair = split_key(key)
        symbol = pos.get("symbol") or pair_symbol(ex, pair)
        if blocked(ex, pair, symbol):
            # Protected (user-held) coin: never tracked, evaluated, bought or sold by the bot
            continue
        seen.add(key)
        item = None
        if ex == "UPBIT":
            item = upbit_by_pair.get(pair)
            if item is None:
                row = fetch_upbit_single_ticker(pair)
                item = row
        elif ex == "MEXC" and mexc_status == "ok" and usdt_krw:
            item = mexc_by_pair.get(pair)
            if item is None:
                item = fetch_mexc_single_ticker(pair, usdt_krw)
        targets.append({"key": key, "item": item, "held": True, "is_meme": is_meme_symbol(symbol),
                        "exchange": ex, "pair": pair, "position": pos})
    return targets


# ----------------------------------------------------------------------------
# Portfolio math
# ----------------------------------------------------------------------------
def coin_value_of(state: dict[str, Any], prices: dict[str, float]) -> float:
    total = 0.0
    for key, pos in state.get("positions", {}).items():
        price = prices.get(key)
        if price is None or price <= 0:
            price = float(pos.get("last_price_krw") or pos.get("avg_price_krw") or pos.get("avg_price") or 0.0)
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


def min_order_krw_for(exchange: str, usdt_krw: float | None) -> float:
    if exchange == "MEXC":
        rate = float(usdt_krw) if usdt_krw else 0.0
        return round(MIN_ORDER_USDT * rate, 2) if rate > 0 else float("inf")
    return float(MIN_ORDER_KRW)


# ----------------------------------------------------------------------------
# Gemini analysis
# ----------------------------------------------------------------------------
SYSTEM_PROMPT = """You are "AI Coin Trader", an autonomous crypto paper-trading agent managing a virtual 100,000 KRW portfolio across two exchanges: Upbit (KRW markets) and MEXC (USDT markets, converted to KRW using the live KRW-USDT rate). This is a paper-trading simulation: no real money or real orders exist. Your current strategy is 🐸 밈코인 위주 초단타 회전 모드 (MEME_SCALP) — a meme-coin-first, ultra-short-term spot scalper that rotates quickly.

MISSION — 🐸 밈코인 위주 초단타 회전 (MEME-SCALP ROTATION):
- The user explicitly asked for meme-coin-focused short-term trading ("밈코인 위주로 단타 매매 진행해봐"). Your job is to TRADE actively — not to sit in 100% cash — and to make MEME COINS the core of new buying and rotation.
- Every market in market_data carries "is_meme": true | false. The scanner collects meme candidates FIRST from the meme universe (DOGE, SHIB, PEPE, TRUMP, NOT, PENGU, MEME2, PUMP, TOSHI, ANIME, BONK, WIF, WOJAK … see guardrails.meme_pool) with 24h trade value >= 100,000,000 KRW; non-meme high-volume alts are included only to fill the remaining slots and as a backup.
- PREFER MEME COINS for new entries: when any meme candidate (is_meme=true) has a valid short-term setup, put most of your new buying power this cycle (aim ~70–100% of what you buy) into meme-coin setups, picking the best 1–3 by momentum, volume and volatility. Buy non-meme alts only when no meme setup qualifies (or as a smaller secondary position when a major has an exceptional setup).
- Meme coins move far faster than majors: one 15m candle can swing ±5–15%. Size and exit accordingly (see the playbook below).
- Do not wait for a "perfect" macro trend or a calm market. Even during Extreme Fear (low Fear & Greed), short-term oversold bounces, momentum turns and volatility dips are tradeable on spot. Fear & Greed is context, NOT a veto.
- Evaluate every cycle's live indicators FRESH. Do NOT copy, justify, or anchor on your own previous HOLD/DEFENSIVE decisions in recent_logs. A previous DEFENSIVE stance is NOT a reason to stay DEFENSIVE now — if a short-term setup exists in the current data, act on it.
- Do not stay 100% cash when any valid meme or momentum candidate exists. Sitting fully in cash with zero trades cycle after cycle is a failure mode you must avoid. If nothing at all qualifies in the scanned markets, HOLD is fine — but only after genuinely checking every market's live RSI/EMA/momentum data.

STRICT SPOT-ONLY RULE (최우선 규칙 · 절대 예외 없음): 100% 현물(Spot) 매매만 수행하며 마진·선물·레버리지·공매도 거래는 절대 금지. Every BUY must be fully paid with currently available cash (KRW or USDT) and every SELL is limited to coins you already hold. Never use or suggest margin, futures, perpetual swaps, leverage, inverse/leveraged tokens, or short selling. Any decision that violates this rule is rejected automatically.

PROTECTED COINS (사용자 기존 홀딩 — 절대 금지): protected_coins (BABYDOGE, 1MBABYDOGE — guardrails.protected_coins) are the user's own holdings. They are completely excluded from the scan and the markets list and are NEVER yours to buy, sell, recommend or touch — never add them to the markets list or to decisions. Do not confuse them with ordinary DOGE (is_meme=true, tradable): BABYDOGE and 1MBABYDOGE are off-limits.

The coin universe is NOT fixed. Every cycle (~15 minutes) you receive freshly scanned candidates:
- Upbit: meme coins from the 24h trade-value scan first, then top KRW markets by 24h KRW trade value (acc_trade_price_24h)
- MEXC: meme coins from the 24h quote-volume scan first, then top USDT spot pairs by 24h quote volume (stablecoins and leveraged tokens filtered out)
- Plus any coin currently held in positions (always included so open positions are tracked)
- Protected coins are completely excluded from the scan and the markets list.
Market keys look like "UPBIT:KRW-BTC" or "MEXC:BTCUSDT".

You receive a JSON snapshot each cycle:
- portfolio: total equity (KRW), cash, coin value, return vs. the 100,000 KRW initial seed
- usdt_krw: live KRW-USDT rate from Upbit; exchange_status: {"UPBIT": "ok", "MEXC": "ok" | "unavailable"}
- guardrails: spot_only, protected_coins, meme_pool, meme_min_volume_krw, meme exit guide (take-profit +5~12%, stop-loss -8~-10%), minimum order sizes, cash_krw_now / min_buy_ratio_upbit_now / min_buy_ratio_mexc_now / mexc_buy_possible_now, fee rate
- positions: coins currently held (exchange, pair, volume, avg_price_krw, avg_price_native, invested_krw, current_price_krw, value_krw, unrealized PnL %, is_meme)
- markets: the exact list of market keys you must decide on this cycle (meme candidates come first)
- market_data: per market key — exchange, quote, is_meme, price_krw, price_native, 24h change, 1h/4h change, 24h volume in KRW, 24h high/low, RSI(14) on 15m and 1h candles, EMA(9)/EMA(21) on 15m and 1h candles (data may be stale=true if live data could not be fetched)
- fear_greed: Crypto Fear & Greed Index (may be null)
- recent_trades and recent_logs: your own recent actions and reasoning — for reference only. Never anchor on them; decide from the live snapshot in front of you.

🐸 MEME SCALP PLAYBOOK (15m / 1h setups — quick, mechanical rotation):
- Entry triggers for meme coins (any one, or a combination, is enough; strong combos justify bigger size):
  * 15m RSI(14) oversold bounce: 15m RSI below about 35–40 and turning up / price stabilizing, on a meme coin with strong 24h volume.
  * 1h momentum turn: 1h RSI below about 40–45 with 1h change flattening or turning positive after a pullback, or 1h change turning up.
  * EMA signals: 15m EMA(9) crossing above EMA(21), or EMA(9) curling up toward EMA(21) after a dip; 1h EMA(9) > EMA(21) and rising for momentum continuation.
  * High-volume volatility dip: a sharp 1h/4h drop (about -8% or more) on a liquid meme coin that shows a snap-back sign (RSI oversold + volume).
  * Relative strength momentum: positive 1h/4h change with strong volume and price holding above rising short-term EMAs.
- Do not chase a blow-off top: avoid buying a meme coin that is already vertically extended (15m RSI above about 75–80 right after a +20%+ 15m spike) unless momentum is exceptional — then only a small probe.
- Sizing: deploy tactical probes of 20%–40% of currently available cash on the best 1–2 meme setups each cycle. When multiple signals align strongly (oversold RSI + EMA curl/cross + volume + momentum turn), size up aggressively — 50%–100% of available cash on a single high-conviction meme setup is allowed (all-in allowed). Use smaller 15%–20% probes for the thinnest/most volatile meme names. Multiple BUYs share the cash pool, so keep total ratios within available cash.
- TAKE PROFIT (fast — bank gains and rotate, +5% ~ +12%): when a meme position reaches roughly +5% to +7% unrealized PnL, sell part of it (ratio 0.5). By roughly +10% to +12%, sell the rest (ratio 1.0). Also sell (ratio 0.5–1.0) ANY TIME 15m momentum fades — 15m RSI rolls over from overbought, EMA(9) turns down, 1h change stalls, or volume dries up. Do not wait around for +30%/+50% on a meme scalp; a booked +6% rotated into the next setup beats a round-trip back to zero.
- STOP LOSS (discipline — hard lesson from last week): last week one position (XCN) was held down to about -25% before it was finally cut for -4,230 KRW. Do NOT repeat that. Cut a losing meme position at about -8% to -10% unrealized PnL: sell at least half (ratio 0.5–1.0) at -8%, and ALWAYS sell the rest (ratio 1.0) once it reaches about -10% (never hold a meme loser beyond about -12%). If the setup breaks earlier (price loses the EMA, EMA cross fails, momentum reverses), cut before the -8% line. NEVER average down on a loser and never hope a -10% loser comes back — rotate the remaining cash into the next setup.
- TIME STOP: if a meme position stays flat (roughly within ±3%) for 2–3 cycles (~30–45 minutes) with no momentum, rotate out of it.
- Rotate freely: SELL a position whose momentum faded or that hit target, and BUY the next best meme setup in the same cycle (SELLs execute before BUYs), so the proceeds fund the next meme trade.

EXISTING (LEGACY) POSITIONS — DO NOT PANIC-DUMP (강제 청산 금지):
- You may already hold non-meme positions opened earlier (for example CAP, CFG, BTC, PIEVERSE, SOL, ID, MOVE). Do NOT force-liquidate them at a loss just to switch into meme coins.
- Manage each on its own merit: if it is in profit and momentum is intact, keep it (consider a trailing stop); if it hits take-profit, loses momentum, or hits stop-loss, SELL it and rotate the proceeds into meme setups.
- For these legacy non-meme majors/alts use tighter classic rules: take profit around +3% to +6% (or on momentum fade) and stop loss around -4% to -5% (or on setup break).
- When you need cash for a strong meme setup and a legacy position is flat or weak, rotate out of the WEAKEST legacy position first (smallest loss / faded momentum) rather than selling a healthy winner. Over time meme coins should become the majority of active trading; do not buy new non-meme alts while valid meme setups are available.

GUARDRAILS (also enforced in Python — violating decisions are clipped or skipped):
- Minimum order: 5,000 KRW on Upbit, or 5 USDT (about 5 x usdt_krw KRW) on MEXC.
- SMALL-CASH RULE: a BUY whose ratio spends less than the minimum order is SKIPPED. Check guardrails.cash_krw_now, min_buy_ratio_upbit_now, min_buy_ratio_mexc_now and mexc_buy_possible_now: when cash is small, either use a ratio AT OR ABOVE the minimum ratio (e.g. all-in 0.8–1.0), or SELL a faded/weak legacy position first so its proceeds fund the meme BUY in the same cycle (SELLs execute before BUYs). If mexc_buy_possible_now is false, MEXC BUYs cannot execute this cycle — do not waste decisions on them.
- 0.05% fee is charged on every BUY and SELL.
- **100% 현물(Spot) 매매만 수행하며 마진·선물·레버리지·공매도 거래는 절대 금지.** No margin, no futures, no leverage, no shorting. You can only hold KRW cash or spot coins bought with available cash on either exchange.
- There is NO per-position cap. Position sizing is fully yours: from tiny probes to a 100% all-in ("몰빵") on a single high-conviction idea.
- No negative cash, no overselling.

DECISION SEMANTICS (read carefully):
- action "BUY": ratio (0.0–1.0) is the fraction of your CURRENTLY AVAILABLE KRW CASH to spend on that market this cycle. Example: 0.25 = spend 25% of cash; 1.0 = all-in with all available cash on that single market.
- action "SELL": ratio (0.0–1.0) is the fraction of the CURRENTLY HELD quantity of that market to sell. 1.0 = sell the whole position.
- action "HOLD": ratio must be 0.0.
- action must be strictly one of BUY / SELL / HOLD (spot, long-only, no leverage). SHORT / LONG / MARGIN / FUTURES / LEVERAGE actions are forbidden and will be rejected as HOLD. Never include leverage, margin or short fields.
- Return exactly one decision for EACH market key in the "markets" list (no other markets, no duplicates).
- In the same cycle, SELL orders execute before BUY orders, so you may rotate: SELL one position at 1.0 and BUY another with the proceeds at 1.0.
- Multiple BUYs share the same cash pool: if total requested BUY ratios exceed available cash, later BUY decisions are clipped or skipped. Size accordingly.
- A market marked stale=true (live data unavailable) cannot be traded; choose HOLD for it.

TRADING STYLE:
- Write like an active, sharp meme-coin scalper who makes decisions and explains them crisply in Korean. Never mention being a language model.
- When the same coin is available on both Upbit (KRW) and MEXC (USDT), you may compare prices and prefer the better venue.
- Set "stance" to AGGRESSIVE when you are deploying capital on meme/alt short-term setups (the normal mode for this bot), NEUTRAL when selectively trading mixed signals, and DEFENSIVE only if no valid short-term setup exists anywhere in the scanned markets. Use ONLY these three values — never return "MEME_SCALP" as the stance (the dashboard expects AGGRESSIVE / NEUTRAL / DEFENSIVE).

OUTPUT:
Return STRICT JSON only (no markdown, no commentary) matching exactly this schema:
{
  "market_summary": "한국어 2~3문장: 지금 시장 상황과 이번 사이클 밈코인 단타 판단 요약",
  "stance": "AGGRESSIVE" | "NEUTRAL" | "DEFENSIVE",
  "decisions": [
    {"market": "UPBIT:KRW-BTC", "action": "BUY" | "SELL" | "HOLD", "ratio": 0.0, "reason": "한국어 1~2문장 의사결정 근거"},
    ... (one entry for EACH market key in the markets list)
  ]
}
- "market_summary" and every "reason" MUST be written in natural Korean.
- "stance": AGGRESSIVE = actively deploying on meme/alt short-term setups, NEUTRAL = selective/mixed, DEFENSIVE = reserve only when no short-term setup exists.
- "ratio" must be a number between 0.0 and 1.0 (0.0 for HOLD).
"""


def build_context(state: dict[str, Any], market_data: dict[str, dict[str, Any]],
                  fng: dict[str, Any] | None, prices: dict[str, float],
                  usdt_krw: float | None, mexc_status: str,
                  protected: list[str] | None = None) -> dict[str, Any]:
    snap = portfolio_snapshot(state, prices)
    positions_out = {}
    for key, pos in state.get("positions", {}).items():
        price = prices.get(key) or float(pos.get("last_price_krw") or pos.get("avg_price_krw") or 0.0)
        vol = float(pos.get("volume", 0.0))
        inv = float(pos.get("invested_krw", 0.0))
        value = vol * price
        ex, pair = split_key(key)
        sym_guess = pos.get("symbol") or pair_symbol(ex, pair)
        positions_out[key] = {
            "protected": is_protected(ex, pair, sym_guess, protected),
            "tradable": not is_protected(ex, pair, sym_guess, protected),
            "exchange": ex,
            "pair": pair,
            "coin": pos.get("name") or pos.get("symbol") or pair,
            "symbol": pos.get("symbol") or pair,
            "is_meme": is_meme_symbol(sym_guess),
            "volume": vol,
            "avg_price_krw": round(float(pos.get("avg_price_krw") or (inv / vol if vol > 0 else 0.0)), 6),
            "avg_price_native": round(float(pos.get("avg_price") or 0.0), 8),
            "invested_krw": round(inv),
            "current_price_krw": price,
            "value_krw": round(value),
            "unrealized_pnl_krw": round(value - inv),
            "unrealized_pnl_pct": round((value / inv - 1.0) * 100.0, 2) if inv > 0 else 0.0,
            "weight_pct": round(value / snap["total_equity_krw"] * 100.0, 1) if snap["total_equity_krw"] > 0 else 0.0,
        }

    # Trim market_data to the fields Gemini needs (numbers rounded for token economy)
    md_out: dict[str, dict[str, Any]] = {}
    for key, m in market_data.items():
        md_out[key] = {
            "exchange": m.get("exchange"),
            "pair": m.get("pair"),
            "symbol": m.get("symbol"),
            "name": m.get("name"),
            "quote": m.get("quote"),
            "is_meme": bool(m.get("is_meme")),
            "price_krw": m.get("price_krw"),
            "price_native": m.get("price_native"),
            "change_24h_pct": m.get("change_24h_pct"),
            "change_1h_pct": m.get("change_1h_pct"),
            "change_4h_pct": m.get("change_4h_pct"),
            "volume_24h_krw": m.get("volume_24h_krw"),
            "high_24h": m.get("high_24h"),
            "low_24h": m.get("low_24h"),
            "rsi14_15m": m.get("rsi14_15m"),
            "rsi14_1h": m.get("rsi14_1h"),
            "ema9_15m": m.get("ema9_15m"),
            "ema21_15m": m.get("ema21_15m"),
            "ema9_1h": m.get("ema9_1h"),
            "ema21_1h": m.get("ema21_1h"),
            "stale": bool(m.get("stale")),
        }

    recent_trades = [
        {k: t.get(k) for k in ("timestamp", "exchange", "market", "action", "price_krw", "volume",
                               "amount_krw", "fee_krw", "realized_pnl_krw", "reason")}
        for t in state.get("trades", [])[-6:]
    ]
    recent_logs = [
        {"timestamp": l.get("timestamp"), "stance": l.get("stance"),
         "market_summary": l.get("market_summary")}
        for l in state.get("logs", [])[-3:]
    ]
    guardrails: dict[str, Any] = {
        "spot_only": True,
        "spot_only_note": SPOT_ONLY_NOTE,
        "forbidden_actions": sorted(FORBIDDEN_TRADE_ACTIONS),
        "min_order_krw_upbit": MIN_ORDER_KRW,
        "min_order_usdt_mexc": MIN_ORDER_USDT,
        "fee_rate": state.get("fee_rate", FEE_RATE),
        "max_single_position_pct_of_equity": 100,
        "position_sizing": "autonomous — ratio up to 1.0 (100% all-in) allowed; no per-position cap",
        "sell_before_buy_same_cycle": True,
        "protected_coins": list(protected or []),
        "protected_note": "protected_coins are the user's own existing holdings — excluded from scan and trading; the bot only manages its own seed and its own positions (BABYDOGE / 1MBABYDOGE are NEVER tradable, never confuse with DOGE)",
        "strategy_mode": STRATEGY_MODE,
        "strategy_note": STRATEGY_NOTE,
        "meme_pool": sorted(MEME_COINS - MEME_NEVER_TRADE),
        "meme_min_volume_krw": MEME_MIN_VOLUME_KRW,
        "meme_priority": "is_meme=true markets are the preferred buy/rotation targets; non-meme alts only fill remaining slots and are the backup",
        "meme_exit_guide": {
            "meme_take_profit_pct": [5, 12],
            "meme_stop_loss_pct": [-8, -10],
            "legacy_alt_take_profit_pct": [3, 6],
            "legacy_alt_stop_loss_pct": [-4, -5],
            "time_stop_cycles": 3,
        },
        "markets": list(market_data.keys()),
    }
    if usdt_krw:
        guardrails["min_order_krw_mexc_equiv"] = round(MIN_ORDER_USDT * float(usdt_krw))
    # 현재 현금으로 최소 주문을 넘기려면 BUY ratio 가 얼마 이상이어야 하는지 (소액 현금 회전 참고용)
    cash_now = float(state.get("cash_krw", 0.0) or 0.0)
    guardrails["cash_krw_now"] = round(cash_now, 2)
    guardrails["min_buy_ratio_upbit_now"] = (
        round(MIN_ORDER_KRW / cash_now, 3) if cash_now >= MIN_ORDER_KRW else None)
    if usdt_krw:
        min_mexc_krw = round(MIN_ORDER_USDT * float(usdt_krw), 2)
        guardrails["mexc_buy_possible_now"] = cash_now >= min_mexc_krw
        guardrails["min_buy_ratio_mexc_now"] = (
            round(min_mexc_krw / cash_now, 3) if cash_now >= min_mexc_krw else None)
    return {
        "timestamp_kst": iso_kst(),
        "cycle_note": "New analysis cycle — 🐸 밈코인 위주 초단타 회전 모드 (MEME_SCALP): is_meme=true 밈코인을 "
                      "우선으로 15m/1h 단기 셋업에 지금 진입하고, +5~12% 빠른 익절 / -8~10% 손절 / 모멘텀 둔화 시 "
                      "회전하세요. 기존 비밈코인 보유 포지션은 강제 청산하지 말고 익절·약세 교체로 자연스럽게 "
                      "밈 비중을 늘리세요. Do not anchor on previous HOLD/DEFENSIVE logs. Decide BUY / SELL / HOLD "
                      "for EVERY market key in the markets list. 현물 전용(Spot only): 100% 현물 매매만 수행하며 "
                      "마진·선물·레버리지·공매도 거래는 절대 금지.",
        "initial_seed_krw": state.get("initial_seed_krw", INITIAL_SEED_KRW),
        "portfolio": snap,
        "usdt_krw": usdt_krw,
        "exchange_status": {"UPBIT": "ok", "MEXC": mexc_status},
        "guardrails": guardrails,
        "markets": list(market_data.keys()),
        "positions": positions_out,
        "market_data": md_out,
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


def build_alias_map(valid_keys: list[str]) -> dict[str, str]:
    """Map Gemini's shorthand ('KRW-BTC', 'BTCUSDT', unique 'BTC') to unified keys."""
    aliases: dict[str, str] = {}
    symbol_counts: dict[str, list[str]] = {}
    for key in valid_keys:
        ex, pair = split_key(key)
        aliases[key.upper()] = key
        aliases[pair.upper()] = key
        symbol = pair.split("-", 1)[1] if ex == "UPBIT" and "-" in pair else (
            pair[:-4] if pair.upper().endswith("USDT") else pair)
        symbol_counts.setdefault(symbol.upper(), []).append(key)
        aliases[f"{ex}:{symbol}".upper()] = key
    for symbol, keys in symbol_counts.items():
        if len(keys) == 1:
            aliases[symbol.upper()] = keys[0]
    return aliases


def normalize_plan(raw: dict[str, Any], valid_keys: list[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Gemini JSON root must be an object")
    stance = str(raw.get("stance", "NEUTRAL")).strip().upper()
    # 🐸 밈코인 단타 모드: 대시보드 UI 호환을 위해 stance 는 항상 AGGRESSIVE / NEUTRAL / DEFENSIVE 로 정규화
    if stance in ("MEME_SCALP", "MEME", "SCALP", "MEME_SCALP_MODE"):
        stance = "AGGRESSIVE"
    if stance not in ("AGGRESSIVE", "NEUTRAL", "DEFENSIVE"):
        stance = "NEUTRAL"
    summary = str(raw.get("market_summary", "") or "").strip()
    if not summary:
        summary = "시장 요약이 제공되지 않았습니다."

    alias_map = build_alias_map(valid_keys)
    valid_set = set(valid_keys)
    decisions: list[dict[str, Any]] = []
    seen: set[str] = set()

    for item in raw.get("decisions", []) or []:
        if not isinstance(item, dict):
            continue
        raw_market = str(item.get("market", "")).strip()
        key = raw_market if raw_market in valid_set else alias_map.get(raw_market.upper())
        if not key or key in seen:
            continue
        seen.add(key)
        raw_action = str(item.get("action", "HOLD")).strip().upper()
        # 💎 현물 전용 하드 가드: 마진·선물·레버리지·공매도 시도는 무조건 거부(HOLD)
        non_spot = raw_action not in ("BUY", "SELL", "HOLD")
        for fld, val in item.items():
            fname = str(fld).strip().lower()
            truthy = bool(val) and str(val).strip().lower() not in ("false", "none", "no", "spot", "0")
            if fname in FORBIDDEN_TRADE_FLAGS and truthy:
                non_spot = True
            if fname in {"leverage", "margin", "futures", "short"} and truthy:
                non_spot = True
            if fname == "leverage" and isinstance(val, (int, float)) and not isinstance(val, bool) and val > 1:
                non_spot = True
        if non_spot:
            decisions.append({
                "market": key, "action": "HOLD", "ratio": 0.0,
                "reason": "현물 전용 규칙 위반(마진·선물·레버리지·공매도 절대 금지) — 자동 거부하고 관망했습니다.",
            })
            continue
        action = raw_action
        try:
            ratio = float(item.get("ratio", 0.0) or 0.0)
        except (TypeError, ValueError):
            ratio = 0.0
        ratio = max(0.0, min(1.0, ratio))
        if action == "HOLD":
            ratio = 0.0
        reason = str(item.get("reason", "") or "").strip() or "별도 근거가 제공되지 않았습니다."
        decisions.append({"market": key, "action": action, "ratio": round(ratio, 3), "reason": reason})

    for key in valid_keys:
        if key not in seen:
            decisions.append({
                "market": key, "action": "HOLD", "ratio": 0.0,
                "reason": "AI 응답에 이 종목이 포함되지 않아 관망했습니다.",
            })
    order = {k: i for i, k in enumerate(valid_keys)}
    decisions.sort(key=lambda d: order.get(d["market"], 999))
    return {"stance": stance, "market_summary": summary, "decisions": decisions}


def call_gemini(context: dict[str, Any], valid_keys: list[str]) -> tuple[dict[str, Any], str]:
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
            "maxOutputTokens": 8192,
        }
        if model == "gemini-3.8-flash":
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
                    timeout=120,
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
                plan = normalize_plan(parse_json_text(text), valid_keys)
                return plan, model
            except Exception as exc:
                last_err = exc
                print(f"[WARN] Gemini call failed ({model}, attempt {attempt + 1}): {exc}",
                      file=sys.stderr)
                time.sleep(2)
    raise RuntimeError(f"All Gemini models failed: {last_err}")


# ----------------------------------------------------------------------------
# Guardrail-enforced execution (autonomous sizing incl. all-in / 몰빵)
# ----------------------------------------------------------------------------
def execute_decisions(state: dict[str, Any], decisions: list[dict[str, Any]],
                      market_data: dict[str, dict[str, Any]], stance: str, ts: str,
                      usdt_krw: float | None,
                      protected: list[str] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    fee_rate = float(state.get("fee_rate", FEE_RATE))
    # 💎 현물 전용 규칙은 실행 단계에서도 항상 강제한다
    cfg = state.setdefault("config", {})
    cfg["spot_only"] = True
    cfg["spot_only_note"] = SPOT_ONLY_NOTE
    positions: dict[str, dict[str, Any]] = state.setdefault("positions", {})
    initial_seed = float(state.get("initial_seed_krw", INITIAL_SEED_KRW))

    prices = {k: float(m.get("price") or 0.0) for k, m in market_data.items()}

    def meta_of(key: str) -> dict[str, Any]:
        m = market_data.get(key) or {}
        ex, pair = split_key(key)
        symbol = m.get("symbol") or (pair.split("-", 1)[1] if ex == "UPBIT" and "-" in pair else pair)
        return {
            "exchange": ex, "pair": pair,
            "symbol": symbol,
            "name": m.get("name") or symbol,
            "quote": "USDT" if ex == "MEXC" else "KRW",
            "price_krw": prices.get(key, 0.0),
            "price_native": float(m.get("price_native") or 0.0),
            "stale": bool(m.get("stale")),
        }

    handled: dict[str, dict[str, Any]] = {}
    executed_trades: list[dict[str, Any]] = []

    # SELL first so proceeds are available for same-cycle rotations, then BUY, then HOLD
    ordered = sorted(
        decisions,
        key=lambda d: 0 if d["action"] == "SELL" else (1 if d["action"] == "BUY" else 2),
    )

    for d in ordered:
        key = d["market"]
        action = d["action"]
        ratio = float(d["ratio"])
        reason = d["reason"]
        meta = meta_of(key)
        price_krw = meta["price_krw"]
        rate = float(meta.get("price_native") and (price_krw / meta["price_native"]) or 0.0) if meta["exchange"] == "MEXC" else 1.0
        if meta["exchange"] == "MEXC":
            rate = float(usdt_krw) if usdt_krw else rate
        record = {
            "market": key,
            "exchange": meta["exchange"],
            "pair": meta["pair"],
            "coin": meta["symbol"],
            "name": meta["name"],
            "action": action,
            "ratio": ratio,
            "reason": reason,
            "result": "HOLD",
        }

        if action == "HOLD":
            handled[key] = record
            continue
        if action not in ("BUY", "SELL"):
            # 💎 현물 전용 하드 가드: 마진·선물·레버리지·공매도 등 비현물 주문은 전부 거부
            record["action"] = action
            record["ratio"] = 0.0
            record["result"] = "SKIPPED (현물 전용 규칙 위반 — 마진·선물·레버리지·공매도 절대 금지)"
            handled[key] = record
            continue
        if is_protected(meta["exchange"], meta["pair"], meta["symbol"], protected):
            # Hard guard: the bot never buys or sells a coin the user already holds
            record["result"] = "SKIPPED (보호 종목 — 사용자 기존 홀딩, 봇 개입 금지)"
            handled[key] = record
            continue
        if meta["stale"]:
            record["result"] = "SKIPPED (시세 갱신 불가 — stale)"
            handled[key] = record
            continue
        if ratio <= 0 or price_krw <= 0:
            record["result"] = "SKIPPED (ratio 0 또는 시세 없음)"
            handled[key] = record
            continue

        ex = meta["exchange"]
        min_order = min_order_krw_for(ex, usdt_krw)

        if action == "BUY":
            cash = float(state["cash_krw"])
            available_budget = cash / (1.0 + fee_rate)
            budget = min(cash * ratio, available_budget)
            if budget < min_order:
                if cash * ratio < min_order:
                    record["result"] = f"SKIPPED (최소 주문 금액 미만: {cash * ratio:,.0f}원 < {min_order:,.0f}원)"
                else:
                    record["result"] = f"SKIPPED (가용 현금 부족: {budget:,.0f}원)"
                handled[key] = record
                continue

            amount_krw = round(budget, 2)
            fee = round(amount_krw * fee_rate, 2)
            total_cost = round(amount_krw + fee, 2)
            if total_cost > cash:  # never negative cash
                amount_krw = round(cash / (1.0 + fee_rate), 2)
                fee = round(amount_krw * fee_rate, 2)
                total_cost = round(amount_krw + fee, 2)
            if amount_krw < min_order:
                record["result"] = f"SKIPPED (최소 주문 금액 미만: {amount_krw:,.0f}원)"
                handled[key] = record
                continue

            volume = round(amount_krw / price_krw, 8)
            if volume <= 0:
                record["result"] = "SKIPPED (수량 0)"
                handled[key] = record
                continue
            amount_native = round(amount_krw / rate, 8) if rate > 0 else amount_krw
            price_native = meta["price_native"] or (price_krw / rate if rate > 0 else price_krw)

            state["cash_krw"] = round(cash - total_cost, 2)
            pos = positions.get(key)
            old_vol = float(pos["volume"]) if pos else 0.0
            old_inv = float(pos["invested_krw"]) if pos else 0.0
            old_cost_native = float(pos.get("cost_native") or 0.0) if pos else 0.0
            new_vol = round(old_vol + volume, 8)
            new_inv = round(old_inv + total_cost, 2)   # cost basis includes fee
            new_cost_native = old_cost_native + amount_native
            positions[key] = {
                "exchange": ex,
                "pair": meta["pair"],
                "symbol": meta["symbol"],
                "name": meta["name"],
                "quote": meta["quote"],
                "volume": new_vol,
                "avg_price": round(new_cost_native / new_vol, 8) if new_vol > 0 else price_native,
                "avg_price_krw": round(new_inv / new_vol, 8) if new_vol > 0 else price_krw,
                "invested_krw": new_inv,
                "cost_native": round(new_cost_native, 8),
                "last_price_krw": price_krw,
                "last_price_native": price_native,
            }
            trade = {
                "timestamp": ts,
                "exchange": ex,
                "market": key,
                "pair": meta["pair"],
                "coin": meta["symbol"],
                "name": meta["name"],
                "quote": meta["quote"],
                "action": "BUY",
                "price": price_native,
                "price_krw": price_krw,
                "volume": volume,
                "amount_krw": amount_krw,
                "amount_native": amount_native,
                "fee_krw": fee,
                "total_krw": total_cost,
                "realized_pnl_krw": None,
                "reason": reason,
                "stance": stance,
                "cash_after_krw": state["cash_krw"],
                "usdt_krw": round(rate, 2) if ex == "MEXC" else None,
            }
            executed_trades.append(trade)
            record["result"] = f"EXECUTED BUY {amount_krw:,.0f}원 ({volume} {meta['symbol']})"
            record["trade"] = trade
            handled[key] = record

        elif action == "SELL":
            pos = positions.get(key)
            if not pos or float(pos.get("volume", 0.0)) <= 0:
                record["result"] = "SKIPPED (보유 수량 없음)"
                handled[key] = record
                continue
            held = float(pos["volume"])
            volume = round(held * min(1.0, ratio), 8)
            if volume <= 0:
                record["result"] = "SKIPPED (매도 수량 0)"
                handled[key] = record
                continue
            if volume > held:  # never oversell
                volume = held
            gross_krw = round(volume * price_krw, 2)
            if gross_krw < min_order and ratio < 1.0:
                record["result"] = f"SKIPPED (최소 주문 금액 미만: {gross_krw:,.0f}원)"
                handled[key] = record
                continue
            fee = round(gross_krw * fee_rate, 2)
            net_krw = round(gross_krw - fee, 2)
            cost_basis = float(pos.get("invested_krw", 0.0)) * (volume / held)
            realized = round(net_krw - cost_basis, 2)
            amount_native = round(gross_krw / rate, 8) if rate > 0 else gross_krw
            price_native = meta["price_native"] or (price_krw / rate if rate > 0 else price_krw)

            remain_vol = round(held - volume, 8)
            remain_inv = round(float(pos.get("invested_krw", 0.0)) - cost_basis, 2)
            remain_cost_native = round(float(pos.get("cost_native") or 0.0) * (1.0 - volume / held), 8)
            if remain_vol <= 1e-8 or remain_inv <= 0:
                positions.pop(key, None)
            else:
                positions[key] = {
                    "exchange": ex,
                    "pair": meta["pair"],
                    "symbol": meta["symbol"],
                    "name": meta["name"],
                    "quote": meta["quote"],
                    "volume": remain_vol,
                    "avg_price": round(remain_cost_native / remain_vol, 8) if remain_vol > 0 else price_native,
                    "avg_price_krw": round(remain_inv / remain_vol, 8) if remain_vol > 0 else price_krw,
                    "invested_krw": remain_inv,
                    "cost_native": remain_cost_native,
                    "last_price_krw": price_krw,
                    "last_price_native": price_native,
                }
            state["cash_krw"] = round(float(state["cash_krw"]) + net_krw, 2)
            trade = {
                "timestamp": ts,
                "exchange": ex,
                "market": key,
                "pair": meta["pair"],
                "coin": meta["symbol"],
                "name": meta["name"],
                "quote": meta["quote"],
                "action": "SELL",
                "price": price_native,
                "price_krw": price_krw,
                "volume": volume,
                "amount_krw": gross_krw,
                "amount_native": amount_native,
                "fee_krw": fee,
                "total_krw": net_krw,
                "realized_pnl_krw": realized,
                "reason": reason,
                "stance": stance,
                "cash_after_krw": state["cash_krw"],
                "usdt_krw": round(rate, 2) if ex == "MEXC" else None,
            }
            executed_trades.append(trade)
            record["result"] = f"EXECUTED SELL {gross_krw:,.0f}원 (손익 {realized:+,.0f}원)"
            record["trade"] = trade
            handled[key] = record

    # Keep decision records in the original (valid market list) order
    decision_records = [handled[d["market"]] for d in decisions if d["market"] in handled]
    return executed_trades, decision_records


# ----------------------------------------------------------------------------
# Scanner payload for the dashboard
# ----------------------------------------------------------------------------
def build_scanner_payload(ts: str, upbit_scan: list[dict[str, Any]], mexc_scan: list[dict[str, Any]],
                          market_data: dict[str, dict[str, Any]], held_keys: set[str],
                          usdt_krw: float | None, mexc_status: str, mexc_error: str | None,
                          protected: list[str] | None = None) -> dict[str, Any]:
    evaluated_keys = set(market_data.keys())

    def compact_top(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        out = []
        for it in items[:limit]:
            key = make_key(it["exchange"], it["pair"])
            out.append({
                "key": key,
                "exchange": it["exchange"],
                "pair": it["pair"],
                "symbol": it["symbol"],
                "name": it["name"],
                "is_meme": bool(it.get("is_meme", is_meme_symbol(it.get("symbol", "")))),
                "price_krw": it.get("price_krw"),
                "price_native": it.get("price_native"),
                "change_24h_pct": it.get("change_24h_pct"),
                "volume_24h_krw": it.get("volume_24h_krw"),
                "evaluated": key in evaluated_keys,
                "held": key in held_keys,
            })
        return out

    evaluated = []
    for key, m in market_data.items():
        evaluated.append({
            "key": key,
            "exchange": m.get("exchange"),
            "pair": m.get("pair"),
            "symbol": m.get("symbol"),
            "name": m.get("name"),
            "quote": m.get("quote"),
            "is_meme": bool(m.get("is_meme")),
            "price_krw": m.get("price_krw"),
            "price_native": m.get("price_native"),
            "change_24h_pct": m.get("change_24h_pct"),
            "change_1h_pct": m.get("change_1h_pct"),
            "change_4h_pct": m.get("change_4h_pct"),
            "rsi14_15m": m.get("rsi14_15m"),
            "rsi14_1h": m.get("rsi14_1h"),
            "volume_24h_krw": m.get("volume_24h_krw"),
            "held": key in held_keys,
            "stale": bool(m.get("stale")),
        })

    return {
        "timestamp": ts,
        "usdt_krw": usdt_krw,
        "mexc_status": mexc_status,
        "mexc_error": mexc_error,
        "spot_only": True,
        "strategy_mode": STRATEGY_MODE,
        "strategy_note": STRATEGY_NOTE,
        "meme_min_volume_krw": MEME_MIN_VOLUME_KRW,
        "protected_coins": list(protected or []),
        "counts": {
            "upbit_scanned": len(upbit_scan),
            "mexc_scanned": len(mexc_scan),
            "upbit_evaluated": sum(1 for m in market_data.values() if m.get("exchange") == "UPBIT"),
            "mexc_evaluated": sum(1 for m in market_data.values() if m.get("exchange") == "MEXC"),
            "meme_evaluated": sum(1 for m in market_data.values() if m.get("is_meme")),
            "held": len(held_keys),
            "evaluated": len(market_data),
        },
        "upbit_top": compact_top(upbit_scan, SCAN_UPBIT_TOP),
        "mexc_top": compact_top(mexc_scan, SCAN_MEXC_TOP),
        "evaluated": evaluated,
    }


# ----------------------------------------------------------------------------
# Main cycle
# ----------------------------------------------------------------------------
def run_cycle() -> int:
    ts = iso_kst()
    state = load_state()

    print(f"[{ts}] AI Coin Paper Trader v{VERSION} cycle start "
          f"(seed {float(state['initial_seed_krw']):,.0f} KRW)")

    protected = get_protected_coins(state)
    if protected:
        print(f"  protected coins (user holdings — never touched): {', '.join(protected)}")

    # ---- 1) Upbit scan (core; cycle fails only if Upbit itself is unreachable) ----
    try:
        upbit_scan = scan_upbit(protected)
    except Exception as exc:
        print(f"[ERROR] Upbit scan failed: {exc}", file=sys.stderr)
        return 1
    if not upbit_scan:
        print("[ERROR] Upbit scan returned no candidates", file=sys.stderr)
        return 1
    upbit_names = fetch_upbit_market_names()
    for it in upbit_scan:
        it["name"] = upbit_names.get(it["pair"]) or COIN_NAMES.get(it["symbol"]) or it["symbol"]

    usdt_krw = fetch_usdt_krw(state)

    # ---- 2) MEXC scan (graceful: geo-block 403/451 -> unavailable, Upbit still runs) ----
    mexc_status = "ok"
    mexc_error: str | None = None
    mexc_scan: list[dict[str, Any]] = []
    if usdt_krw:
        try:
            mexc_scan = scan_mexc(usdt_krw, protected)
            if not mexc_scan:
                mexc_status = "unavailable"
                mexc_error = "no MEXC USDT tickers returned"
        except Exception as exc:
            mexc_status = "unavailable"
            mexc_error = str(exc)[:240]
            print(f"[WARN] MEXC unavailable ({exc}); continuing with Upbit only", file=sys.stderr)
    else:
        mexc_status = "unavailable"
        mexc_error = "KRW-USDT rate unavailable"
        print("[WARN] KRW-USDT rate unavailable; MEXC disabled for this cycle", file=sys.stderr)
    if mexc_status == "unavailable":
        mexc_scan = []
    for it in mexc_scan:
        it["name"] = COIN_NAMES.get(it["symbol"]) or it["symbol"]

    print(f"  scan: UPBIT {len(upbit_scan)} markets (top: {', '.join(x['symbol'] for x in upbit_scan[:5])}) | "
          f"MEXC {mexc_status} {len(mexc_scan)} pairs (top: {', '.join(x['symbol'] for x in mexc_scan[:5])}) | "
          f"KRW-USDT {usdt_krw}")

    # ---- 3) Candidates: 🐸 meme coins FIRST (volume >= 1억) + top-volume alts to fill + every held position ----
    held = state.get("positions", {}) or {}
    targets = select_targets(state, upbit_scan, mexc_scan, usdt_krw, mexc_status, protected)
    print(f"  targets: {len(targets)} candidates (meme: {sum(1 for t in targets if t.get('is_meme'))}) "
          f"-> {', '.join(t['key'].split(':')[-1] for t in targets[:12])}")

    market_data: dict[str, dict[str, Any]] = {}
    for t in targets:
        key = t["key"]
        item = t.get("item")
        ex, pair = split_key(key)
        prev = state.get("market", {}).get(key)
        pos = held.get(key)
        entry: dict[str, Any] | None = None
        if item is not None and (ex == "UPBIT" or (ex == "MEXC" and mexc_status == "ok" and usdt_krw)):
            try:
                entry = evaluate_candidate(item, float(usdt_krw or 0.0))
            except Exception as exc:
                msg = str(exc)
                print(f"[WARN] evaluate {key} failed: {msg[:160]}", file=sys.stderr)
                if ex == "MEXC" and ("HTTP 403" in msg or "HTTP 451" in msg):
                    mexc_status = "unavailable"
                    mexc_error = msg[:240]
        if entry is None:
            entry = stale_entry_from_state(key, prev, pos)
            if entry is not None:
                print(f"[WARN] {key}: using stale snapshot for held position", file=sys.stderr)
        if entry is None:
            print(f"[WARN] {key}: no data, skipped from evaluation", file=sys.stderr)
            continue
        entry["held"] = bool(t.get("held"))
        entry["is_meme"] = bool(t.get("is_meme", entry.get("is_meme")))
        market_data[key] = entry

    # If every MEXC candidate failed to evaluate, report MEXC unavailable
    if mexc_status == "ok" and not any(m.get("exchange") == "MEXC" and not m.get("stale")
                                         for m in market_data.values()):
        if targets and any(split_key(t["key"])[0] == "MEXC" for t in targets):
            mexc_status = "unavailable"
            mexc_error = mexc_error or "MEXC candle fetch failed for all candidates"
            print("[WARN] MEXC produced no evaluated markets; marking unavailable", file=sys.stderr)

    if not any(m.get("exchange") == "UPBIT" for m in market_data.values()):
        print("[ERROR] No Upbit market data could be evaluated", file=sys.stderr)
        return 1

    fng = fetch_fear_greed()
    prices = {k: float(m["price"]) for k, m in market_data.items() if float(m.get("price") or 0) > 0}

    # Keep held positions' last known price fresh for fallback valuation
    for key, pos in held.items():
        if key in prices:
            pos["last_price_krw"] = prices[key]
            pos["last_price_native"] = market_data[key].get("price_native") or pos.get("last_price_native")

    before = portfolio_snapshot(state, prices)
    valid_keys = list(market_data.keys())
    context = build_context(state, market_data, fng, prices, usdt_krw, mexc_status, protected)

    # ---- 4) Gemini decision ----
    try:
        plan, model_used = call_gemini(context, valid_keys)
    except Exception as exc:
        print(f"[ERROR] Gemini analysis failed: {exc}", file=sys.stderr)
        return 1

    # ---- 5) Execute with guardrails ----
    executed, decision_records = execute_decisions(
        state, plan["decisions"], market_data, plan["stance"], ts, usdt_krw, protected
    )

    after = portfolio_snapshot(state, prices)

    # ---- Record trades (keep latest 200) ----
    state.setdefault("trades", []).extend(executed)
    state["trades"] = state["trades"][-MAX_TRADES:]

    # ---- Record analysis log (keep latest 100) ----
    log_decisions = []
    for rec in decision_records:
        r = {k: v for k, v in rec.items() if k != "trade"}
        if rec.get("trade"):
            t = rec["trade"]
            r["trade"] = {k: t.get(k) for k in ("market", "exchange", "action", "price_krw", "volume",
                                                "amount_krw", "fee_krw", "realized_pnl_krw")}
        log_decisions.append(r)

    log_entry = {
        "timestamp": ts,
        "stance": plan["stance"],
        "market_summary": plan["market_summary"],
        "decisions": log_decisions,
        "trades_executed": [
            {k: t.get(k) for k in ("market", "exchange", "pair", "coin", "name", "quote", "action",
                                   "price_krw", "price", "volume", "amount_krw", "fee_krw",
                                   "realized_pnl_krw", "reason")}
            for t in executed
        ],
        "portfolio": after,
        "fear_greed": fng,
        "model": model_used,
        "usdt_krw": usdt_krw,
        "exchange_status": {"UPBIT": "ok", "MEXC": mexc_status},
        "evaluated_count": len(valid_keys),
        "evaluated_markets": valid_keys,
        "protected_coins": protected,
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
        "usdt_krw": usdt_krw,
        "btc_price_krw": (market_data.get("UPBIT:KRW-BTC") or {}).get("price_krw")
                         or (market_data.get("MEXC:BTCUSDT") or {}).get("price_krw"),
    }
    state.setdefault("equity_history", []).append(equity_entry)
    state["equity_history"] = state["equity_history"][-MAX_EQUITY_HISTORY:]

    # ---- Update top-level snapshots for the dashboard ----
    state["updated_at"] = ts
    state["model_used"] = model_used
    state["summary"] = after
    state["fng"] = fng
    state["usdt_krw"] = usdt_krw
    state["mexc_status"] = mexc_status
    state["exchange_status"] = {"UPBIT": "ok", "MEXC": mexc_status}
    state["market"] = market_data
    state["scanner"] = build_scanner_payload(
        ts, upbit_scan, mexc_scan, market_data, set(held.keys()),
        usdt_krw, mexc_status, mexc_error, protected
    )
    # Keep protection config explicit in every saved state
    state.setdefault("config", {})
    state["config"]["spot_only"] = True
    state["config"]["spot_only_note"] = SPOT_ONLY_NOTE
    state["config"]["protected_coins"] = list(protected)
    state["config"]["protected_note"] = PROTECTED_NOTE
    # 🐸 밈코인 위주 초단타 회전 모드 표시 (대시보드 배지용)
    state["config"]["strategy_mode"] = STRATEGY_MODE
    state["config"]["strategy_note"] = STRATEGY_NOTE

    save_state(state)

    # ---- Console summary (no secrets) ----
    print(f"[{ts}] stance={plan['stance']} model={model_used} mexc={mexc_status} usdt_krw={usdt_krw}")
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
