#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

VENV_PY="$APP_DIR/.venv/bin/python"
UVICORN_BIN="$APP_DIR/.venv/bin/uvicorn"
SERVER_LOG="$APP_DIR/.server.log"
SERVER_PID=""

notify_user() {
  local title="$1"
  local body="$2"
  if command -v notify-send >/dev/null 2>&1; then
    notify-send "$title" "$body" 2>/dev/null || true
  fi
}

cleanup() {
  if [[ -n "${SERVER_PID:-}" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    for _ in $(seq 1 20); do
      if ! kill -0 "$SERVER_PID" 2>/dev/null; then
        break
      fi
      sleep 0.2
    done
    if kill -0 "$SERVER_PID" 2>/dev/null; then
      kill -KILL "$SERVER_PID" 2>/dev/null || true
    fi
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

if [[ ! -x "$VENV_PY" ]] || [[ ! -x "$UVICORN_BIN" ]]; then
  MSG="No se encontró el entorno virtual en '$APP_DIR/.venv'. Ejecuta primero ./instalar_fedora.sh"
  echo "[ERROR] $MSG" >&2
  notify_user "Falabella Scraper Pro" "$MSG"
  exit 1
fi

# Elegir puerto libre comenzando en 8765
PORT="$("$VENV_PY" - <<'PY'
import socket

for candidate in range(8765, 8800):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", candidate))
            print(candidate)
            break
        except OSError:
            continue
PY
)"

if [[ -z "${PORT:-}" ]]; then
  MSG="No se encontró ningún puerto libre entre 8765 y 8799."
  echo "[ERROR] $MSG" >&2
  notify_user "Falabella Scraper Pro" "$MSG"
  exit 1
fi

APP_URL="http://127.0.0.1:${PORT}"

# Iniciar servidor FastAPI en segundo plano
"$UVICORN_BIN" app:app --host 127.0.0.1 --port "$PORT" --log-level warning > "$SERVER_LOG" 2>&1 &
SERVER_PID=$!

# Esperar hasta 15s a que el servidor responda en /api/health
READY=0
for _ in $(seq 1 75); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "[ERROR] El servidor FastAPI se cerró inesperadamente. Revisa '$SERVER_LOG':" >&2
    tail -n 20 "$SERVER_LOG" >&2 || true
    notify_user "Falabella Scraper Pro" "Error al iniciar el servidor. Revisa .server.log"
    exit 1
  fi

  if command -v curl >/dev/null 2>&1; then
    if curl -sf "${APP_URL}/api/health" >/dev/null 2>&1; then
      READY=1
      break
    fi
  else
    if "$VENV_PY" -c "import urllib.request; urllib.request.urlopen('${APP_URL}/api/health', timeout=1)" >/dev/null 2>&1; then
      READY=1
      break
    fi
  fi
  sleep 0.2
done

if [[ "$READY" -ne 1 ]]; then
  echo "[ERROR] Tiempo agotado esperando el servidor en ${APP_URL}. Revisa '$SERVER_LOG'." >&2
  notify_user "Falabella Scraper Pro" "Tiempo agotado al iniciar el servidor local."
  exit 1
fi

if [[ "$PORT" -eq 8765 ]]; then
  UI_PROFILE_DIR="$APP_DIR/.ui_browser_profile"
else
  UI_PROFILE_DIR="$APP_DIR/.ui_browser_profile_${PORT}"
fi
mkdir -p "$UI_PROFILE_DIR"

# Detectar navegador Chromium nativo compatible con modo --app
BROWSER_BIN=""
for candidate in google-chrome google-chrome-stable brave-browser chromium chromium-browser; do
  if command -v "$candidate" >/dev/null 2>&1; then
    BROWSER_BIN="$candidate"
    break
  fi
done

if [[ -n "$BROWSER_BIN" ]]; then
  "$BROWSER_BIN" \
    --app="$APP_URL" \
    --user-data-dir="$UI_PROFILE_DIR" \
    --class="FalabellaScraperPro" \
    --window-size=1280,860 \
    --no-first-run \
    --no-default-browser-check \
    >/dev/null 2>&1 || true
  exit 0
fi

# Fallback a Flatpak (Chrome / Brave / Chromium)
FLATPAK_APP=""
if command -v flatpak >/dev/null 2>&1; then
  for fp_id in com.google.Chrome com.brave.Browser org.chromium.Chromium; do
    if flatpak info "$fp_id" >/dev/null 2>&1; then
      FLATPAK_APP="$fp_id"
      break
    fi
  done
fi

if [[ -n "$FLATPAK_APP" ]]; then
  flatpak run --filesystem="$UI_PROFILE_DIR" "$FLATPAK_APP" \
    --app="$APP_URL" \
    --user-data-dir="$UI_PROFILE_DIR" \
    --class="FalabellaScraperPro" \
    --window-size=1280,860 \
    --no-first-run \
    --no-default-browser-check \
    >/dev/null 2>&1 || true
  exit 0
fi

# Fallback final a xdg-open
if command -v xdg-open >/dev/null 2>&1; then
  echo "[INFO] No se detectó navegador Chromium nativo. Abriendo ${APP_URL} con el navegador predeterminado..."
  notify_user "Falabella Scraper Pro" "Servidor activo en ${APP_URL}. Presiona Ctrl+C en la terminal para cerrarlo."
  xdg-open "$APP_URL" >/dev/null 2>&1 &
  wait "$SERVER_PID"
else
  echo "[INFO] Servidor ejecutándose en ${APP_URL}. Ábrelo manualmente en tu navegador."
  wait "$SERVER_PID"
fi
