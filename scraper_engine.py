"""Motor de extracción resiliente para Falabella Perú y exportador CSV v2 para IA."""

from __future__ import annotations

import asyncio
import csv
import html
import inspect
import json
import math
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from data_cleaner import (
    SIMILARITY_THRESHOLD,
    STOPWORDS_COMERCIALES,
    clean_and_deduplicate,
    compute_mejor_precio,
    extract_model_code,
    normalize_title,
    strip_accents,
)

BASE_URL = "https://www.falabella.com.pe"

COLUMNS: list[str] = [
    "ID Producto",
    "SKU",
    "Nombre",
    "Marca",
    "Precio CMR",
    "Precio Internet",
    "Precio Lista",
    "Precio Efectivo",
    "Descuento",
    "Calificación",
    "Reseñas",
    "Vendedor",
    "Vendido por Falabella",
    "Patrocinado",
    "URL",
]

CLEAN_COLUMNS: list[str] = [*COLUMNS, "mejor_precio", "ofertas_agrupadas"]

_NEXT_DATA_RE = re.compile(
    r'<script[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>([\s\S]*?)</script>',
    re.IGNORECASE,
)


@dataclass
class ScrapeConfig:
    """Parámetros de ejecución para una tarea de extracción."""

    url: str
    delay_min_ms: int = 1800
    delay_max_ms: int = 3400
    max_pages: int = 0  # 0 = extraer todas las páginas detectadas
    visible_browser: bool = False


def validate_falabella_url(url: str) -> str:
    """Valida que la URL pertenezca a falabella.com.pe y tenga esquema HTTP/HTTPS."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("Debes ingresar una URL de falabella.com.pe.")

    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("La URL debe comenzar con https:// o http://.")

    hostname = (parts.hostname or "").lower()
    if hostname != "falabella.com.pe" and not hostname.endswith(".falabella.com.pe"):
        raise ValueError(
            "La URL debe pertenecer al dominio falabella.com.pe (por ejemplo: https://www.falabella.com.pe/...)."
        )

    return cleaned


def build_page_url(base_url: str, page_num: int) -> str:
    """Construye la URL paginada preservando todos los filtros y parámetros existentes."""
    parts = urlsplit(base_url)
    query_items = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() != "page"
    ]
    query_items.append(("page", str(page_num)))
    encoded_query = urlencode(query_items, doseq=True, safe=":.,")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, encoded_query, ""))


def get_url_page_number(url: str) -> int:
    """Obtiene el número de página desde el query string, o 1 si no existe."""
    parts = urlsplit(url)
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k.lower() == "page":
            try:
                num = int(v)
                if num >= 1:
                    return num
            except ValueError:
                pass
    return 1


def extract_next_data_from_html(html_text: str) -> Optional[dict[str, Any]]:
    """Extrae y parsea el JSON contenido dentro de <script id='__NEXT_DATA__'>."""
    if not html_text:
        return None
    match = _NEXT_DATA_RE.search(html_text)
    if not match:
        return None
    raw_json = match.group(1).strip()
    if not raw_json:
        return None

    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        try:
            parsed = json.loads(html.unescape(raw_json))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def _looks_like_product_list(candidate: Any) -> bool:
    if not isinstance(candidate, list) or not candidate:
        return False
    for item in candidate:
        if isinstance(item, dict) and "displayName" in item and (
            "productId" in item or "skuId" in item
        ):
            return True
    return False


def _search_product_lists(node: Any, depth: int = 0) -> list[list[dict[str, Any]]]:
    if depth > 16:
        return []
    found: list[list[dict[str, Any]]] = []
    if isinstance(node, list):
        if _looks_like_product_list(node):
            found.append([x for x in node if isinstance(x, dict)])
        for item in node:
            if isinstance(item, (dict, list)):
                found.extend(_search_product_lists(item, depth + 1))
    elif isinstance(node, dict):
        for val in node.values():
            if isinstance(val, (dict, list)):
                found.extend(_search_product_lists(val, depth + 1))
    return found


def find_results(next_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Busca la lista de productos en props.pageProps.results o mediante búsqueda recursiva."""
    if not isinstance(next_data, dict):
        return []

    primary = next_data.get("props", {}).get("pageProps", {}).get("results")
    if _looks_like_product_list(primary):
        return [x for x in primary if isinstance(x, dict)]

    candidates = _search_product_lists(next_data)
    if candidates:
        return max(candidates, key=len)

    return []


def _search_pagination_dict(node: Any, depth: int = 0) -> Optional[dict[str, Any]]:
    if depth > 14:
        return None
    if isinstance(node, dict):
        if "count" in node and ("perPage" in node or "currentPage" in node):
            return node
        for val in node.values():
            if isinstance(val, (dict, list)):
                found = _search_pagination_dict(val, depth + 1)
                if found is not None:
                    return found
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                found = _search_pagination_dict(item, depth + 1)
                if found is not None:
                    return found
    return None


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(float(str(value).strip()))
    except (ValueError, TypeError):
        return default


def extract_pagination(next_data: dict[str, Any]) -> tuple[int, int, int]:
    """Devuelve (total_pages, count, per_page) usando perPage=48 como fallback."""
    if not isinstance(next_data, dict):
        return (1, 0, 48)

    pagination = next_data.get("props", {}).get("pageProps", {}).get("pagination")
    if not isinstance(pagination, dict):
        pagination = _search_pagination_dict(next_data) or {}

    count = max(0, _safe_int(pagination.get("count"), 0))
    per_page = _safe_int(pagination.get("perPage"), 48)
    if per_page <= 0:
        per_page = 48

    total_pages = max(1, math.ceil(count / per_page)) if count > 0 else 1
    return (total_pages, count, per_page)


def clean_price(raw: Any) -> Optional[float]:
    """Limpia cadenas/listas/números de precios peruanos o internacionales a float."""
    if raw is None or isinstance(raw, bool):
        return None

    if isinstance(raw, list):
        for elem in raw:
            if elem is not None and str(elem).strip() != "":
                cleaned = clean_price(elem)
                if cleaned is not None:
                    return cleaned
        return None

    if isinstance(raw, (int, float)):
        val = float(raw)
        if math.isnan(val) or math.isinf(val) or val < 0:
            return None
        return round(val, 2)

    if isinstance(raw, str):
        s = re.sub(r"[^\d.,]", "", raw.strip())
        if not s:
            return None

        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                # Formato europeo: 1.299,90
                s = s.replace(".", "").replace(",", ".")
            else:
                # Formato Perú / US: 1,299.90
                s = s.replace(",", "")
        elif "," in s:
            if re.fullmatch(r"\d{1,3}(,\d{3})+", s):
                s = s.replace(",", "")
            elif re.fullmatch(r"\d+,\d{1,2}", s):
                s = s.replace(",", ".")
            else:
                s = s.replace(",", "")
        elif "." in s and s.count(".") > 1:
            s = s.replace(".", "")

        try:
            val = float(s)
        except ValueError:
            return None
        if math.isnan(val) or math.isinf(val) or val < 0:
            return None
        return round(val, 2)

    return None


def extract_price_by_types(prices: Any, types: list[str]) -> Optional[float]:
    """Busca el primer precio válido respetando la prioridad de tipos indicada."""
    if not isinstance(prices, list):
        return None

    for target_type in types:
        for entry in prices:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") == target_type:
                cleaned = clean_price(entry.get("price"))
                if cleaned is not None:
                    return cleaned
    return None


def normalize_url(raw_url: Any) -> str:
    """Normaliza URLs relativas de producto agregando https://www.falabella.com.pe."""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    if text.startswith("/"):
        return f"{BASE_URL}{text}"
    if text.startswith("www."):
        return f"https://{text}"
    return text


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None and mapping[key] != "":
            return mapping[key]
    return None


def parse_product(item: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Convierte un nodo crudo de __NEXT_DATA__ al diccionario estándar de 15 columnas."""
    if not isinstance(item, dict):
        return None

    product_id = str(item.get("productId") or "").strip()
    sku_id = str(item.get("skuId") or item.get("sku") or "").strip()
    name = str(item.get("displayName") or item.get("name") or "").strip()

    if not name and not product_id and not sku_id:
        return None

    raw_brand = item.get("brand")
    if isinstance(raw_brand, dict):
        brand = str(raw_brand.get("name") or "").strip()
    else:
        brand = str(raw_brand or "").strip()

    prices = item.get("prices") or []
    cmr_price = extract_price_by_types(prices, ["cmrPrice"])
    internet_price = extract_price_by_types(prices, ["eventPrice", "internetPrice"])
    normal_price = extract_price_by_types(prices, ["normalPrice"])

    if cmr_price is not None:
        effective_price = cmr_price
    elif internet_price is not None:
        effective_price = internet_price
    else:
        effective_price = normal_price

    # Descuento: badge, propiedad directa o cálculo sobre precio lista vs efectivo
    discount = ""
    badge = item.get("discountBadge")
    if isinstance(badge, dict) and badge.get("label"):
        discount = str(badge.get("label")).strip()
    if not discount:
        raw_discount = _first_present(item, "discount", "discountPercent")
        if raw_discount is not None:
            discount = str(raw_discount).strip()
    if not discount and isinstance(prices, list):
        for entry in prices:
            if isinstance(entry, dict) and entry.get("discount"):
                discount = str(entry.get("discount")).strip()
                break
    if (
        not discount
        and normal_price is not None
        and effective_price is not None
        and normal_price > effective_price > 0
    ):
        pct = round((1.0 - effective_price / normal_price) * 100)
        if pct > 0:
            discount = f"-{pct}%"

    raw_rating = item.get("rating")
    rating: Any = ""
    if raw_rating is not None and raw_rating != "" and not isinstance(raw_rating, bool):
        try:
            r_val = float(raw_rating)
            if r_val > 0 and not math.isnan(r_val):
                rating = round(r_val, 2)
        except (ValueError, TypeError):
            rating = ""

    raw_reviews = _first_present(item, "totalReviews", "reviewsCount", "reviewCount")
    reviews: Any = ""
    if raw_reviews is not None and not isinstance(raw_reviews, bool):
        try:
            reviews = int(float(str(raw_reviews).strip()))
        except (ValueError, TypeError):
            reviews = ""

    raw_seller = item.get("sellerName")
    if not raw_seller and isinstance(item.get("seller"), dict):
        raw_seller = item["seller"].get("name")
    seller = str(raw_seller or "").strip()
    sold_by_falabella = "SÍ" if "falabella" in seller.lower() else "NO"

    is_sponsored_raw = item.get("isSponsored")
    is_sponsored = is_sponsored_raw is True or str(is_sponsored_raw).lower() == "true"
    sponsored = "SÍ" if is_sponsored else "NO"

    product_url = normalize_url(_first_present(item, "url", "productUrl") or "")

    return {
        "ID Producto": product_id,
        "SKU": sku_id,
        "Nombre": name,
        "Marca": brand,
        "Precio CMR": cmr_price,
        "Precio Internet": internet_price,
        "Precio Lista": normal_price,
        "Precio Efectivo": effective_price,
        "Descuento": discount,
        "Calificación": rating,
        "Reseñas": reviews,
        "Vendedor": seller,
        "Vendido por Falabella": sold_by_falabella,
        "Patrocinado": sponsored,
        "URL": product_url,
    }


def merge_products(
    products_map: dict[str, dict[str, Any]], raw_items: list[dict[str, Any]]
) -> tuple[int, int, int]:
    """Deduplica productos por productId/skuId y actualiza Patrocinado SÍ -> NO si aparece orgánico."""
    added = 0
    duplicates = 0
    sponsored_flipped = 0

    for raw in raw_items:
        parsed = parse_product(raw)
        if not parsed:
            continue

        key = (
            parsed["ID Producto"]
            or parsed["SKU"]
            or parsed["URL"]
            or parsed["Nombre"]
        )
        if not key:
            continue

        existing = products_map.get(key)
        if existing is None:
            products_map[key] = parsed
            added += 1
        else:
            duplicates += 1
            if existing.get("Patrocinado") == "SÍ" and parsed.get("Patrocinado") == "NO":
                existing["Patrocinado"] = "NO"
                sponsored_flipped += 1

            for col in COLUMNS:
                if existing.get(col) in ("", None) and parsed.get(col) not in ("", None):
                    existing[col] = parsed[col]

    return (added, duplicates, sponsored_flipped)


def extract_search_slug(url: str) -> str:
    """Extrae un identificador limpio de búsqueda o categoría desde la URL."""
    parts = urlsplit(url)
    query_params = dict(
        (k.lower(), v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
    )
    candidate = ""
    for key in ("ntt", "q", "searchterm", "query"):
        if query_params.get(key):
            candidate = unquote(query_params[key])
            break

    if not candidate:
        segments = [seg for seg in unquote(parts.path).split("/") if seg]
        if segments:
            candidate = segments[-1]
            if (
                re.fullmatch(r"cat\d+", candidate, re.IGNORECASE)
                and len(segments) >= 2
                and segments[-2].lower() not in ("category", "falabella-pe", "search")
            ):
                candidate = segments[-2]

    normalized = strip_accents(candidate)
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", normalized).strip("_").lower()
    return (cleaned[:40].strip("_") or "catalogo") if cleaned else "catalogo"


def build_export_filenames(url: str) -> tuple[str, str]:
    """Genera los nombres exactos v2: raw_[nombre]_[YYYYMMDD_HHMM].csv y clean_[...].csv."""
    slug = extract_search_slug(url)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    return (
        f"raw_{slug}_{timestamp}.csv",
        f"clean_{slug}_{timestamp}.csv",
    )


def export_to_csv(
    products: list[dict[str, Any]],
    filepath: Path,
    columns: Optional[list[str]] = None,
) -> Path:
    """Exporta la lista de productos a CSV UTF-8 con BOM separado por coma (,)."""
    filepath = Path(filepath)
    filepath.parent.mkdir(parents=True, exist_ok=True)
    target_cols = columns if columns is not None else COLUMNS
    price_cols = {
        "Precio CMR",
        "Precio Internet",
        "Precio Lista",
        "Precio Efectivo",
        "mejor_precio",
    }

    with filepath.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, delimiter=",", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(target_cols)
        for product in products:
            row: list[Any] = []
            for col in target_cols:
                val = product.get(col)
                if col in price_cols:
                    if (
                        isinstance(val, (int, float))
                        and not isinstance(val, bool)
                        and not math.isnan(float(val))
                    ):
                        row.append(f"{float(val):.2f}")
                    else:
                        row.append("")
                elif val is None:
                    row.append("")
                else:
                    row.append(val)
            writer.writerow(row)

    return filepath


class FalabellaScraperEngine:
    """Motor asincrónico basado en Playwright con contexto persistente y fetch interno."""

    def __init__(
        self,
        profile_dir: Path,
        exports_dir: Path,
        on_event: Optional[Callable[[dict[str, Any]], Awaitable[None] | None]] = None,
    ) -> None:
        self.profile_dir = Path(profile_dir)
        self.exports_dir = Path(exports_dir)
        self.on_event = on_event

        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self._stop_requested = False

        self.status: str = "idle"
        self.raw_products: list[dict[str, Any]] = []
        self.clean_products: list[dict[str, Any]] = []
        self.clean_stats: dict[str, int] = {}
        self.products_map: dict[str, dict[str, Any]] = {}
        self.current_page: int = 0
        self.total_pages: int = 0
        self.pages_done: int = 0
        self.total_detected_items: int = 0
        self.duplicates: int = 0
        self.sponsored_updated: int = 0
        self.eta_seconds: Optional[int] = None
        self.status_message: str = "Motor listo para extraer."
        self.started_at: Optional[float] = None
        self.paused_total_seconds: float = 0.0
        self.pause_started_at: Optional[float] = None
        self.last_raw_csv: Optional[str] = None
        self.last_clean_csv: Optional[str] = None
        self.last_config: Optional[ScrapeConfig] = None

    def _reset_for_run(self, config: ScrapeConfig) -> None:
        self._resume_event.set()
        self._stop_requested = False
        self.status = "running"
        self.raw_products = []
        self.clean_products = []
        self.clean_stats = {}
        self.products_map = {}
        self.current_page = 0
        self.total_pages = 0
        self.pages_done = 0
        self.total_detected_items = 0
        self.duplicates = 0
        self.sponsored_updated = 0
        self.eta_seconds = None
        self.status_message = "Preparando motor de extracción..."
        self.started_at = time.monotonic()
        self.paused_total_seconds = 0.0
        self.pause_started_at = None
        self.last_raw_csv = None
        self.last_clean_csv = None
        self.last_config = config

    def _append_raw_items(self, raw_items: list[dict[str, Any]]) -> int:
        added_raw = 0
        for raw in raw_items:
            parsed = parse_product(raw)
            if parsed:
                self.raw_products.append(parsed)
                added_raw += 1
        return added_raw

    async def _emit(self, event_type: str, **data: Any) -> None:
        if not self.on_event:
            return
        payload = {"type": event_type, **data}
        result = self.on_event(payload)
        if inspect.isawaitable(result):
            await result

    async def _log(self, level: str, message: str) -> None:
        await self._emit("log", level=level, message=message)

    async def _emit_state(self) -> None:
        await self._emit("state", snapshot=self.get_metrics_snapshot())

    def get_metrics_snapshot(self) -> dict[str, Any]:
        """Devuelve un resumen liviano del estado actual de la extracción."""
        progress_percent = 0.0
        if self.total_pages > 0:
            progress_percent = min(
                100.0, round((self.pages_done / self.total_pages) * 100.0, 1)
            )
        elif self.status == "completed":
            progress_percent = 100.0

        return {
            "status": self.status,
            "status_message": self.status_message,
            "current_page": self.current_page,
            "total_pages": self.total_pages,
            "pages_done": self.pages_done,
            "progress_percent": progress_percent,
            "raw_products": len(self.raw_products),
            "clean_products": len(self.clean_products),
            "clean_stats": dict(self.clean_stats),
            "unique_products": (
                len(self.clean_products)
                if self.clean_products
                else len(self.products_map)
            ),
            "duplicates": self.duplicates,
            "sponsored_updated": self.sponsored_updated,
            "total_detected_items": self.total_detected_items,
            "eta_seconds": self.eta_seconds,
            "last_raw_csv": self.last_raw_csv,
            "last_clean_csv": self.last_clean_csv,
        }

    def pause(self) -> bool:
        """Pausa la extracción si está en ejecución."""
        if self.status == "running" and self._resume_event.is_set():
            self._resume_event.clear()
            self.pause_started_at = time.monotonic()
            self.status = "paused"
            self.status_message = "Extracción pausada por el usuario."
            return True
        return False

    def resume(self) -> bool:
        """Reanuda una extracción pausada."""
        if self.status == "paused" and not self._resume_event.is_set():
            if self.pause_started_at is not None:
                self.paused_total_seconds += time.monotonic() - self.pause_started_at
                self.pause_started_at = None
            self.status = "running"
            self.status_message = "Reanudando extracción..."
            self._resume_event.set()
            return True
        return False

    def toggle_pause(self) -> str:
        """Alterna entre pausa y ejecución."""
        if self.status == "running":
            self.pause()
        elif self.status == "paused":
            self.resume()
        return self.status

    def request_stop(self) -> None:
        """Solicita detener la extracción y guardar los productos acumulados."""
        self._stop_requested = True
        if not self._resume_event.is_set():
            if self.pause_started_at is not None:
                self.paused_total_seconds += time.monotonic() - self.pause_started_at
                self.pause_started_at = None
            self._resume_event.set()
        if self.status in ("running", "paused"):
            self.status_message = "Deteniendo extracción y guardando resultados..."

    async def _wait_if_paused(self) -> None:
        if self._resume_event.is_set():
            return
        await self._log("warn", "Extracción en pausa. Esperando reanudación...")
        await self._emit_state()
        await self._resume_event.wait()
        if not self._stop_requested:
            await self._log("info", "Extracción reanudada.")
            await self._emit_state()

    async def _sleep_interruptible(self, seconds: float) -> None:
        end_at = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end_at:
            if self._stop_requested:
                return
            await self._wait_if_paused()
            if self._stop_requested:
                return
            remaining = end_at - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.2, remaining))

    def _update_eta(self, total_targets: int) -> None:
        if self.started_at is None or self.pages_done <= 0 or total_targets <= 0:
            self.eta_seconds = None
            return
        remaining_pages = max(0, total_targets - self.pages_done)
        if remaining_pages == 0:
            self.eta_seconds = 0
            return
        active_elapsed = max(
            0.1, time.monotonic() - self.started_at - self.paused_total_seconds
        )
        avg_per_page = active_elapsed / self.pages_done
        self.eta_seconds = max(1, int(round(avg_per_page * remaining_pages)))

    async def _wait_for_next_data(
        self, page: Any, visible_browser: bool, timeout_ms: int = 25000
    ) -> None:
        try:
            await page.wait_for_selector(
                "script#__NEXT_DATA__", state="attached", timeout=timeout_ms
            )
            return
        except Exception as exc:
            if self._stop_requested:
                raise asyncio.CancelledError from exc

            if not visible_browser:
                raise RuntimeError(
                    "No se detectó __NEXT_DATA__ en la página (posible bloqueo o CAPTCHA). "
                    "Activa 'Mostrar ventana del navegador (Modo visible)' en Opciones avanzadas e intenta de nuevo."
                ) from exc

            self.status_message = (
                "Verificación o CAPTCHA detectado. Resuélvelo en la ventana de Chromium..."
            )
            await self._log(
                "warn",
                "Se detectó una verificación o CAPTCHA. Resuélvelo en la ventana del navegador; continuaré automáticamente al detectar los productos...",
            )
            await self._emit_state()

            deadline = time.monotonic() + 180.0
            while time.monotonic() < deadline:
                if self._stop_requested:
                    raise asyncio.CancelledError
                await self._wait_if_paused()
                if self._stop_requested:
                    raise asyncio.CancelledError
                try:
                    count = await page.locator("script#__NEXT_DATA__").count()
                    if count > 0:
                        return
                except Exception:
                    pass
                await asyncio.sleep(1.5)

            raise RuntimeError(
                "Tiempo de espera agotado (180s) esperando que cargue __NEXT_DATA__ tras la verificación."
            )

    async def _read_next_data_from_page(self, page: Any) -> Optional[dict[str, Any]]:
        raw_text = await page.locator("script#__NEXT_DATA__").first.text_content()
        if not raw_text:
            return None
        try:
            parsed = json.loads(raw_text)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None

    async def _fetch_page_in_context(
        self, page: Any, target_url: str, page_num: int, total_targets: int
    ) -> Optional[dict[str, Any]]:
        js_fetch = """
        async (url) => {
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 25000);
            try {
                const resp = await fetch(url, {
                    method: 'GET',
                    credentials: 'same-origin',
                    signal: controller.signal,
                    headers: {
                        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                        'Accept-Language': 'es-PE,es;q=0.9'
                    }
                });
                const html = await resp.text();
                return { ok: resp.ok, status: resp.status, html: html };
            } catch (err) {
                return { ok: false, status: 0, error: String(err), html: '' };
            } finally {
                clearTimeout(timer);
            }
        }
        """

        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            if self._stop_requested:
                return None
            await self._wait_if_paused()
            if self._stop_requested:
                return None

            try:
                resp = await page.evaluate(js_fetch, target_url)
            except Exception as exc:
                resp = {"ok": False, "status": 0, "error": str(exc), "html": ""}

            status_code = int(resp.get("status") or 0)
            if resp.get("ok"):
                parsed = extract_next_data_from_html(resp.get("html") or "")
                if parsed is not None:
                    return parsed
                await self._log(
                    "warn",
                    f"Página {page_num}/{total_targets}: fetch devolvió HTTP 200 pero sin __NEXT_DATA__.",
                )
                return None

            retryable = status_code == 429 or (500 <= status_code < 600) or status_code == 0
            if retryable and attempt < max_attempts:
                base_wait = 5.0 * attempt if status_code == 429 else 2.5 * attempt
                wait_s = base_wait + random.uniform(0.8, 2.0)
                reason = (
                    f"HTTP {status_code}"
                    if status_code
                    else resp.get("error", "error de red")
                )
                self.status_message = (
                    f"Reintentando página {page_num}/{total_targets} en {wait_s:.1f}s ({reason})..."
                )
                await self._log(
                    "warn",
                    f"Página {page_num}: {reason}. Reintento {attempt}/{max_attempts} tras {wait_s:.1f}s...",
                )
                await self._emit_state()
                await self._sleep_interruptible(wait_s)
                continue

            await self._log(
                "warn",
                f"Fetch interno falló en página {page_num} (status {status_code}).",
            )
            return None

        return None

    async def _goto_page_fallback(
        self, page: Any, target_url: str, visible_browser: bool
    ) -> Optional[dict[str, Any]]:
        await page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
        await self._wait_for_next_data(page, visible_browser=visible_browser)
        return await self._read_next_data_from_page(page)

    async def run(self, config: ScrapeConfig) -> dict[str, Any]:
        """Ejecuta el flujo completo de extracción y exportación automática."""
        from playwright.async_api import async_playwright

        validated_url = validate_falabella_url(config.url)
        config.url = validated_url

        self._reset_for_run(config)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

        await self._log(
            "info",
            f"Iniciando Chromium con perfil persistente ({'visible' if config.visible_browser else 'headless'})...",
        )
        self.status_message = "Iniciando navegador Chromium..."
        await self._emit_state()

        context = None
        try:
            async with async_playwright() as p:
                context = await p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    headless=not config.visible_browser,
                    viewport={"width": 1366, "height": 860},
                    locale="es-PE",
                    timezone_id="America/Lima",
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                    ],
                )

                await context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )
                page = context.pages[0] if context.pages else await context.new_page()

                # --- Página inicial ---
                self.current_page = get_url_page_number(config.url)
                self.status_message = "Abriendo URL inicial y esperando datos de Falabella..."
                await self._log("info", f"Navegando a la URL objetivo: {config.url}")
                await self._emit_state()

                await page.goto(config.url, wait_until="domcontentloaded", timeout=45000)
                await self._wait_for_next_data(
                    page, visible_browser=config.visible_browser
                )

                if self._stop_requested:
                    raise asyncio.CancelledError

                next_data = await self._read_next_data_from_page(page)
                if not next_data:
                    raise RuntimeError(
                        "No se pudo parsear el JSON de __NEXT_DATA__ en la página inicial."
                    )

                base_url = page.url or config.url
                detected_pages, total_count, per_page = extract_pagination(next_data)
                initial_page = get_url_page_number(base_url)

                raw_pagination = (
                    next_data.get("props", {}).get("pageProps", {}).get("pagination")
                )
                if isinstance(raw_pagination, dict) and initial_page == 1:
                    cp = _safe_int(raw_pagination.get("currentPage"), 1)
                    if cp >= 1:
                        initial_page = cp

                target_pages = (
                    min(detected_pages, config.max_pages)
                    if config.max_pages > 0
                    else detected_pages
                )
                remaining_pages = [
                    p_num for p_num in range(1, target_pages + 1) if p_num != initial_page
                ]
                planned_total = 1 + len(remaining_pages)

                self.current_page = initial_page
                self.total_pages = planned_total
                self.total_detected_items = total_count

                first_results = find_results(next_data)
                raw_added = self._append_raw_items(first_results)
                added, dups, flipped = merge_products(self.products_map, first_results)
                self.duplicates += dups
                self.sponsored_updated += flipped
                self.pages_done = 1
                self._update_eta(planned_total)

                self.status_message = (
                    f"Página {initial_page} procesada ({raw_added} crudos · {added} IDs únicos)."
                )
                await self._log(
                    "success",
                    f"Página {initial_page} cargada: {raw_added} productos extraídos ({added} IDs únicos). "
                    f"Catálogo detectado: {detected_pages} páginas (~{total_count} productos, {per_page}/pág). "
                    f"Objetivo de esta sesión: {planned_total} páginas.",
                )
                await self._emit("products", items=list(self.products_map.values())[-50:][::-1])
                await self._emit_state()

                # --- Páginas siguientes (2..N) ---
                consecutive_empty = 0
                for page_num in remaining_pages:
                    if self._stop_requested:
                        break
                    await self._wait_if_paused()
                    if self._stop_requested:
                        break

                    delay_s = random.uniform(config.delay_min_ms, config.delay_max_ms) / 1000.0
                    self.status_message = (
                        f"Esperando {delay_s:.1f}s antes de consultar la página {page_num}/{target_pages}..."
                    )
                    await self._emit_state()
                    await self._sleep_interruptible(delay_s)

                    if self._stop_requested:
                        break

                    self.current_page = page_num
                    target_url = build_page_url(base_url, page_num)
                    self.status_message = (
                        f"Extrayendo página {page_num}/{target_pages} (fetch en contexto)..."
                    )
                    await self._emit_state()

                    page_next_data = await self._fetch_page_in_context(
                        page, target_url, page_num, target_pages
                    )

                    if page_next_data is None and not self._stop_requested:
                        await self._log(
                            "warn",
                            f"Fetch interno no devolvió datos válidos en página {page_num}. "
                            "Usando navegación directa (page.goto)...",
                        )
                        self.status_message = (
                            f"Navegación fallback a página {page_num}/{target_pages}..."
                        )
                        await self._emit_state()
                        try:
                            page_next_data = await self._goto_page_fallback(
                                page, target_url, config.visible_browser
                            )
                        except Exception as nav_exc:
                            if self._stop_requested:
                                break
                            await self._log(
                                "error",
                                f"Error en navegación fallback página {page_num}: {nav_exc}",
                            )
                            page_next_data = None

                    if self._stop_requested:
                        break

                    results = find_results(page_next_data) if page_next_data else []
                    if not results:
                        consecutive_empty += 1
                        await self._log(
                            "warn",
                            f"Página {page_num}: no se encontraron productos ({consecutive_empty}/2 vacías).",
                        )
                        self.pages_done += 1
                        self._update_eta(planned_total)
                        await self._emit_state()
                        if consecutive_empty >= 2:
                            await self._log(
                                "info",
                                "2 páginas consecutivas sin productos; fin del catálogo detectado.",
                            )
                            break
                        continue

                    consecutive_empty = 0
                    self._append_raw_items(results)
                    added, dups, flipped = merge_products(self.products_map, results)
                    self.duplicates += dups
                    self.sponsored_updated += flipped
                    self.pages_done += 1
                    self._update_eta(planned_total)

                    extra_notes: list[str] = []
                    if dups:
                        extra_notes.append(f"{dups} duplicados omitidos")
                    if flipped:
                        extra_notes.append(f"{flipped} patrocinado→orgánico")
                    suffix = f" ({', '.join(extra_notes)})" if extra_notes else ""

                    self.status_message = (
                        f"Página {page_num}/{target_pages} completada (+{added} nuevos)."
                    )
                    await self._log(
                        "info",
                        f"Página {page_num}/{target_pages}: +{added} productos nuevos{suffix}. "
                        f"Total único: {len(self.products_map)}.",
                    )
                    await self._emit(
                        "products", items=list(self.products_map.values())[-50:][::-1]
                    )
                    await self._emit_state()

        except asyncio.CancelledError:
            self._stop_requested = True
            await self._log("warn", "Extracción cancelada. Procesando guardado parcial...")
        except Exception as exc:
            self.status = "error"
            self.status_message = f"Error: {exc}"
            await self._log("error", f"Error durante la extracción: {exc}")
        finally:
            if context is not None:
                try:
                    await context.close()
                except Exception:
                    pass

        # --- Exportación doble automática v2 (Crudo + Limpio CSV para IA) ---
        if self.raw_products:
            raw_name, clean_name = build_export_filenames(config.url)
            raw_path = self.exports_dir / raw_name
            clean_path = self.exports_dir / clean_name

            export_to_csv(self.raw_products, raw_path, columns=COLUMNS)
            clean_list, stats = clean_and_deduplicate(self.raw_products)
            self.clean_products = clean_list
            self.clean_stats = stats
            export_to_csv(clean_list, clean_path, columns=CLEAN_COLUMNS)

            self.last_raw_csv = raw_name
            self.last_clean_csv = clean_name

            if self.status != "error":
                self.status = "stopped" if self._stop_requested else "completed"
            self.eta_seconds = 0
            action_label = "detenida y guardada" if self._stop_requested else "completada"
            self.status_message = (
                f"Extracción {action_label}: {stats['clean_count']} productos limpios "
                f"(de {stats['raw_count']} crudos)."
            )
            await self._emit("products", items=clean_list[:50])
            await self._log(
                "success",
                f"Limpieza ETL completada: {stats['raw_count']} crudos -> {stats['clean_count']} limpios "
                f"({stats['removed_duplicates']} duplicados fusionados: "
                f"{stats['merged_by_id']} por ID, {stats['merged_by_model']} por marca+modelo, "
                f"{stats['merged_by_similarity']} por similitud >= 82%).",
            )
            await self._log(
                "success",
                f"CSV guardados en exports/: {raw_name} y {clean_name}.",
            )
        else:
            if self.status != "error":
                self.status = "stopped" if self._stop_requested else "completed"
                self.status_message = (
                    "Extracción detenida sin productos recolectados."
                    if self._stop_requested
                    else "Extracción finalizada: no se encontraron productos en esa URL."
                )
            self.eta_seconds = 0
            await self._log("warn", self.status_message)

        snapshot = self.get_metrics_snapshot()
        await self._emit("done", snapshot=snapshot)
        return snapshot
