#!/usr/bin/env bash
# =============================================================================
#  «ВелесстройМонтаж» — полный прогон тестов
#
#  bash scripts/run_tests.sh              # все наборы на отдельной БД, порт 8001
#  bash scripts/run_tests.sh s04 s09      # только наборы, чей код начинается с s04/s09
#  VELES_KEEP_SERVER=1 bash scripts/run_tests.sh   # не гасить сервер после прогона
#
#  Тесты работают против отдельной БД backend/data/test_veles.db и отдельного
#  порта (8001) — рабочая база и запущенный дев-сервер не затрагиваются.
# =============================================================================
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
ROOT="$(pwd)"
BACKEND="$ROOT/backend"
PORT="${VELES_TEST_PORT:-8001}"
BASE="http://127.0.0.1:$PORT"
DB="$BACKEND/data/test_veles.db"
if [[ "${VELES_SMOKE_FIXTURE:-0}" == "1" ]]; then
  DB="$BACKEND/data/test_veles_smoke_$$.db"
fi
LOG="${VELES_TEST_LOG:-/tmp/veles_tests.log}"

# --- окружение тестов -------------------------------------------------------
# Клиентские наборы импортируют app.* напрямую (миграции, настройки, секреты),
# поэтому прогон не должен зависеть от production-переменных окружения хоста.
export VELES_TEST_MODE="${VELES_TEST_MODE:-1}"
export ENVIRONMENT="${ENVIRONMENT:-development}"
if [ -z "${SECRET_KEY:-}" ]; then
  SECRET_KEY="$(openssl rand -hex 32 2>/dev/null || echo 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef)"
  export SECRET_KEY
fi

# --- python -----------------------------------------------------------------
if [ -x "$BACKEND/.venv/bin/python" ]; then
  PY="$BACKEND/.venv/bin/python"
  UVICORN="$BACKEND/.venv/bin/uvicorn"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
  UVICORN="python3 -m uvicorn"
else
  echo "Не найден python. Создайте окружение:"
  echo "  python3 -m venv backend/.venv && backend/.venv/bin/pip install -r backend/requirements.txt"
  exit 1
fi

if ! "$PY" -c "import httpx, fastapi" >/dev/null 2>&1; then
  echo "Не установлены зависимости. Выполните:"
  echo "  $PY -m pip install -r backend/requirements.txt"
  exit 1
fi

# --- чистая тестовая БД ------------------------------------------------------
mkdir -p "$BACKEND/data"
rm -f "$DB" "$DB-wal" "$DB-shm"
rm -f "$LOG"

echo "Тестовая БД : $DB"
echo "Тестовый API: $BASE"
echo "Лог сервера : $LOG"

# --- запуск сервера ----------------------------------------------------------
cd "$BACKEND" || exit 1
DATABASE_URL="sqlite:///$DB" \
DEMO_DATA=1 \
VELES_TEST_MODE=1 \
CELERY_TASK_ALWAYS_EAGER=1 \
STORAGE_PATH="$BACKEND/data/test_storage" \
  $UVICORN app.main:app --host 127.0.0.1 --port "$PORT" --log-level warning > "$LOG" 2>&1 &
SERVER_PID=$!

cleanup() {
  if [ "${VELES_KEEP_SERVER:-0}" != "1" ]; then
    kill "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
    if [[ "${VELES_SMOKE_FIXTURE:-0}" == "1" ]]; then rm -f "$DB" "$DB-wal" "$DB-shm"; fi
  fi
}
trap cleanup EXIT INT TERM

echo -n "Ожидание старта сервера"
for _ in $(seq 1 120); do
  if "$PY" - "$BASE" <<'PYWAIT' >/dev/null 2>&1
import sys, httpx
sys.exit(0 if httpx.get(sys.argv[1] + "/api/health", timeout=3).status_code == 200 else 1)
PYWAIT
  then
    echo " — готово"
    break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo " — сервер упал при старте. Лог:"
    tail -40 "$LOG"
    exit 1
  fi
  echo -n "."
  sleep 1
done

if ! "$PY" -c "import httpx,sys; httpx.get(sys.argv[1]+'/api/health', timeout=5).raise_for_status()" "$BASE" >/dev/null 2>&1; then
  echo "Сервер не поднялся на $BASE. Последние строки лога:"
  tail -40 "$LOG"
  exit 1
fi

# --- наборы -------------------------------------------------------------------
FILTER="${*:-}"
SUITES=$(ls "$ROOT"/scripts/tests/s*.py 2>/dev/null | sort)

TOTAL_PASS=0
TOTAL_FAIL=0
FAILED_SUITES=""
RAN=0

run_one() {
  local file="$1" label="$2"
  local out rc
  echo
  echo "############################################################"
  echo "# $label"
  echo "############################################################"
  out=$("$PY" "$file" "$BASE" 2>&1)
  rc=$?
  echo "$out"
  local line
  line=$(echo "$out" | grep "^SUITE_RESULT " | tail -1)
  if [ -n "$line" ]; then
    local p f
    p=$(echo "$line" | awk '{print $3}')
    f=$(echo "$line" | awk '{print $4}')
    TOTAL_PASS=$((TOTAL_PASS + p))
    TOTAL_FAIL=$((TOTAL_FAIL + f))
  elif [ $rc -eq 0 ]; then
    TOTAL_PASS=$((TOTAL_PASS + 1))
  else
    TOTAL_FAIL=$((TOTAL_FAIL + 1))
    FAILED_SUITES="$FAILED_SUITES $label(запуск)"
  fi
  RAN=$((RAN + 1))
  return 0
}

for file in $SUITES; do
  name=$(basename "$file" .py)
  if [ -n "$FILTER" ]; then
    match=0
    for f in $FILTER; do
      case "$name" in
        "$f"*) match=1 ;;
      esac
    done
    [ $match -eq 1 ] || continue
  fi
  run_one "$file" "$name"
done

# сквозной e2e-сценарий (отдельный скрипт, свой формат итога)
if [ -z "$FILTER" ] || [ "${FILTER//e2e/}" != "$FILTER" ]; then
  echo
  echo "############################################################"
  echo "# e2e: scripts/smoke.py (сквозной сценарий смены)"
  echo "############################################################"
  # smoke.py validates the pristine reference totals. Import suites publish real new positions.
  if [[ "$FILTER" == "e2e" ]]; then
    out=$("$PY" "$ROOT/scripts/smoke.py" "$BASE" 2>&1)
    rc=$?
  else
    out=$(VELES_SMOKE_FIXTURE=1 VELES_KEEP_SERVER=0 VELES_BUILD_FRONTEND=0 VELES_TEST_PORT=$((PORT + 1)) \
          VELES_TEST_LOG="$LOG.smoke" bash "$ROOT/scripts/run_tests.sh" e2e 2>&1)
    rc=$?
  fi
  echo "$out"
  line=$(echo "$out" | grep "^ИТОГО:" | tail -1)
  if [ -n "$line" ]; then
    p=$(echo "$line" | sed -E 's/.*ИТОГО: ([0-9]+) успешно.*/\1/')
    f=$(echo "$line" | sed -E 's/.*успешно, ([0-9]+) ошибок.*/\1/')
    TOTAL_PASS=$((TOTAL_PASS + p))
    TOTAL_FAIL=$((TOTAL_FAIL + f))
  fi
  if [ $rc -ne 0 ]; then
    [[ -z "$line" ]] && TOTAL_FAIL=$((TOTAL_FAIL + 1))
    FAILED_SUITES="$FAILED_SUITES e2e"
  fi
  RAN=$((RAN + 1))
  echo "SUITE_RESULT e2e ${p:-0} ${f:-0}"
fi

# --- опционально: сборка фронтенда -------------------------------------------
if [ "${VELES_BUILD_FRONTEND:-0}" = "1" ] && [ -d "$ROOT/frontend/node_modules" ]; then
  echo
  echo "############################################################"
  echo "# frontend: vite build"
  echo "############################################################"
  (cd "$ROOT/frontend" && npm run build) && TOTAL_PASS=$((TOTAL_PASS + 1)) \
    || { TOTAL_FAIL=$((TOTAL_FAIL + 1)); FAILED_SUITES="$FAILED_SUITES frontend-build"; }
fi

# --- сводка -------------------------------------------------------------------
echo
echo "======================================================================"
echo "  ИТОГО ПО ВСЕМ НАБОРАМ: набор запущено $RAN"
echo "  проверок успешно : $TOTAL_PASS"
echo "  проверок с ошибкой: $TOTAL_FAIL"
if [ -n "$FAILED_SUITES" ]; then
  echo "  проблемные наборы:$FAILED_SUITES"
fi
echo "======================================================================"
if [ "$TOTAL_FAIL" -gt 0 ]; then
  echo "Подробности ошибок сервера: $LOG"
  exit 1
fi
exit 0
