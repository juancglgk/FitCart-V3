# Cambios V3 (sobre V2)

## Corregido
- **Gemini fallaba por diseño**: el código capturaba `RateLimitError` de Groq (no existe en Gemini) y hacía 1 solo intento por lote; con 10 peticiones/min y pausa de 4 s casi todos los lotes recibían 429 y se perdían. Ahora hay limitador de ritmo, reintentos que respetan el `retryDelay`, detección de cuota diaria y respaldo a Groq.
- Gemini ya no "piensa" (thinking_budget=0) en extracción: más rápido y menos tokens.
- `ofertas.json`: 23 precios que eran en realidad el €/kg del envase (p. ej. "Turrón Oreo 230 g" a 21,70 €) corregidos y marcados con `precioCorregido`. La tolerancia del scraper para este caso pasa de 0,08 € a max(0,08; 3 %).
- Workflow de diagnóstico: la URL estaba fija a la semana 49 y dejaba de existir; ahora se calcula.
- `aldi_extractor.py`: ya no depende de páginas ni fechas de una semana concreta (por defecto procesa todas).
- Descarga de Aldi: prueba enlace directo y clic, con 25 s de espera, y guarda el HTML para diagnóstico.

## Nuevo
- `llm.py` (proveedores, respaldo, caché) + `tests/test_llm.py` (11 tests).
- `cache_llm.json`: no se repiten llamadas de páginas ya procesadas.
- `validar_ofertas.py` acepta €/kg del precio anterior y detecta la confusión precio/€-kg como error.
