#!/usr/bin/env python3
"""Conservative, text-first ALDI leaflet extractor (MVP).

This first version deliberately produces reviewable candidates rather than
pretending every price/product association is certain. It uses PDF text blocks
and their coordinates; it does not call an AI service or OCR engine.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24.3
except ImportError:  # versiones antiguas
    import fitz

# Por defecto se procesan TODAS las páginas; usa --pages 5,8,10 o 3-9 para limitar.
DEFAULT_PAGES = "all"

# Explicit non-food terms/brands seen on mixed pages. This list is intentionally
# conservative and should be expanded only after checking the PDF.
NON_FOOD_HINTS = {
    "nivea", "papel de cocina", "mascarilla facial", "parche de ojos",
    "set de maquillaje", "l'oréal", "paw patrol", "cosmética", "sartén",
    "muñeca", "chaqueta", "juguete", "pijama", "calcetines",
    "cápsulas de café",  # keep coffee capsules out of nutrition MVP for now
}

FOOD_HINTS = {
    "queso", "sopa", "pollo", "cerdo", "vacuno", "pato", "pescado",
    "salmón", "atún", "bacalao", "cigalas", "vieira", "coquinas",
    "langostino", "gambón", "camarón", "nachos", "patatas", "burger",
    "minipan", "knoppers", "tortitas", "bombones", "congeladas",
    "mandarina", "zanahoria", "albóndigas", "chorizo", "vino", "embutidos",
    "calabacín", "champiñones", "tomate", "pimiento", "patata", "mix de verduras", "naranja",
    "manzana", "caqui", "granada", "pera", "mejillón", "codillo",
    "mayonesa", "refresco", "turrón", "panettone", "frutas deshidratadas",
    "marisco", "carne", "lomo", "redondo", "solomillo", "gildas",
    "foie", "patés", "quesos", "vino tinto", "vino blanco",
}
QUANTITY_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|g|gr|ml|cl|l|litros?)\b|"
    r"\b\d+\s*[x×]\s*\d+",
    re.IGNORECASE,
)
PRICE_RE = re.compile(r"(?<!\d)(\d{1,3}[.,]\d{2})(?!\d)")
DISCOUNT_RE = re.compile(r"-(\d{1,2})\s*%", re.IGNORECASE)
UNIT_PRICE_RE = re.compile(
    r"(\d+[.,]\d{2})\s*€?\s*/\s*(kg|g|l|ml|unidad|cápsula|par|metro)",
    re.IGNORECASE,
)
SECTION_ONLY = {
    "carnes", "pescados", "embutidos", "quesos semicurados",
    "fruta y verdura", "vinos",
}
# Cabecera de vigencia, p. ej. "lun. 30/11 – dom. 6/12" (vale para cualquier semana)
VIGENCIA_RE = re.compile(r"^(lun|mar|mi[eé]|jue|vie|s[aá]b|dom)\.?\s+\d{1,2}/\d{1,2}", re.IGNORECASE)
PROMO_RE = re.compile(
    r"2ª\s*UD\.?\s*AL\s*-?\s*50\s*%|"
    r"2ª\s*UD\.?\s*AL\s*-?\s*\d+\s*%|"
    r"\d+\s*[xX]\s*\d+\s*€|PACK\s+DE\s+\d+",
    re.IGNORECASE,
)


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def block_record(block: tuple) -> dict[str, Any]:
    x0, y0, x1, y1, text = block[:5]
    return {
        "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
        "text": "\n".join(clean_text(line) for line in text.splitlines() if clean_text(line)),
    }


def is_food_candidate(text: str) -> bool:
    low = clean_text(text).casefold().strip("® ")
    if low in SECTION_ONLY or VIGENCIA_RE.match(low):
        return False
    if any(term in low for term in NON_FOOD_HINTS):
        return False
    has_food_hint = any(term in low for term in FOOD_HINTS)
    has_quantity = bool(QUANTITY_RE.search(low))
    has_unit_price = bool(UNIT_PRICE_RE.search(low))
    return has_food_hint or (has_quantity and has_unit_price)


def page_category(page_text: str) -> str | None:
    low = page_text.casefold()
    for term, category in [
        ("fruta y verdura", "fruta_verdura"),
        ("carnes", "carne"),
        ("pescados", "pescado"),
        ("vinos", "bebidas"),
    ]:
        if term in low:
            return category
    return None


def price_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = []
    for item in blocks:
        text = item["text"]
        # Exclude percentages and €/kg strings from candidate retail prices.
        if "/" in text or "%" in text or "PVPR" in text.upper():
            continue
        vals = PRICE_RE.findall(text)
        if vals:
            found.append({**item, "prices": vals})
    return found


def distance_between(a: list[float], b: list[float]) -> float:
    ax = (a[0] + a[2]) / 2
    ay = (a[1] + a[3]) / 2
    bx = (b[0] + b[2]) / 2
    by = (b[1] + b[3]) / 2
    # Slightly favour same-column proximity; normalized page coordinates.
    return ((ax - bx) ** 2 + (1.35 * (ay - by)) ** 2) ** 0.5


def split_merged_product_blocks(block: dict[str, Any]) -> list[dict[str, Any]]:
    """Split a PDF text block when separate product cards were merged.

    PDF text extraction sometimes joins adjacent cards into one block. A new
    product-looking line starts a new candidate; descriptive continuation
    lines remain attached to the preceding product. Coordinates are retained
    as the source block bounds, so split candidates are still review-only.
    """
    lines = [clean_text(line) for line in block["text"].splitlines() if clean_text(line)]
    if len(lines) < 2:
        return [block]

    chunks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        low = line.casefold().lstrip("® ")
        starts_product = any(low.startswith(term) for term in FOOD_HINTS)
        # Do not split on a food word embedded in a description or on labels.
        if (starts_product and current and is_food_candidate(" ".join(current))
                and (PRICE_RE.search(" ".join(current)) or QUANTITY_RE.search(" ".join(current)))):
            chunks.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        chunks.append(current)

    if len(chunks) == 1:
        return [block]
    return [{**block, "text": " ".join(chunk)} for chunk in chunks]


def extract_page(page: fitz.Page, page_number: int) -> list[dict[str, Any]]:
    raw_blocks = [block_record(b) for b in page.get_text("blocks") if len(b) >= 5 and str(b[4]).strip()]
    raw_blocks = [piece for block in raw_blocks for piece in split_merged_product_blocks(block)]
    full_text = " ".join(b["text"] for b in raw_blocks)
    prices = price_blocks(raw_blocks)
    candidates = []

    for block in raw_blocks:
        text = block["text"]
        if not is_food_candidate(text):
            continue

        # A text block may contain its own price; otherwise list nearby price
        # blocks as candidates for human review, never silently assign one.
        # Separate shelf-price candidates from €/kg or €/l unit prices and
        # package quantities. This prevents 3.63 €/kg being mistaken for
        # the product price when the actual pack price is 1.09 €.
        retail_text = UNIT_PRICE_RE.sub(" ", text)
        retail_text = QUANTITY_RE.sub(" ", retail_text)
        retail_prices = PRICE_RE.findall(retail_text)
        embedded_prices = retail_prices
        nearby = sorted(
            (
                {
                    "text": p["text"],
                    "prices": p["prices"],
                    "bbox": p["bbox"],
                    "distance": round(distance_between(block["bbox"], p["bbox"]), 2),
                }
                for p in prices if p is not block
            ),
            key=lambda p: p["distance"],
        )[:4]

        discount = DISCOUNT_RE.findall(text)
        unit_price = UNIT_PRICE_RE.findall(text)
        promo = PROMO_RE.findall(text)
        quantity = QUANTITY_RE.findall(text)

        candidates.append({
            "name_or_description": text,
            "embedded_prices": embedded_prices,
            "retail_price_candidates": retail_prices,
            "nearby_price_candidates": nearby,
            "quantity_mentions": quantity,
            "unit_price_mentions": [
                {"value": value, "unit": unit}
                for value, unit in unit_price
            ],
            "discount_percent_mentions": [int(v) for v in discount],
            "promotion_mentions": promo,
            "bbox": block["bbox"],
            "source_page": page_number,
            "review_status": "needs_visual_validation",
        })

    return candidates


def parse_pages(spec: str, total: int) -> list[int]:
    """'all' | '5,8,10' | '3-9' | '1-4,12' -> lista de páginas (desde 1) dentro del rango del PDF."""
    spec = (spec or "all").strip().lower()
    if spec in ("all", "todas", ""):
        return list(range(1, total + 1))
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))
    return pages


def extract_pdf(pdf_path: Path, pages: list[int] | None = None) -> dict[str, Any]:
    doc = fitz.open(pdf_path)
    if pages is None:
        pages = parse_pages("all", len(doc))
    output = {
        "retailer": "ALDI",
        "source_file": pdf_path.name,
        "pages_requested": pages,
        "pages_processed": [],
        "ia_used": False,
        "ocr_used": False,
        "method": "PyMuPDF text blocks + coordinates",
        "products": [],
        "warnings": [
            "MVP conservador: los precios cercanos son candidatos, no asociaciones confirmadas.",
            "Revisar visualmente cada registro antes de importarlo a FitCart.",
        ],
    }
    for page_number in pages:
        if page_number < 1 or page_number > len(doc):
            output["warnings"].append(f"Página fuera de rango: {page_number}")
            continue
        page = doc[page_number - 1]
        candidates = extract_page(page, page_number)
        output["pages_processed"].append({
            "page": page_number,
            "candidate_count": len(candidates),
            "page_text_chars": len(page.get_text("text").strip()),
        })
        output["products"].extend(candidates)

    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", required=True, type=Path, help="Ruta al folleto PDF")
    parser.add_argument("--out", default=Path("aldi_candidates.json"), type=Path)
    parser.add_argument(
        "--pages", default=DEFAULT_PAGES,
        help="'all' (por defecto), lista '5,8,10' o rangos '3-9'; numeración desde 1",
    )
    args = parser.parse_args()
    with fitz.open(args.pdf) as _doc:
        pages = parse_pages(args.pages, len(_doc))
    result = extract_pdf(args.pdf, pages)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "result": "OK",
        "output": str(args.out),
        "pages_processed": result["pages_processed"],
        "candidate_products": len(result["products"]),
        "ia_used": False,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
