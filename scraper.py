#!/usr/bin/env python3
"""
FitCart España — Scraper Automático Multi-Folleto (DIA ES + Lidl ES + ALDI ES) v5.0
- Prioriza DIA ES y deduplica PDFs por huella MD5
- Extracción híbrida (texto nativo + OCR 210 DPI) cuando el PDF de DIA tiene precios en imagen
- Rescate robusto de JSON (soporta respuestas largas o truncadas de modelos razonadores)
- Guardado incremental tras cada folleto para no perder avances
"""

import asyncio
import hashlib
import io
import json
import os
import re
import sys
import time
from datetime import date, timedelta
from urllib.parse import parse_qs, urljoin, urlparse

import pymupdf
import pytesseract
from dotenv import load_dotenv

load_dotenv()  # carga .env local sin sobrescribir variables ya definidas
from curl_cffi import requests as cffi_requests

import llm
from PIL import Image

try:
    from playwright.async_api import async_playwright
    PLAYWRIGHT_DISPONIBLE = True
except Exception:
    PLAYWRIGHT_DISPONIBLE = False


# Configuración (sobrescribible con variables de entorno en GitHub Actions)
PAUSA_ENTRE_PAGINAS_SEG = float(os.environ.get("PAUSA_PAGINAS_SEG", "4.0"))
URL_TIENDA_DIA = os.environ.get(
    "URL_TIENDA_DIA",
    "https://www.dia.es/tiendas/buscador-folletos/madrid/madrid/28017/9870",
)
MAX_FOLLETOS_POR_SUPER = int(os.environ.get("MAX_FOLLETOS_POR_SUPER", "3"))
MAX_PAGINAS_POR_FOLLETO = int(os.environ.get("MAX_PAGINAS_POR_FOLLETO", "100"))
HOY_ISO = date.today().isoformat()

MESES_ES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12,
}
MAX_DIAS_FOLLETO = 45  # un folleto de súper no dura más; si el rango es mayor, el OCR/LLM leyó mal la fecha


def id_estable(supermercado: str, producto: str, unidad: str) -> str:
    """ID basado en el contenido (no en la posición), para que la cesta de los usuarios
    no apunte a otro producto cuando ofertas.json se regenera."""
    base = re.sub(r"[^a-z0-9]", "", f"{producto}{unidad}".lower())
    return f"ES_{supermercado}_{hashlib.md5(base.encode()).hexdigest()[:8]}"


def asignar_ids(ofertas: list) -> None:
    usados = {}
    for o in ofertas:
        base = id_estable(o["super"], o["producto"], o.get("unidad", ""))
        n = usados.get(base, 0)
        usados[base] = n + 1
        o["id"] = base if n == 0 else f"{base}_{n}"


def limpiar_precio(valor) -> float:
    if valor is None or valor == "":
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    txt = str(valor).replace(",", ".").strip()
    m_esp = re.match(r"^(\d{1,3})\s+(\d{2})$", txt)
    if m_esp:
        return float(f"{m_esp.group(1)}.{m_esp.group(2)}")
    match = re.search(r"\d+(?:\.\d+)?", txt)
    return float(match.group(0)) if match else 0.0


def limpiar_entero(valor):
    if valor is None or valor == "":
        return None
    if isinstance(valor, (int, float)):
        return int(round(abs(valor)))
    m = re.search(r"\d+", str(valor))
    return int(m.group(0)) if m else None


def normalizar_tag(tag_raw: str, nombre_prod: str = "") -> str:
    t = (str(tag_raw) + " " + str(nombre_prod)).lower()
    if any(
        x in t
        for x in [
            "prot", "carn", "pesc", "pollo", "pavo", "terner", "cerdo", "marisc",
            "huevo", "atun", "atún", "jamon", "jamón", "lomo", "embut", "mejill",
            "chipir", "salm", "boquer", "anchoa", "merluz", "bacalao", "gamba",
            "langost", "vieira", "fuet", "chorizo", "sardina", "solomillo", "pechuga",
            "hamburgues", "filete", "dorada", "lubina", "pulpo", "calamar", "tofu",
            "albóndig", "albondig", "croqueta", "san jacobo", "nugget", "mortadela",
            "salchich", "bacon", "beicon", "panceta", "costilla", "chuleta", "entrecot",
        ]
    ):
        return "proteina"
    if any(
        x in t
        for x in [
            "carb", "past", "arroz", "pan", "patat", "cereal", "avena", "harin",
            "legumb", "lentej", "garbanz", "alubia", "nacho", "macarr", "espaguet",
            "tostada", "galleta", "tortita", "quinoa", "cuscus", "cuscús", "gnocchi",
            "pizza", "empanada", "magdalena", "bizcocho", "cruasán", "croissant",
        ]
    ):
        return "carbo"
    if any(
        x in t
        for x in [
            "verd", "frut", "hort", "ensal", "tomat", "kiwi", "calabaz", "crema",
            "manzan", "platan", "plátan", "ceboll", "pimiento", "brocoli", "brócoli",
            "espinac", "lechug", "aguacat", "naranj", "fresa", "pepino", "zanahor",
            "calabac", "berenjen", "champi", "seta", "uva", "pera", "mandarin", "limon",
            "melocot", "sandía", "sandia", "melón", "melon", "piña", "alcachof", "espárrag",
        ]
    ):
        return "verdura"
    if any(
        x in t
        for x in [
            "lact", "queso", "lech", "yogur", "mantequ", "kefir", "kéfir",
            "reques", "cuajada", "bebida de", "almendra", "soja", "skyr", "mozzarella",
            "nata", "batido", "flan", "natilla", "petit", "quesito", "burrata",
        ]
    ):
        return "lacteo"
    return "otro"

def parsear_rango_validez(validez_str: str, ref_hoy: date | None = None) -> tuple[str | None, str | None, str]:
    """
    Extrae (fecha_inicio_iso, fecha_fin_iso, estadoVigencia) desde textos como:
    - 'Del 2026-11-30 al 2026-12-06' (Lidl)
    - 'DEL 25/11 AL 01/12' o 'Desde el lunes 30/11 hasta el 6/12' (DIA / Lidl)
    estadoVigencia: 'activa' | 'proxima' | 'vencida'
    """
    hoy = ref_hoy or date.today()
    txt = str(validez_str or "").strip()

    isos = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", txt)
    if len(isos) >= 2:
        try:
            d_ini = date.fromisoformat(isos[0])
            d_fin = date.fromisoformat(isos[1])
            estado = "proxima" if d_ini > hoy else ("vencida" if d_fin < hoy else "activa")
            return d_ini.isoformat(), d_fin.isoformat(), estado
        except Exception:
            pass

    # "Del 25 nov al 1 dic" (formato habitual de DIA)
    con_mes = re.findall(r"\b(\d{1,2})\s*(?:de\s+)?(ene|feb|mar|abr|may|jun|jul|ago|sep|set|oct|nov|dic)[a-z]*", txt.lower())
    if len(con_mes) >= 2:
        try:
            d1, m1 = int(con_mes[0][0]), MESES_ES[con_mes[0][1]]
            d2, m2 = int(con_mes[1][0]), MESES_ES[con_mes[1][1]]
            anio_ini = hoy.year - 1 if (hoy.month == 1 and m1 == 12) else hoy.year
            anio_fin = anio_ini + 1 if m2 < m1 else anio_ini
            d_ini, d_fin = date(anio_ini, m1, d1), date(anio_fin, m2, d2)
            if (d_fin - d_ini).days <= MAX_DIAS_FOLLETO:
                estado = "proxima" if d_ini > hoy else ("vencida" if d_fin < hoy else "activa")
                return d_ini.isoformat(), d_fin.isoformat(), estado
        except Exception:
            pass

    pares = re.findall(r"\b(\d{1,2})[./](\d{1,2})(?:[./](20\d{2}|\d{2}))?\b", txt)
    if len(pares) >= 2:
        try:
            d1, m1, y1 = int(pares[0][0]), int(pares[0][1]), pares[0][2]
            d2, m2, y2 = int(pares[1][0]), int(pares[1][1]), pares[1][2]

            anio_ini = int(y1) + (2000 if y1 and len(y1) == 2 else 0) if y1 else hoy.year
            if not y1:
                if hoy.month == 1 and m1 == 12:
                    anio_ini = hoy.year - 1
                elif hoy.month == 12 and m1 == 1:
                    anio_ini = hoy.year + 1

            anio_fin = int(y2) + (2000 if y2 and len(y2) == 2 else 0) if y2 else anio_ini
            if not y2 and m2 < m1:
                anio_fin = anio_ini + 1

            d_ini = date(anio_ini, m1, d1)
            d_fin = date(anio_fin, m2, d2)
            if (d_fin - d_ini).days > MAX_DIAS_FOLLETO:
                # p. ej. "Del 25/1 al 01/12": lectura errónea, no devolvemos fechas dudosas
                return None, None, "activa"
            estado = "proxima" if d_ini > hoy else ("vencida" if d_fin < hoy else "activa")
            return d_ini.isoformat(), d_fin.isoformat(), estado
        except Exception:
            pass

    return None, None, "activa"
    
def contar_precios_en_texto(txt: str) -> int:
    # Descarta fechas (dd.mm o dd/mm/yyyy) para no confundirlas con precios tipo 30.11 €
    sin_fechas = re.sub(r"\b(?:0?[1-9]|[12]\d|3[01])[./](?:0?[1-9]|1[0-2])(?:[./]\d{2,4})?\b", " ", txt)
    return len(re.findall(r"(?:\d+[.,]\d{2}\s*€?|\b\d{1,2}\s*€|\b\d{1,2}\s+\d{2}\b)", sin_fechas))


def extraer_texto_pagina(page: pymupdf.Page) -> tuple[str, str]:
    """
    Extrae texto híbrido de una página PDF.
    En folletos de DIA muchas páginas tienen >250 chars de textos legales/condiciones
    en capa nativa mientras los precios y productos van en imagen/curvas.
    Por eso, si el texto nativo tiene pocos precios (< 3), ejecutamos también OCR.
    """
    texto_nativo = page.get_text("text").strip()
    precios_nativos = contar_precios_en_texto(texto_nativo)

    if len(texto_nativo) > 250 and precios_nativos >= 3:
        return texto_nativo, "nativo"

    pix = page.get_pixmap(dpi=210)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    txt_ocr = ""
    for psm in ("--psm 11", "--psm 3"):
        try:
            candidato = pytesseract.image_to_string(img, lang="spa", config=psm, timeout=25).strip()
            if contar_precios_en_texto(candidato) > contar_precios_en_texto(txt_ocr) or len(candidato) > len(txt_ocr) + 120:
                txt_ocr = candidato
            if contar_precios_en_texto(txt_ocr) >= 4:
                break
        except RuntimeError:
            continue

    if texto_nativo and txt_ocr:
        return f"{texto_nativo}\n--- OCR ---\n{txt_ocr}", "nativo+ocr"
    return (txt_ocr or texto_nativo), ("ocr" if txt_ocr else "nativo")


def pagina_parece_alimentacion(txt: str) -> bool:
    """Filtra páginas sin precios o puramente de bazar/herramientas antes de gastar cuota de IA."""
    if len(txt.strip()) < 35:
        return False
    if contar_precios_en_texto(txt) == 0:
        return False
    low = txt.lower()
    palabras_bazar = [
        "parkside", "esmara", "livergy", "silvercrest", "crivit", "taladro",
        "sudadera", "pantalón", "zapatillas", "colchón", "aspirador", "juguete",
        "destornillador", "bricolaje", "ropa interior", "calcetines",
        "ambiano", "gardenline", "easy home", "bauhn", "tarrington", "work pro", "crane", "lily & dan",
    ]
    palabras_comida = [
        "€/kg", "/kg", "/l", "g ", "gr", "ml", "pollo", "pavo", "queso", "leche",
        "yogur", "pan", "tomate", "aceite", "atún", "atun", "jamón", "jamon",
        "fruta", "verdura", "pescado", "carne", "arroz", "pasta", "café", "cafe",
        "agua", "cerveza", "vino", "galleta", "chocolate", "huevo", "patata",
        "salmón", "salmon", "merluza", "lomo", "filete", "fresco", "congelado",
        "unidad", "pack", "2ª unidad", "descuento", "ahorra", "club dia", "dia",
        "charcuter", "carnicer", "pescader", "fruter", "panader", "lácteo", "lacteo",
    ]
    hits_bazar = sum(1 for w in palabras_bazar if w in low)
    hits_comida = sum(1 for w in palabras_comida if w in low)
    if hits_bazar >= 2 and hits_comida == 0:
        return False
    return True


def extraer_gramos_envase(nombre: str) -> float | None:
    txt = nombre.lower()
    m_multi = re.search(r"(\d+)\s*[x×]\s*(\d+(?:[.,]\d+)?)\s*(g|gr|ml|cl|kg|l)\b", txt)
    if m_multi:
        cant = int(m_multi.group(1))
        val = float(m_multi.group(2).replace(",", "."))
        u = m_multi.group(3)
        factor = 1000.0 if u in ("kg", "l") else (10.0 if u == "cl" else 1.0)
        total_g = cant * val * factor
        if 15 <= total_g <= 10000:
            return total_g

    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(g|gr|ml|cl|kg|l)\b", txt)
    if m:
        val = float(m.group(1).replace(",", "."))
        u = m.group(2)
        factor = 1000.0 if u in ("kg", "l") else (10.0 if u == "cl" else 1.0)
        total_g = val * factor
        if 15 <= total_g <= 10000:
            return total_g
    return None


def validar_y_calcular_descuento(
    nombre: str,
    precio_raw,
    precio_socio_raw,
    precio_anterior_raw,
    precio_kg_raw,
    dto_explicito_raw,
    unidad: str,
):
    p_base = limpiar_precio(precio_raw)
    p_socio = limpiar_precio(precio_socio_raw)
    p_ant = limpiar_precio(precio_anterior_raw)
    p_kg = limpiar_precio(precio_kg_raw)
    dto_exp = limpiar_entero(dto_explicito_raw)

    if dto_exp is not None and not (3 <= dto_exp <= 70):
        dto_exp = None

    if p_base > 120:
        p_base = round(p_base / 100, 2)
    if p_socio > 120:
        p_socio = round(p_socio / 100, 2)
    if p_ant > 120:
        p_ant = round(p_ant / 100, 2)
    if p_kg > 120:
        p_kg = round(p_kg / 100, 2)

    candidatos_validos = [x for x in [p_socio, p_base] if x > 0]
    if not candidatos_validos:
        return 0.0, 0.0, (round(p_kg, 2) if p_kg > 0 else None), 0, 0.0

    p_final = min(candidatos_validos)
    p_ref = p_ant if p_ant > p_final else (max(candidatos_validos) if len(candidatos_validos) > 1 else p_final)

    gramos = extraer_gramos_envase(nombre)
    es_por_peso = unidad.lower() in ("kg", "l", "litro")

    if gramos and not es_por_peso and not (900 <= gramos <= 1100):
        factor_kg = gramos / 1000.0

        # Caso 1 (Lidl Butifarra 700g): p_final tomó el valor de €/kg (p_kg) en vez del precio del envase
        if p_kg > 0 and abs(p_final - p_kg) <= max(0.08, 0.03 * p_kg):
            p_final = round(p_kg * factor_kg, 2)
            if p_ref > p_final:
                p_ref = round(p_ref * factor_kg, 2)

        # Caso 2 (DIA Gambas 350g): p_final y p_kg vinieron intercambiados
        elif p_kg > 0 and abs((p_kg / factor_kg) - p_final) / max(p_final, 0.01) <= 0.12:
            p_final, p_kg = round(p_kg, 2), round(p_final, 2)
            if p_ref <= p_final:
                p_ref = p_final

        # Caso 3: p_ref confundió el €/kg con precioAnterior tachado
        if p_kg > 0 and p_ref > p_final and abs(p_ref - p_kg) / max(p_kg, 0.01) <= 0.08:
            p_ref = p_final

        precio_kg_calc = round(p_final / factor_kg, 2)
        if p_ref > p_final and abs(p_ref - precio_kg_calc) / max(precio_kg_calc, 0.01) <= 0.12:
            if p_kg <= 0:
                p_kg = precio_kg_calc
            p_ref = p_final

        # Normalizar precioPorKg si falta o si el OCR lo leyó mal (ej. 1654 -> 16.54)
        if p_kg <= 0 or abs(p_kg - precio_kg_calc) / max(precio_kg_calc, 0.01) > 0.25:
            p_kg = precio_kg_calc

    if p_ref > p_final:
        dto_calc = int(round(((p_ref - p_final) / p_ref) * 100))
        if dto_calc >= 65:
            if dto_exp and abs(dto_calc - dto_exp) <= 5:
                pass
            else:
                if p_kg <= 0 and p_ref >= p_final * 2.5:
                    p_kg = round(p_ref, 2)
                p_ref = p_final

    if p_ref <= p_final and dto_exp:
        p_ref = round(p_final / (1.0 - dto_exp / 100.0), 2)

    p_ref = round(max(p_ref, p_final), 2)
    p_final = round(p_final, 2)
    dto_final = int(round(((p_ref - p_final) / p_ref) * 100)) if p_ref > p_final else 0
    if dto_final >= 75 and not (dto_exp and dto_exp >= 75):
        p_ref = p_final
        dto_final = 0

    ahorro = round(max(0.0, p_ref - p_final), 2)
    return p_ref, p_final, (round(p_kg, 2) if p_kg > 0 else None), dto_final, ahorro


def extraer_json_robusto(texto: str) -> dict:
    if not texto:
        return {"ofertas": []}
    limpio = re.sub(r"<think>.*?</think>", "", texto, flags=re.DOTALL).strip()
    decoder = json.JSONDecoder()

    # 1. Intento directo del objeto JSON completo
    for idx in range(len(limpio)):
        if limpio[idx] == "{":
            try:
                obj, _ = decoder.raw_decode(limpio[idx:])
                if isinstance(obj, dict) and isinstance(obj.get("ofertas"), list):
                    return obj
            except Exception:
                continue

    # 2. Rescate item por item si el JSON se truncó antes de cerrar el array
    m_arr = re.search(r'"ofertas"\s*:\s*\[', limpio)
    if m_arr:
        pos = m_arr.end()
        rescatadas = []
        while pos < len(limpio):
            brace = limpio.find("{", pos)
            if brace == -1:
                break
            try:
                item, end_pos = decoder.raw_decode(limpio[brace:])
                if isinstance(item, dict) and "producto" in item:
                    rescatadas.append(item)
                pos = brace + end_pos
            except Exception:
                break
        if rescatadas:
            return {"ofertas": rescatadas}

    return {"ofertas": []}


def ordenar_ofertas(ofertas: list) -> list:
    return sorted(
        ofertas,
        key=lambda x: (x.get("descuentoPct", 0), x.get("ahorro", 0.0), -x.get("precioSocio", 0.0)),
        reverse=True,
    )


def deduplicar_ofertas(ofertas: list) -> list:
    mapa = {}
    for o in ofertas:
        sup = str(o.get("super", "")).strip().lower()
        prod_clean = re.sub(r"[^a-z0-9]", "", str(o.get("producto", "")).lower())
        unidad_clean = re.sub(r"[^a-z0-9]", "", str(o.get("unidad", "")).lower())
        clave = f"{sup}::{prod_clean}::{unidad_clean}"
        if prod_clean:
            if clave not in mapa:
                mapa[clave] = o
            else:
                prev = mapa[clave]
                if (o["precioSocio"] < prev["precioSocio"]) or (
                    o["precioSocio"] == prev["precioSocio"] and o["descuentoPct"] > prev["descuentoPct"]
                ):
                    mapa[clave] = o
    return ordenar_ofertas(list(mapa.values()))


# --- Capa de IA (ver llm.py) y caché ---------------------------------------------------------
_CADENA: "llm.Cadena | None" = None
_CACHE = llm.CacheLLM(ruta=os.environ.get("CACHE_LLM_RUTA", "cache_llm.json"), activa=os.environ.get("CACHE_LLM", "1") != "0")


def obtener_cadena() -> "llm.Cadena":
    global _CADENA
    if _CADENA is None:
        _CADENA = llm.crear_cadena_desde_entorno(lambda m: print(m, flush=True))
    return _CADENA


def extraer_paginas_pdf(doc: pymupdf.Document, max_paginas: int = MAX_PAGINAS_POR_FOLLETO):
    """Devuelve (paginas_validas, saltadas, total) donde cada página es (num, texto, fuente)."""
    total = min(max_paginas, len(doc))
    paginas, saltadas = [], 0
    for i in range(total):
        txt, fuente = extraer_texto_pagina(doc[i])
        if not pagina_parece_alimentacion(txt):
            saltadas += 1
            continue
        paginas.append((i + 1, txt[:6000], fuente))
    return paginas, saltadas, total


def procesar_pdf_con_ia(
    doc: pymupdf.Document,
    supermercado: str,
    folleto_nombre: str = "Folleto semanal",
    validez_defecto: str = "Consulta vigencia en folleto",
    max_paginas: int = MAX_PAGINAS_POR_FOLLETO,
) -> list:
    print(f"[{supermercado}] '{folleto_nombre}' ({len(doc)} págs) -> analizando hasta {min(max_paginas, len(doc))} págs...", flush=True)
    paginas, saltadas, total = extraer_paginas_pdf(doc, max_paginas)
    return procesar_paginas_con_ia(paginas, saltadas, total, supermercado, folleto_nombre, validez_defecto)


def procesar_paginas_con_ia(
    paginas_validas: list,
    saltadas: int,
    total_pags: int,
    supermercado: str,
    folleto_nombre: str = "Folleto semanal",
    validez_defecto: str = "Consulta vigencia en folleto",
) -> list:
    """Núcleo común: recibe páginas ya extraídas (de PDF o de web) y las estructura con IA."""
    cadena = obtener_cadena()
    if not cadena.activa:
        print("   ⛔ No hay ningún proveedor de IA disponible (revisa GEMINI_API_KEY / GROQ_API_KEY).", flush=True)
        return []
    print(f"   🤖 Cadena de IA: {cadena.descripcion()}", flush=True)

    nombre_socio = {"Lidl": "Lidl Plus", "DIA": "Club DIA"}.get(supermercado, "precio normal (sin club)")
    resultados = []

    print(f"   📄 Páginas con productos/precios detectadas: {len(paginas_validas)}/{total_pags} ({saltadas} saltadas).", flush=True)

    for idx_lote in range(0, len(paginas_validas), 2):
        if not cadena.activa:
            print("   ⛔ Ningún proveedor de IA con cuota disponible. Deteniendo este folleto.", flush=True)
            break

        lote = paginas_validas[idx_lote : idx_lote + 2]
        etiqueta_pags = "+".join(f"{p[0]}({p[2]})" for p in lote)
        pag_ref = lote[0][0]
        bloque_texto = "\n\n".join(f"--- PÁG {num} ---\n{t}" for num, t, _ in lote)

        prompt = f"""Extrae TODOS los ALIMENTOS y bebidas de {supermercado} España ("{folleto_nombre}").
Prioridad crítica: NO omitas alimentos sólidos (carnes, pescados, mariscos, frutas, verduras, lácteos, quesos, yogures, huevos, panadería, pastas, arroces, legumbres, conservas, aceites, embutidos, congelados).
Reglas ESTRICTAS de precios:
- En Lidl: líneas como "6,41 €/kg / 5,13 €/kg" son SIEMPRE precioPorKg (5.13), NUNCA el precio del envase. El precio del envase es el número grande en amarillo (ej. 3.59 y 4.49 tachado para 700 g). Si solo ves €/kg y el peso (ej. 700 g), calcula precioSocio = precioPorKg * 0.700.
- En DIA: dentro del recuadro rojo, el número grande (ej. "5 79" -> 5.79) es el precio del envase y el pequeño de al lado (ej. "16,54 €/kg") es precioPorKg.
- En ALDI no hay club: precioSocio = precio. Las líneas tipo "(1 kg = 5,49 €)" o "1 l = 1,20 €" son precioPorKg. Si un producto indica fecha propia (ej. "desde el miércoles 2/12"), pon validez "Del AAAA-MM-DD al AAAA-MM-DD" con ese inicio y el fin de la semana; si no, deja la validez por defecto.
- NO confundas €/kg o €/l con precioAnterior.
- precio: precio normal del envase. precioSocio: precio rebajado o {nombre_socio} (si no hay, igual a precio).
- precioAnterior: solo si está tachado del mismo envase; si no, null.
- precioPorKg: número €/kg o €/l si sale; si no, null. descuentoExplicito: % entero si sale (2ª ud 50% -> 25); si no, null.
- Punto decimal (2.49). Ignora SOLO bazar/hogar/limpieza/droguería/ropa/mascotas.
- tag: "proteina"|"carbo"|"verdura"|"lacteo"|"otro".
JSON exacto:
{{"ofertas":[{{"producto":"Nombre marca peso","precio":4.49,"precioSocio":3.59,"precioAnterior":4.49,"precioPorKg":5.13,"descuentoExplicito":20,"unidad":"ud","tag":"proteina","validez":"{validez_defecto}"}}]}}

{bloque_texto}"""
        clave = llm.CacheLLM.clave(prompt)
        en_cache = _CACHE.obtener(clave)
        if en_cache:
            res, modelo_cache = en_cache
            modelo_usado = f"{modelo_cache} (caché)"
            print(f"   [{supermercado} | {folleto_nombre[:18]}] Pág {etiqueta_pags}/{total_pags} -> caché", flush=True)
        else:
            print(f"   [{supermercado} | {folleto_nombre[:18]}] Pág {etiqueta_pags}/{total_pags}...", flush=True)
            try:
                res, modelo_usado = cadena.generar(prompt)
            except llm.SinProveedores:
                print("   ⛔ Sin proveedores de IA con cuota. Deteniendo este folleto.", flush=True)
                break
            _CACHE.guardar_entrada(clave, res, modelo_usado)

        datos = extraer_json_robusto(res)
        items_crudos = datos.get("ofertas", [])
        validos_lote = 0

        for item in items_crudos:
            nombre = str(item.get("producto", "")).strip()
            if not nombre:
                continue
            unidad = str(item.get("unidad") or "ud").strip()
            p_norm, p_oferta, p_kg, dto, ahorro = validar_y_calcular_descuento(
                nombre=nombre,
                precio_raw=item.get("precio"),
                precio_socio_raw=item.get("precioSocio"),
                precio_anterior_raw=item.get("precioAnterior"),
                precio_kg_raw=item.get("precioPorKg"),
                dto_explicito_raw=item.get("descuentoExplicito"),
                unidad=unidad,
            )
            if not (0 < p_oferta < 250):
                continue

            validez_txt = str(item.get("validez") or validez_defecto).strip()
            f_ini_iso, f_fin_iso, estado_vig = parsear_rango_validez(validez_txt)
            if estado_vig == "vencida":
                continue

            validos_lote += 1

            resultados.append(
                {
                    "id": "",
                    "region": "ES",
                    "super": supermercado,
                    "supermercado": supermercado,
                    "producto": nombre,
                    "precio": p_norm,
                    "precioSocio": p_oferta,
                    "precioAnterior": p_norm if dto > 0 else None,
                    "precioPorKg": p_kg,
                    "descuentoPct": dto,
                    "ahorro": ahorro,
                    "unidad": unidad,
                    "tag": normalizar_tag(item.get("tag", "otro"), nombre),
                    "folleto": folleto_nombre,
                    "validez": validez_txt,
                    "fechaInicio": f_ini_iso,
                    "fechaFin": f_fin_iso,
                    "estadoVigencia": estado_vig,
                    "pagina": pag_ref,
                    "modelo": modelo_usado or None,
                    "actualizado": HOY_ISO,
                }
            )

        print(f"      -> Respuesta: {len(res)} chars | extraídas: {validos_lote}/{len(items_crudos)}", flush=True)

        if idx_lote + 2 < len(paginas_validas) and PAUSA_ENTRE_PAGINAS_SEG > 0:
            time.sleep(PAUSA_ENTRE_PAGINAS_SEG)

    print(f"   [{supermercado}] '{folleto_nombre}': {len(resultados)} ofertas extraídas ({saltadas} págs saltadas).", flush=True)
    return deduplicar_ofertas(resultados)


def deduplicar_pdfs(folletos: list) -> list:
    vistos_md5 = set()
    unicos = []
    for titulo, validez, pdf_bytes in folletos:
        h = hashlib.md5(pdf_bytes).hexdigest()
        if h not in vistos_md5:
            vistos_md5.add(h)
            unicos.append((titulo, validez, pdf_bytes))
    return unicos


def fecha_en_rango(f_ini_str: str, f_fin_str: str) -> bool:
    hoy = date.today()
    try:
        fin = date.fromisoformat(f_fin_str[:10]) if f_fin_str else hoy + timedelta(days=7)
        return fin >= hoy
    except Exception:
        return True


def obtener_folletos_lidl_es() -> list:
    session = cffi_requests.Session(impersonate="chrome124")
    urls_overview = [
        "https://endpoints.leaflets.schwarz/v4/overview?client_locale=lidl/es-ES",
        "https://endpoints.leaflets.schwarz/v4/overview?client_locale=lidl/es-ES&region_id=0",
    ]
    data = None
    for url_ov in urls_overview:
        try:
            print(f"[Lidl] Consultando API Schwarz: {url_ov}", flush=True)
            resp = session.get(url_ov, timeout=25)
            if resp.status_code == 200:
                data = resp.json()
                break
        except Exception as e:
            print(f"   [Lidl] Reintento overview: {e}", flush=True)

    if not data:
        print("⚠️ [Lidl] No se pudo obtener el listado de folletos.", flush=True)
        return []

    flyers = []

    def buscar_flyers(obj):
        if isinstance(obj, dict):
            if ("flyerJson" in obj or "flyerIdentifier" in obj or "slug" in obj) and ("title" in obj or "name" in obj):
                flyers.append(obj)
            for v in obj.values():
                buscar_flyers(v)
        elif isinstance(obj, list):
            for it in obj:
                buscar_flyers(it)

    buscar_flyers(data)
    evitar = ["bazar", "moda", "hogar", "jardín", "jardin", "parkside", "crivit", "juguete", "bricolaje", "textil", "esmara", "viajes", "flores"]

    vistos = set()
    titulos_vistos = set()
    pdfs_vistos = set()
    folletos_descargados = []

    for f in flyers:
        titulo = str(f.get("title") or f.get("name") or "Folleto Lidl").strip()
        if any(e in titulo.lower() for e in evitar):
            continue
        if titulo.lower() in titulos_vistos:
            continue

        slug = f.get("flyerIdentifier") or f.get("slug")
        if not slug and f.get("flyerJson"):
            qs = parse_qs(urlparse(f["flyerJson"]).query)
            slug = qs.get("flyer_identifier", [None])[0]
        if not slug or slug in vistos:
            continue
        vistos.add(slug)

        try:
            url_flyer = f.get("flyerJson") or f"https://endpoints.leaflets.schwarz/v4/flyer?flyer_identifier={slug}&region_id=0&region_code=0"
            detalle = session.get(url_flyer, timeout=20).json()
            flyer_obj = detalle.get("flyer", detalle)
            f_ini = str(flyer_obj.get("startDate") or flyer_obj.get("validFrom") or f.get("startDate") or "")[:10]
            f_fin = str(flyer_obj.get("endDate") or flyer_obj.get("validTo") or f.get("endDate") or "")[:10]

            if not fecha_en_rango(f_ini, f_fin):
                continue

            pdf_url = flyer_obj.get("pdfUrl") or flyer_obj.get("hiResPdfUrl")
            if not pdf_url or pdf_url in pdfs_vistos:
                continue
            pdfs_vistos.add(pdf_url)
            titulos_vistos.add(titulo.lower())

            validez = f"Del {f_ini} al {f_fin}" if (f_ini and f_fin) else "Folleto activo Lidl"
            print(f"[Lidl] Descargando: '{titulo}' ({validez})...", flush=True)
            pdf_bytes = session.get(pdf_url, timeout=60).content
            if pdf_bytes[:4] == b"%PDF":
                folletos_descargados.append((titulo, validez, pdf_bytes))
            if len(folletos_descargados) >= MAX_FOLLETOS_POR_SUPER:
                break
        except Exception as e:
            print(f"   [Lidl] Aviso en folleto {slug}: {e}", flush=True)

    return folletos_descargados


def obtener_folletos_dia_http(url_tienda: str) -> list:
    session = cffi_requests.Session(impersonate="chrome124")
    urls_a_probar = [
        url_tienda,
        "https://www.dia.es/tiendas/buscador-folletos/madrid/madrid/28008/18161",
        url_tienda.replace("www.dia.es/tiendas/", "tutienda.dia.es/"),
        "https://www.dia.es/folleto",
    ]
    pdfs_vistos = set()
    folletos = []

    for u in urls_a_probar:
        try:
            print(f"[DIA HTTP] Consultando: {u}", flush=True)
            r = session.get(u, timeout=20)
            print(f"   [DIA HTTP] Status {r.status_code} ({len(r.text)} bytes)", flush=True)
            if r.status_code != 200:
                continue

            html = r.text.replace("\\/", "/")
            m_fecha = re.search(
                r"(Del\s+\d{1,2}\s+[a-zA-Z]+\s+al\s+\d{1,2}\s+[a-zA-Z]+|Válido\s+del\s+[^<\n]{5,35})",
                html,
                re.IGNORECASE,
            )
            validez = m_fecha.group(1).strip() if m_fecha else "Folleto activo DIA"

            patrones = [
                r'(https?://[^"\'\s<>\\]*folletosdia\.es[^"\'\s<>\\]*\.pdf)',
                r'((?:https?://[^"\'\s<>\\]+)?/tiendas/download-resources/folleto-pdf/\d+)',
                r'((?:https?://[^"\'\s<>\\]+)?/download-resources/folleto-pdf/\d+)',
                r'(https?://[^"\'\s<>\\]+\.pdf)',
            ]
            for pat in patrones:
                for m in re.finditer(pat, html, re.IGNORECASE):
                    pdf_url = urljoin(u, m.group(1))
                    if pdf_url in pdfs_vistos or any(
                        b in pdf_url.lower() for b in ["bbll", "bases", "empleo", "privacidad", "cookies", "legal"]
                    ):
                        continue
                    pdfs_vistos.add(pdf_url)
                    print(f"   [DIA HTTP] Probando PDF candidato: {pdf_url}", flush=True)
                    pdf_r = session.get(pdf_url, headers={"Referer": u}, timeout=35, allow_redirects=True)
                    if pdf_r.status_code == 200 and pdf_r.content[:4] == b"%PDF":
                        nombre = f"Folleto DIA #{len(folletos)+1}"
                        print(f"   ✅ [DIA HTTP] Descargado '{nombre}' ({len(pdf_r.content)//1024} KB)", flush=True)
                        folletos.append((nombre, validez, pdf_r.content))
                        if len(folletos) >= MAX_FOLLETOS_POR_SUPER:
                            return folletos
        except Exception as e:
            print(f"   [DIA HTTP] Aviso en {u}: {e}", flush=True)
    return folletos


async def obtener_folletos_dia_playwright(url_tienda: str) -> list:
    if not PLAYWRIGHT_DISPONIBLE:
        print("⚠️ [DIA Playwright] Playwright no está disponible.", flush=True)
        return []

    folletos = []
    vistos = set()
    urls_interceptadas = set()
    validez = "Folleto activo DIA"

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            locale="es-ES",
            accept_downloads=True,
        )
        page = await context.new_page()

        def on_response(resp):
            u = resp.url
            ct = (resp.headers.get("content-type") or "").lower()
            if (".pdf" in u.lower() or "application/pdf" in ct or "folleto-pdf" in u.lower()) and not any(
                b in u.lower() for b in ["bbll", "bases", "privacidad", "empleo", "legal"]
            ):
                urls_interceptadas.add(u)

        page.on("response", on_response)

        for target_url in [
            url_tienda,
            "https://www.dia.es/tiendas/buscador-folletos/madrid/madrid/28008/18161",
            "https://www.dia.es/folleto",
        ]:
            try:
                print(f"[DIA Playwright] Cargando: {target_url}", flush=True)
                resp = await page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                print(f"   [DIA Playwright] Status página: {resp.status if resp else 'N/A'}", flush=True)
                await page.wait_for_timeout(4000)
                if resp and resp.status == 200:
                    break
            except Exception as e:
                print(f"   [DIA Playwright] Aviso al cargar {target_url}: {e}", flush=True)

        for sel in ["button#onetrust-accept-btn-handler", "button:has-text('Aceptar')"]:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    await page.wait_for_timeout(1000)
            except Exception:
                pass

        try:
            texto_pag = await page.inner_text("body")
            m_fecha = re.search(
                r"(Del\s+\d{1,2}\s+[a-zA-Z]+\s+al\s+\d{1,2}\s+[a-zA-Z]+|Válido\s+del\s+[^\n]{5,35})",
                texto_pag,
                re.IGNORECASE,
            )
            if m_fecha:
                validez = m_fecha.group(1).strip()
        except Exception:
            pass

        botones_pdf = page.locator("a:has-text('Descargar PDF'), button:has-text('Descargar PDF'), a:has-text('Descargar folleto')")
        total_btns = await botones_pdf.count()
        print(f"   [DIA Playwright] Botones de descarga detectados: {total_btns}", flush=True)
        for idx in range(min(total_btns, MAX_FOLLETOS_POR_SUPER)):
            try:
                el = botones_pdf.nth(idx)
                href = await el.get_attribute("href")
                if href:
                    urls_interceptadas.add(urljoin(page.url, href))
                else:
                    async with page.expect_download(timeout=20000) as dl_info:
                        await el.click()
                    dl = await dl_info.value
                    path = await dl.path()
                    if path:
                        with open(path, "rb") as f_pdf:
                            body = f_pdf.read()
                        if body[:4] == b"%PDF":
                            folletos.append((f"Folleto DIA #{len(folletos)+1}", validez, body))
            except Exception as e:
                print(f"   [DIA Playwright] Aviso en botón #{idx+1}: {e}", flush=True)

        hrefs = await page.eval_on_selector_all(
            "a, iframe",
            "els => els.map(e => ({href: e.href || e.src || '', text: (e.innerText || '').trim()}))",
        )
        candidatos = [(u, "Folleto DIA") for u in urls_interceptadas]
        for x in hrefs:
            href = x["href"]
            if (
                href.startswith("http")
                and any(k in href.lower() for k in [".pdf", "folletosdia", "folleto-pdf"])
                and not any(bad in href.lower() for bad in ["bbll", "bases", "privacidad", "empleo", "legal"])
            ):
                candidatos.append((href, x["text"][:40] or "Folleto DIA"))

        print(f"   [DIA Playwright] URLs candidatas totales: {len(candidatos)}", flush=True)
        for href, titulo in candidatos:
            if href in vistos or len(folletos) >= MAX_FOLLETOS_POR_SUPER:
                continue
            vistos.add(href)
            try:
                api_resp = await context.request.get(href, headers={"Referer": page.url}, timeout=35000)
                if api_resp.status == 200:
                    body = await api_resp.body()
                    if body[:4] == b"%PDF":
                        print(f"   ✅ [DIA Playwright] Descargado PDF desde {href} ({len(body)//1024} KB)", flush=True)
                        folletos.append((titulo or f"Folleto DIA #{len(folletos)+1}", validez, body))
            except Exception as e:
                print(f"   [DIA Playwright] Error descargando {href}: {e}", flush=True)

        await browser.close()
    return folletos


# =============================================================================
# ALDI ESPAÑA
# El folleto de ALDI se publica como visor web (https://www.aldi.es/folleto/semanal-<semana>-<año>.html),
# no como PDF directo. Se prueban, por orden: PDF interceptado -> JSON de red con precios -> texto
# del DOM página a página (?page=N) con OCR de captura como último recurso.
# Todo queda registrado en debug_aldi.json para poder ajustar los selectores si ALDI cambia la web.
# =============================================================================
URL_ALDI_BASE = os.environ.get("URL_ALDI_BASE", "https://www.aldi.es/folleto/semanal-{semana}-{anio}.html")
ALDI_REGION = os.environ.get("ALDI_REGION", "Península")
ALDI_MAX_PAGINAS = int(os.environ.get("ALDI_MAX_PAGINAS", "40"))
ALDI_MAX_SEG = int(os.environ.get("ALDI_MAX_SEG", "900"))
DEBUG_ALDI: list = []
DIR_DIAG_ALDI = os.environ.get("DIR_DIAG_ALDI", "diagnosticos/aldi")


def urls_folleto_aldi(hoy: date | None = None) -> list:
    """Folleto de la semana actual y de la siguiente (ALDI lo publica entre viernes y sábado)."""
    hoy = hoy or date.today()
    urls = []
    for d in (hoy, hoy + timedelta(days=7)):
        iso = d.isocalendar()
        urls.append(URL_ALDI_BASE.format(semana=iso.week, anio=iso.year))
    return list(dict.fromkeys(urls))


def validez_aldi_desde_url(url: str) -> str:
    m = re.search(r"semanal-(\d{1,2})-(20\d{2})", url)
    if m:
        try:
            lunes = date.fromisocalendar(int(m.group(2)), int(m.group(1)), 1)
            return f"Del {lunes.isoformat()} al {(lunes + timedelta(days=6)).isoformat()}"
        except ValueError:
            pass
    return "Folleto activo ALDI"


def quitar_lineas_repetidas(textos: list) -> list:
    """Elimina menús/pies de página que se repiten en casi todas las páginas del visor."""
    if len(textos) < 4:
        return textos
    from collections import Counter
    cont = Counter()
    for _, t, _ in textos:
        cont.update(set(l.strip() for l in t.splitlines() if l.strip()))
    umbral = max(3, int(len(textos) * 0.8))
    comunes = {l for l, c in cont.items() if c >= umbral}
    limpios = []
    for n, t, f in textos:
        t2 = "\n".join(l for l in t.splitlines() if l.strip() and l.strip() not in comunes)
        limpios.append((n, t2, f))
    return limpios


async def _aceptar_cookies_y_region(page):
    for sel in ["#onetrust-accept-btn-handler", "button:has-text('Aceptar todo')", "button:has-text('Aceptar')"]:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=1500):
                await btn.click()
                await page.wait_for_timeout(800)
                break
        except Exception:
            pass
    try:
        await page.get_by_text(ALDI_REGION, exact=True).first.click(timeout=1500)
        await page.wait_for_timeout(800)
    except Exception:
        pass


async def _texto_pagina_aldi(page) -> tuple:
    """Texto del DOM (incluye iframes); si casi no hay precios, OCR de una captura."""
    partes = []
    for fr in page.frames:
        try:
            partes.append(await fr.inner_text("body", timeout=3000))
        except Exception:
            continue
    txt = "\n".join(p for p in partes if p).strip()
    if contar_precios_en_texto(txt) >= 3:
        return txt, "dom"
    try:
        png = await page.screenshot(full_page=False)
        img = Image.open(io.BytesIO(png)).convert("RGB")
        ocr = pytesseract.image_to_string(img, lang="spa", config="--psm 11", timeout=25).strip()
        return (f"{txt}\n--- OCR ---\n{ocr}" if txt else ocr), "ocr"
    except Exception:
        return txt, "dom"


async def _descargar_pdf_aldi(page, context, info: dict):
    """Busca el control 'Descargar' del visor de ALDI por varias vías y devuelve los bytes del PDF (o None)."""
    candidatos = [
        ("enlace_descargar", page.get_by_role("link", name=re.compile("descargar", re.I))),
        ("boton_descargar", page.get_by_role("button", name=re.compile("descargar", re.I))),
        ("a_download", page.locator("a[download]")),
        ("a_pdf", page.locator("a[href*='.pdf' i]")),
        ("aria_descargar", page.locator("[aria-label*='escarg' i], [title*='escarg' i]")),
    ]
    info["candidatos_descarga"] = {}
    for nombre, loc in candidatos:
        try:
            n = await loc.count()
        except Exception:
            n = 0
        info["candidatos_descarga"][nombre] = n
        for i in range(min(n, 3)):
            el = loc.nth(i)
            # a) enlace directo a un PDF
            try:
                href = await el.get_attribute("href")
            except Exception:
                href = None
            if href and not href.startswith(("javascript:", "#", "mailto:")):
                try:
                    r = await context.request.get(urljoin(page.url, href), timeout=60000)
                    cuerpo = await r.body()
                    if r.ok and cuerpo[:4] == b"%PDF":
                        info["descarga"] = f"href:{nombre}"
                        return cuerpo
                except Exception:
                    pass
            # b) clic y espera de descarga
            try:
                if not await el.is_visible(timeout=800):
                    continue
                async with page.expect_download(timeout=25000) as di:
                    await el.click(timeout=4000)
                d = await di.value
                ruta = await d.path()
                contenido = open(ruta, "rb").read() if ruta else b""
                if contenido[:4] == b"%PDF":
                    info["descarga"] = f"click:{nombre}"
                    return contenido
            except Exception as exc:
                info.setdefault("errores_descarga", []).append(f"{nombre}[{i}]: {str(exc)[:100]}")
    return None


async def _extraer_folleto_aldi(context, url: str, t0: float):
    info = {"url": url, "status": None, "title": None, "pdf": 0, "json": 0, "paginas": 0}
    DEBUG_ALDI.append(info)
    page = await context.new_page()
    respuestas = []
    manejador = lambda r: respuestas.append(r)  # noqa: E731
    context.on("response", manejador)
    try:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=40000)
        info["status"] = resp.status if resp else None
        if not resp or resp.status >= 400:
            print(f"   [ALDI] {url} -> {info['status']}, se omite.", flush=True)
            return None
        await _aceptar_cookies_y_region(page)
        try:
            await page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        await page.wait_for_timeout(3000)
        info["title"] = await page.title()
        validez = validez_aldi_desde_url(url)
        titulo = (info["title"] or "Folleto semanal ALDI").split(" - ")[0][:60]

        # Instantánea del HTML para poder diagnosticar si ALDI cambia el visor (se sube como artefacto)
        try:
            os.makedirs(DIR_DIAG_ALDI, exist_ok=True)
            nombre_html = re.sub(r"[^a-z0-9]+", "_", url.lower().split("//")[-1])[:60] + ".html"
            with open(os.path.join(DIR_DIAG_ALDI, nombre_html), "w", encoding="utf-8") as fh:
                fh.write((await page.content())[:400_000])
        except Exception:
            pass

        # 1) PDF oficial: botón/enlace "Descargar" y, si no, respuestas PDF interceptadas.
        pdf_bytes = await _descargar_pdf_aldi(page, context, info)
        if pdf_bytes:
            info["pdf"] += 1
            return {"titulo": titulo, "validez": validez, "pdf": pdf_bytes, "textos": []}

        for r in respuestas:
            try:
                ct = (r.headers.get("content-type") or "").lower()
                if "pdf" in ct or r.url.lower().split("?")[0].endswith(".pdf"):
                    body = await r.body()
                    if body[:4] == b"%PDF":
                        info["pdf"] += 1
                        return {"titulo": titulo, "validez": validez, "pdf": body, "textos": []}
            except Exception:
                continue

        # 2) JSON de red con precios
        textos = []
        for r in respuestas:
            try:
                ct = (r.headers.get("content-type") or "").lower()
                if "json" not in ct:
                    continue
                cuerpo = await r.text()
                low = cuerpo.lower()
                if len(cuerpo) < 300 or not ("€" in cuerpo or "price" in low or "precio" in low):
                    continue
                info["json"] += 1
                for k in range(0, min(len(cuerpo), 6000 * 20), 5500):
                    textos.append((len(textos) + 1, cuerpo[k:k + 5500], "json"))
            except Exception:
                continue
        if textos:
            info["paginas"] = len(textos)
            return {"titulo": titulo, "validez": validez, "pdf": None, "textos": textos}

        # 3) DOM página a página
        previo = None
        repetidas = 0
        for n in range(1, ALDI_MAX_PAGINAS + 1):
            if time.time() - t0 > ALDI_MAX_SEG:
                print("   [ALDI] Tiempo máximo alcanzado.", flush=True)
                break
            if n > 1:
                try:
                    await page.goto(f"{url}?page={n}", wait_until="domcontentloaded", timeout=30000)
                    await page.wait_for_timeout(2500)
                except Exception:
                    break
            txt, fuente = await _texto_pagina_aldi(page)
            huella = hashlib.md5(txt.encode()).hexdigest()
            repetidas = repetidas + 1 if huella == previo else 0
            previo = huella
            if repetidas >= 2 or not txt:
                break
            textos.append((n, txt, fuente))
        textos = quitar_lineas_repetidas(textos)
        info["paginas"] = len(textos)
        return {"titulo": titulo, "validez": validez, "pdf": None, "textos": textos}
    except Exception as e:
        info["error"] = str(e)[:200]
        print(f"   [ALDI] Error en {url}: {e}", flush=True)
        return None
    finally:
        try:
            context.remove_listener("response", manejador)
        except Exception:
            pass
        await page.close()


async def obtener_folletos_aldi_playwright() -> list:
    if not PLAYWRIGHT_DISPONIBLE:
        print("⚠️ [ALDI] Playwright no está disponible.", flush=True)
        return []
    t0 = time.time()
    folletos = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            locale="es-ES",
            viewport={"width": 1280, "height": 1800},
        )
        for url in urls_folleto_aldi():
            if len(folletos) >= MAX_FOLLETOS_POR_SUPER or time.time() - t0 > ALDI_MAX_SEG:
                break
            print(f"[ALDI] Cargando {url}", flush=True)
            f = await _extraer_folleto_aldi(context, url, t0)
            if f and (f["pdf"] or f["textos"]):
                folletos.append(f)
        await browser.close()
    return folletos


SUPERS = ("DIA", "Lidl", "Aldi")


def cargar_ofertas_previas() -> list:
    try:
        with open("ofertas.json", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def reutilizar_previas(actuales: list, previas: list) -> list:
    """Si un súper no ha dado ninguna oferta en esta ejecución (web caída, cuota agotada...),
    conserva sus ofertas anteriores que sigan vigentes en vez de borrarlas."""
    reutilizadas = []
    for sup in SUPERS:
        if any(o.get("super") == sup for o in actuales):
            continue
        reutilizadas_super = []
        for o in previas:
            if o.get("super") != sup:
                continue
            # Exigimos una fecha final parseable y no vencida; un simple estado
            # "activa" sin fechas puede proceder de una validez mal leída por OCR.
            fin = None
            try:
                if o.get("fechaFin"):
                    fin = date.fromisoformat(str(o["fechaFin"]))
                elif o.get("fechaInicio"):
                    _, fin_iso, _ = parsear_rango_validez(f"Del {o['fechaInicio']} al {o.get('fechaFin', '')}")
                    fin = date.fromisoformat(fin_iso) if fin_iso else None
                else:
                    _, fin_iso, _ = parsear_rango_validez(o.get("validez", ""))
                    fin = date.fromisoformat(fin_iso) if fin_iso else None
            except Exception:
                fin = None
            if fin is not None and fin >= date.today():
                copia = dict(o)
                copia["origenDato"] = "historico_reutilizado"
                reutilizadas_super.append(copia)
        if reutilizadas_super:
            reutilizadas.extend(reutilizadas_super)
            print(f"♻️ Sin datos nuevos de {sup}: se conservan {len(reutilizadas_super)} ofertas con vigencia verificable.", flush=True)
    return reutilizadas


def procesar_folletos(folletos: list, supermercado: str) -> list:
    """Procesa folletos que pueden venir como PDF (bytes) o como páginas de texto."""
    resultado = []
    for f in folletos:
        if f.get("pdf"):
            doc = pymupdf.open(stream=f["pdf"], filetype="pdf")
            resultado.extend(procesar_pdf_con_ia(doc, supermercado, folleto_nombre=f["titulo"], validez_defecto=f["validez"]))
        else:
            paginas = [(n, t[:6000], fu) for n, t, fu in f["textos"] if pagina_parece_alimentacion(t)]
            total = len(f["textos"])
            print(f"[{supermercado}] '{f['titulo']}' ({total} bloques de texto) -> {len(paginas)} con precios.", flush=True)
            resultado.extend(procesar_paginas_con_ia(paginas, total - len(paginas), total, supermercado, f["titulo"], f["validez"]))
    return resultado


def main():
    sys.stdout.reconfigure(line_buffering=True)
    print("🚀 Iniciando FitCart Scraper (DIA + Lidl + ALDI)...", flush=True)
    t0 = time.time()
    cadena = obtener_cadena()
    if not cadena.activa:
        raise RuntimeError(
            "No hay ningún proveedor de IA configurado. Define GEMINI_API_KEY y/o GROQ_API_KEY "
            "(o OPENAI_COMPAT_*). Mira .env.example."
        )
    print(f"🤖 Cadena de IA: {cadena.descripcion()} | caché: {'on' if _CACHE.activa else 'off'}", flush=True)

    previas = cargar_ofertas_previas()
    todas_ofertas = []

    def guardar_progreso(lista_actual: list, parcial: bool = False):
        completa = lista_actual + reutilizar_previas(lista_actual, previas)
        dedup = deduplicar_ofertas(completa)
        asignar_ids(dedup)
        if not dedup:
            return None
        _CACHE.volcar()
        tmp = "ofertas.json.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dedup, f, ensure_ascii=False, indent=2)
        os.replace(tmp, "ofertas.json")
        if parcial:
            print(f"   💾 Progreso guardado en ofertas.json ({len(dedup)} ofertas acumuladas).", flush=True)
        return dedup

    # 1. DIA ES
    try:
        folletos_dia = obtener_folletos_dia_http(URL_TIENDA_DIA)
        if not folletos_dia:
            print("[DIA] HTTP directo sin resultados, intentando con Playwright...", flush=True)
            folletos_dia = asyncio.run(obtener_folletos_dia_playwright(URL_TIENDA_DIA))
        folletos_dia = deduplicar_pdfs(folletos_dia)
        print(f"[DIA] Total folletos únicos activos descargados: {len(folletos_dia)}", flush=True)
        todas_ofertas.extend(procesar_folletos([{"titulo": t, "validez": v, "pdf": b, "textos": []} for t, v, b in folletos_dia], "DIA"))
        guardar_progreso(todas_ofertas, parcial=True)
    except Exception as e:
        print(f"⚠️ Error extrayendo DIA: {e}", flush=True)

    # 2. Lidl ES
    try:
        folletos_lidl = deduplicar_pdfs(obtener_folletos_lidl_es())
        print(f"[Lidl] Total folletos únicos activos descargados: {len(folletos_lidl)}", flush=True)
        todas_ofertas.extend(procesar_folletos([{"titulo": t, "validez": v, "pdf": b, "textos": []} for t, v, b in folletos_lidl], "Lidl"))
        guardar_progreso(todas_ofertas, parcial=True)
    except Exception as e:
        print(f"⚠️ Error extrayendo Lidl: {e}", flush=True)

    # 3. ALDI ES (un fallo aquí nunca debe tirar el resto)
    try:
        folletos_aldi = asyncio.run(obtener_folletos_aldi_playwright())
        print(f"[ALDI] Folletos obtenidos: {len(folletos_aldi)}", flush=True)
        todas_ofertas.extend(procesar_folletos(folletos_aldi, "Aldi"))
        guardar_progreso(todas_ofertas, parcial=True)
    except Exception as e:
        print(f"⚠️ Error extrayendo ALDI: {e}", flush=True)
    finally:
        if DEBUG_ALDI:
            os.makedirs(DIR_DIAG_ALDI, exist_ok=True)
            with open(os.path.join(DIR_DIAG_ALDI, "debug_aldi.json"), "w", encoding="utf-8") as f:
                json.dump(DEBUG_ALDI, f, ensure_ascii=False, indent=2)

    elapsed = round(time.time() - t0, 1)
    final = guardar_progreso(todas_ofertas, parcial=False)
    if not final:
        print(f"⚠️ No se extrajeron ofertas nuevas en {elapsed}s; se mantiene el ofertas.json previo.", flush=True)
        return

    conteo = {sup: sum(1 for x in final if x["super"] == sup) for sup in SUPERS}
    print(f"\n✅ ofertas.json actualizado en {elapsed}s con {len(final)} ofertas ({', '.join(f'{k}: {v}' for k, v in conteo.items())}).", flush=True)


if __name__ == "__main__":
    main()
