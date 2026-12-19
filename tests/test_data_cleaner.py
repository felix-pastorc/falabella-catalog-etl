"""Pruebas unitarias offline para el pipeline ETL en data_cleaner.py."""

from __future__ import annotations

import unittest

from data_cleaner import (
    SIMILARITY_THRESHOLD,
    clean_and_deduplicate,
    compute_mejor_precio,
    extract_model_code,
    normalize_price_value,
    normalize_title,
    normalize_title_tokens,
)


class TestNormalizePriceValue(unittest.TestCase):
    def test_integers_and_floats(self) -> None:
        self.assertEqual(normalize_price_value(1299), 1299.0)
        self.assertEqual(normalize_price_value(0), 0.0)
        self.assertEqual(normalize_price_value(1299.9), 1299.9)
        self.assertEqual(normalize_price_value(1299.996), 1300.0)

    def test_currency_and_separator_formats(self) -> None:
        self.assertEqual(normalize_price_value("S/ 1,299.90"), 1299.9)
        self.assertEqual(normalize_price_value("1.299,50"), 1299.5)
        self.assertEqual(normalize_price_value("2,499"), 2499.0)
        self.assertEqual(normalize_price_value("99,50"), 99.5)
        self.assertEqual(normalize_price_value("1.299.000"), 1299000.0)

    def test_list_returns_first_valid_price(self) -> None:
        self.assertEqual(normalize_price_value([None, "", "S/ 459.90"]), 459.9)
        self.assertIsNone(normalize_price_value([None, "N/A"]))

    def test_invalid_empty_none_nan_negative_and_bool(self) -> None:
        for raw in (
            None,
            "",
            "   ",
            "nan",
            "NaN",
            "none",
            "null",
            "N/A",
            "-",
            float("nan"),
            float("inf"),
            float("-inf"),
            -1,
            -19.9,
            True,
            False,
            {},
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_price_value(raw))


class TestComputeMejorPrecio(unittest.TestCase):
    def test_prefers_lowest_including_cmr(self) -> None:
        row = {
            "Precio CMR": "S/ 899.00",
            "Precio Internet": "S/ 999.00",
            "Precio Lista": "S/ 1,199.00",
            "Precio Efectivo": "S/ 950.00",
        }
        self.assertEqual(compute_mejor_precio(row), 899.0)

    def test_without_cmr_uses_internet_or_lista(self) -> None:
        row = {
            "Precio CMR": None,
            "Precio Internet": "S/ 1,049.90",
            "Precio Lista": "S/ 1,299.90",
            "Precio Efectivo": "S/ 1,100.00",
        }
        self.assertEqual(compute_mejor_precio(row), 1049.9)

        row_only_lista = {
            "Precio CMR": "",
            "Precio Internet": None,
            "Precio Lista": "1.299,50",
            "Precio Efectivo": "1500",
        }
        self.assertEqual(compute_mejor_precio(row_only_lista), 1299.5)

    def test_fallback_to_precio_efectivo(self) -> None:
        row = {
            "Precio CMR": None,
            "Precio Internet": "",
            "Precio Lista": "N/A",
            "Precio Efectivo": "S/ 749.50",
        }
        self.assertEqual(compute_mejor_precio(row), 749.5)

    def test_returns_none_when_no_price_available(self) -> None:
        self.assertIsNone(compute_mejor_precio({}))


class TestNormalizeTitleAndUnits(unittest.TestCase):
    def test_accents_inches_decimals_and_units(self) -> None:
        tokens = normalize_title_tokens(
            'Televisor Lámpara 55" 1,5 litros 1200 watts 2 kilogramos 32 pulgadas'
        )
        self.assertEqual(
            tokens,
            ["televisor", "lampara", "55pulg", "1.5l", "1200w", "2kg", "32pulg"],
        )

    def test_removes_commercial_stopwords_and_sorts_alphabetically(self) -> None:
        title_a = (
            "Oferta! Licuadora Eléctrica Plus 1,5 litros con Envío Gratis "
            "para Cocina Original"
        )
        title_b = "1.5L cocina electrica licuadora promo nueva"
        self.assertEqual(normalize_title(title_a), "1.5l cocina electrica licuadora")
        self.assertEqual(normalize_title(title_a), normalize_title(title_b))

    def test_empty_title(self) -> None:
        self.assertEqual(normalize_title_tokens(""), [])
        self.assertEqual(normalize_title(""), "")


class TestExtractModelCode(unittest.TestCase):
    def test_valid_model_codes_with_and_without_hyphen(self) -> None:
        cases = [
            ("Celular Samsung Galaxy SM-S928B 256GB 5G", "SMS928B"),
            ("Olla Arrocera Oster DX-700 1.8L", "DX700"),
            ("Smart TV Samsung 55Q60D 55\" 4K", "55Q60D"),
            ("Cafetera Oster BVST8970 1200W", "BVST8970"),
            ("Aspiradora Electrolux STK15 1200W", "STK15"),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(extract_model_code(title), expected)

    def test_rejects_spec_false_positives(self) -> None:
        false_positive_titles = [
            "Olla a Presión 5L",
            "Aspiradora de Mano 1200W",
            "Termo Acero Inoxidable 500ML",
            "Tablet Android 256GB",
            "Televisor LED 4K",
            "Smartphone Dual SIM 5G",
            "",
        ]
        for title in false_positive_titles:
            with self.subTest(title=title):
                self.assertIsNone(extract_model_code(title))


class TestCleanAndDeduplicate(unittest.TestCase):
    def test_merge_by_exact_id_or_sku(self) -> None:
        raw = [
            {
                "ID Producto": "1001",
                "SKU": "SKU-A",
                "Nombre": "Licuadora Clasica 1.5L",
                "Marca": "Oster",
                "Precio CMR": None,
                "Precio Internet": "S/ 299.90",
                "Precio Lista": "S/ 349.90",
                "Precio Efectivo": None,
                "Patrocinado": "NO",
                "Vendido por Falabella": "SÍ",
            },
            {
                "ID Producto": "1001",
                "SKU": "SKU-B",
                "Nombre": "Licuadora Clasica 1.5L Promo",
                "Marca": "Oster",
                "Precio CMR": "S/ 249.90",
                "Precio Internet": "S/ 289.90",
                "Precio Lista": "S/ 349.90",
                "Precio Efectivo": None,
                "Patrocinado": "SÍ",
                "Vendido por Falabella": "NO",
            },
        ]

        clean, stats = clean_and_deduplicate(raw)
        self.assertEqual(len(clean), 1)
        self.assertEqual(clean[0]["mejor_precio"], 249.9)
        self.assertEqual(clean[0]["Precio Efectivo"], 249.9)
        self.assertEqual(clean[0]["ofertas_agrupadas"], 2)
        self.assertEqual(clean[0]["Patrocinado"], "NO")
        self.assertEqual(stats["raw_count"], 2)
        self.assertEqual(stats["clean_count"], 1)
        self.assertEqual(stats["removed_duplicates"], 1)
        self.assertEqual(stats["merged_by_id"], 1)
        self.assertEqual(stats["merged_by_model"], 0)
        self.assertEqual(stats["merged_by_similarity"], 0)

    def test_merge_by_brand_and_model_code(self) -> None:
        raw = [
            {
                "ID Producto": "2001",
                "SKU": "SKU-2001",
                "Nombre": "Cafetera Express Oster BVST8970 Negra",
                "Marca": "Oster",
                "Precio CMR": "S/ 799.00",
                "Precio Internet": "S/ 899.00",
                "Precio Lista": "S/ 999.00",
                "Precio Efectivo": None,
                "Patrocinado": "SÍ",
                "Vendido por Falabella": "SÍ",
            },
            {
                "ID Producto": "2002",
                "SKU": "SKU-2002",
                "Nombre": "Maquina Espresso Profesional BVST8970 Acero Envio Gratis",
                "Marca": "Oster",
                "Precio CMR": "S/ 749.00",
                "Precio Internet": "S/ 849.00",
                "Precio Lista": "S/ 999.00",
                "Precio Efectivo": None,
                "Patrocinado": "SÍ",
                "Vendido por Falabella": "NO",
            },
            {
                "ID Producto": "2003",
                "SKU": "SKU-2003",
                "Nombre": "Cafetera Oster BVST8970 Oferta",
                "Marca": "",
                "Precio CMR": None,
                "Precio Internet": "S/ 820.00",
                "Precio Lista": "S/ 999.00",
                "Precio Efectivo": None,
                "Patrocinado": "NO",
                "Vendido por Falabella": "SÍ",
            },
        ]

        clean, stats = clean_and_deduplicate(raw)
        self.assertEqual(len(clean), 1)
        winner = clean[0]
        self.assertEqual(winner["ID Producto"], "2002")
        self.assertEqual(winner["mejor_precio"], 749.0)
        self.assertEqual(winner["ofertas_agrupadas"], 3)
        self.assertEqual(winner["Patrocinado"], "NO")
        self.assertEqual(stats["merged_by_model"], 2)
        self.assertEqual(stats["removed_duplicates"], 2)

    def test_merge_by_title_similarity(self) -> None:
        raw = [
            {
                "ID Producto": "3001",
                "SKU": "SKU-3001",
                "Nombre": "Aspiradora Inalambrica Ciclonica 1200 watts Negra",
                "Marca": "Imaco",
                "Precio CMR": None,
                "Precio Internet": "S/ 399.00",
                "Precio Lista": "S/ 499.00",
                "Precio Efectivo": None,
                "Patrocinado": "NO",
                "Vendido por Falabella": "SÍ",
            },
            {
                "ID Producto": "3002",
                "SKU": "SKU-3002",
                "Nombre": "Envio Gratis Aspiradora Negra Ciclonica Inalambrica 1200W Plus",
                "Marca": "Imaco",
                "Precio CMR": "S/ 359.00",
                "Precio Internet": "S/ 389.00",
                "Precio Lista": "S/ 499.00",
                "Precio Efectivo": None,
                "Patrocinado": "SÍ",
                "Vendido por Falabella": "NO",
            },
        ]

        clean, stats = clean_and_deduplicate(raw, similarity_threshold=SIMILARITY_THRESHOLD)
        self.assertEqual(len(clean), 1)
        self.assertEqual(clean[0]["ID Producto"], "3002")
        self.assertEqual(clean[0]["mejor_precio"], 359.0)
        self.assertEqual(clean[0]["ofertas_agrupadas"], 2)
        self.assertEqual(clean[0]["Patrocinado"], "NO")
        self.assertEqual(stats["merged_by_similarity"], 1)

    def test_does_not_merge_different_explicit_brands(self) -> None:
        raw = [
            {
                "ID Producto": "4001",
                "SKU": "SKU-4001",
                "Nombre": "Licuadora Clasica Vidrio 1.5L 600W",
                "Marca": "Oster",
                "Precio Internet": "S/ 299.00",
                "Patrocinado": "NO",
            },
            {
                "ID Producto": "4002",
                "SKU": "SKU-4002",
                "Nombre": "Licuadora Clasica Vidrio 1.5L 600W",
                "Marca": "Imaco",
                "Precio Internet": "S/ 199.00",
                "Patrocinado": "NO",
            },
        ]

        clean, stats = clean_and_deduplicate(raw)
        self.assertEqual(len(clean), 2)
        self.assertEqual(stats["removed_duplicates"], 0)
        self.assertEqual(stats["merged_by_similarity"], 0)
        self.assertTrue(all(item["ofertas_agrupadas"] == 1 for item in clean))

    def test_does_not_merge_different_explicit_model_codes(self) -> None:
        raw = [
            {
                "ID Producto": "5001",
                "SKU": "SKU-5001",
                "Nombre": "Licuadora Profesional Acero Inoxidable 1.5L DX700",
                "Marca": "Oster",
                "Precio Internet": "S/ 429.00",
                "Patrocinado": "NO",
            },
            {
                "ID Producto": "5002",
                "SKU": "SKU-5002",
                "Nombre": "Licuadora Profesional Acero Inoxidable 1.5L DX800",
                "Marca": "Oster",
                "Precio Internet": "S/ 459.00",
                "Patrocinado": "NO",
            },
        ]

        clean, stats = clean_and_deduplicate(raw)
        self.assertEqual(len(clean), 2)
        self.assertEqual(stats["removed_duplicates"], 0)
        self.assertEqual(stats["merged_by_model"], 0)
        self.assertEqual(stats["merged_by_similarity"], 0)

    def test_tie_break_prefers_cmr_and_organic_falabella_offer(self) -> None:
        raw = [
            {
                "ID Producto": "6001",
                "SKU": "SKU-6001",
                "Nombre": "Batidora de Mano 5 Velocidades 300W",
                "Marca": "Oster",
                "Precio CMR": None,
                "Precio Internet": "S/ 150.00",
                "Patrocinado": "SÍ",
                "Vendido por Falabella": "NO",
            },
            {
                "ID Producto": "6002",
                "SKU": "SKU-6002",
                "Nombre": "Batidora de Mano 5 Velocidades 300W",
                "Marca": "Oster",
                "Precio CMR": "S/ 150.00",
                "Precio Internet": "S/ 180.00",
                "Patrocinado": "NO",
                "Vendido por Falabella": "SÍ",
            },
        ]

        clean, stats = clean_and_deduplicate(raw)
        self.assertEqual(len(clean), 1)
        self.assertEqual(clean[0]["ID Producto"], "6002")
        self.assertEqual(clean[0]["ofertas_agrupadas"], 2)
        self.assertEqual(clean[0]["Patrocinado"], "NO")
        self.assertEqual(stats["merged_by_similarity"], 1)


if __name__ == "__main__":
    unittest.main()
