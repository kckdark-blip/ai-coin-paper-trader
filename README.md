# 🤖 AI 코인 모의매매 봇 v2 (24/7 Paper Trading · Upbit + MEXC)

**Upbit(KRW) · MEXC(USDT)** 공개 시세를 매 사이클 자율 스캔하고 **Google Gemini** AI 판단으로 가상 포트폴리오(**초기 시드 100,000 KRW = 10만 원**)를 15분마다 운용하는 모의매매 봇입니다. 실제 주문·결제는 전혀 일어나지 않습니다.

> 💎 **현물 전용 (Spot only)** — 100% 현물(Spot) 매매만 수행하며 **마진·선물·레버리지·공매도 거래는 절대 금지**입니다 (`config.spot_only: true`, 항상 강제).
>
> 🐸 **밈코인 단타 모드 (MEME_SCALP · 밈코인 위주 초단타 회전)** — 24h 거래대금 1억 원 이상 밈코인을 **후보 최상단에 우선 편성**해(Upbit 최대 10개 + MEXC 최대 6개, `is_meme: true`) 15분·1시간봉 단기 셋업으로 빠르게 회전합니다. **빠른 익절 +5~12%**(모멘텀 둔화 시 즉시 차익 실현) · **규율 있는 손절 -8~10%**(XCN −25% 물타기 손절 교훈 반영, 절대 물타기 금지) · 2~3사이클 무반응 시 시간손절. 기존 비밈코인 보유 포지션(CAP·CFG·BTC·PIEVERSE·SOL 등)은 **강제 청산하지 않고** 자연스러운 익절·약세 교체로 밈코인 비중을 늘립니다. `stance`는 대시보드 호환을 위해 기존 `AGGRESSIVE`/`NEUTRAL`/`DEFENSIVE`를 유지합니다.

- 🌐 라이브 대시보드: <https://kckdark-blip.github.io/ai-coin-paper-trader/>
- ⚙️ 자동 실행: GitHub Actions (`*/15 * * * *`, 매시 0·15·30·45분, UTC = KST 동일)

## v2 핵심 변경점

| 항목 | v1 | **v2** |
|---|---|---|
| 초기 시드 | 1,000,000 KRW | **100,000 KRW (10만 원)** |
| 종목 선정 | 고정 5종목 | **자율 스캔 + 🐸 밈코인 우선**: Upbit 24h 거래대금 상위 20 + MEXC 24h 거래량 상위 15 (+ 보유 종목 전부)에서 **밈코인을 먼저** 뽑고(Upbit 최대 10 + MEXC 최대 6) 남는 슬롯을 상위 알트로 채워 Upbit 14 + MEXC 10개 평가 |
| 거래소 | Upbit (KRW) | **Upbit (KRW) + MEXC (USDT)** — Upbit `KRW-USDT` 환율로 KRW 통합 회계 |
| 비중 제한 | 단일 종목 최대 35% | **제한 없음** — Gemini가 분할 매수부터 100% 몰빵까지 자율 결정 |
| 보호 종목 | 없음 | **`config.protected_coins`** — 사용자가 기존에 홀딩 중인 코인은 스캔·매매·매도 완전 제외 |
| 거래 유형 | — | **💎 현물 전용 (Spot only)** — 마진·선물·레버리지·공매도 절대 금지 (`config.spot_only: true`) |

## 동작 방식

1. **자율 마켓 스캔 (고정 종목 없음)**
   - **Upbit**: `GET /v1/ticker/all?quote_currencies=KRW` 로 전체 KRW 마켓을 받아 24h 거래대금(`acc_trade_price_24h`) 상위 **20개**를 스캔합니다. 한국어 종목명은 `GET /v1/market/all` 에서 가져옵니다.
   - **MEXC**: `GET /api/v3/ticker/24hr` 로 전체 USDT 페어를 받아 24h quote volume 상위 **15개**를 스캔합니다.
   - **필터링**: 스테이블코인(USDT·USDC·USDS·DAI·FDUSD·PYUSD 등), 레버리지 토큰(3L/3S/5L/5S/…UP/DOWN), **보호 종목(`protected_coins`)** 은 스캔에서 제외됩니다.
   - **보유 종목은 항상 포함**: `positions`에 있는 코인은 상위 목록에서 밀려나도 항상 후보에 들어가 추적됩니다.
   - **평가 후보 (🐸 밈코인 우선)**: ① `MEME_COINS` 밈코인 풀(DOGE·SHIB·PEPE·TRUMP·NOT·PENGU·MEME2·PUMP·TOSHI·ANIME·BONK·WIF·WOJAK 등, `BABYDOGE`/`1MBABYDOGE`는 풀에서도 하드 제외) 중 24h 거래대금 **1억 원 이상**인 종목을 거래대금 순으로 Upbit 최대 10개 + MEXC 최대 6개(같은 심볼 중복 제외) → ② 남는 슬롯은 거래대금 상위 비밈코인 알트로 보완(Upbit 14 / MEXC 10 슬롯) → ③ 보유 종목 전부. 각 후보는 `is_meme: true|false`로 표시되고 `market_data`·컨텍스트·스캐너에 전달됩니다. 각 후보의 **15분봉·1시간봉 200개**를 받아 `RSI(14)`, `EMA(9)`, `EMA(21)`, 1시간·4시간 변동률을 계산합니다. (MEXC klines interval은 `15m` / `60m`)
   - Upbit 공개 API는 키가 필요 없습니다. 공포탐욕지수(alternative.me)는 실패해도 무시하고 진행합니다.

2. **환율 & MEXC 장애 대응**
   - Upbit `GET /v1/ticker?markets=KRW-USDT` 로 실시간 `KRW-USDT` 환율을 받아 MEXC USDT 가격·손익을 KRW로 환산합니다(`state.json → usdt_krw`).
   - MEXC가 HTTP 403/451(지역 차단 등)을 반환하면 사이클은 죽지 않고 **`mexc_status: "unavailable"`** 로 기록한 뒤 Upbit만으로 계속 운용합니다. 보유 중인 MEXC 코인은 마지막 스냅샷(`stale: true`)으로 평가만 하고 매매는 보류합니다.

3. **Gemini API** (`gemini-3.5-flash-lite` 우선, 실패 시 `gemini-3.8-flash` 폴백 — 폐기된 `gemini-2.5-flash`는 제거)
   - 포트폴리오·환율·거래소 상태·후보별 지표·보유 포지션·최근 매매/일지를 JSON으로 주고 JSON 판단을 받습니다.
   - 출력: `market_summary` (한국어 2~3문장), `stance` (`AGGRESSIVE`/`NEUTRAL`/`DEFENSIVE`), 후보별 `decisions` (`BUY`/`SELL`/`HOLD`, `ratio` 0.0~1.0, 한국어 `reason`).
   - `BUY`의 `ratio` = 가용 현금 중 사용 비율 (**1.0 = 전액 몰빵**), `SELL`의 `ratio` = 보유 수량 중 매도 비율 (1.0 = 전량 매도). 같은 사이클에서는 **SELL이 먼저 체결**되어 회전 매매(팔고 바로 사기)가 가능합니다.
   - **🐸 밈코인 단타 모드 (`config.strategy_mode: "MEME_SCALP"`)**: 시스템 프롬프트가 밈코인 위주 초단타 회전 트레이더로 동작하도록 지시합니다. `is_meme=true` 후보 중 15분/1시간 단기 셋업(과매도 RSI 반등, 1h 모멘텀 전환, EMA9/EMA21 교차·컬, 고거래량 변동성 딥)에 가용 현금의 20~40%(고확신 시 50~100%)로 진입하고, **+5~12% 빠른 익절 / -8~10% 손절 / 모멘텀 둔화·2~3사이클 정체 시 회전**을 지시합니다. 기존 비밈코인 보유 포지션은 강제 청산하지 않고 익절·약세 교체로 자연스럽게 밈 비중을 늘립니다. 매 사이클 라이브 지표만 새로 평가하고 이전 `HOLD`/`DEFENSIVE` 로그에 억매이지 않습니다. (`stance`는 UI 호환을 위해 `AGGRESSIVE`/`NEUTRAL`/`DEFENSIVE` 유지 — 모델이 `MEME_SCALP`을 반환해도 `AGGRESSIVE`로 정규화)

4. **Python 가드레일** (핵심 안전장치만 유지, 비중 상한 없음)
   - 최소 주문: Upbit **5,000 KRW**, MEXC **5 USDT**(환율 환산, ≈6,800원)
   - 매수·매도 각각 **0.05% 수수료** (`0.0005`) 차감
   - 현금 음수 불가, 보유 수량 초과 매도(oversell) 불가
   - **💎 현물 전용 하드 룰**: `config.spot_only = true` — 100% 현물(Spot) 매매만 수행하며 마진·선물·레버리지·공매도 거래는 절대 금지. Gemini 시스템 프롬프트·`guardrails`·Python 판단 정규화(`normalize_plan`)·체결(`execute_decisions`) 모든 단계에서 차단하며, `SHORT`/`LONG`/`MARGIN`/`FUTURES`/`LEVERAGE` 같은 비현물 주문이나 `leverage`·`margin`·`short` 필드가 오면 자동으로 `HOLD`/`SKIPPED` 처리됩니다.
   - **단일 종목 비중 제한 없음** — ratio 1.0까지 허용
   - **보호 종목 하드 가드**: `protected_coins`에 걸린 시장은 실행 단계에서도 무조건 `SKIPPED (보호 종목)`

5. **기록 & 대시보드**
   - `data/state.json`: `positions`/`trades`/`logs`/`equity_history`, `market`(통합 키 스냅샷), `scanner`(이번 사이클 스캔 상위 + 평가 후보 + `is_meme`·`strategy_mode`), `usdt_krw`, `mexc_status`, `config.spot_only`, `config.protected_coins`, `config.strategy_mode`
   - 마켓/포지션 키는 `"UPBIT:KRW-BTC"`, `"MEXC:BTCUSDT"` 형식이며 거래·로그에 `exchange`(`UPBIT`/`MEXC`)가 기록됩니다.
   - `trades` 최근 200건 · `logs` 최근 100건 · `equity_history` 최근 500건 (KST 타임스탬프)

## 🛡 보호(홀딩) 종목 — 사용자 기존 보유 코인은 건드리지 않음

태영님이 **기존에 홀딩 중인 코인**은 봇의 스캔·매수·매도·매도(손절) 대상에서 **완전히 제외**됩니다. 봇은 오직 자기 시드(100,000원)와 자기가 직접 연 포지션(`positions`)만 관리합니다. 나중에 실전 API를 붙이더라도 사용자의 기존 보유분과 봇의 포지션은 섞이지 않습니다.

설정 방법 — `data/state.json` 의 `config.protected_coins` 를 편집:

```json
"config": {
  "spot_only": true,
  "spot_only_note": "100% 현물(Spot) 매매만 수행하며 마진·선물·레버리지·공매도 거래는 절대 금지.",
  "protected_coins": ["BTC", "ETH"],
  "protected_note": "사용자가 기존에 홀딩 중인 종목 — 봇은 이 코인들을 스캔·매수·매도·손절 대상에서 완전히 제외하며 절대 건드리지 않습니다. 봇은 자기 시드와 자기가 연 포지션만 관리합니다."
}
```

- 코인 심볼만 적으면(`"BTC"`, `"ETH"`, `"XRP"`) **Upbit·MEXC 모든 거래소**에서 그 코인을 제외합니다.
- 특정 거래소만 제외하려면 `"UPBIT:KRW-BTC"`, `"MEXC:BTCUSDT"`, `"KRW-ETH"` 처럼 적습니다.
- 환경변수 `PROTECTED_COINS="BTC,ETH"` 로도 추가할 수 있습니다(둘은 합쳐집니다).
- 기본값은 `["BABYDOGE", "1MBABYDOGE"]`(베이비도지 계열 보호)이며, 대시보드의 **🛡️ 보호(홀딩) 종목** 카드와 상단 배지에 현재 설정이 그대로 표시됩니다.

## 💎 현물 전용 (마진·선물·레버리지·공매도 금지)

이 봇은 **100% 현물(Spot) 매매만** 합니다. **마진거래·선물거래·레버리지·공매도는 절대 하지 않습니다.**

- `data/state.json` → `config.spot_only` 는 항상 `true` 이며, `load_state()` · `execute_decisions()` · `run_cycle()` 에서 매번 `true` 로 강제합니다 (파일에 `false` 가 적혀 있어도 무시).
- Gemini 시스템 프롬프트와 `guardrails` 에 `"100% 현물(Spot) 매매만 수행하며 마진·선물·레버리지·공매도 거래는 절대 금지."` 규칙을 명시하고, `guardrails.spot_only: true` 도 함께 전달합니다.
- 비현물 주문(`SHORT`/`LONG`/`MARGIN`/`FUTURES`/`LEVERAGE` 등)이나 `leverage`·`margin`·`short` 필드가 응답에 섞이면 `normalize_plan()` 에서 자동으로 `HOLD` 로 거부하고, 체결 단계에서도 `SKIPPED (현물 전용 규칙 위반)` 처리됩니다.
- 대시보드 상단에 **💎 현물 전용 (마진·선물 X)** 배지가 표시되고, 안내 배너·푸터에도 같은 내용이 적혀 있습니다.

## 파일 구성

| 파일 | 설명 |
|---|---|
| `bot.py` | 자율 스캔(Upbit+MEXC) → Gemini 판단 → 가드레일 체결 → 상태 저장 |
| `index.html` | 모바일 최적화 다크모드 v2 대시보드 (GitHub Pages, 외부 CDN 없음) |
| `data/state.json` | 포트폴리오·매매·AI 저널·자산곡선·스캐너·보호 설정 상태 |
| `.github/workflows/trade.yml` | 15분 주기 자동 실행 + 상태 커밋 |
| `requirements.txt` | `requests` |

## GitHub Secrets

| 이름 | 용도 |
|---|---|
| `GEMINI_API_KEY` | Gemini API 호출 키 (저장소 Secrets에만 보관) |

## 수동 실행

```bash
export GEMINI_API_KEY="..."
pip install -r requirements.txt
python bot.py
```

## 주의

- **가상 모의투자** 시뮬레이션입니다. 실제 Upbit/MEXC 주문, 입출금, API 키는 사용하지 않습니다.
- 투자 조언이 아니며 수익을 보장하지 않습니다.
