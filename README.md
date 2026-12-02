# FitCart V2 — España

PWA con ofertas de **Lidl, DIA y Aldi**, 100 recetas fitness, plan semanal, cesta y registro de gimnasio. Un scraper (GitHub Actions) lee los folletos PDF, los estructura con IA y publica `ofertas.json`.

## Cómo funciona la IA (y qué elegir)

`llm.py` admite varios proveedores a la vez con **respaldo automático**: si uno se queda sin cuota, usa el siguiente.

| Proveedor | Secreto en GitHub | Notas (plan gratuito, sujetas a cambios: míralo en cada panel) |
|---|---|---|
| **Gemini** (AI Studio) | `GEMINI_API_KEY` | `gemini-2.5-flash`: ~10 peticiones/min y varios cientos al día. El scraper limita el ritmo solo (`GEMINI_RPM=8`). |
| **Groq** | `GROQ_API_KEY` | Muy rápido; cuota diaria por modelo (rota entre 5 modelos). |
| Compatible OpenAI | `OPENAI_COMPAT_*` | OpenRouter, Cerebras, Mistral… (ver `.env.example`). |

**Recomendación:** pon **las dos claves** (Gemini y Groq). Con `AI_PROVIDER=auto` se usa Gemini y, si se agota, Groq. Además `cache_llm.json` guarda lo ya procesado: si el folleto no cambia entre ejecuciones (lunes, miércoles, jueves, sábado), **no se gasta ninguna petición**.

## Puesta en marcha

1. Sube el repo y añade los secretos: *Settings → Secrets and variables → Actions → New repository secret*.
2. *Settings → Actions → General → Workflow permissions → Read and write*.
3. *Actions → Actualizar Folletos FitCart → Run workflow*.
4. Si Aldi no sale: *Actions → Diagnostico Aldi y extraccion → Run workflow* y descarga el artefacto (HTML, informe JSON y PDF si lo obtuvo).

## Local (Windows)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
copy .env.example .env      # rellena GEMINI_API_KEY y/o GROQ_API_KEY
python scraper.py
python validar_ofertas.py   # audita ofertas.json (no modifica nada)
python -m unittest discover -s tests
python -m http.server 8000  # abre http://localhost:8000
```

Para OCR en local hace falta instalar Tesseract (y `TESSERACT_CMD` si no está en el PATH).

## Archivos

| Archivo | Descripción |
|---|---|
| `scraper.py` | Descarga folletos (Lidl, DIA, Aldi), extrae texto/OCR y estructura con IA |
| `llm.py` | Proveedores de IA, límite de ritmo, reintentos, respaldo y caché |
| `aldi_extractor.py` | Extractor sin IA de candidatos de Aldi (para validar) |
| `diagnostico_aldi.py` | Diagnóstico de la descarga del PDF de Aldi |
| `validar_ofertas.py` | Auditoría de precios, €/kg y fechas |
| `cache_llm.json` | Caché de respuestas de la IA (se sube al repo a propósito) |

## Limpieza recomendada del repositorio

Si en GitHub ves las carpetas `__pycache__/` y `github/` (sin punto), bórralas: no sirven y `github/workflows` **no** ejecuta nada (solo `.github/workflows`).

```bash
git rm -r --cached __pycache__ github
git commit -m "chore: limpiar archivos innecesarios" && git push
```

## Limitaciones

- Aldi puede cambiar su visor o el botón Descargar: el diagnóstico guarda lo necesario para ajustarlo.
- Los precios los extrae una IA: `validar_ofertas.py` detecta incoherencias, no las garantiza todas. Revisa muestras.
- La clasificación nutricional es heurística.
