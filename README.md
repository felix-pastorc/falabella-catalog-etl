# Falabella Catalog ETL

[![CI](https://github.com/felix-pastorc/falabella-catalog-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/felix-pastorc/falabella-catalog-etl/actions/workflows/ci.yml)

Herramienta local de ingesta de catálogos web (`falabella.com.pe`) y pipeline ETL de normalización y resolución de entidades que exporta datasets CSV (`utf-8-sig`) limpios y deduplicados para análisis posterior.

El proyecto combina automatización de navegador con Playwright sobre contexto persistente, comunicación reactiva en tiempo real mediante Server-Sent Events (SSE) sobre FastAPI y un motor ETL implementado íntegramente con la librería estándar de Python.

---

## Arquitectura

```mermaid
flowchart LR
    A["URL filtrada"] --> B["FastAPI (app.py) + SSE /api/stream"]
    B --> C["Playwright/Chromium (scraper_engine.py, __NEXT_DATA__)"]
    C --> D["CSV crudo (raw_*.csv) + ETL (data_cleaner.py)"]
    D --> E["CSV limpio (clean_*.csv)"]
```

---

## Arquitectura y componentes técnicos

### 1. Extracción híbrida resiliente (`scraper_engine.py`)
- **Contexto persistente en Chromium:** Ejecuta Playwright con `launch_persistent_context` sobre `./browser_profile`, viewport `1366x860`, configuración regional `es-PE` (`America/Lima`) y mitigación básica de huella (`--disable-blink-features=AutomationControlled` y ocultamiento de `navigator.webdriver`).
- **Hidratación Next.js (`__NEXT_DATA__`):** Lee el nodo `<script id="__NEXT_DATA__">` buscando productos en `props.pageProps.results` con respaldo de búsqueda recursiva (hasta profundidad 16) de arreglos que contengan `displayName` y `productId`/`skuId`, además de calcular la paginación desde `props.pageProps.pagination` (`perPage = 48` como valor por defecto).
- **Paginación híbrida y tolerancia a fallos:**
  - La página inicial se carga mediante `page.goto(..., wait_until="domcontentloaded")`.
  - Las páginas `2..N` se consultan ejecutando `fetch()` con `credentials: 'same-origin'` dentro del contexto de la página abierta (`page.evaluate`), con `AbortController` de `25 s` y delays aleatorios configurables (`1800–3400 ms` por defecto).
  - Incluye hasta 3 reintentos con backoff ante códigos `429` (`5.0 * intento + jitter`) o `5xx`/errores de red (`2.5 * intento + jitter`), fallback automático a `page.goto()` cuando `fetch()` no devuelve un `__NEXT_DATA__` válido, y detención limpia tras 2 páginas consecutivas sin resultados.
- **Modo visible bajo demanda:** Permite desactivar el modo `headless` desde la interfaz para resolver verificaciones manuales; si detecta ausencia de `__NEXT_DATA__` en modo visible, espera hasta `180 s` realizando polling hasta que el usuario complete la verificación.
- **Control en vivo:** Soporta pausa/reanudación sin distorsionar el cálculo de ETA (`paused_total_seconds`) y detención anticipada con guardado automático de los registros recolectados hasta ese momento.

### 2. Pipeline ETL sin dependencias externas (`data_cleaner.py`)
Desarrollado exclusivamente con la librería estándar de Python (`re`, `difflib`, `unicodedata`, `csv`, `math`), sin `pandas` ni `openpyxl`:

- **Normalización multiformato de precios:** `normalize_price_value` unifica enteros, flotantes, listas y cadenas con separadores peruanos/europeos (`S/ 1,299.90`, `1.299,50`, `2,499`), descartando valores `None` o `NaN`. `compute_mejor_precio` calcula el menor valor disponible entre `Precio CMR`, `Precio Internet` y `Precio Lista`.
- **Normalización de títulos y unidades físicas:** `normalize_title_tokens` convierte a minúsculas, elimina tildes (`NFKD`), unifica decimales y pulgadas (`"` -> `pulg`), y estandariza 12 unidades físicas (`ml`, `l`, `kw`, `w`, `kg`, `g`, `gb`, `tb`, `cm`, `mm`, `pulg`, `v`). Luego elimina frases multipalabra y palabras de relleno configurables en `STOPWORDS_COMERCIALES` y ordena alfabéticamente los tokens (`normalize_title`).
- **Extracción de códigos de modelo:** `extract_model_code` aplica tres patrones de expresiones regulares para identificar códigos alfanuméricos de modelo (por ejemplo `DX700`, `BVST8970`, `STK15`, `SM-S928B` -> `SMS928B`, `55Q60D`), filtrando falsos positivos de especificaciones técnicas (`5L`, `1200W`, `500ML`, `256GB`, `4K`, `5G`, `2EN1`, `IP68`, etc.).
- **Resolución de entidades en cascada (`clean_and_deduplicate`):**
  1. Coincidencia exacta por `ID Producto` o `SKU`.
  2. Coincidencia por `Marca + Código de Modelo` (incluyendo casos donde la marca aparece en el título).
  3. Similitud de firma de tokens ordenados mediante `difflib.SequenceMatcher` con umbral `SIMILARITY_THRESHOLD = 0.82`, protegida mediante guardas explícitas para no fusionar marcas distintas ni modelos distintos (por ejemplo `DX700` frente a `DX800`).
- **Ranking de ofertas:** Conserva una única fila por entidad según `_offer_rank_key` (menor `mejor_precio`, prioridad de `Precio CMR` disponible, menor precio normal, publicación orgánica y venta directa por Falabella) y añade la columna `ofertas_agrupadas`.

### 3. Backend asíncrono y streaming en tiempo real (`app.py`, `static/index.html`)
- **Coordinador `ScraperHub`:** Administra la tarea asíncrona de extracción, un buffer circular de eventos (`deque(maxlen=200)`) y colas por cliente (`asyncio.Queue(maxsize=256)`), garantizando el cierre controlado de Playwright al apagar el servidor (`lifespan`).
- **Server-Sent Events (`GET /api/stream`):** Emite eventos `snapshot`, `state`, `log`, `products` y `done` con keepalive cada `15 s` para actualizar progreso, tarjetas KPI, ETA, registro de actividad y tabla de vista previa en vivo.
- **Seguridad en descargas:** `GET /api/export/{dataset}` valida que el archivo solicitado tenga extensión `.csv` y resida estrictamente dentro de `exports/` (`Path.is_relative_to`) para prevenir *path traversal*.
- **Interfaz web:** Panel único en [static/index.html](static/index.html) (Tailwind CSS y Lucide Icons vía CDN) con validación en tiempo real de URLs, configuración de delays/límite de páginas/modo visible, buscador instantáneo sobre `GET /api/products` y descarga directa de ambos datasets.

### 4. Integración nativa en Fedora Linux (`instalar_fedora.sh`, `iniciar.sh`)
- `instalar_fedora.sh` valida Python `3.11+`, crea el entorno `.venv`, instala las dependencias de [requirements.txt](requirements.txt), descarga Chromium para Playwright, prepara `exports/` y `browser_profile/` y registra el lanzador `~/.local/share/applications/falabella-scraper-pro.desktop` con `icon.svg`.
- `iniciar.sh` selecciona un puerto libre entre `8765` y `8799`, inicia `uvicorn` en segundo plano verificando `GET /api/health`, abre la interfaz en modo ventana `--app` con perfil aislado (`.ui_browser_profile`) en Chrome, Brave o Chromium (nativo o Flatpak, con fallback a `xdg-open`) y finaliza el servidor automáticamente mediante `trap` al cerrar la ventana.

---

## Estructura del proyecto

```text
.
├── .github/workflows/
│   └── ci.yml            # Integración continua (Bash, sintaxis Python y tests)
├── app.py                # Servidor FastAPI, ScraperHub, SSE y endpoints REST
├── scraper_engine.py     # Motor Playwright, parseo de __NEXT_DATA__ y exportación CSV
├── data_cleaner.py       # Pipeline ETL: normalización, modelos y deduplicación
├── static/
│   └── index.html        # Interfaz web oscura reactiva (Tailwind + Lucide + SSE)
├── tests/
│   └── test_data_cleaner.py # 19 pruebas unitarias offline (unittest)
├── instalar_fedora.sh    # Instalador de entorno virtual, Chromium y acceso .desktop
├── iniciar.sh            # Lanzador en modo --app con gestión automática del servidor
├── icon.svg              # Ícono vectorial de la aplicación
└── requirements.txt      # fastapi, uvicorn, playwright
```

---

## Doble exportación CSV y esquema de datos

Cada ejecución genera automáticamente dos archivos en `./exports/` con codificación **`utf-8-sig`** (UTF-8 con BOM) y delimitador coma (`,`):

1. `raw_[nombre_busqueda]_[YYYYMMDD_HHMM].csv`: Todos los productos extraídos página por página sin filtrar ni fusionar filas (15 columnas).
2. `clean_[nombre_busqueda]_[YYYYMMDD_HHMM].csv`: Dataset depurado y deduplicado con 17 columnas:
   - Columnas base (`raw`): `ID Producto`, `SKU`, `Nombre`, `Marca`, `Precio CMR`, `Precio Internet`, `Precio Lista`, `Precio Efectivo`, `Descuento`, `Calificación`, `Reseñas`, `Vendedor`, `Vendido por Falabella`, `Patrocinado`, `URL`.
   - Columnas calculadas en ETL (`clean`): `mejor_precio` y `ofertas_agrupadas`.

---

## Ejemplo de salida ETL (ilustrativo)

Los siguientes datos son **ficticios** y se muestran únicamente para ilustrar la consolidación de `raw_*.csv` a `clean_*.csv`:

| Entrada (`raw_*.csv`) | Marca | Precio entrada | Resultado en `clean_*.csv` | `mejor_precio` | `ofertas_agrupadas` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `Licuadora Profesional 1.5L DX-700 Promo` (`Patrocinado: SÍ`) | `Oster` | `S/ 429.00` (Internet) | Consolidada con la oferta inferior (misma marca y modelo `DX700`) | `389.0` | `2` |
| `Licuadora Profesional 1,5 litros DX700` (`Patrocinado: NO`) | `Oster` | `S/ 389.00` (CMR) | Fila ganadora (menor precio; conserva `Patrocinado = "NO"`) | `389.0` | `2` |
| `Licuadora Profesional 1.5L DX800` (`Patrocinado: NO`) | `Oster` | `S/ 459.00` (Internet) | No se fusiona (código de modelo distinto: `DX800` vs `DX700`) | `459.0` | `1` |

---

## Instalación y uso (Fedora Linux)

### Requisitos
- Python `3.11` o superior (`python3-venv` habilitado).
- Navegador basado en Chromium (`google-chrome`, `brave-browser` o `chromium`, nativo o Flatpak) para abrir el modo `--app` (o cualquier navegador compatible vía `xdg-open`).

### Instalación
```bash
chmod +x instalar_fedora.sh
./instalar_fedora.sh
```

Si en Fedora faltan librerías compartidas del sistema para el Chromium de Playwright:

```bash
sudo ./.venv/bin/playwright install-deps chromium
```

### Ejecución
Desde el menú de aplicaciones de Fedora buscando **Falabella Scraper Pro**, o desde la terminal:

```bash
./iniciar.sh
```

También es posible iniciar únicamente el servidor web sin lanzador de escritorio:

```bash
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8765
```

### Flujo de operación
1. Copia una URL de `falabella.com.pe` con los filtros de categoría, marca, precio u orden ya aplicados.
2. Pégala en la interfaz y ajusta, si es necesario, los delays entre peticiones, el límite de páginas (`0` = todas) o el modo visible.
3. Inicia la extracción y monitorea el progreso en tiempo real. Puedes pausar, reanudar o detener guardando el avance parcial.
4. Descarga `clean_*.csv` o `raw_*.csv` desde la interfaz o directamente desde `./exports/`.

---

## Personalización del pipeline ETL

Al inicio de [data_cleaner.py](data_cleaner.py) se encuentran los parámetros principales del motor de limpieza:

- `STOPWORDS_COMERCIALES`: lista de palabras de relleno y frases comerciales (como `"envio gratis"`, `"plus"`, `"promo"`, `"original"`) donde pueden agregarse términos propios de cada categoría.
- `SIMILARITY_THRESHOLD`: umbral de similitud de `SequenceMatcher` (`0.82` por defecto) sobre tokens normalizados ordenados.

---

## Pruebas

La suite de pruebas unitarias offline ([tests/test_data_cleaner.py](tests/test_data_cleaner.py)) usa únicamente `unittest` de la librería estándar (sin red ni navegador) y contiene **19 tests** que verifican normalización de precios, cálculo de `mejor_precio`, normalización de títulos y unidades, extracción de códigos de modelo, deduplicación y selección de oferta ganadora:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m unittest discover -s tests -v
```

---

## Referencia rápida de API

| Método | Ruta | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Estado de salud del servicio. |
| `GET` | `/api/state` | Snapshot actual de métricas, configuración, logs y vista previa. |
| `POST` | `/api/start` | Inicia una extracción (`url`, `delay_min_ms`, `delay_max_ms`, `max_pages`, `visible_browser`). |
| `POST` | `/api/pause` | Alterna entre pausa y reanudación. |
| `POST` | `/api/stop` | Detiene la extracción y ejecuta la exportación parcial + ETL. |
| `GET` | `/api/stream` | Flujo SSE con eventos `snapshot`, `state`, `log`, `products` y `done`. |
| `GET` | `/api/products` | Búsqueda en vivo (`q`, `limit`, `dataset=auto\|clean\|raw`). |
| `GET` | `/api/export/{dataset}` | Descarga de CSV (`raw` o `clean`). |
| `POST` | `/api/open-exports` | Abre `./exports/` en el gestor de archivos mediante `xdg-open`. |

---

## Licencia

Este proyecto se distribuye bajo la licencia MIT. Consulta el archivo [LICENSE](LICENSE) para más detalles.
