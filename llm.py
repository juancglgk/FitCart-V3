#!/usr/bin/env python3
"""
Capa de IA de FitCart: Gemini, Groq y cualquier API compatible con OpenAI, con
 - limitador de ritmo (los planes gratuitos tienen pocas peticiones por minuto),
 - reintentos que respetan el "retry in 49s" que devuelven las APIs,
 - detección de cuota DIARIA agotada (no tiene sentido reintentar) y
 - cadena de respaldo: si un proveedor se queda sin cuota, se usa el siguiente.

Variables de entorno:
  AI_PROVIDER          auto (por defecto) | gemini | groq | openai_compat | lista separada por comas
  GEMINI_API_KEY, GEMINI_MODEL (gemini-2.5-flash), GEMINI_RPM (8)
  GROQ_API_KEY, GROQ_MODEL (llama-3.3-70b-versatile), GROQ_MODELS_EXCLUIR ("8b,instant")
  OPENAI_COMPAT_BASE_URL, OPENAI_COMPAT_API_KEY, OPENAI_COMPAT_MODEL, OPENAI_COMPAT_RPM (15)
      (sirve para OpenRouter, Cerebras, Mistral, etc.)
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request


class LLMError(Exception):
    """Error no recuperable de un proveedor (clave inválida, modelo inexistente...)."""


class CuotaAgotada(LLMError):
    """El proveedor ya no puede atender más peticiones hoy."""


class SinProveedores(LLMError):
    """Ningún proveedor de la cadena puede responder."""


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def segundos_de_espera(msg: str, defecto: float = 15.0) -> float:
    """Extrae el tiempo de espera sugerido: 'retryDelay': '49s', 'retry in 49.5s', 'try again in 1m5s'..."""
    txt = str(msg)
    m = re.search(r"retry(?:Delay)?[^\d]{1,12}?(\d+(?:\.\d+)?)\s*s\b", txt, re.I)
    if m:
        return float(m.group(1))
    m = re.search(r"try again in\s+(?:(\d+)m)?\s*(\d+(?:\.\d+)?)s", txt, re.I)
    if m:
        return float(m.group(1) or 0) * 60 + float(m.group(2))
    m = re.search(r"try again in\s+(\d+(?:\.\d+)?)\s*ms", txt, re.I)
    if m:
        return float(m.group(1)) / 1000
    return defecto


def es_cuota_diaria(msg: str) -> bool:
    low = str(msg).lower()
    return any(k in low for k in ("perday", "per day", "tokens per day", "requests per day", "tpd", "daily"))


def _codigo_http(exc: Exception) -> int | None:
    for attr in ("code", "status_code", "status"):
        v = getattr(exc, attr, None)
        if isinstance(v, int):
            return v
    m = re.search(r"\b(4\d\d|5\d\d)\b", str(exc)[:60])
    return int(m.group(1)) if m else None


class _Limitador:
    def __init__(self, rpm: float):
        self.intervalo = 60.0 / max(rpm, 0.5)
        self._ultima = 0.0

    def esperar(self):
        falta = self.intervalo - (time.monotonic() - self._ultima)
        if falta > 0:
            time.sleep(falta)
        self._ultima = time.monotonic()


def _reintentar(llamada, etiqueta: str, max_intentos: int = 4, log=print):
    """Ejecuta llamada() con reintentos. Devuelve el texto o lanza CuotaAgotada / LLMError."""
    ultimo = None
    for intento in range(1, max_intentos + 1):
        try:
            return llamada()
        except CuotaAgotada:
            raise
        except Exception as exc:  # noqa: BLE001 - los SDK lanzan tipos distintos
            ultimo = exc
            codigo = _codigo_http(exc)
            msg = str(exc)
            if codigo == 429:
                if es_cuota_diaria(msg):
                    raise CuotaAgotada(f"{etiqueta}: cuota diaria agotada") from exc
                espera = min(segundos_de_espera(msg, 20.0) + 1.0, 70.0)
                log(f"   ⏳ {etiqueta}: límite por minuto, espero {espera:.0f}s (intento {intento}/{max_intentos})")
                time.sleep(espera)
            elif codigo in (500, 502, 503, 504) or any(k in msg.lower() for k in ("overloaded", "unavailable", "timed out", "timeout", "connection")):
                espera = (4, 12, 30, 60)[min(intento - 1, 3)]
                log(f"   ⚠️ {etiqueta}: error temporal ({codigo or 'red'}), reintento en {espera}s")
                time.sleep(espera)
            elif codigo in (400, 401, 403, 404):
                raise LLMError(f"{etiqueta}: error {codigo}: {msg[:200]}") from exc
            else:
                log(f"   ⚠️ {etiqueta}: {msg[:160]} (intento {intento}/{max_intentos})")
                time.sleep(3)
    raise LLMError(f"{etiqueta}: agotados los reintentos ({str(ultimo)[:160]})")


# ---------------------------------------------------------------------------
# Proveedores
# ---------------------------------------------------------------------------
class Gemini:
    nombre = "gemini"

    def __init__(self, api_key: str, modelo: str, rpm: float, log=print):
        from google import genai  # import perezoso: solo si se usa Gemini
        from google.genai import types

        self._types = types
        self.modelo = modelo
        self.log = log
        self.limitador = _Limitador(rpm)
        self.cliente = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=90_000))

    def _config(self):
        t = self._types
        kwargs = dict(temperature=0.05, response_mime_type="application/json", max_output_tokens=8192)
        # Extraer precios no necesita "razonar": sin pensamiento es más rápido y gasta menos cuota de tokens.
        if "flash" in self.modelo.lower():
            try:
                return t.GenerateContentConfig(**kwargs, thinking_config=t.ThinkingConfig(thinking_budget=0))
            except Exception:  # SDK antiguo
                pass
        return t.GenerateContentConfig(**kwargs)

    def generar(self, prompt: str) -> tuple[str, str]:
        def llamada():
            self.limitador.esperar()
            r = self.cliente.models.generate_content(model=self.modelo, contents=prompt, config=self._config())
            return r.text or ""

        return _reintentar(llamada, f"Gemini {self.modelo}", log=self.log), f"gemini:{self.modelo}"


class Groq:
    nombre = "groq"
    FALLBACK = [
        "llama-3.3-70b-versatile",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3-32b",
    ]

    def __init__(self, api_key: str, modelo_preferido: str, log=print):
        from groq import Groq as _Groq

        self.log = log
        self.cliente = _Groq(api_key=api_key, timeout=40.0, max_retries=0)
        excluir = tuple(x.strip().lower() for x in os.environ.get("GROQ_MODELS_EXCLUIR", "8b,instant").split(",") if x.strip())
        base = [modelo_preferido] + [m for m in self.FALLBACK if m != modelo_preferido]
        self.modelos = [m for m in base if not any(x in m.lower() for x in excluir)]
        self.turno = 0
        self.limitador = _Limitador(float(os.environ.get("GROQ_RPM", "20")))

    def _una_llamada(self, modelo: str, prompt: str) -> str:
        kwargs = dict(model=modelo, messages=[{"role": "user", "content": prompt}], temperature=0.05, max_tokens=8192)
        extra = {"response_format": {"type": "json_object"}}
        if any(k in modelo.lower() for k in ("gpt-oss", "qwen3", "deepseek-r1")):
            extra["reasoning_effort"] = "low"
        try:
            return self.cliente.chat.completions.create(**kwargs, **extra).choices[0].message.content or ""
        except Exception as exc:  # noqa: BLE001
            if _codigo_http(exc) == 429:
                raise
            # algunos modelos no admiten reasoning_effort: reintento sin él
            return self.cliente.chat.completions.create(
                **kwargs, response_format={"type": "json_object"}
            ).choices[0].message.content or ""

    def generar(self, prompt: str) -> tuple[str, str]:
        n = len(self.modelos)
        for k in range(n):
            if not self.modelos:
                break
            modelo = self.modelos[(self.turno + k) % len(self.modelos)]
            try:
                self.limitador.esperar()
                texto = _reintentar(lambda: self._una_llamada(modelo, prompt), f"Groq {modelo}", max_intentos=3, log=self.log)
                self.turno = (self.turno + k) % len(self.modelos)
                return texto, f"groq:{modelo}"
            except CuotaAgotada:
                self.log(f"   🔄 Groq {modelo}: cuota diaria agotada, se retira.")
                self.modelos.remove(modelo)
            except LLMError as exc:
                self.log(f"   🚫 Groq {modelo} no disponible ({str(exc)[:120]}), se retira.")
                self.modelos.remove(modelo)
        raise CuotaAgotada("Groq: todos los modelos agotados o no disponibles")


class OpenAICompat:
    """Cualquier API con el formato /chat/completions (OpenRouter, Cerebras, Mistral, etc.)."""

    nombre = "openai_compat"

    def __init__(self, base_url: str, api_key: str, modelo: str, rpm: float, log=print):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.api_key, self.modelo, self.log = api_key, modelo, log
        self.limitador = _Limitador(rpm)

    def _post(self, prompt: str) -> str:
        cuerpo = json.dumps({
            "model": self.modelo,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.05,
            "max_tokens": 8192,
            "response_format": {"type": "json_object"},
        }).encode()
        req = urllib.request.Request(
            self.url, data=cuerpo,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            e.code_http = e.code
            detalle = e.read().decode("utf-8", "ignore")[:300]
            raise RuntimeError(f"{e.code} {detalle}") from e
        return data["choices"][0]["message"]["content"] or ""

    def generar(self, prompt: str) -> tuple[str, str]:
        def llamada():
            self.limitador.esperar()
            return self._post(prompt)

        return _reintentar(llamada, f"{self.modelo}", log=self.log), f"openai_compat:{self.modelo}"


# ---------------------------------------------------------------------------
# Cadena de respaldo
# ---------------------------------------------------------------------------
class Cadena:
    def __init__(self, proveedores: list, log=print):
        self.proveedores = list(proveedores)
        self.log = log

    @property
    def activa(self) -> bool:
        return bool(self.proveedores)

    def descripcion(self) -> str:
        return " → ".join(f"{p.nombre}({getattr(p, 'modelo', '') or ','.join(getattr(p, 'modelos', [])[:2])})" for p in self.proveedores)

    def generar(self, prompt: str) -> tuple[str, str]:
        """Devuelve (texto, 'proveedor:modelo'). Lanza SinProveedores si ya no queda ninguno."""
        while self.proveedores:
            prov = self.proveedores[0]
            try:
                return prov.generar(prompt)
            except CuotaAgotada as exc:
                self.log(f"   ⛔ {exc}. Paso al siguiente proveedor.")
                self.proveedores.pop(0)
            except LLMError as exc:
                self.log(f"   ⛔ {exc}. Paso al siguiente proveedor.")
                self.proveedores.pop(0)
        raise SinProveedores("No queda ningún proveedor de IA con cuota disponible.")


def crear_cadena_desde_entorno(log=print) -> Cadena:
    env = os.environ.get
    pedido = [x.strip().lower() for x in env("AI_PROVIDER", "auto").split(",") if x.strip()]
    orden = ["gemini", "groq", "openai_compat"] if "auto" in pedido else pedido
    proveedores = []
    for nombre in orden:
        try:
            if nombre == "gemini" and env("GEMINI_API_KEY", "").strip():
                proveedores.append(Gemini(env("GEMINI_API_KEY").strip(), env("GEMINI_MODEL", "gemini-2.5-flash"),
                                          float(env("GEMINI_RPM", "8")), log))
            elif nombre == "groq" and env("GROQ_API_KEY", "").strip():
                proveedores.append(Groq(env("GROQ_API_KEY").strip(), env("GROQ_MODEL", "llama-3.3-70b-versatile"), log))
            elif nombre == "openai_compat" and env("OPENAI_COMPAT_API_KEY", "").strip() and env("OPENAI_COMPAT_BASE_URL", "").strip():
                proveedores.append(OpenAICompat(env("OPENAI_COMPAT_BASE_URL"), env("OPENAI_COMPAT_API_KEY").strip(),
                                                env("OPENAI_COMPAT_MODEL", "meta-llama/llama-3.3-70b-instruct:free"),
                                                float(env("OPENAI_COMPAT_RPM", "15")), log))
            elif nombre in ("gemini", "groq", "openai_compat"):
                log(f"ℹ️ Proveedor '{nombre}' omitido: falta su clave API.")
            else:
                log(f"⚠️ AI_PROVIDER desconocido: '{nombre}'")
        except ImportError as exc:
            log(f"⚠️ Proveedor '{nombre}' omitido: falta instalar su librería ({exc}).")
    return Cadena(proveedores, log)


# ---------------------------------------------------------------------------
# Caché en disco: no se vuelve a pagar una página que no ha cambiado
# ---------------------------------------------------------------------------
class CacheLLM:
    VERSION = 1

    def __init__(self, ruta: str = "cache_llm.json", dias_vida: int = 21, activa: bool = True):
        self.ruta, self.dias_vida, self.activa = ruta, dias_vida, activa
        self.datos: dict = {}
        self.hoy = time.strftime("%Y-%m-%d")
        self.aciertos = self.fallos = 0
        if activa:
            try:
                with open(ruta, encoding="utf-8") as f:
                    cont = json.load(f)
                if cont.get("version") == self.VERSION:
                    self.datos = cont.get("entradas", {})
            except Exception:
                self.datos = {}

    @staticmethod
    def clave(prompt: str) -> str:
        import hashlib
        return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:24]

    def obtener(self, clave: str):
        e = self.datos.get(clave) if self.activa else None
        if e:
            e["visto"] = self.hoy
            self.aciertos += 1
            return e["res"], e.get("modelo", "?")
        self.fallos += 1
        return None

    def guardar_entrada(self, clave: str, res: str, modelo: str):
        if self.activa and res and res.strip():
            self.datos[clave] = {"res": res, "modelo": modelo, "visto": self.hoy}

    def volcar(self):
        if not self.activa:
            return
        limite = time.strftime("%Y-%m-%d", time.gmtime(time.time() - self.dias_vida * 86400))
        vivas = {k: v for k, v in self.datos.items() if v.get("visto", self.hoy) >= limite}
        tmp = self.ruta + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": self.VERSION, "entradas": vivas}, f, ensure_ascii=False)
        os.replace(tmp, self.ruta)
