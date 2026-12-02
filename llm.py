#!/usr/bin/env python3
"""Capa LLM de FitCart: Gemini -> Groq -> OpenRouter, con reintentos y caché."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request


class LLMError(Exception):
    """Error no recuperable de un proveedor."""


class CuotaAgotada(LLMError):
    """El proveedor ya no puede atender más peticiones en esta ejecución."""


class SinProveedores(LLMError):
    """No queda ningún proveedor de IA disponible."""


def _codigo_http(exc: Exception) -> int | None:
    for attr in ("code", "status_code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    match = re.search(r"\b(4\d\d|5\d\d)\b", str(exc)[:500])
    return int(match.group(1)) if match else None


def _espera_sugerida(msg: str, defecto: float = 15.0) -> float:
    patterns = [
        r"retry(?:Delay)?[^\d]{1,16}?(\d+(?:\.\d+)?)\s*s\b",
        r"try again in\s+(?:(\d+)m)?\s*(\d+(?:\.\d+)?)s",
    ]
    match = re.search(patterns[0], msg, re.I)
    if match:
        return float(match.group(1))
    match = re.search(patterns[1], msg, re.I)
    if match:
        return float(match.group(1) or 0) * 60 + float(match.group(2))
    return defecto


def _es_cuota_diaria(msg: str) -> bool:
    low = msg.lower()
    return any(x in low for x in (
        "per day", "perday", "requests per day", "daily limit",
        "daily quota", "quota exceeded for metric", "tokens per day",
    ))


class _Limitador:
    def __init__(self, rpm: float):
        self.intervalo = 60.0 / max(float(rpm), 0.2)
        self.ultima = 0.0

    def esperar(self):
        restante = self.intervalo - (time.monotonic() - self.ultima)
        if restante > 0:
            time.sleep(restante)
        self.ultima = time.monotonic()


def _reintentar(llamada, etiqueta: str, log=print, max_intentos: int = 3):
    """Reintenta 429/5xx temporalmente; los errores permanentes pasan al proveedor siguiente."""
    ultimo = None
    for intento in range(1, max_intentos + 1):
        try:
            return llamada()
        except CuotaAgotada:
            raise
        except Exception as exc:
            ultimo = exc
            codigo = _codigo_http(exc)
            mensaje = str(exc)
            if codigo == 429:
                if _es_cuota_diaria(mensaje):
                    raise CuotaAgotada(f"{etiqueta}: cuota diaria agotada") from exc
                espera = min(max(_espera_sugerida(mensaje, 12), 5), 60)
                log(f"   ⏳ {etiqueta}: límite temporal 429; espero {espera:.0f}s ({intento}/{max_intentos})")
            elif codigo in (500, 502, 503, 504) or any(
                word in mensaje.lower() for word in ("overloaded", "unavailable", "timed out", "timeout")
            ):
                espera = (5, 15, 30)[min(intento - 1, 2)]
                log(f"   ⚠️ {etiqueta}: error temporal {codigo or 'red'}; reintento en {espera}s ({intento}/{max_intentos})")
            elif codigo in (400, 401, 403, 404):
                raise LLMError(f"{etiqueta}: error {codigo}: {mensaje[:260]}") from exc
            else:
                espera = (4, 10, 20)[min(intento - 1, 2)]
                log(f"   ⚠️ {etiqueta}: {mensaje[:180]}; reintento en {espera}s ({intento}/{max_intentos})")
            if intento < max_intentos:
                time.sleep(espera)
    raise LLMError(f"{etiqueta}: agotados los reintentos ({str(ultimo)[:220]})") from ultimo


class Gemini:
    nombre = "gemini"

    def __init__(self, api_key: str, modelo: str, rpm: float, log=print):
        from google import genai
        from google.genai import types
        self.types = types
        self.modelo = modelo
        self.log = log
        self.limiter = _Limitador(rpm)
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=90000),
        )

    def generar(self, prompt: str) -> tuple[str, str]:
        def llamada():
            self.limiter.esperar()
            cfg = self.types.GenerateContentConfig(
                temperature=0.05,
                response_mime_type="application/json",
                max_output_tokens=8192,
            )
            response = self.client.models.generate_content(
                model=self.modelo, contents=prompt, config=cfg
            )
            return response.text or ""

        texto = _reintentar(llamada, f"Gemini {self.modelo}", self.log)
        return texto, f"gemini:{self.modelo}"


class Groq:
    nombre = "groq"
    # IDs publicados en el catálogo actual de Groq; se evitan IDs que fallaron
    # en los registros de FitCart (Llama 3.3 y Llama 4 Scout).
    MODELOS = [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b",
    ]

    def __init__(self, api_key: str, modelo_preferido: str = "", log=print):
        from groq import Groq as GroqClient
        self.client = GroqClient(api_key=api_key, timeout=60.0, max_retries=0)
        self.log = log
        self.modelos = list(dict.fromkeys(
            ([modelo_preferido] if modelo_preferido else []) + self.MODELOS
        ))
        self.turno = 0
        self.limiter = _Limitador(float(os.environ.get("GROQ_RPM", "8")))

    def _llamada_modelo(self, modelo: str, prompt: str) -> str:
        kwargs = dict(
            model=modelo,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.05,
            max_tokens=8192,
            response_format={"type": "json_object"},
        )
        result = self.client.chat.completions.create(**kwargs)
        return result.choices[0].message.content or ""

    def generar(self, prompt: str) -> tuple[str, str]:
        while self.modelos:
            modelo = self.modelos[self.turno % len(self.modelos)]
            try:
                def llamada():
                    self.limiter.esperar()
                    return self._llamada_modelo(modelo, prompt)
                texto = _reintentar(llamada, f"Groq {modelo}", self.log)
                self.turno = (self.turno + 1) % max(len(self.modelos), 1)
                return texto, f"groq:{modelo}"
            except CuotaAgotada:
                self.log(f"   ⛔ Groq {modelo}: cuota agotada; pruebo otro modelo.")
                self.modelos.remove(modelo)
                self.turno = 0
            except LLMError as exc:
                self.log(f"   🚫 Groq {modelo} no disponible ({str(exc)[:160]}). Pruebo otro.")
                self.modelos.remove(modelo)
                self.turno = 0
        raise CuotaAgotada("Groq: no quedan modelos disponibles con cuota.")


class OpenAICompat:
    """API compatible con OpenAI Chat Completions (OpenRouter)."""
    nombre = "openai_compat"

    def __init__(self, base_url: str, api_key: str, modelo: str, rpm: float, log=print):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.modelo = modelo
        self.log = log
        self.limiter = _Limitador(rpm)

    def _post(self, prompt: str) -> str:
        payload = {
            "model": self.modelo,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.05,
            "max_tokens": 8192,
            "response_format": {"type": "json_object"},
        }
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "HTTP-Referer": "https://github.com/juancglgk/FitCart-V3",
                "X-Title": "FitCart V3",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:500]
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
        return data["choices"][0]["message"]["content"] or ""

    def generar(self, prompt: str) -> tuple[str, str]:
        def llamada():
            self.limiter.esperar()
            return self._post(prompt)
        texto = _reintentar(llamada, f"OpenRouter {self.modelo}", self.log)
        return texto, f"openrouter:{self.modelo}"


class Cadena:
    def __init__(self, proveedores: list, log=print):
        self.proveedores = list(proveedores)
        self.log = log

    @property
    def activa(self) -> bool:
        return bool(self.proveedores)

    def descripcion(self) -> str:
        nombres = []
        for provider in self.proveedores:
            modelos = getattr(provider, "modelos", None)
            modelo = getattr(provider, "modelo", "") or (
                ",".join(modelos[:2]) if modelos else ""
            )
            nombres.append(f"{provider.nombre}({modelo})")
        return " → ".join(nombres)

    def generar(self, prompt: str) -> tuple[str, str]:
        while self.proveedores:
            provider = self.proveedores[0]
            try:
                return provider.generar(prompt)
            except (CuotaAgotada, LLMError) as exc:
                self.log(f"   ⛔ {exc}. Paso al siguiente proveedor.")
                self.proveedores.pop(0)
        raise SinProveedores("No queda ningún proveedor de IA con cuota disponible.")


def crear_cadena_desde_entorno(log=print) -> Cadena:
    env = os.environ.get
    solicitado = [x.strip().lower() for x in env("AI_PROVIDER", "auto").split(",") if x.strip()]
    orden = ["gemini", "groq", "openai_compat"] if ("auto" in solicitado or not solicitado) else solicitado
    proveedores = []

    for nombre in orden:
        try:
            if nombre == "gemini":
                key = env("GEMINI_API_KEY", "").strip()
                if key:
                    proveedores.append(Gemini(
                        key,
                        env("GEMINI_MODEL", "gemini-3.5-flash-lite"),
                        float(env("GEMINI_RPM", "5")),
                        log,
                    ))
                else:
                    log("ℹ️ Gemini omitido: falta GEMINI_API_KEY.")
            elif nombre == "groq":
                key = env("GROQ_API_KEY", "").strip()
                if key:
                    proveedores.append(Groq(key, env("GROQ_MODEL", ""), log))
                else:
                    log("ℹ️ Groq omitido: falta GROQ_API_KEY.")
            elif nombre in ("openai_compat", "openrouter"):
                key = env("OPENROUTER_API_KEY", "").strip() or env("OPENAI_COMPAT_API_KEY", "").strip()
                base = env("OPENAI_COMPAT_BASE_URL", "https://openrouter.ai/api/v1").strip()
                model = env("OPENAI_COMPAT_MODEL", "openrouter/free").strip()
                if key:
                    proveedores.append(OpenAICompat(
                        base, key, model, float(env("OPENAI_COMPAT_RPM", "8")), log
                    ))
                else:
                    log("ℹ️ OpenRouter omitido: falta OPENROUTER_API_KEY.")
            else:
                log(f"⚠️ AI_PROVIDER desconocido: '{nombre}'")
        except ImportError as exc:
            log(f"⚠️ Proveedor '{nombre}' omitido: falta su dependencia ({exc}).")
    return Cadena(proveedores, log)


class CacheLLM:
    VERSION = 1

    def __init__(self, ruta: str = "cache_llm.json", dias_vida: int = 21, activa: bool = True):
        self.ruta = ruta
        self.dias_vida = dias_vida
        self.activa = activa
        self.datos = {}
        self.hoy = time.strftime("%Y-%m-%d")
        self.aciertos = self.fallos = 0
        if activa:
            try:
                with open(ruta, encoding="utf-8") as file:
                    content = json.load(file)
                if content.get("version") == self.VERSION:
                    self.datos = content.get("entradas", {})
            except (OSError, ValueError, TypeError):
                self.datos = {}

    @staticmethod
    def clave(prompt: str) -> str:
        return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:24]

    def obtener(self, clave: str):
        entry = self.datos.get(clave) if self.activa else None
        if entry:
            entry["visto"] = self.hoy
            self.aciertos += 1
            return entry["res"], entry.get("modelo", "?")
        self.fallos += 1
        return None

    def guardar_entrada(self, clave: str, res: str, modelo: str):
        if self.activa and res and res.strip():
            self.datos[clave] = {"res": res, "modelo": modelo, "visto": self.hoy}

    def volcar(self):
        if not self.activa:
            return
        limite = time.strftime("%Y-%m-%d", time.gmtime(time.time() - self.dias_vida * 86400))
        vivas = {key: value for key, value in self.datos.items()
                 if value.get("visto", self.hoy) >= limite}
        temporal = self.ruta + ".tmp"
        with open(temporal, "w", encoding="utf-8") as file:
            json.dump({"version": self.VERSION, "entradas": vivas}, file, ensure_ascii=False)
        os.replace(temporal, self.ruta)
