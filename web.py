"""Utilidades web: sesión HTTP, texto de páginas, niveles de fiabilidad por dominio y búsqueda (Brave, opcional)."""

import asyncio
import html
import json
import logging
import re
import time
from urllib.parse import urlparse

import aiohttp
import trafilatura

import config

log = logging.getLogger("bot-arte.web")
USER_AGENT = f"BotArteDiscord/5.0 (+{config.CONTACTO})"
TIMEOUT = aiohttp.ClientTimeout(total=30)

# Nivel 1: instituciones, museos, enciclopedias. Nivel 2: medios con redacción. Resto: nivel 3.
_NIVEL_1 = (".gob.es", ".gov", ".gov.uk", ".edu", ".museum", ".ac.uk", "museodelprado.es", "museoreinasofia.es",
            "museothyssen.org", "metmuseum.org", "moma.org", "tate.org.uk", "louvre.fr", "musee-orsay.fr",
            "rijksmuseum.nl", "britannica.com", "rae.es", "bne.es", "unesco.org", "europeana.eu",
            "artic.edu", "clevelandart.org", "vam.ac.uk", "cervantesvirtual.com", "nga.gov",
            "nationalgallery.org.uk", "smarthistory.org", "artsandculture.google.com", "khanacademy.org",
            "guggenheim.org", "guggenheim-bilbao.eus", "museupicasso.bcn.cat", "mnac.cat")
_NIVEL_2 = ("elpais.com", "elmundo.es", "lavanguardia.com", "abc.es", "rtve.es", "eldiario.es", "europapress.es",
            "efe.com", "elperiodico.com", "20minutos.es", "theguardian.com", "nytimes.com", "bbc.com", "bbc.co.uk",
            "archdaily.com", "archdaily.cl", "dezeen.com",
            "pitchfork.com", "rollingstone.com", "mondosonoro.com", "jenesaispop.com",
            "hyperallergic.com", "artnews.com", "masdearte.com", "elcultural.com",
            "smithsonianmag.com", "nationalgeographic.com", "nationalgeographic.com.es",
            "allmusic.com", "time.com", "theatlantic.com", "newyorker.com", "lemonde.fr")
_EXCLUIDOS = ("wikipedia.org", "wikidata.org", "wikimedia.org", "pinterest.", "facebook.com", "instagram.com",
              "tiktok.com", "twitter.com", "x.com", "youtube.com", "quora.com", "amazon.")


def nueva_sesion() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(headers={"User-Agent": USER_AGENT, "AIC-User-Agent": USER_AGENT})


def dominio(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def _termina(d: str, lista: tuple) -> bool:
    for x in lista:
        if x.startswith("."):
            if d.endswith(x):
                return True
        elif d == x or d.endswith("." + x):
            return True
    return False


# Palabras que delatan una institución cultural (museos, galerías, fundaciones, archivos...) en el dominio
_INSTITUCION = ("museum", "museo", "musee", "museu", "muzeum", "kunsthalle", "kunst", "gallery", "galleria",
                "galeria", "galerie", "fundacion", "fundacio", "foundation", "stiftung", "fondation", "archive",
                "archivo", "biblioteca", "library", "filmoteca", "cinematheque", "philharmon", "opera", "teatro",
                "theatre", "theater", "academia", "academy", "conservatorio", "bienal", "biennale")


def nivel_de(url: str) -> int:
    d = dominio(url)
    if _termina(d, _NIVEL_1) or any(x in d for x in _INSTITUCION):
        return 1
    if _termina(d, _NIVEL_2):
        return 2
    return 3


def excluido(url: str) -> bool:
    d = dominio(url)
    return any(x in d for x in _EXCLUIDOS)


def limpiar(texto) -> str:
    if not texto:
        return ""
    if isinstance(texto, list):
        texto = " ".join(str(t) for t in texto)
    texto = html.unescape(re.sub(r"<[^>]+>", " ", str(texto)))
    return re.sub(r"[ \t\r\f\v]+", " ", texto).strip()


def recortar(texto: str, maximo: int) -> str:
    texto = re.sub(r"\n{3,}", "\n\n", texto or "").strip()
    if len(texto) > maximo:
        texto = texto[:maximo].rsplit(" ", 1)[0] + "…"
    return texto


_cerrojo_wikimedia = asyncio.Lock()
_ultima_wikimedia = [0.0]
PAUSA_WIKIMEDIA = 1.0  # segundos mínimos entre consultas a Wikipedia/Wikidata


async def _turno_wikimedia(url: str) -> None:
    """Wikimedia limita a quien consulta muy seguido: una consulta cada segundo como mucho."""
    if "wikipedia.org" not in url and "wikidata.org" not in url:
        return
    async with _cerrojo_wikimedia:
        espera = _ultima_wikimedia[0] + PAUSA_WIKIMEDIA - time.monotonic()
        if espera > 0:
            await asyncio.sleep(espera)
        _ultima_wikimedia[0] = time.monotonic()


async def get_json(s: aiohttp.ClientSession, url: str, params=None, **kw):
    timeout = kw.pop("timeout", TIMEOUT)
    for intento in range(4):
        await _turno_wikimedia(url)
        try:
            async with s.get(url, params=params, timeout=timeout, **kw) as r:
                if r.status in (429, 503) and intento < 3:
                    espera = float(r.headers.get("Retry-After", "0") or 0) or 5 * (intento + 1)
                    log.info("%s respondió %s; reintento en %.0f s", dominio(url), r.status, espera)
                    await asyncio.sleep(min(espera, 60))
                    continue
                r.raise_for_status()
                cuerpo = await r.read()
            return json.loads(cuerpo)
        except (aiohttp.ClientPayloadError, json.JSONDecodeError):
            if intento >= 1:
                raise
            await asyncio.sleep(5)  # respuesta cortada a medias: un reintento
    raise RuntimeError(f"Sin respuesta de {dominio(url)}")


async def texto_de_pagina(s: aiohttp.ClientSession, url: str, maximo: int = 3500) -> str:
    """Descarga una página y extrae su texto principal (sin menús ni publicidad)."""
    try:
        async with s.get(url, timeout=aiohttp.ClientTimeout(total=20),
                         headers={"Accept": "text/html,application/xhtml+xml"}) as r:
            if r.status >= 400 or "html" not in r.headers.get("Content-Type", "html"):
                return ""
            contenido = await r.text(errors="ignore")
    except Exception as e:  # noqa: BLE001
        log.info("No se pudo leer %s: %s", url, e)
        return ""
    texto = await asyncio.to_thread(trafilatura.extract, contenido, include_comments=False,
                                    include_tables=True, favor_precision=True)
    return recortar(texto or "", maximo)


async def buscar_web(s: aiohttp.ClientSession, consulta: str, n: int = 8) -> list[dict]:
    """Búsqueda web con Brave (opcional: necesita BRAVE_API_KEY). Devuelve [{url, titulo, resumen}]."""
    if not config.BRAVE_API_KEY:
        return []
    datos = await get_json(s, "https://api.search.brave.com/res/v1/web/search",
                           {"q": consulta, "count": str(n)},
                           headers={"X-Subscription-Token": config.BRAVE_API_KEY, "Accept": "application/json"})
    return [{"url": r.get("url", ""), "titulo": limpiar(r.get("title")), "resumen": limpiar(r.get("description"))}
            for r in (datos.get("web") or {}).get("results", []) if r.get("url")]


# ---------------------------------------------------------------- YouTube (música en modo obra)
def url_youtube(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


async def youtube_funciona(s: aiohttp.ClientSession, video_id: str | None) -> bool:
    """
    Pregunta a YouTube (oEmbed) si el vídeo existe, es público y se puede reproducir fuera de YouTube,
    que es lo que necesita Discord para mostrar el reproductor. 200 = sí; 401/403 = reproducción externa
    desactivada o privado; 404 = borrado.
    """
    if not video_id or not re.fullmatch(r"[\w-]{6,20}", video_id):
        return False
    try:
        async with s.get("https://www.youtube.com/oembed", params={"url": url_youtube(video_id), "format": "json"},
                         timeout=TIMEOUT) as r:
            return r.status == 200
    except Exception as e:  # noqa: BLE001
        log.info("No se pudo comprobar el vídeo de YouTube %s: %s", video_id, e)
        return False

