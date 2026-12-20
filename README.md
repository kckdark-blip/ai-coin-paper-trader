# 🤖 AI 코인 모의매매 봇 (24/7 Paper Trading)

Upbit 실시간 시세와 **Google Gemini** AI 판단으로 가상 포트폴리오(**초기 시드 1,000,000 KRW**)를 15분마다 자동 운용하는 모의매매 봇입니다. 실제 주문·결제는 전혀 일어나지 않습니다.

- 🌐 라이브 대시보드: <https://kckdark-blip.github.io/ai-coin-paper-trader/>
- ⚙️ 자동 실행: GitHub Actions (`*/15 * * * *`, 매시 0·15·30·45분, UTC 기준 = KST 동일)

## 동작 방식

1. **Upbit 공개 API** (키 불필요)로 5개 종목의 현재가·24h 변동률·거래대금과 15분/1시간 캔들(최근 200개)을 가져와 `RSI(14)`, `EMA(9)`, `EMA(21)`, 1시간·4시간 변동률을 계산합니다.
   - 대상: `KRW-BTC`, `KRW-ETH`, `KRW-XRP`, `KRW-SOL`, `KRW-DOGE`
   - 공포탐욕지수(alternative.me)는 실패해도 무시하고 진행합니다.
2. **Gemini API** (`gemini-3.5-flash-lite` 우선, 실패 시 `gemini-3.8-flash` → `gemini-2.5-flash` 폴백)에 포트폴리오·시장 스냅샷을 주고 JSON으로 판단을 받습니다.
   - `market_summary` (한국어 2~3문장), `stance` (`AGGRESSIVE`/`NEUTRAL`/`DEFENSIVE`), 종목별 `decisions` (`BUY`/`SELL`/`HOLD`, `ratio`, 한국어 `reason`)
3. **Python 가드레일**이 모든 주문을 검증합니다.
   - 최소 주문 5,000 KRW
   - 단일 종목 최대 35% (총자산 대비)
   - 매수·매도 각각 0.05% 수수료
   - 현금 음수·과매도(oversell) 불가
   - BUY의 `ratio` = 가용 현금 중 사용 비율, SELL의 `ratio` = 보유 수량 중 매도 비율
4. 결과를 `data/state.json`에 기록하고 커밋합니다.
   - `trades` 최근 200건 · `logs` 최근 100건 · `equity_history` 최근 500건 (KST 타임스탬프)

## 파일 구성

| 파일 | 설명 |
|---|---|
| `bot.py` | 시세 수집 → Gemini 판단 → 가드레일 체결 → 상태 저장 |
| `index.html` | 모바일 최적화 다크모드 대시보드 (GitHub Pages, 외부 CDN 없음) |
| `data/state.json` | 포트폴리오·매매·AI 저널·자산곡선 상태 |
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

- **가상 모의투자** 시뮬레이션입니다. 실제 Upbit 주문, 입출금, API 키는 사용하지 않습니다.
- 투자 조언이 아니며 수익을 보장하지 않습니다.
