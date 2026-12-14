"""
Newsletter de las 8:00: 3 noticias breves de actualidad artística.

1. Lee los RSS de feeds.json (últimas 48 h) y la agenda abierta del Ayuntamiento de Madrid.
2. El modelo elige 3 siguiendo las prioridades del canal.
3. Para cada una se descarga el artículo original y el modelo escribe un resumen propio
   con los datos prácticos (fechas, países, precios, dónde comprar), solo si aparecen en el artículo.
"""

import asyncio
import calendar
import datetime
import json
import logging
import random
import re

import feedparser

import config
import db
import llm
import web

log = logging.getLogger("bot-arte.noticias")
HORAS_ANTIGUEDAD = 48


def _cargar_feeds() -> dict:
    return json.loads(config.ARCHIVO_FEEDS.read_text(encoding="utf-8"))


async def _leer_feed(s, feed: dict) -> list[dict]:
    try:
        async with s.get(feed["url"], timeout=web.aiohttp.ClientTimeout(total=20)) as r:
            r.raise_for_status()
            contenido = await r.read()
    except Exception as e:  # noqa: BLE001
        log.info("Feed %s no disponible: %s", feed["nombre"], e)
        return []
    datos = await asyncio.to_thread(feedparser.parse, contenido)
    limite = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=HORAS_ANTIGUEDAD)
    items = []
    for e in datos.entries[:40]:
        fecha_t = e.get("published_parsed") or e.get("updated_parsed")
        if not fecha_t:
            continue
        fecha = datetime.datetime.fromtimestamp(calendar.timegm(fecha_t), datetime.timezone.utc)
        url = e.get("link", "")
        if fecha < limite or not url or db.noticia_vista(url):
            continue
        items.append({"titulo": web.limpiar(e.get("title")), "resumen": web.recortar(web.limpiar(
            e.get("summary") or e.get("description")), 280), "url": url, "fuente": feed["nombre"],
            "temas": feed.get("temas", []), "ambito": feed.get("ambito", "espana"), "fecha": fecha.isoformat()})
    return items


async def _agenda_madrid(s, url: str) -> list[dict]:
    """Eventos culturales municipales de Madrid de los próximos 10 días (datos abiertos)."""
    if not url:
        return []
    try:
        datos = await web.get_json(s, url, timeout=web.aiohttp.ClientTimeout(total=40))
    except Exception as e:  # noqa: BLE001
        log.info("Agenda de Madrid no disponible: %s", e)
        return []
    hoy = db.ahora().date()
    items = []
    for ev in datos.get("@graph", []):
        inicio = str(ev.get("dtstart", ""))[:10]
        try:
            dia = datetime.date.fromisoformat(inicio)
        except ValueError:
            continue
        enlace = ev.get("link") or ""
        if not (hoy <= dia <= hoy + datetime.timedelta(days=10)) or not enlace or db.noticia_vista(enlace):
            continue
        lugar = ev.get("event-location") or ""
        resumen = web.recortar(web.limpiar(ev.get("description")), 250)
        items.append({"titulo": web.limpiar(ev.get("title")), "resumen": f"{inicio} · {lugar} · {resumen}",
                      "url": enlace, "fuente": "Agenda del Ayuntamiento de Madrid", "temas": ["agenda"],
                      "ambito": "madrid", "fecha": inicio, "texto_base": web.limpiar(json.dumps(
                          {k: ev.get(k) for k in ("title", "description", "dtstart", "dtend", "event-location",
                                                  "price", "free", "audience")}, ensure_ascii=False))})
    random.shuffle(items)
    return items[:15]


async def recoger_candidatas(s) -> list[dict]:
    cfg = _cargar_feeds()
    listas = await asyncio.gather(*[_leer_feed(s, f) for f in cfg.get("feeds", [])],
                                  _agenda_madrid(s, cfg.get("agenda_madrid", "")))
    candidatas = [i for lista in listas for i in lista]
    # sin duplicados por URL, más recientes primero, como mucho 12 por fuente y 70 en total
    vistas, por_fuente, salida = set(), {}, []
    for c in sorted(candidatas, key=lambda c: c["fecha"], reverse=True):
        if c["url"] in vistas or por_fuente.get(c["fuente"], 0) >= 12 or es_anuncio(c["titulo"]):
            continue
        vistas.add(c["url"])
        por_fuente[c["fuente"]] = por_fuente.get(c["fuente"], 0) + 1
        salida.append(c)
    return salida[:70]


SYSTEM_SELECCION = """Eres el editor de un newsletter sobre ARTE para un servidor de Discord de España.
El público son fans de los VIDEOJUEGOS y del CINE vistos como arte; la mayoría vive en MADRID y BARCELONA.
Recibirás una lista numerada de noticias candidatas. Elige exactamente 3, por este orden de prioridad:

1. Videojuegos y cine como arte y como oficio:
   - proceso creativo: dirección de arte, concept art, animación, efectos visuales, dirección de fotografía,
     diseño de sonido, música, montaje;
   - interpretación: actores y actrices de voz, captura de movimiento, trabajo de los intérpretes;
   - tecnología e IA en la creación: motores, herramientas, técnicas, y los debates sobre la IA en el oficio;
   - artistas, estudios y cineastas emergentes; festivales;
   - eventos culturales con información práctica: conciertos sinfónicos, exposiciones, giras, con fechas,
     lugares, precios y venta de entradas.
2. Exposiciones, conciertos y eventos artísticos en España, sobre todo en Madrid y Barcelona.
3. Algo interesante de otra región española o de otra arte (música, teatro, arquitectura, pintura,
   fotografía, escultura, moda).

DESCARTA SIEMPRE: anuncios o fechas de lanzamiento de juegos, tráilers, estrenos y cartelera, taquilla,
ventas, ofertas y descuentos, análisis o notas de juegos y películas, rumores, filtraciones, cotilleos,
fichajes y resultados de empresas.
Intenta que las 3 sean de temas distintos.
Responde en JSON: {"elegidas": [número, número, número]}"""

SYSTEM_REDACCION = """Escribes una noticia breve para un newsletter sobre arte en Discord, en español de España.
Recibirás el título, la fuente y el TEXTO del artículo original.
Escribe con tus propias palabras (no copies frases del artículo):
- "titular": máximo 12 palabras, informativo.
- "texto": 2-4 frases. Destaca el ángulo artístico o técnico (cómo se hizo, quién lo hizo, qué técnica o
  herramienta se usó). Si es un evento, incluye TODOS los datos prácticos que aparezcan: fechas, ciudades o
  países, precios, dónde y cuándo se compran las entradas. Así el lector no necesita abrir el enlace.
- Usa SOLO datos que estén en el texto. Si algo no aparece (por ejemplo el precio), no lo menciones ni lo inventes.
- "emoji": un emoji adecuado al tema.
Responde en JSON: {"titular": "...", "texto": "...", "emoji": "..."}"""

# Filtro previo barato: titulares que casi seguro son anuncios comerciales (el editor descarta el resto)
_DESCARTE = re.compile(r"\b(tr[aá]iler|teaser|fecha de (lanzamiento|estreno)|ya tiene fecha|llega el \d|"
                       r"estrenos? de la semana|cartelera|taquilla|box office|oferta|rebaja|descuento|gratis en|"
                       r"black friday|cyber monday|release date|launch(es)? (on|in)|deal|sale\b|review|an[aá]lisis de|"
                       r"rumor|filtra(do|ción)|leak)", re.I)


def es_anuncio(titulo: str) -> bool:
    return bool(_DESCARTE.search(titulo or ""))


async def preparar_newsletter(s, dia: str) -> int | None:
    """Prepara el newsletter del día y lo deja en estado 'lista'. Devuelve su id o None."""
    if db.newsletter_lista(dia):
        return db.newsletter_lista(dia)["id"]
    candidatas = await recoger_candidatas(s)
    if len(candidatas) < 3:
        log.warning("Solo hay %d noticias candidatas; no se prepara newsletter", len(candidatas))
        return None
    lista = "\n".join(f"{i}. [{c['ambito']} · {', '.join(c['temas'])} · {c['fuente']}] {c['titulo']} — {c['resumen']}"
                      for i, c in enumerate(candidatas, 1))
    seleccion, _ = await llm.chat_json(s, SYSTEM_SELECCION, [{"role": "user", "content": lista}], 120, 0.2)
    elegidas = []
    for n in seleccion.get("elegidas", []):
        try:
            n = int(n)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(candidatas) and candidatas[n - 1] not in elegidas:
            elegidas.append(candidatas[n - 1])
    elegidas = elegidas[:3]
    if not elegidas:
        return None

    items, fuentes = [], []
    await asyncio.sleep(15)
    for c in elegidas:
        texto = c.get("texto_base") or await web.texto_de_pagina(s, c["url"], 3500) or c["resumen"]
        entrada = f"TÍTULO: {c['titulo']}\nFUENTE: {c['fuente']}\n\nTEXTO:\n{texto}"
        try:
            red, _ = await llm.chat_json(s, SYSTEM_REDACCION, [{"role": "user", "content": entrada}], 350, 0.4)
        except Exception as e:  # noqa: BLE001
            log.warning("No se pudo redactar la noticia %s: %s", c["url"], e)
            continue
        items.append({"titular": red.get("titular") or c["titulo"], "texto": red.get("texto", ""),
                      "emoji": red.get("emoji") or "📰", "url": c["url"], "fuente": c["fuente"]})
        fuentes.append({"nombre": c["fuente"], "url": c["url"], "texto": web.recortar(texto, 2000),
                        "nivel": web.nivel_de(c["url"]), "familia": f"web:{web.dominio(c['url'])}"})
        await asyncio.sleep(15)  # límite de tokens por minuto del plan gratuito
    if not items:
        return None
    db.marcar_noticias([c["url"] for c in elegidas])
    fecha = datetime.date.fromisoformat(dia)
    clave = f"newsletter:{dia}"
    if db.clave_usada(clave):  # ya hubo uno hoy (p.ej. una prueba con /publicar-ahora)
        clave = f"{clave}:{db.ahora().strftime('%H%M%S')}"
    return db.guardar_publicacion({
        "clase": "newsletter", "tipo": "newsletter", "arte": None, "clave": clave,
        "titulo": f"Newsletter del {fecha.day}/{fecha.month}/{fecha.year}",
        "ficha": "", "cuerpo": "", "verificacion": "", "fuentes": fuentes, "imagen": None,
        "extra": {"items": items}})
