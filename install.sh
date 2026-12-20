#!/bin/bash

# ============================================================
#  Установщик бота Playerok Universal
# ============================================================

set -e

BOT_NAME="playerokuniversal"
SERVICE="$BOT_NAME"
BOT_DIR="/root/playerokuniversal"
BOT_FILE="bot.py"
REPO="alleexxeeyy/playerok-universal"
SERVICE_FILE="/etc/systemd/system/${BOT_NAME}.service"
PYTHON="python3.12"
CMD="pluniversal"

# Цвета
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BLUE='\033[0;34m'
MAGENTA='\033[0;35m'
WHITE='\033[1;37m'
GRAY='\033[0;90m'
NC='\033[0m'
BOLD='\033[1m'

# Символы
CHECK="${GREEN}✔${NC}"
CROSS="${RED}✘${NC}"
ARROW="${CYAN}›${NC}"
DOT="${GRAY}·${NC}"

info()    { echo -e "  ${CYAN}  ${NC} $1"; }
success() { echo -e "  ${CHECK}  $1"; }
warn()    { echo -e "  ${YELLOW}⚠${NC}  $1"; }
error()   { echo -e "\n  ${CROSS}  ${RED}${BOLD}$1${NC}\n"; exit 1; }
step()    { echo -e "\n  ${BOLD}${WHITE}$1${NC}"; echo -e "  ${GRAY}$(printf '─%.0s' {1..44})${NC}"; }

finish_release() {
  local result=$? name
  trap - EXIT
  if (( result != 0 )) && [[ -d "$STAGE/old" ]]; then
    echo "Обновление не удалось, возвращаю прежние файлы" >&2
    if [[ "$STARTED" == true ]]; then
      systemctl stop "$SERVICE" || { echo "Не удалось остановить бота. Копия осталась в $STAGE" >&2; exit 1; }
    fi
    for name in "${CHANGED[@]}"; do
      if [[ -e "$STAGE/old/$name" || -L "$STAGE/old/$name" ]]; then
        if [[ -e "$BOT_DIR/$name" ]]; then mv "$BOT_DIR/$name" "$STAGE/failed/$name"; fi
        mv "$STAGE/old/$name" "$BOT_DIR/$name"
      elif [[ ! -e "$SOURCE/$name" ]]; then
        mv "$BOT_DIR/$name" "$STAGE/failed/$name"
      fi
    done
    if [[ -d "$STAGE/venv" ]]; then
      mv "$BOT_DIR/venv" "$STAGE/failed/venv"
      mv "$STAGE/venv" "$BOT_DIR/venv"
    fi
    if [[ "$WAS_ACTIVE" == true ]]; then
      systemctl start "$SERVICE" || echo "Не удалось запустить прежнюю версию. Проверьте pluniversal log" >&2
    fi
  fi
  rm -rf -- "$STAGE"
  exit "$result"
}

prepare_release() {
  local url roots name
  set -o pipefail
  mkdir -p "$BOT_DIR"
  if command -v flock >/dev/null; then
    exec 9<"$BOT_DIR"
    flock -n 9 || { echo "Обновление уже выполняется" >&2; exit 1; }
  fi
  STAGE=$(mktemp -d "$BOT_DIR.update.XXXXXXXX")
  trap finish_release EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  RELEASE_FILES=(.templates core playerokapi plbot tgbot bot.py bootstrap.py data.py settings.py updater.py utils.py
                 requirements.txt install.sh install.bat install_mac.command start.bat start_mac.command LICENSE README.md __init__.py)
  if [[ -n "${1:-}" ]]; then
    mkdir -p "$STAGE/unpacked/local"
    for name in "${RELEASE_FILES[@]}"; do
      [[ -e "$1/$name" ]] || continue
      cp -a "$1/$name" "$STAGE/unpacked/local/"
    done
  else
    url=$(curl -fsSL --max-time 30 "https://api.github.com/repos/alleexxeeyy/playerok-universal/releases/latest" |
      sed -n 's/.*"zipball_url"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
    if [[ "$url" != https://api.github.com/repos/alleexxeeyy/playerok-universal/zipball/* ]]; then
      echo "Не удалось получить ссылку на последний релиз Playerok Universal" >&2
      exit 1
    fi
    curl -fsSL --max-time 180 "$url" -o "$STAGE/bot.zip"
    unzip -q "$STAGE/bot.zip" -d "$STAGE/unpacked"
  fi
  roots=("$STAGE"/unpacked/*)
  SOURCE=${roots[0]}
  if [[ ${#roots[@]} != 1 || ! -d "$SOURCE" || -n "$(find "$SOURCE" -type l -print -quit)" ]]; then
    echo "Неверная структура архива Playerok Universal" >&2
    exit 1
  fi
  for name in bot.py __init__.py data.py settings.py updater.py utils.py requirements.txt core/modules.py \
              plbot/playerokbot.py tgbot/telegrambot.py playerokapi/__init__.py; do
    if [[ ! -f "$SOURCE/$name" || ! -s "$SOURCE/$name" ]]; then
      echo "В архиве отсутствует или пуст файл $name" >&2
      exit 1
    fi
  done
  if grep -q '^import bootstrap' "$SOURCE/bot.py" && [[ ! -s "$SOURCE/bootstrap.py" ]]; then
    echo "В архиве отсутствует bootstrap.py" >&2
    exit 1
  fi
}

install_release() {
  local name state
  PYTHONPYCACHEPREFIX="$STAGE/pycache" python3.12 -m compileall -q "$SOURCE"
  STARTED=false
  WAS_ACTIVE=false
  CHANGED=()
  if [[ -L "$BOT_DIR/venv" ]]; then
    echo "venv ссылается на внешнее окружение. Проверьте путь перед обновлением" >&2
    exit 1
  fi
  mkdir "$STAGE/old" "$STAGE/failed"
  if [[ -f "$SERVICE_FILE" ]]; then
    state=$(systemctl show "$SERVICE" -p ActiveState --value)
    case "$state" in
      active|activating|reloading)
        systemctl stop "$SERVICE"
        WAS_ACTIVE=true
        ;;
      deactivating) systemctl stop "$SERVICE" ;;
    esac
  fi
  if [[ -d "$BOT_DIR/venv" ]]; then
    cp -a "$BOT_DIR/venv" "$STAGE/venv-copy"
    mv "$STAGE/venv-copy" "$STAGE/venv"
  fi
  if [[ ! -x "$BOT_DIR/venv/bin/python" || ! -f "$BOT_DIR/venv/bin/pip" ]]; then
    python3.12 -m venv "$BOT_DIR/venv"
  fi
  sed '/^-i /d; /^--index-url/d; /^--extra-index-url/d; / -i http/d' "$SOURCE/requirements.txt" > "$STAGE/requirements.txt"
  "$BOT_DIR/venv/bin/python" -m pip install -r "$STAGE/requirements.txt" -q -i https://pypi.org/simple

  # Архив может содержать чужие настройки и модули.
  for name in "${RELEASE_FILES[@]}"; do
    [[ -e "$SOURCE/$name" ]] || continue
    CHANGED+=("$name")
    if [[ -e "$BOT_DIR/$name" || -L "$BOT_DIR/$name" ]]; then
      mv "$BOT_DIR/$name" "$STAGE/old/$name"
    fi
    mv "$SOURCE/$name" "$BOT_DIR/$name"
  done
}

start_release() {
  local restarts
  STARTED=true
  systemctl start "$SERVICE"
  restarts=$(systemctl show "$SERVICE" -p NRestarts --value)
  sleep 6
  if ! systemctl is-active --quiet "$SERVICE" || [[ "$(systemctl show "$SERVICE" -p NRestarts --value)" != "$restarts" ]]; then
    echo "Бот не запустился. Проверьте pluniversal log" >&2
    exit 1
  fi
}

clear

echo ""
echo -e "  ${CYAN}${BOLD}██████╗ ██╗      ${NC}"
echo -e "  ${CYAN}${BOLD}██╔══██╗██║      ${NC}  ${WHITE}${BOLD}Playerok Universal${NC}"
echo -e "  ${CYAN}${BOLD}██████╔╝██║      ${NC}  ${GRAY}Установщик${NC}"
echo -e "  ${CYAN}${BOLD}██╔═══╝ ██║      ${NC}"
echo -e "  ${CYAN}${BOLD}██║     ███████╗ ${NC}  ${GRAY}github.com/alleexxeeyy/playerok-universal${NC}"
echo -e "  ${CYAN}${BOLD}╚═╝     ╚══════╝ ${NC}"
echo ""
echo -e "  ${GRAY}$(printf '═%.0s' {1..48})${NC}"
echo ""

if [[ $EUID -ne 0 ]]; then
  error "Запустите скрипт от root: sudo bash install.sh"
fi

# ── 1. Обновление системы ────────────────────────────────────
step "Подготовка системы"
info "Обновление списка пакетов..."
apt-get update -qq
success "Система обновлена"

# ── 2. Установка curl/unzip ──────────────────────────────────
info "Проверка curl и unzip..."
apt-get install -y curl unzip -qq
success "curl и unzip готовы"

# ── 3. Источник файлов бота ──────────────────────────────────
step "Источник установки"
echo ""
echo -e "  ${WHITE}Откуда установить бота?${NC}"
echo ""
echo -e "  ${CYAN}${BOLD}1${NC}  ${WHITE}Скачать с GitHub${NC}  ${GRAY}(рекомендуется)${NC}"
echo -e "  ${CYAN}${BOLD}2${NC}  ${WHITE}Использовать файлы с сервера${NC}  ${GRAY}(уже загружены вручную)${NC}"
echo ""
read -rp "$(echo -e "  ${CYAN}›${NC} Ваш выбор [1/2]: ")" SOURCE_CHOICE

STAGE=""
WAS_ACTIVE=false
case "$SOURCE_CHOICE" in
  1)
    echo ""
    info "Скачиваю последний релиз с GitHub..."
    prepare_release
    ;;
  2)
    echo ""
    read -rp "$(echo -e "  ${CYAN}›${NC} Путь к папке с ботом [${GRAY}$BOT_DIR${NC}]: ")" CUSTOM_DIR
    CUSTOM_DIR="${CUSTOM_DIR:-$BOT_DIR}"
    echo ""
    if [[ ! -d "$CUSTOM_DIR" ]]; then
      error "Папка не найдена: $CUSTOM_DIR"
    fi
    if [[ -d "$BOT_DIR" && ! "$CUSTOM_DIR" -ef "$BOT_DIR" ]]; then
      info "Обновляю файлы бота из $CUSTOM_DIR..."
      prepare_release "$CUSTOM_DIR"
    elif [[ ! -d "$BOT_DIR" ]]; then
      info "Копирую файлы из $CUSTOM_DIR..."
      cp -r "$CUSTOM_DIR/." "$BOT_DIR"
      success "Файлы скопированы в $BOT_DIR"
    else
      success "Используем файлы из $BOT_DIR"
    fi
    ;;
  *)
    error "Неверный выбор. Запустите установщик снова."
    ;;
esac

if [[ -z "$STAGE" && ! -f "$BOT_DIR/$BOT_FILE" ]]; then
  error "Файл бота не найден: $BOT_DIR/$BOT_FILE"
fi

# ── 4. Установка Python 3.12 ─────────────────────────────────
step "Python 3.12"
info "Проверка Python 3.12..."
if ! command -v python3.12 &>/dev/null; then
  info "Устанавливаю Python 3.12..."
  # Определяем версию Ubuntu
  UBUNTU_VER=$(lsb_release -rs 2>/dev/null | cut -d'.' -f1 || echo "0")
  if [[ "$UBUNTU_VER" -ge 24 ]]; then
    # Ubuntu 24+: python3.12 есть в стандартных репах
    apt-get install -y python3.12 python3.12-venv -qq
  else
    # Ubuntu 22 и старше: нужен deadsnakes ppa
    apt-get install -y software-properties-common -qq
    add-apt-repository -y ppa:deadsnakes/ppa > /dev/null 2>&1
    apt-get update -qq
    apt-get install -y python3.12 python3.12-venv -qq
  fi
  success "Python 3.12 установлен"
else
  success "Python $(python3.12 --version | cut -d' ' -f2) уже установлен"
  # Всегда доставляем python3.12-venv — он может отсутствовать даже если python есть
  apt-get install -y python3.12-venv -qq
fi

# ── 5–6. Окружение и зависимости ───────────────────────────────
step "Виртуальное окружение и зависимости"
if [[ -n "$STAGE" ]]; then
  install_release
  success "Файлы бота и зависимости установлены"
else
  cd "$BOT_DIR"
  if [[ ! -x venv/bin/python || ! -f venv/bin/pip ]]; then
    "$PYTHON" -m venv venv
  fi
  if [[ -f requirements.txt ]]; then
    sed -i '/^-i /d; /^--index-url/d; /^--extra-index-url/d; / -i http/d' requirements.txt
    "$BOT_DIR/venv/bin/python" -m pip install -r requirements.txt -q -i https://pypi.org/simple
    success "Все зависимости установлены"
  else
    warn "requirements.txt не найден — пропускаю"
  fi
fi

# ── 7. Wrapper-скрипт ────────────────────────────────────────
step "Настройка запуска"
if [[ ! -s "$BOT_DIR/run.sh" ]]; then
  info "Создаю wrapper-скрипт..."

  cat > "${BOT_DIR}/run.sh" << 'WRAPPER'
#!/bin/bash
export PYTHONUNBUFFERED=1
export TERM=xterm-256color
cd /root/playerokuniversal
exec /root/playerokuniversal/venv/bin/python - << 'PYEOF'
import colorama.ansitowin32 as _a32
class _FakeWinTerm:
    def set_title(self, t): pass
    def set_cursor_position(self, *a, **k): pass
    def set_foreground(self, *a, **k): pass
    def set_background(self, *a, **k): pass
    def reset_all(self, *a, **k): pass
    def style(self, *a, **k): pass
_a32.winterm = _FakeWinTerm()
import colorama
colorama.init()
import runpy, sys
sys.argv = ['/root/playerokuniversal/bot.py']
runpy.run_path('/root/playerokuniversal/bot.py', run_name='__main__')
PYEOF
WRAPPER

  chmod +x "$BOT_DIR/run.sh"
  success "Wrapper-скрипт создан"
fi

# ── 8. Systemd-сервис ────────────────────────────────────────
if [[ ! -s "$SERVICE_FILE" ]]; then
  info "Создаю systemd-сервис..."

  cat > "$SERVICE_FILE" << EOF
[Unit]
Description=Telegram Bot - Playerok Universal
After=network.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${BOT_DIR}
ExecStart=/bin/bash ${BOT_DIR}/run.sh
Restart=on-failure
RestartSec=5
StandardOutput=journal
StandardError=journal
SyslogIdentifier=${BOT_NAME}
Environment=PYTHONUNBUFFERED=1
Environment=TERM=xterm-256color

[Install]
WantedBy=multi-user.target
EOF

  success "Systemd-сервис зарегистрирован"
fi

# ── 9. Команда pluniversal ───────────────────────────────────
install_command() (
  local dest="/usr/local/bin/$CMD" tmp
  tmp=$(mktemp "$dest.XXXXXXXX")
  trap 'rm -f -- "$tmp"' EXIT
  {
    echo '#!/bin/bash'
    declare -f finish_release prepare_release install_release start_release
    cat << 'BOTCMD'
SERVICE="playerokuniversal"
SERVICE_FILE="/etc/systemd/system/$SERVICE.service"
BOT_DIR="/root/playerokuniversal"
CONFIG="$BOT_DIR/bot_settings/config.json"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
WHITE='\033[1;37m'
GRAY='\033[0;90m'
NC='\033[0m'
BOLD='\033[1m'

is_configured() {
  # в консоли нужен только токен — Playerok и доступы настраиваются в самом Telegram боте
  [[ -f "$CONFIG" ]] || return 1
  token=$(python3 -c "import json; c=json.load(open('$CONFIG')); print(c['telegram']['api']['token'])" 2>/dev/null)
  [[ -n "$token" ]]
}

case "$1" in
  start)
    if ! is_configured; then
      echo ""
      echo -e "  ${YELLOW}⚠  Бот не настроен!${NC}"
      echo -e "  ${GRAY}Запустите настройку:${NC} ${CYAN}pluniversal setup${NC}"
      echo ""
      exit 1
    fi
    systemctl start "$SERVICE"
    echo ""
    echo -e "  ${GREEN}✔${NC}  Бот запущен"
    echo -e "  ${GRAY}Логи:${NC} pluniversal log"
    echo ""
    ;;
  stop)
    systemctl stop "$SERVICE"
    echo ""
    echo -e "  ${RED}■${NC}  Бот остановлен"
    echo ""
    ;;
  restart)
    if ! is_configured; then
      echo ""
      echo -e "  ${YELLOW}⚠  Бот не настроен!${NC}"
      echo -e "  ${GRAY}Запустите настройку:${NC} ${CYAN}pluniversal setup${NC}"
      echo ""
      exit 1
    fi
    systemctl restart "$SERVICE"
    echo ""
    echo -e "  ${CYAN}↺${NC}  Бот перезапущен"
    echo -e "  ${GRAY}Логи:${NC} pluniversal log"
    echo ""
    ;;
  status)
    echo ""
    IS_ACTIVE=$(systemctl is-active "$SERVICE" 2>/dev/null)
    IS_ENABLED=$(systemctl is-enabled "$SERVICE" 2>/dev/null)

    if [[ "$IS_ACTIVE" == "active" ]]; then
      STATUS_ICON="${GREEN}●${NC}"
      STATUS_TEXT="${GREEN}${BOLD}запущен${NC}"
    else
      STATUS_ICON="${RED}●${NC}"
      STATUS_TEXT="${RED}${BOLD}остановлен${NC}"
    fi

    if [[ "$IS_ENABLED" == "enabled" ]]; then
      AUTOSTART="${GREEN}включён${NC}"
    else
      AUTOSTART="${YELLOW}выключен${NC}"
    fi

    echo -e "  ${STATUS_ICON}  Playerok Universal — ${STATUS_TEXT}"
    echo ""
    echo -e "  ${GRAY}Автозапуск:${NC}  $AUTOSTART"

    if [[ "$IS_ACTIVE" == "active" ]]; then
      UPTIME=$(systemctl show "$SERVICE" --property=ActiveEnterTimestamp | cut -d= -f2)
      echo -e "  ${GRAY}Запущен:${NC}     $UPTIME"
    fi

    if is_configured; then
      echo -e "  ${GRAY}Конфиг:${NC}      ${GREEN}заполнен${NC}"
    else
      echo -e "  ${GRAY}Конфиг:${NC}      ${YELLOW}не заполнен${NC}  › pluniversal setup"
    fi
    echo ""
    ;;
  log | logs)
    echo ""
    echo -e "  ${GRAY}Playerok Universal — живые логи  ${NC}${CYAN}(Ctrl+C для выхода)${NC}"
    echo -e "  ${GRAY}$(printf '─%.0s' {1..44})${NC}"
    echo ""
    journalctl -u "$SERVICE" -f --output=cat
    ;;
  log100)
    echo ""
    echo -e "  ${GRAY}Playerok Universal — последние 100 строк${NC}"
    echo -e "  ${GRAY}$(printf '─%.0s' {1..44})${NC}"
    echo ""
    journalctl -u "$SERVICE" -n 100 --output=cat
    ;;
  setup)
    echo ""
    echo -e "  ${CYAN}${BOLD}Первоначальная настройка Playerok Universal${NC}"
    echo -e "  ${GRAY}$(printf '─%.0s' {1..44})${NC}"
    echo ""
    systemctl stop "$SERVICE" 2>/dev/null || true
    cd "$BOT_DIR"
    export TERM=xterm-256color
    /root/playerokuniversal/venv/bin/python -c "
import colorama.ansitowin32 as _a32
class _FakeWinTerm:
    def set_title(self, t): pass
    def set_cursor_position(self, *a, **k): pass
    def set_foreground(self, *a, **k): pass
    def set_background(self, *a, **k): pass
    def reset_all(self, *a, **k): pass
    def style(self, *a, **k): pass
_a32.winterm = _FakeWinTerm()
import colorama; colorama.init()
import sys; sys.path.insert(0, '/root/playerokuniversal')
from utils import configure_config
configure_config()
"
    echo ""
    echo -e "  ${GREEN}✔${NC}  Настройка завершена — запускаю бота..."
    systemctl start "$SERVICE"
    sleep 1
    if systemctl is-active --quiet "$SERVICE"; then
      echo -e "  ${GREEN}✔${NC}  Бот запущен успешно"
      echo -e "  ${GRAY}Логи:${NC} pluniversal log"
    else
      echo -e "  ${RED}✘${NC}  Не удалось запустить. Проверьте логи: pluniversal log"
    fi
    echo ""
    ;;
  update)
    set -e
    echo ""
    echo -e "  ${CYAN}⬇${NC}  Скачиваю последний релиз с GitHub..."
    prepare_release
    install_release
    start_release
    echo ""
    echo -e "  ${GREEN}✔${NC}  Бот обновлён и перезапущен"
    echo -e "  ${GRAY}Логи:${NC} pluniversal log"
    echo ""
    ;;
  enable)
    systemctl enable "$SERVICE" 2>/dev/null
    echo ""
    echo -e "  ${GREEN}✔${NC}  Автозапуск при старте сервера включён"
    echo ""
    ;;
  disable)
    systemctl disable "$SERVICE" 2>/dev/null
    echo ""
    echo -e "  ${YELLOW}■${NC}  Автозапуск отключён"
    echo ""
    ;;
  *)
    echo ""
    echo -e "  ${CYAN}${BOLD}Playerok Universal${NC}  ${GRAY}управление ботом${NC}"
    echo -e "  ${GRAY}$(printf '─%.0s' {1..44})${NC}"
    echo ""
    echo -e "  ${CYAN}pluniversal setup${NC}    ${GRAY}→${NC}  первоначальная настройка"
    echo -e "  ${CYAN}pluniversal start${NC}    ${GRAY}→${NC}  запустить бота"
    echo -e "  ${CYAN}pluniversal stop${NC}     ${GRAY}→${NC}  остановить бота"
    echo -e "  ${CYAN}pluniversal restart${NC}  ${GRAY}→${NC}  перезапустить бота"
    echo -e "  ${CYAN}pluniversal status${NC}   ${GRAY}→${NC}  статус и информация"
    echo -e "  ${CYAN}pluniversal log${NC}      ${GRAY}→${NC}  живые логи  ${GRAY}(Ctrl+C для выхода)${NC}"
    echo -e "  ${CYAN}pluniversal log100${NC}   ${GRAY}→${NC}  последние 100 строк"
    echo -e "  ${CYAN}pluniversal update${NC}   ${GRAY}→${NC}  обновить с GitHub"
    echo -e "  ${CYAN}pluniversal enable${NC}   ${GRAY}→${NC}  включить автозапуск"
    echo -e "  ${CYAN}pluniversal disable${NC}  ${GRAY}→${NC}  выключить автозапуск"
    echo ""
    ;;
esac
BOTCMD
  } > "$tmp"
  bash -n "$tmp"
  chmod +x "$tmp"
  mv -f "$tmp" "$dest"
)

# ── 10. Автозапуск ───────────────────────────────────────────
step "Финальная настройка"
systemctl daemon-reload
systemctl enable "$BOT_NAME" > /dev/null 2>&1
success "Автозапуск при старте сервера включён"

# ── 11. Запуск ───────────────────────────────────────────────
CONFIG_FILE="$BOT_DIR/bot_settings/config.json"
CONFIGURED=false

if [[ -f "$CONFIG_FILE" ]]; then
  TOKEN=$(python3 -c "import json; c=json.load(open('$CONFIG_FILE')); print(c['telegram']['api']['token'])" 2>/dev/null || echo "")
  if [[ -n "$TOKEN" ]]; then
    CONFIGURED=true
  fi
fi

if [[ "$CONFIGURED" == "true" || "$WAS_ACTIVE" == true ]]; then
  CONFIGURED=true
  info "Конфиг заполнен — запускаю бота..."
  start_release
  success "Бот запущен!"
fi

install_command
success "Команда '$CMD' установлена"

# ── Итог ─────────────────────────────────────────────────────
echo ""
echo ""
echo -e "  ${GRAY}$(printf '═%.0s' {1..48})${NC}"
echo ""
echo -e "  ${GREEN}${BOLD}Установка завершена успешно!${NC}"
echo ""

if [[ "$CONFIGURED" == "false" ]]; then
  echo -e "  ${YELLOW}⚠${NC}  Конфиг не заполнен — запустите настройку:"
  echo ""
  echo -e "      ${CYAN}${BOLD}pluniversal setup${NC}"
  echo ""
else
  echo -e "  ${GREEN}✔${NC}  Бот работает в фоне"
  echo ""
  echo -e "      ${CYAN}pluniversal log${NC}     ${GRAY}— посмотреть логи${NC}"
  echo -e "      ${CYAN}pluniversal status${NC}  ${GRAY}— статус бота${NC}"
  echo ""
fi

echo -e "  ${GRAY}Все команды:${NC} pluniversal"
echo -e "  ${GRAY}$(printf '═%.0s' {1..48})${NC}"
echo ""