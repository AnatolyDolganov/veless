#!/usr/bin/env bash
# =============================================================================
#  «ВелесстройМонтаж» — установка на Ubuntu (22.04 / 24.04) для работы по адресу
#  https://app.anatolydolganov.ru
#
#  Запуск (из корня репозитория, на сервере, под root/sudo):
#      sudo bash deploy/install-ubuntu.sh
#
#  Переменные (необязательно):
#      DOMAIN=app.anatolydolganov.ru  — домен сайта
#      APP_DIR=/opt/veles             — куда установить
#      BUILD_FRONTEND=auto            — auto|yes|no (auto: собирает, если нет dist)
#      SETUP_TLS=1                    — 1: сразу выпустить сертификат certbot
#      EMAIL=admin@anatolydolganov.ru — e-mail для Let's Encrypt
#
#  Скрипт идемпотентен: повторный запуск обновляет код, зависимости и конфиги,
#  не трогая /opt/veles/backend/data (БД и файлы) и существующий /opt/veles/.env.
# =============================================================================
set -euo pipefail

DOMAIN="${DOMAIN:-app.anatolydolganov.ru}"
APP_DIR="${APP_DIR:-/opt/veles}"
BUILD_FRONTEND="${BUILD_FRONTEND:-auto}"
SETUP_TLS="${SETUP_TLS:-1}"
EMAIL="${EMAIL:-admin@${DOMAIN#*.}}"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

[ "$(id -u)" = "0" ] || { echo "Запустите под root: sudo bash deploy/install-ubuntu.sh"; exit 1; }
echo "==> Установка «ВелесстройМонтаж» в $APP_DIR (домен $DOMAIN)"

# --- 1. Системные пакеты -------------------------------------------------------
echo "==> Системные пакеты"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip nginx certbot \
    python3-certbot-nginx rsync openssl curl ca-certificates \
    openssh-client tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus >/dev/null

# Node.js 20.x нужен только если фронтенд собирается на сервере
need_node=0
if [ "$BUILD_FRONTEND" = "yes" ]; then need_node=1; fi
if [ "$BUILD_FRONTEND" = "auto" ] && [ ! -f "$SRC_DIR/frontend/dist/index.html" ]; then need_node=1; fi
if [ "$need_node" = "1" ] && ! command -v node >/dev/null 2>&1; then
  echo "==> Node.js 20 (для сборки фронтенда)"
  curl -fsSL https://deb.nodesource.com/setup_20.x | bash - >/dev/null
  apt-get install -y -qq nodejs >/dev/null
fi
if [ "$need_node" = "1" ]; then
  node -e 'const [a,b]=process.versions.node.split(".").map(Number); if (!((a===20 && b>=19) || (a===22 && b>=12) || a>22)) { console.error("Для сборки нужен Node.js 20.19+ или 22.12+"); process.exit(1); }'
fi

# --- 2. Пользователь и каталог -------------------------------------------------
id -u veles >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin veles
mkdir -p "$APP_DIR/backend/data/storage" "$APP_DIR/data/rd"

echo "==> Копирование кода (без БД, .venv и node_modules)"
rsync -a --delete \
  --exclude '.git' --exclude 'backend/.venv' --exclude 'backend/data' \
  --exclude '/data/rd/' --exclude 'frontend/node_modules' --exclude 'e2e/.cache' \
  "$SRC_DIR"/ "$APP_DIR"/
# собранный dist тоже переносим (он не в backend/data)
[ -d "$SRC_DIR/frontend/dist" ] && rsync -a --delete "$SRC_DIR/frontend/dist/" "$APP_DIR/frontend/dist/"

# --- 3. Конфигурация .env (создаётся один раз) ---------------------------------
if [ ! -f "$APP_DIR/.env" ]; then
  echo "==> Создаю $APP_DIR/.env"
  SECRET="$(openssl rand -hex 32)"
  cat > "$APP_DIR/.env" <<EOF
ENVIRONMENT=production
SECRET_KEY=$SECRET
ACCESS_TOKEN_TTL_MINUTES=720
CORS_ORIGINS=https://$DOMAIN
DATABASE_URL=sqlite:///$APP_DIR/backend/data/veles.db
DB_ECHO=false
# схема БД управляется миграциями Alembic (см. docs/DEPLOY.md)
USE_ALEMBIC=1
# Очереди задач: на одиночном сервере без Redis — синхронный режим.
# Для фонового воркера: поставьте redis, CELERY_TASK_ALWAYS_EAGER=0, REDIS_ENABLED=1
# и запустите: celery -A app.celery_app worker (см. docs/DEPLOY.md).
CELERY_TASK_ALWAYS_EAGER=1
REDIS_ENABLED=0
REDIS_URL=redis://127.0.0.1:6379/0
STORAGE_BACKEND=filesystem
STORAGE_DIR=$APP_DIR/backend/data/storage
FRONTEND_DIST=$APP_DIR/frontend/dist
DEMO_DATA=0
# демо-учётки отключены: при первом старте создаётся admin со случайным паролем
# (файл backend/data/initial_admin_password.txt, смена пароля обязательна при входе)
DEMO_USERS=0
# планировщик ведёт отдельный юнит veles-scheduler (Environment RUN_SCHEDULER=1)
RUN_SCHEDULER=0
DAY_SHIFT_DEADLINE=08:30
NIGHT_SHIFT_DEADLINE=20:00
REPORT_MAIL_FROM=noreply@$DOMAIN
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
# --- ИИ-помощник: локальная модель (on-prem Ollama, docs/AI_ASSISTANT.md) ---
# off | stub | on — «вопросы к данным» и полировка черновиков локальной моделью
ASSISTANT_LLM=off
ASSISTANT_LLM_URL=http://127.0.0.1:11434
ASSISTANT_LLM_MODEL=qwen3:4b
# автозапуск `ollama serve` при старте веб-приложения (внешний сервис не
# трогается; нет бинаря — мягкая деградация в 503). Подробности: docs/DEPLOY.md.
ASSISTANT_LLM_AUTOSTART=0
# ASSISTANT_LLM_AUTOPULL=1
EOF
  chmod 600 "$APP_DIR/.env"
  chown veles:veles "$APP_DIR/.env"   # сервис читает .env из-под User=veles
else
  echo "==> $APP_DIR/.env уже есть — не трогаю (проверьте CORS_ORIGINS=https://$DOMAIN)"
fi

# --- 4. Python-окружение --------------------------------------------------------
echo "==> Виртуальное окружение и зависимости Python"
[ -d "$APP_DIR/backend/.venv" ] || python3 -m venv "$APP_DIR/backend/.venv"
"$APP_DIR/backend/.venv/bin/pip" install -q --upgrade pip wheel
"$APP_DIR/backend/.venv/bin/pip" install -q -r "$APP_DIR/backend/requirements.txt"

# --- 5. Сборка фронтенда --------------------------------------------------------
if [ "$BUILD_FRONTEND" = "yes" ] || { [ "$BUILD_FRONTEND" = "auto" ] && [ ! -f "$APP_DIR/frontend/dist/index.html" ]; }; then
  echo "==> Сборка фронтенда (npm ci && npm run build)"
  (cd "$APP_DIR/frontend" && npm ci --no-audit --no-fund && npm run build)
else
  echo "==> Фронтенд: использую готовый frontend/dist из репозитория"
fi

# --- 6. systemd + nginx ---------------------------------------------------------
echo "==> systemd-сервисы veles, veles-scheduler и veles-rd-worker"
cp "$APP_DIR/deploy/veles.service" /etc/systemd/system/veles.service
cp "$APP_DIR/deploy/veles-scheduler.service" /etc/systemd/system/veles-scheduler.service
cp "$APP_DIR/deploy/veles-rd-worker.service" /etc/systemd/system/veles-rd-worker.service
sed -i "s#/opt/veles#$APP_DIR#g" /etc/systemd/system/veles.service /etc/systemd/system/veles-scheduler.service /etc/systemd/system/veles-rd-worker.service
systemctl daemon-reload
systemctl enable veles veles-scheduler veles-rd-worker >/dev/null 2>&1 || true

echo "==> Сайт nginx для $DOMAIN"
# Самоподписанная заглушка: конфиг сайта объявляет listen 443 ssl, а сертификата
# Let's Encrypt ещё нет — без этих строк `nginx -t` падает и установка обрывается.
# После `certbot --nginx` пути заменятся на выданные автоматически.
mkdir -p /etc/nginx/ssl /var/www/html
if [ ! -f /etc/nginx/ssl/veles-selfsigned.pem ]; then
  openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
    -keyout /etc/nginx/ssl/veles-selfsigned.pem \
    -out /etc/nginx/ssl/veles-selfsigned.pem \
    -subj "/CN=$DOMAIN" >/dev/null 2>&1
  chmod 600 /etc/nginx/ssl/veles-selfsigned.pem
fi
cp "$APP_DIR/deploy/nginx-veles.conf" /etc/nginx/sites-available/veles
sed -i "s/app\.anatolydolganov\.ru/$DOMAIN/g" /etc/nginx/sites-available/veles
ln -sf /etc/nginx/sites-available/veles /etc/nginx/sites-enabled/veles
rm -f /etc/nginx/sites-enabled/default
nginx -t

chown -R veles:veles "$APP_DIR"

echo "==> Перезапуск сервисов"
systemctl restart veles
systemctl restart veles-scheduler
systemctl restart veles-rd-worker
systemctl reload nginx || systemctl restart nginx

# --- 7. Firewall -----------------------------------------------------------------
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow 'Nginx Full' >/dev/null || true
  ufw allow OpenSSH >/dev/null || true
fi

# --- 8. TLS -----------------------------------------------------------------------
if [ "$SETUP_TLS" = "1" ]; then
  echo "==> Выпуск сертификата Let's Encrypt для $DOMAIN"
  if certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect; then
    systemctl reload nginx
  else
    echo "!! certbot не смог выпустить сертификат (проверьте DNS A-запись $DOMAIN → этот сервер"
    echo "   и доступность порта 80). Если домен за Cloudflare — временно переключите"
    echo "   A-запись в режим 'DNS only' (серое облако), повторите выпуск, затем верните"
    echo "   проксирование и SSL/TLS mode 'Full (strict)':"
    echo "   sudo certbot --nginx -d $DOMAIN"
    echo "   Сайт при этом уже работает по HTTPS с самоподписанным сертификатом"
    echo "   (браузер покажет предупреждение до успешного выпуска)."
  fi
fi

# --- 9. Контроль -------------------------------------------------------------------
sleep 2
if curl -fsS "http://127.0.0.1:8000/api/health" >/dev/null 2>&1; then
  echo
  echo "=============================================================================="
  echo "  Готово. Сервис veles запущен, nginx проксирует https://$DOMAIN"
  echo "  Проверка:   systemctl status veles veles-scheduler veles-rd-worker && curl -s https://$DOMAIN/api/health"
  echo "  Логи:       journalctl -u veles -f"
  if [ -f "$APP_DIR/backend/data/initial_admin_password.txt" ]; then
    echo "  Админ:      логин admin, временный пароль —"
    echo "              $APP_DIR/backend/data/initial_admin_password.txt"
    echo "              (смена пароля потребуется при первом входе)"
  fi
  echo "  Обновление: sudo bash $APP_DIR/deploy/install-ubuntu.sh   (из нового кода)"
  echo "=============================================================================="
else
  echo "!! Бэкенд не отвечает на 127.0.0.1:8000 — смотрите journalctl -u veles -n 50"
  exit 1
fi
