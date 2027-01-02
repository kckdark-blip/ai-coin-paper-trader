#!/usr/bin/env bash
# ============================================================================
# S22(Termux) 실시간 감시 모드 실행 스크립트
#   - 매 5분(기본)마다 시세 조회 + pure-Python 룰 감시 (트레일링 스탑 / 손절 / 익절 / 서킷브레이커)
#   - Gemini AI 호출은 ① 급등락·신규 진입 기회 ② 보유 상태 변경 ③ 정기 간격(기본 30분)에만!
#   - 사용법:  export GEMINI_API_KEY="발급키" && bash run_s22.sh
# ============================================================================
set -u
cd "$(dirname "$0")" || exit 1

if [ -z "${GEMINI_API_KEY:-}" ]; then
  echo "❌ GEMINI_API_KEY 가 없습니다. 먼저 실행하세요:"
  echo '   export GEMINI_API_KEY="발급받은_키"'
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ python3 가 없습니다 — Termux 에서: pkg install -y python"
  exit 1
fi
python3 -c "import requests" >/dev/null 2>&1 || pip install -q requests

# 화면이 꺼져도 CPU/네트워크가 잠들지 않도록 wake-lock (Termux:API)
WAKE_LOCKED=0
if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock && WAKE_LOCKED=1
  trap '[ "$WAKE_LOCKED" = "1" ] && termux-wake-unlock' EXIT
  echo "🔒 termux-wake-lock 활성화 (종료 시 자동 해제)"
else
  echo "ℹ️ termux-wake-lock 없음 — pkg install -y termux-api 후 사용 권장 (배터리 최적화 제외도 필요)"
fi

INTERVAL="${WATCH_INTERVAL:-300}"
export WATCH_AI_COOLDOWN_SEC="${WATCH_AI_COOLDOWN_SEC:-1800}"
export WATCH_INTERVAL="$INTERVAL"
echo "🟢 S22 실시간 감시 시작 — ${INTERVAL}초 주기 · 정기 Gemini ${WATCH_AI_COOLDOWN_SEC}초 · 중지 Ctrl+C"

python3 bot.py --watch --interval "$INTERVAL"
