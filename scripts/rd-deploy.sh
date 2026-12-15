#!/usr/bin/env bash
# Helpers for scripts/deploy.sh. The caller supplies the real systemd and proc paths.
rd_api_dir() {
  local proc_root=$1 pid entry value
  pid=$(systemctl show veles -p MainPID --value)
  if [[ "$pid" =~ ^[1-9][0-9]*$ ]]; then
    if [[ ! -r "$proc_root/$pid/environ" ]]; then
      echo "Не удалось прочитать окружение работающего API." >&2
      return 1
    fi
    entry=$(tr '\0' '\n' < "$proc_root/$pid/environ" | sed -n '/^RD_DATA_DIR=/p' | tail -n 1)
    if [[ -z "$entry" ]]; then
      # Repository default only applies when the variable is absent.
      value=/opt/veles/backend/data/rd
    else
      value=${entry#RD_DATA_DIR=}
      if [[ -z "$value" ]]; then
        echo 'Пустой RD_DATA_DIR API: проверьте рабочий каталог и обе базы РД до обновления и бэкапа.' >&2
        return 1
      fi
    fi
  elif [[ -f /opt/veles/backend/data/rd/rd.sqlite3 && -f /opt/veles/data/rd/rd.sqlite3 ]]; then
    echo 'Две базы РД, а API остановлен: невозможно определить активную очередь.' >&2
    return 1
  elif [[ -f /opt/veles/backend/data/rd/rd.sqlite3 ]]; then
    value=/opt/veles/backend/data/rd
  else
    value=/opt/veles/data/rd
  fi
  case "$value" in
    /opt/veles/backend/data/rd|/opt/veles/data/rd) printf '%s\n' "$value" ;;
    *) echo "Нестандартный RD_DATA_DIR API: $value. Проверьте конфигурацию." >&2; return 1 ;;
  esac
}

rd_write_overrides() {
  local systemd_root=$1 data_dir=$2 unit dir tmp env_file
  case "$data_dir" in
    /opt/veles/backend/data/rd|/opt/veles/data/rd) ;;
    *) echo 'Недопустимый каталог РД.' >&2; return 1 ;;
  esac
  for unit in veles veles-rd-worker; do
    dir="$systemd_root/$unit.service.d"
    mkdir -p "$dir"
    # EnvironmentFile values override Environment values, including those in
    # drop-ins. Append our own file after the unit's /opt/veles/.env.
    env_file="$dir/zzzz-veles-rd-queue.env"
    tmp=$(mktemp "$dir/.veles-rd-env.XXXXXX")
    printf 'RD_DATA_DIR="%s"\n' "$data_dir" > "$tmp"
    chmod 0644 "$tmp"
    mv -f "$tmp" "$env_file"
    tmp=$(mktemp "$dir/.veles-rd-queue.XXXXXX")
    printf '[Service]\nEnvironmentFile=%s\nReadWritePaths="%s"\n' "$env_file" "$data_dir" > "$tmp"
    chmod 0644 "$tmp"
    mv -f "$tmp" "$dir/zzzz-veles-rd-queue.conf"
  done
}

rd_verify_process() {
  local unit=$1 expected=$2 proc_root=$3 pid actual
  systemctl is-active --quiet "$unit" || {
    echo "Сервис $unit не активен." >&2; return 1;
  }
  pid=$(systemctl show "$unit" -p MainPID --value)
  [[ "$pid" =~ ^[1-9][0-9]*$ && -r "$proc_root/$pid/environ" ]] || {
    echo "Нет работающего процесса $unit." >&2; return 1;
  }
  actual=$(tr '\0' '\n' < "$proc_root/$pid/environ" | sed -n 's/^RD_DATA_DIR=//p' | tail -n 1)
  [[ "$actual" == "$expected" ]] || {
    echo "$unit использует RD_DATA_DIR=$actual вместо $expected." >&2; return 1;
  }
}

rd_wait_for_processes() {
  local expected=$1 proc_root=$2 attempts=${3:-15} delay=${4:-1}
  local i stable=0 error=''
  for ((i=1; i<=attempts; i++)); do
    if error=$(rd_verify_process veles "$expected" "$proc_root" 2>&1) &&
       error=$(rd_verify_process veles-rd-worker "$expected" "$proc_root" 2>&1); then
      ((stable+=1))
      ((stable < 3)) || return 0
    else
      stable=0
    fi
    ((i == attempts)) || sleep "$delay"
  done
  echo "Не удалось трижды подряд подтвердить каталог РД API и воркера." >&2
  [[ -z "$error" ]] || printf '%s\n' "$error" >&2
  return 1
}
