#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$APP_DIR/.venv"
DESKTOP_DIR="$HOME/.local/share/applications"
DESKTOP_FILE="$DESKTOP_DIR/falabella-scraper-pro.desktop"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

info() { echo -e "${CYAN}[INFO]${NC} $*"; }
ok()   { echo -e "${GREEN}[OK]${NC} $*"; }
warn() { echo -e "${YELLOW}[AVISO]${NC} $*"; }
err()  { echo -e "${RED}[ERROR]${NC} $*" >&2; }

echo -e "${BOLD}${GREEN}=== Instalador de Falabella Scraper Pro (Fedora Linux) ===${NC}"
echo ""

# 1. Verificar Python 3.11+
info "Verificando versión de Python 3 (se requiere 3.11 o superior)..."
if ! command -v python3 >/dev/null 2>&1; then
  err "No se encontró 'python3'. Instálalo con: sudo dnf install python3"
  exit 1
fi

if ! python3 -c 'import sys; exit(0 if sys.version_info >= (3, 11) else 1)'; then
  PY_VER="$(python3 --version 2>&1 || true)"
  err "Se requiere Python 3.11 o superior. Versión detectada: $PY_VER"
  exit 1
fi
ok "Python compatible detectado: $(python3 --version)"

# 2. Crear entorno virtual (.venv)
info "Creando entorno virtual en '$VENV_DIR'..."
if [[ ! -d "$VENV_DIR" ]]; then
  python3 -m venv "$VENV_DIR"
  ok "Entorno virtual creado."
else
  ok "Entorno virtual existente reutilizado."
fi

# 3. Actualizar pip e instalar dependencias Python
info "Actualizando pip e instalando dependencias de requirements.txt..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip
"$VENV_DIR/bin/pip" install -r "$APP_DIR/requirements.txt"
ok "Dependencias Python instaladas (FastAPI, Uvicorn, Playwright)."

# 4. Instalar navegador Chromium para Playwright
info "Descargando Chromium para Playwright (puede tardar un par de minutos)..."
if "$VENV_DIR/bin/playwright" install chromium; then
  ok "Chromium de Playwright instalado correctamente."
else
  warn "Hubo un problema al instalar Chromium de Playwright."
  warn "Si faltan librerías del sistema en Fedora, ejecuta:"
  warn "  sudo \"$VENV_DIR/bin/playwright\" install-deps chromium"
  exit 1
fi

echo ""
info "Nota sobre dependencias del sistema: si al extraer ves un error de librerías faltantes de Chromium, ejecuta una sola vez:"
echo "  sudo \"$VENV_DIR/bin/playwright\" install-deps chromium"
echo ""

# 5. Crear directorios de trabajo y asignar permisos de ejecución
info "Preparando carpetas 'exports/' y 'browser_profile/'..."
mkdir -p "$APP_DIR/exports" "$APP_DIR/browser_profile"
chmod +x "$APP_DIR/instalar_fedora.sh" "$APP_DIR/iniciar.sh"
ok "Permisos de ejecución configurados."

# 6. Registrar lanzador .desktop en Fedora
info "Registrando acceso directo en '$DESKTOP_FILE'..."
mkdir -p "$DESKTOP_DIR"
cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Falabella Scraper Pro
Comment=Extractor resiliente de Falabella Perú a CSV limpio para IA
Exec="$APP_DIR/iniciar.sh"
Path=$APP_DIR
Icon=$APP_DIR/icon.svg
Terminal=false
StartupNotify=true
StartupWMClass=FalabellaScraperPro
Categories=Utility;Network;Development;
EOF

chmod +x "$DESKTOP_FILE"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
fi
ok "Acceso directo creado en el menú de aplicaciones de Fedora."

echo ""
echo -e "${BOLD}${GREEN}Instalación completada con éxito.${NC}"
echo "Puedes abrir la app buscando 'Falabella Scraper Pro' en el menú de aplicaciones de Fedora,"
echo "o ejecutando directamente:"
echo "  \"$APP_DIR/iniciar.sh\""
