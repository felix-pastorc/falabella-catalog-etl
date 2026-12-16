"""Pipeline ETL v2 de limpieza, normalización y deduplicación inteligente de productos."""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from typing import Any, Optional, Sequence

SIMILARITY_THRESHOLD: float = 0.82

# Lista configurable de palabras de relleno o marketing que se ignoran al comparar títulos.
# Puedes agregar términos específicos de tu categoría (ollas, aspiradoras, laptops, etc.).
STOPWORDS_COMERCIALES: list[str] = [
    # Frases multipalabra
    "envio gratis",
    "delivery gratis",
    "precio exclusivo",
    "producto original",
    # Relleno comercial / marketing
    "plus",
    "nuevo",
    "nueva",
    "nuevos",
    "nuevas",
    "oferta",
    "ofertas",
    "promo",
    "promocion",
    "promociones",
    "original",
    "originales",
    "garantia",
    "pack",
    "combo",
    "super",
    "mega",
    "edicion",
    "especial",
    "exclusivo",
    "exclusiva",
    "oficial",
    "modelo",
    "mod",
    "importado",
    "importada",
    "barato",
    "descuento",
    "liquidacion",
    "remate",
    # Conectores gramaticales comunes
    "con",
    "para",
    "de",
    "del",
    "la",
    "el",
    "los",
    "las",
    "en",
    "por",
    "y",
]

_GENERIC_BRANDS = {
    "sin marca",
    "generico",
    "generica",
    "generic",
    "n/a",
    "na",
    "none",
    "otros",
    "otro",
}

_UNIT_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:mililitros?|ml)(?![a-z0-9])"), r"\1ml"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:litros?|lts?|l)(?![a-z0-9])"), r"\1l"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:kilowatts?|kw)(?![a-z0-9])"), r"\1kw"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:watts?|w)(?![a-z0-9])"), r"\1w"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:kilogramos?|kilos?|kgs?|kg)(?![a-z0-9])"), r"\1kg"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:gramos?|grs?|gr|g)(?![a-z0-9])"), r"\1g"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:gigabytes?|gb)(?![a-z0-9])"), r"\1gb"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:terabytes?|tb)(?![a-z0-9])"), r"\1tb"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:centimetros?|cms?|cm)(?![a-z0-9])"), r"\1cm"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:milimetros?|mms?|mm)(?![a-z0-9])"), r"\1mm"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:pulgadas?|pulg)(?![a-z0-9])"), r"\1pulg"),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:voltios?|volts?|v)(?![a-z0-9])"), r"\1v"),
]

_MODEL_PATTERN_HYPHEN_PREFIX = re.compile(
    r"(?<![A-Z0-9])([A-Z]{1,4}-[A-Z]{1,3}\d{2,6}[A-Z0-9]{0,6})(?![A-Z0-9])"
)
_MODEL_PATTERN_MAIN = re.compile(
    r"(?<![A-Z0-9])([A-Z]{1,6}-?\d{2,6}[A-Z0-9]{0,8})(?![A-Z0-9])"
)
_MODEL_PATTERN_DIGITS_FIRST = re.compile(
    r"(?<![A-Z0-9])(\d{2,4}[A-Z]{1,4}\d{1,4}[A-Z0-9]{0,6})(?![A-Z0-9])"
)

_SPEC_TOKEN_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:L|LT|LTS|ML|W|KW|V|HZ|KG|GR|G|GB|TB|MB|CM|MM|M|PULG|IN|OZ|LB|RPM|BTU|MAH|MP|PX|K|X)$"
)
_COMBO_TOKEN_RE = re.compile(r"^\d+(?:EN|X)\d+$")
_GEN_TOKEN_RE = re.compile(r"^GEN\d+$")
_GENERIC_TECH_LABELS = {
    "MP3",
    "MP4",
    "USB2",
    "USB3",
    "HDMI2",
    "WIFI6",
    "WIFI7",
    "DDR4",
    "DDR5",
    "WIN10",
    "WIN11",
    "IP67",
    "IP68",
    "BT5",
    "UV400",
    "SPF50",
    "FHD",
    "UHD",
    "4K",
    "5G",
    "3G",
    "4G",
}


def strip_accents(text: str) -> str:
    """Elimina tildes y diacríticos manteniendo los caracteres ASCII base."""
    normalized = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")


def normalize_price_value(raw: Any) -> Optional[float]:
    """Convierte cualquier representación de precio a float redondeado, o None si no existe."""
    if raw is None or isinstance(raw, bool):
        return None

    if isinstance(raw, list):
        for elem in raw:
            val = normalize_price_value(elem)
            if val is not None:
                return val
        return None

    if isinstance(raw, (int, float)):
        val = float(raw)
        if math.isnan(val) or math.isinf(val) or val < 0:
            return None
        return round(val, 2)

    if isinstance(raw, str):
        text = raw.strip()
        if not text or text.lower() in ("nan", "none", "null", "n/a", "-"):
            return None
        s = re.sub(r"[^\d.,]", "", text)
        if not s:
            return None

        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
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


def compute_mejor_precio(row: dict[str, Any]) -> Optional[float]:
    """Calcula el menor precio disponible entre Precio CMR y Precio Normal/Internet."""
    precio_cmr = normalize_price_value(row.get("Precio CMR"))
    precio_internet = normalize_price_value(row.get("Precio Internet"))
    precio_lista = normalize_price_value(row.get("Precio Lista"))
    precio_efectivo = normalize_price_value(row.get("Precio Efectivo"))

    precio_normal = precio_internet if precio_internet is not None else precio_lista

    candidates = [p for p in (precio_cmr, precio_normal, precio_lista) if p is not None]
    if not candidates and precio_efectivo is not None:
        candidates = [precio_efectivo]
    return min(candidates) if candidates else None


def normalize_brand(brand: Any) -> str:
    """Normaliza la marca para agrupaciones consistentes."""
    text = strip_accents(str(brand or "")).lower().strip()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text in _GENERIC_BRANDS:
        return ""
    return text


def _compile_stopwords(
    stopwords: Optional[Sequence[str]],
) -> tuple[list[str], set[str]]:
    raw_list = STOPWORDS_COMERCIALES if stopwords is None else stopwords
    phrases: list[str] = []
    singles: set[str] = set()
    for word in raw_list:
        cleaned = strip_accents(str(word or "")).lower().strip()
        cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            continue
        if " " in cleaned:
            phrases.append(cleaned)
        else:
            singles.add(cleaned)
    phrases.sort(key=len, reverse=True)
    return phrases, singles


def normalize_title_tokens(
    title: str, stopwords: Optional[Sequence[str]] = None
) -> list[str]:
    """Normaliza un título (minúsculas, sin tildes, unidades unificadas y sin stopwords)."""
    text = strip_accents(str(title or "")).lower()
    if not text:
        return []

    # Comas decimales entre dígitos y comillas de pulgadas
    text = re.sub(r"(\d+),(\d+)", r"\1.\2", text)
    text = re.sub(r'(\d+(?:\.\d+)?)\s*"', r"\1pulg ", text)

    # Estandarización de unidades (de sufijos largos a cortos)
    for pattern, repl in _UNIT_REPLACEMENTS:
        text = pattern.sub(repl, text)

    # Eliminar símbolos especiales conservando puntos decimales entre dígitos
    text = re.sub(r"[^a-z0-9.\s]", " ", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    phrases, single_stopwords = _compile_stopwords(stopwords)
    for phrase in phrases:
        text = re.sub(rf"\b{re.escape(phrase)}\b", " ", text)

    tokens = [tok for tok in text.split() if tok and tok not in single_stopwords]
    return tokens


def normalize_title(title: str, stopwords: Optional[Sequence[str]] = None) -> str:
    """Devuelve la firma normalizada de tokens ordenados para comparar similitud."""
    tokens = normalize_title_tokens(title, stopwords=stopwords)
    return " ".join(sorted(tokens))


def _is_valid_model_code(code: str) -> bool:
    if len(code) < 4:
        return False
    if code in _GENERIC_TECH_LABELS:
        return False
    if _SPEC_TOKEN_RE.fullmatch(code) or _COMBO_TOKEN_RE.fullmatch(code) or _GEN_TOKEN_RE.fullmatch(code):
        return False
    letters = sum(1 for ch in code if ch.isalpha())
    digits = sum(1 for ch in code if ch.isdigit())
    if letters < 1 or digits < 1:
        return False
    if re.fullmatch(r"[A-Z]+\d+", code) and len(code) < 5 and digits < 2:
        return False
    return True


def extract_model_code(title: str) -> Optional[str]:
    """Extrae el código alfanumérico de modelo más específico presente en el título."""
    upper = strip_accents(str(title or "")).upper()
    if not upper:
        return None

    candidates: list[str] = []
    for pattern in (
        _MODEL_PATTERN_HYPHEN_PREFIX,
        _MODEL_PATTERN_MAIN,
        _MODEL_PATTERN_DIGITS_FIRST,
    ):
        for match in pattern.finditer(upper):
            code = match.group(1).replace("-", "")
            if _is_valid_model_code(code) and code not in candidates:
                candidates.append(code)

    if not candidates:
        return None

    def _score(code: str) -> tuple[int, int, int]:
        letters = sum(1 for ch in code if ch.isalpha())
        digits = sum(1 for ch in code if ch.isdigit())
        rich = 1 if (letters >= 2 and digits >= 2) else 0
        return (rich, len(code), digits)

    return max(candidates, key=_score)


def _offer_rank_key(row: dict[str, Any]) -> tuple[Any, ...]:
    mejor = row.get("mejor_precio")
    cmr = normalize_price_value(row.get("Precio CMR"))
    internet = normalize_price_value(row.get("Precio Internet"))
    lista = normalize_price_value(row.get("Precio Lista"))
    normal = internet if internet is not None else lista

    return (
        mejor is None,
        mejor if mejor is not None else float("inf"),
        cmr is None,
        cmr if cmr is not None else float("inf"),
        normal is None,
        normal if normal is not None else float("inf"),
        row.get("Patrocinado") != "NO",
        row.get("Vendido por Falabella") != "SÍ",
    )


def clean_and_deduplicate(
    raw_products: list[dict[str, Any]],
    similarity_threshold: float = SIMILARITY_THRESHOLD,
    stopwords: Optional[Sequence[str]] = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """
    Normaliza precios, agrupa publicaciones duplicadas por marca+modelo o similitud >= 82%
    y conserva la oferta con menor mejor_precio (priorizando Precio CMR).
    """
    clusters: list[dict[str, Any]] = []
    merged_by_id = 0
    merged_by_model = 0
    merged_by_similarity = 0

    for original in raw_products:
        row = dict(original)
        for price_col in (
            "Precio CMR",
            "Precio Internet",
            "Precio Lista",
            "Precio Efectivo",
        ):
            row[price_col] = normalize_price_value(row.get(price_col))

        mejor_precio = compute_mejor_precio(row)
        row["mejor_precio"] = mejor_precio
        if row.get("Precio Efectivo") is None and mejor_precio is not None:
            row["Precio Efectivo"] = mejor_precio

        brand_norm = normalize_brand(row.get("Marca"))
        title_raw = str(row.get("Nombre") or "")
        tokens = normalize_title_tokens(title_raw, stopwords=stopwords)
        tokens_set = set(tokens)
        title_sig = " ".join(sorted(tokens))
        model_code = extract_model_code(title_raw)

        exact_ids = {
            str(val).strip()
            for val in (row.get("ID Producto"), row.get("SKU"))
            if val is not None and str(val).strip()
        }

        target_cluster: Optional[dict[str, Any]] = None

        # 1. Coincidencia exacta por ID Producto o SKU
        if exact_ids:
            for cluster in clusters:
                if exact_ids & cluster["ids"]:
                    target_cluster = cluster
                    merged_by_id += 1
                    break

        # 2. Coincidencia por Marca + Código de Modelo
        if target_cluster is None and model_code:
            for cluster in clusters:
                if brand_norm and (brand_norm, model_code) in cluster["models"]:
                    target_cluster = cluster
                    merged_by_model += 1
                    break
                if (
                    not brand_norm
                    and cluster["rep_brand"]
                    and model_code in cluster["model_codes"]
                    and cluster["rep_brand"] in tokens_set
                ):
                    target_cluster = cluster
                    merged_by_model += 1
                    break
                if (
                    brand_norm
                    and not cluster["rep_brand"]
                    and model_code in cluster["model_codes"]
                    and brand_norm in cluster["rep_tokens_set"]
                ):
                    target_cluster = cluster
                    merged_by_model += 1
                    break

        # 3. Coincidencia por similitud de título normalizado >= umbral (0.82)
        if target_cluster is None and title_sig:
            best_score = 0.0
            for cluster in clusters:
                rep_sig = cluster["rep_sig"]
                if not rep_sig:
                    continue

                # Evitar fusionar marcas explícitamente distintas
                if brand_norm and cluster["rep_brand"] and brand_norm != cluster["rep_brand"]:
                    continue

                # Evitar fusionar códigos de modelo distintos (ej. DX700 vs DX800)
                if model_code and cluster["rep_model"] and model_code != cluster["rep_model"]:
                    continue

                matcher = difflib.SequenceMatcher(None, title_sig, rep_sig)
                if matcher.quick_ratio() < similarity_threshold:
                    continue
                ratio = matcher.ratio()
                if ratio >= similarity_threshold and ratio > best_score:
                    best_score = ratio
                    target_cluster = cluster

            if target_cluster is not None:
                merged_by_similarity += 1

        if target_cluster is not None:
            target_cluster["rows"].append(row)
            target_cluster["ids"].update(exact_ids)
            if model_code:
                target_cluster["model_codes"].add(model_code)
                if brand_norm:
                    target_cluster["models"].add((brand_norm, model_code))
            if not target_cluster["rep_brand"] and brand_norm:
                target_cluster["rep_brand"] = brand_norm
            if not target_cluster["rep_model"] and model_code:
                target_cluster["rep_model"] = model_code
        else:
            clusters.append(
                {
                    "rows": [row],
                    "rep_brand": brand_norm,
                    "rep_model": model_code,
                    "rep_sig": title_sig,
                    "rep_tokens_set": tokens_set,
                    "ids": set(exact_ids),
                    "model_codes": {model_code} if model_code else set(),
                    "models": {(brand_norm, model_code)} if (brand_norm and model_code) else set(),
                }
            )

    clean_products: list[dict[str, Any]] = []
    for cluster in clusters:
        group_rows = cluster["rows"]
        winner = dict(min(group_rows, key=_offer_rank_key))
        winner["ofertas_agrupadas"] = len(group_rows)
        # Si otra publicación del grupo era orgánica, conservar estado orgánico
        if winner.get("Patrocinado") == "SÍ" and any(
            r.get("Patrocinado") == "NO" for r in group_rows
        ):
            winner["Patrocinado"] = "NO"
        clean_products.append(winner)

    raw_count = len(raw_products)
    clean_count = len(clean_products)
    stats = {
        "raw_count": raw_count,
        "clean_count": clean_count,
        "removed_duplicates": max(0, raw_count - clean_count),
        "merged_by_id": merged_by_id,
        "merged_by_model": merged_by_model,
        "merged_by_similarity": merged_by_similarity,
    }
    return (clean_products, stats)
