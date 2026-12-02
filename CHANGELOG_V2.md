# FitCart V2 — cambios y auditoría inicial

## Cambios realizados
- Base de trabajo: FitCart mejorado de Claude (PWA, recetas, cesta, gimnasio, workflow y scraper).
- Añadido diagnóstico de descarga Aldi sin IA.
- Añadido intento de pulsar el botón Descargar en el scraper de producción antes de extraer el DOM.
- Añadido proveedor Gemini seleccionable y Groq como alternativa.
- Gemini no realiza reintentos automáticos múltiples por lote: evita multiplicar consumo de cuota ante fallos.
- Reutilización histórica más conservadora: requiere fecha final verificable y futura.
- Añadido auditor de datos no destructivo.
- Añadidos `.env.example` y `.gitignore`.
- Workflow preparado para `GEMINI_API_KEY`.

## Comprobaciones ejecutadas
- `py_compile` correcto para `scraper.py`, `diagnostico_aldi.py` y `validar_ofertas.py`.
- Auditoría sobre el JSON adjunto: 290 ofertas, 0 errores estructurales críticos y 95 avisos de coherencia/fechas que requieren revisión. Los avisos no se corrigen automáticamente.
- No se ha ejecutado el navegador Playwright de extremo a extremo en el entorno de construcción porque no tiene descargado Chromium. Por tanto, la descarga real del folleto Aldi sigue pendiente de ejecutar en el PC del usuario.

## Nota de auditoría
El registro `Café molido 500 g` tiene `precioSocio=3.20` y `precioPorKg=6.40`, que sí son matemáticamente coherentes (3.20 €/500 g = 6.40 €/kg). La observación anterior de que ese ejemplo debía ser 12.80 €/kg fue incorrecta. Los avisos del auditor se basan en comparar el €/kg indicado con el precio de envase y deben revisarse teniendo en cuenta promociones, multipacks y peso escurrido.


## Paquete de validación Aldi
- Añadido extractor conservador basado en texto y coordenadas (PyMuPDF), sin IA ni OCR.
- Añadido workflow manual integrado para diagnóstico, extracción y tests.
- El workflow de producción multi-supermercado y los archivos de interfaz se conservan sin cambios.
- Los candidatos de Aldi no se publican automáticamente como ofertas activas.
