"""
Modelos de IA gratuitos con respaldo automático.

Orden: Groq (gpt-oss-120b) -> Gemini Flash -> Groq rápido (gpt-oss-20b) -> Ollama local (opcional).
Si un proveedor falla o agota su cupo, se usa el siguiente y el agotado se aparta un rato.
"""

import asyncio
import json
import logging
import re
import time

import aiohttp

import config
import db

log = logging.getLogger("bot-arte.llm")
TIMEOUT = aiohttp.ClientTimeout(total=60)
TIMEOUT_BUSQUEDA = aiohttp.ClientTimeout(total=120)
_PENSAMIENTO = re.compile(r"<think>.*?</think>", re.S | re.I)


class SinModelo(Exception):
    pass


def _extra_groq() -> dict:
    # gpt-oss "razona" antes de responder: poco razonamiento y sin devolverlo = más rápido y barato
    return {"reasoning_effort": "low", "include_reasoning": False}


def _proveedores() -> list[dict]:
    lista = []
    if config.GROQ_API_KEY:
        lista.append({"nombre": "Groq", "url": "https://api.groq.com/openai/v1",
                      "clave": config.GROQ_API_KEY, "modelo": config.GROQ_MODELO, "extra": _extra_groq()})
    if config.GEMINI_API_KEY:
        extra = {"reasoning_effort": config.GEMINI_RAZONAMIENTO} if config.GEMINI_RAZONAMIENTO else {}
        lista.append({"nombre": "Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
                      "clave": config.GEMINI_API_KEY, "modelo": config.GEMINI_MODELO, "extra": extra})
    if config.GROQ_API_KEY and config.GROQ_MODELO_RAPIDO:
        lista.append({"nombre": "Groq rápido", "url": "https://api.groq.com/openai/v1",
                      "clave": config.GROQ_API_KEY, "modelo": config.GROQ_MODELO_RAPIDO, "extra": _extra_groq()})
    if config.OLLAMA_URL:
        lista.append({"nombre": "Ollama", "url": config.OLLAMA_URL.rstrip("/") + "/v1",
                      "clave": "", "modelo": config.OLLAMA_MODELO, "extra": {}})
    return lista


PROVEEDORES = _proveedores()
_apartado_hasta: dict[str, float] = {}

# ---------------------------------------------------------------- límites (error 429)
# Groq tiene límites por minuto (TPM/RPM) y por día (TPD/RPD). Su aviso de error incluye siempre
# "Upgrade to Dev Tier today", así que no basta con buscar "day": eso hacía que un simple límite por
# minuto apartara el modelo principal una hora entera.
_DIARIO = re.compile(r"per day|perday|\(tpd\)|\(rpd\)|daily", re.I)
_TRY_AGAIN = re.compile(r"try again in\s+((?:\d+(?:\.\d+)?(?:ms|h|m|s))+)", re.I)
_RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')  # formato de Gemini
_UNIDADES = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}


def es_limite_diario(texto_error: str) -> bool:
    return bool(_DIARIO.search(texto_error or ""))


def segundos_de_espera(texto_error: str, retry_after: str | None = None) -> float | None:
    """Cuánto pide esperar el proveedor: 'try again in 1m3.5s' (Groq), retryDelay (Gemini) o la cabecera."""
    m = _TRY_AGAIN.search(texto_error or "")
    if m:
        return sum(float(n) * _UNIDADES[u] for n, u in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", m.group(1)))
    m = _RETRY_DELAY.search(texto_error or "")
    if m:
        return float(m.group(1))
    try:
        return float(retry_after) if retry_after else None
    except ValueError:
        return None


def descripcion() -> str:
    return " → ".join(f"{p['nombre']} ({p['modelo']})" for p in PROVEEDORES) or "ninguno configurado"


async def _peticion(s: aiohttp.ClientSession, p: dict, mensajes: list[dict], max_tokens: int,
                    temperatura: float, json_mode: bool, herramientas: list | None = None,
                    reintento: bool = False) -> tuple[str, int, dict]:
    """Una llamada a un proveedor. Devuelve (texto, tokens, mensaje completo de la respuesta)."""
    margen = 1024 if ("gpt-oss" in p["modelo"] or "gemini" in p["modelo"]) else 0
    # el razonamiento interno de estos modelos también cuenta como tokens de salida
    cuerpo = {"model": p["modelo"], "messages": mensajes, "max_tokens": max_tokens + margen,
              "temperature": temperatura, **p["extra"]}
    if json_mode:
        cuerpo["response_format"] = {"type": "json_object"}
    if herramientas:
        cuerpo["tools"] = herramientas
        cuerpo["tool_choice"] = "auto"
    headers = {"Authorization": f"Bearer {p['clave']}"} if p["clave"] else {}
    repetir = lambda **kw: _peticion(s, p, mensajes, max_tokens, temperatura, json_mode,  # noqa: E731
                                     herramientas, **kw)
    timeout = TIMEOUT_BUSQUEDA if herramientas else TIMEOUT
    async with s.post(f"{p['url']}/chat/completions", json=cuerpo, headers=headers, timeout=timeout) as r:
        texto_error = "" if r.status < 400 else await r.text()
        retry_after = r.headers.get("retry-after")
        if r.status == 400 and "include_reasoning" in texto_error:
            p["extra"].pop("include_reasoning", None)
            return await repetir()
        if r.status == 400 and p["extra"] and "reasoning" in texto_error.lower() and not herramientas:
            p["extra"] = {}  # este modelo no acepta el parámetro: se quita y se reintenta
            return await repetir()
        if r.status in (500, 502, 503) and not reintento:
            await asyncio.sleep(4)  # saturación momentánea: un reintento antes de pasar al siguiente
            return await repetir(reintento=True)
        if r.status in (500, 502, 503):
            # sigue saturado: se aparta 10 minutos para no gastar peticiones del día en errores
            _apartado_hasta[p["nombre"]] = time.time() + 600
            raise RuntimeError(f"{r.status} (apartado 10 min): {texto_error[:200]}")
        if r.status >= 400 and r.status != 429:
            raise RuntimeError(f"{r.status}: {texto_error[:300]}")
        if r.status != 429:
            datos = await r.json(content_type=None)
    if r.status == 429:
        espera = segundos_de_espera(texto_error, retry_after)
        if es_limite_diario(texto_error):
            # cupo del día agotado: apartar este modelo lo que diga el proveedor (mínimo 10 min, máximo 1 h)
            _apartado_hasta[p["nombre"]] = time.time() + min(max(espera or 3600, 600), 3600)
            raise RuntimeError(f"429 cupo diario agotado: {texto_error[:200]}")
        # límite por minuto: si la espera es corta, esperar y repetir una vez con el mismo modelo
        espera = espera if espera is not None else 10
        if espera <= config.ESPERA_MAX_LIMITE and not reintento:
            log.info("%s: límite por minuto, espero %.1f s y reintento", p["nombre"], espera)
            await asyncio.sleep(espera + 0.5)
            return await repetir(reintento=True)
        # espera larga (o ya se reintentó): pasar al siguiente proveedor y apartar este solo lo necesario
        _apartado_hasta[p["nombre"]] = time.time() + min(max(espera, 5), 120)
        raise RuntimeError(f"429 límite por minuto: {texto_error[:200]}")
    mensaje = datos["choices"][0]["message"]
    texto = _PENSAMIENTO.sub("", (mensaje.get("content") or "")).strip()
    if not texto:
        raise RuntimeError("respuesta vacía")
    tokens = int((datos.get("usage") or {}).get("total_tokens") or 0)
    return texto, tokens, mensaje


async def _llamar(s, p, mensajes, max_tokens, temperatura, json_mode) -> tuple[str, int]:
    texto, tokens, _ = await _peticion(s, p, mensajes, max_tokens, temperatura, json_mode)
    return texto, tokens


def _error(e: Exception) -> str:
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__  # p.ej. TimeoutError sin mensaje


def _orden(rapido: bool) -> list[dict]:
    """rapido=True: primero el modelo rápido (tareas sencillas como clasificar una pregunta)."""
    return sorted(PROVEEDORES, key=lambda p: p["nombre"] != "Groq rápido") if rapido else PROVEEDORES


async def chat(s: aiohttp.ClientSession, system: str, mensajes: list[dict], max_tokens: int = 600,
               temperatura: float = 0.5, json_mode: bool = False, rapido: bool = False) -> tuple[str, str]:
    """Devuelve (texto, nombre del proveedor que respondió)."""
    todos = [{"role": "system", "content": system}, *mensajes]
    errores = []
    for p in _orden(rapido):
        if _apartado_hasta.get(p["nombre"], 0) > time.time():
            continue
        try:
            texto, tokens = await _llamar(s, p, todos, max_tokens, temperatura, json_mode)
            db.anotar_uso(p["nombre"], tokens)
            return texto, p["nombre"]
        except Exception as e:  # noqa: BLE001
            log.warning("Proveedor %s falló: %s", p["nombre"], _error(e))
            errores.append(f"{p['nombre']}: {_error(e)}")
    raise SinModelo("; ".join(errores) or "No hay proveedores de IA configurados o disponibles")


def puede_buscar() -> bool:
    return any(p["nombre"].startswith("Groq") and "gpt-oss" in p["modelo"] and not p.get("sin_busqueda")
               and _apartado_hasta.get(p["nombre"], 0) <= time.time() for p in PROVEEDORES)


_URL = re.compile(r"https?://[^\s\"'<>)\]\\]+")


async def chat_con_busqueda(s: aiohttp.ClientSession, system: str, mensajes: list[dict],
                            max_tokens: int = 700) -> tuple[str, str, set[str]]:
    """
    Como chat(), pero los modelos gpt-oss de Groq pueden buscar en internet si lo necesitan
    (búsqueda integrada de Groq). Devuelve (texto, proveedor, URLs que aparecieron en la búsqueda).
    Si la búsqueda no está disponible, responde sin ella.
    """
    todos = [{"role": "system", "content": system}, *mensajes]
    errores = []
    for p in PROVEEDORES:
        if _apartado_hasta.get(p["nombre"], 0) > time.time():
            continue
        puede_buscar = p["nombre"].startswith("Groq") and "gpt-oss" in p["modelo"] \
            and not p.get("sin_busqueda")
        if puede_buscar:
            try:
                texto, tokens, mensaje = await _peticion(s, p, todos, max_tokens, 0.4, False,
                                                         herramientas=[{"type": "browser_search"}])
                db.anotar_uso(p["nombre"], tokens)
                usadas = set(_URL.findall(json.dumps(mensaje.get("executed_tools") or [], ensure_ascii=False)))
                return texto, p["nombre"], {u.rstrip(".,;") for u in usadas}
            except Exception as e:  # noqa: BLE001
                log.warning("Búsqueda web con %s falló: %s", p["nombre"], _error(e)[:200])
                if _es_fallo_de_formato(e):
                    try:  # un reintento: suele ser un fallo puntual de Groq
                        texto, tokens, mensaje = await _peticion(s, p, todos, max_tokens, 0.2, False,
                                                                 herramientas=[{"type": "browser_search"}])
                        db.anotar_uso(p["nombre"], tokens)
                        usadas = set(_URL.findall(json.dumps(mensaje.get("executed_tools") or [],
                                                             ensure_ascii=False)))
                        return texto, p["nombre"], {u.rstrip(".,;") for u in usadas}
                    except Exception as e2:  # noqa: BLE001
                        log.warning("Búsqueda web con %s falló otra vez: %s", p["nombre"], _error(e2)[:200])
                        e = e2
                if "429" in str(e):
                    errores.append(f"{p['nombre']}: {_error(e)}")
                    continue
                if any(x in str(e).lower() for x in ("browser_search", "tool", "not supported", "unsupported")):
                    p["sin_busqueda"] = True  # este modelo/cuenta no admite búsqueda: no volver a intentarlo
        try:
            texto, tokens = await _llamar(s, p, todos, max_tokens, 0.4, False)
            db.anotar_uso(p["nombre"], tokens)
            return texto, p["nombre"], set()
        except Exception as e:  # noqa: BLE001
            log.warning("Proveedor %s falló: %s", p["nombre"], _error(e))
            errores.append(f"{p['nombre']}: {_error(e)}")
    raise SinModelo("; ".join(errores) or "No hay proveedores de IA configurados o disponibles")


def _es_fallo_de_formato(e: Exception) -> bool:
    """Groq a veces no sabe leer la llamada del modelo al buscador (output_parse_failed): vale la pena repetir."""
    return "output_parse_failed" in str(e) or "Parsing failed" in str(e)


async def buscar(s: aiohttp.ClientSession, system: str, mensajes: list[dict],
                 max_tokens: int = 700) -> tuple[str, set[str]]:
    """
    Solo búsqueda web, para la investigación de las publicaciones. Usa primero el modelo rápido (gasta menos
    del cupo diario del principal), repite una vez si Groq no entiende la salida del modelo y NO responde sin
    buscar: si no hay búsqueda, devuelve ("", set()) y la investigación sigue por otra vía (Brave).
    """
    todos = [{"role": "system", "content": system}, *mensajes]
    for p in _orden(rapido=True):
        if not (p["nombre"].startswith("Groq") and "gpt-oss" in p["modelo"] and not p.get("sin_busqueda")):
            continue
        for intento in range(2 if p["nombre"] == "Groq rápido" else 1):
            if _apartado_hasta.get(p["nombre"], 0) > time.time():
                break
            try:
                texto, tokens, mensaje = await _peticion(s, p, todos, max_tokens, 0.2, False,
                                                         herramientas=[{"type": "browser_search"}])
                db.anotar_uso(p["nombre"], tokens)
                usadas = set(_URL.findall(json.dumps(mensaje.get("executed_tools") or [], ensure_ascii=False)))
                return texto, {u.rstrip(".,;") for u in usadas}
            except Exception as e:  # noqa: BLE001
                log.warning("Búsqueda web con %s falló (intento %d): %s", p["nombre"], intento + 1, _error(e)[:200])
                if not _es_fallo_de_formato(e):
                    break
    return "", set()


def extraer_json(texto: str) -> dict:
    """Lee el JSON de la respuesta aunque venga rodeado de texto o de ```."""
    try:
        return json.loads(texto)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", texto, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


async def chat_json(s, system: str, mensajes: list[dict], max_tokens: int = 700,
                    temperatura: float = 0.4, rapido: bool = False) -> tuple[dict, str]:
    texto, proveedor = await chat(s, system, mensajes, max_tokens, temperatura, json_mode=True, rapido=rapido)
    try:
        return extraer_json(texto), proveedor
    except (json.JSONDecodeError, ValueError):
        # segundo intento sin modo JSON forzado (algunos modelos lo llevan mal)
        texto, proveedor = await chat(s, system + "\nResponde SOLO con un objeto JSON válido.", mensajes,
                                      max_tokens, temperatura, json_mode=False, rapido=rapido)
        return extraer_json(texto), proveedor
