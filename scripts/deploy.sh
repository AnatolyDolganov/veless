#!/usr/bin/env bash
# Выкладка Veles: GitHub -> /opt/veles. Запускать от root: bash scripts/deploy.sh
set -euo pipefail
APP=/opt/veles
BRANCH=main
[ "$(id -u)" -eq 0 ] || { echo "Запускать от root"; exit 1; }
cd "$APP"

echo "==> 0. Проверка состояния"
git fetch origin
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "!! Есть незакоммиченные правки, прерываю:"; git status --short; exit 1
fi
PREV=$(git rev-parse HEAD)
echo "$PREV" > /root/veles-prev-commit.txt
echo "локально: $(git rev-parse --short HEAD)  ->  origin: $(git rev-parse --short origin/$BRANCH)"
git diff --stat HEAD "origin/$BRANCH" || true

# Capture the queue used by the running API before installing new unit files.
# This also preserves installations that still use backend/data/rd.
source "$APP/scripts/rd-deploy.sh"
RD_DIR=$(rd_api_dir /proc)
echo "Очередь РД: $RD_DIR"

echo "==> 1. Бэкап БД и .env"
sudo -u veles env RD_DATA_DIR="$RD_DIR" bash "$APP/scripts/backup_db.sh"
cp "$APP/.env" "/root/veles-env-$(date +%F-%H%M).bak"

echo "==> 2. Pull"
git pull --ff-only origin "$BRANCH"
# The initial helper was loaded before pulling; use the installed revision for
# the unit overrides and post-restart checks below. Keep the selected RD_DIR.
source "$APP/scripts/rd-deploy.sh"
CHANGED=$(git diff --name-only "$PREV" HEAD || true)
printf '%s\n' "$CHANGED" | while read -r f; do
  [ -n "$f" ] && [ -e "$APP/$f" ] && chown veles:veles "$APP/$f" || true
done

echo "==> 3. Зависимости бэкенда"
OCR_LANGS=$(tesseract --list-langs 2>/dev/null || true)
if ! grep -qx eng <<< "$OCR_LANGS" || ! grep -qx rus <<< "$OCR_LANGS"; then
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus
fi
(cd "$APP/backend" && sudo -u veles .venv/bin/pip install -q -r requirements.txt)

echo "==> 4. Миграции"
(cd "$APP/backend" && sudo -u veles .venv/bin/alembic upgrade head)

echo "==> 5. Фронтенд"
if printf '%s\n' "$CHANGED" | grep -q '^frontend/' || [ ! -f "$APP/frontend/dist/index.html" ]; then
  sudo -u veles -H bash -lc "cd $APP/frontend && npm ci && npm run build"
else
  echo "frontend/ не менялся — сборка пропущена"
fi

if printf '%s\n' "$CHANGED" | grep -q '^deploy/nginx'; then
  echo "!! Менялся nginx-конфиг — обнови вручную: cp deploy/nginx-veles.conf ... && nginx -t && systemctl reload nginx"
fi

echo "==> 6. Рестарт"
install -d -o veles -g veles -m 0750 "$RD_DIR"
install -m 0644 "$APP/deploy/veles.service" /etc/systemd/system/veles.service
install -m 0644 "$APP/deploy/veles-rd-worker.service" /etc/systemd/system/veles-rd-worker.service
# Apply after older drop-ins, without deleting them or moving either database.
rd_write_overrides /etc/systemd/system "$RD_DIR"
systemctl daemon-reload
systemctl enable veles-rd-worker
systemctl restart veles veles-scheduler veles-rd-worker

echo "==> 7. Проверка"
systemctl is-active veles veles-scheduler veles-rd-worker
# Allow processes to finish starting, then require three consecutive checks.
# A persistent mismatch must still fail deployment.
rd_wait_for_processes "$RD_DIR" /proc
echo "API и воркер используют очередь РД: $RD_DIR"
for i in $(seq 1 40); do
  curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS http://127.0.0.1:8000/api/health || { echo "!! API не поднялся. Смотри: journalctl -u veles -n 50 --no-pager"; exit 1; }
echo
echo "Готово: $(git rev-parse --short HEAD). Откат: git reset --hard \$(cat /root/veles-prev-commit.txt)"
