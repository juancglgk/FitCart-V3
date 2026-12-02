#!/usr/bin/env python3
"""Diagnóstico del folleto Aldi SIN IA y sin llamadas a proveedores LLM.

Descarga el PDF desde el botón/enlace de Aldi si el navegador lo permite,
registra respuestas de red y guarda HTML + JSON de diagnóstico.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from playwright.async_api import async_playwright
import pymupdf

DEFAULT_URL = "https://www.aldi.es/folleto/semanal-49-2026.html?page=1"

async def run(url: str, region: str, out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "url": url,
        "fecha_diagnostico": datetime.now().astimezone().isoformat(),
        "region_solicitada": region,
        "ia_utilizada": False,
        "respuestas_pdf": [],
        "enlaces_descarga": [],
        "botones_descarga": [],
        "errores": [],
    }
    pdf_path = out_dir / "aldi_folleto.pdf"
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(accept_downloads=True, locale="es-ES")
        page = await context.new_page()
        async def on_response(response):
            try:
                ctype = (await response.all_headers()).get("content-type", "").lower()
                if "pdf" in ctype or response.url.lower().split("?")[0].endswith(".pdf"):
                    body = await response.body()
                    item = {"url": response.url, "status": response.status, "content_type": ctype, "bytes": len(body)}
                    report["respuestas_pdf"].append(item)
                    if body.startswith(b"%PDF") and not pdf_path.exists():
                        pdf_path.write_bytes(body)
            except Exception as exc:
                report["errores"].append(f"response: {exc}")
        page.on("response", on_response)
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            report["http_status"] = response.status if response else None
            await page.wait_for_timeout(2500)
            # Cookies: aceptar si aparece un botón inequívoco.
            for selector in ["#onetrust-accept-btn-handler", "button:has-text('Aceptar todo')", "button:has-text('Aceptar')"]:
                try:
                    loc = page.locator(selector).first
                    if await loc.is_visible(timeout=1200):
                        await loc.click(timeout=2000)
                        await page.wait_for_timeout(1000)
                        break
                except Exception:
                    pass
            # Región solo si se ofrece una opción exacta.
            try:
                region_loc = page.get_by_text(region, exact=True).first
                if await region_loc.is_visible(timeout=1200):
                    await region_loc.click(timeout=2000)
                    await page.wait_for_timeout(1500)
                    report["region_click"] = "ok"
            except Exception:
                report["region_click"] = "no_visible_o_no_necesario"

            report["title"] = await page.title()
            report["final_url"] = page.url
            report["html_file"] = "aldi_page.html"
            (out_dir / "aldi_page.html").write_text(await page.content(), encoding="utf-8")

            # Recolectar enlaces que mencionen descarga/folleto/PDF.
            anchors = await page.locator("a").evaluate_all("els => els.map(a => ({text:(a.innerText||a.getAttribute('aria-label')||'').trim(), href:a.href, download:a.hasAttribute('download')}))")
            for a in anchors:
                if re.search(r"descarg|download|folleto|pdf|catalog", (a.get("text", "") + " " + a.get("href", "")), re.I):
                    report["enlaces_descarga"].append(a)
            buttons = await page.locator("button, [role=button]").evaluate_all("els => els.map(b => ({text:(b.innerText||'').trim(), aria:b.getAttribute('aria-label')}))")
            report["botones_descarga"] = [b for b in buttons if re.search(r"descarg|download|pdf", (b.get("text", "") + " " + str(b.get("aria", ""))), re.I)]

            # Primero intentar clic real en el control Descargar y capturar descarga.
            download_candidates = [
                page.get_by_role("link", name=re.compile("descargar", re.I)).first,
                page.get_by_role("button", name=re.compile("descargar", re.I)).first,
                page.locator("a[download]").first,
            ]
            for candidate in download_candidates:
                try:
                    if await candidate.count() and await candidate.is_visible(timeout=1000):
                        async with page.expect_download(timeout=10000) as download_info:
                            await candidate.click(timeout=3000)
                        download = await download_info.value
                        await download.save_as(pdf_path)
                        report["descarga_por_click"] = {"suggested_filename": download.suggested_filename}
                        break
                except Exception as exc:
                    report["errores"].append(f"click_download: {str(exc)[:180]}")

            # Como alternativa, visitar los enlaces encontrados que parezcan PDF.
            if not pdf_path.exists():
                for item in report["enlaces_descarga"]:
                    href = item.get("href", "")
                    if not href or href.startswith("javascript:"):
                        continue
                    if ".pdf" in href.lower() or "download" in href.lower() or "descarg" in href.lower():
                        try:
                            r = await context.request.get(urljoin(page.url, href), timeout=20000)
                            body = await r.body()
                            if r.ok and body.startswith(b"%PDF"):
                                pdf_path.write_bytes(body)
                                report["descarga_por_enlace"] = {"url": r.url, "status": r.status}
                                break
                        except Exception as exc:
                            report["errores"].append(f"fetch_link: {str(exc)[:180]}")
            await page.wait_for_timeout(2000)
        except Exception as exc:
            report["errores"].append(f"page: {exc}")
        finally:
            await browser.close()

    if pdf_path.exists():
        try:
            doc = pymupdf.open(pdf_path)
            report["pdf"] = {"descargado": True, "archivo": pdf_path.name, "bytes": pdf_path.stat().st_size, "paginas": len(doc), "texto_por_pagina": [len(pg.get_text("text").strip()) for pg in doc], "muestra_texto_pagina_1": doc[0].get_text("text")[:2500] if len(doc) else ""}
            doc.close()
        except Exception as exc:
            report["pdf"] = {"descargado": True, "error_lectura": str(exc)}
    else:
        report["pdf"] = {"descargado": False, "motivo": "No se detectó una respuesta PDF ni se pudo activar el control de descarga."}

    report["resultado"] = "PDF_DESCARGADO" if pdf_path.exists() else "PDF_NO_DETECTADO"
    (out_dir / "diagnostico_aldi.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"resultado": report["resultado"], "directorio": str(out_dir.resolve()), "pdf": report["pdf"], "enlaces_detectados": len(report["enlaces_descarga"]), "respuestas_pdf": len(report["respuestas_pdf"]), "ia_utilizada": False}, ensure_ascii=False, indent=2))
    return 0 if pdf_path.exists() else 2

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Diagnostica descarga del folleto Aldi sin IA")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--region", default="Península")
    parser.add_argument("--out", default="diagnosticos/aldi")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.url, args.region, Path(args.out))))
