"""
Calendario del bot (hora peninsular española):

  Lunes a sábado  07:00 prepara el newsletter · 08:00 lo publica
                  13:00 y 18:00 publica arte (artes distintas, sin repetir la franja anterior)
  Domingo         no publica
  Cada noche      02:30 prepara publicaciones para la reserva (RESERVA_NOCHE como máximo, unos 2 minutos cada una),
                  hasta tener RESERVA_POR_ARTE por arte. Repartirlo cada noche evita agotar el cupo diario de la IA.

Si el bot se reinicia, una publicación pendiente se hace igualmente si no han pasado 90 minutos.
"""

import asyncio
import datetime
import logging
import random

import config
import db
import fuentes
import llm
import noticias
import redaccion

log = logging.getLogger("bot-arte.programador")
MARGEN = datetime.timedelta(minutes=90)
PAUSA_ENTRE_PREPARACIONES = 30  # segundos
_cerrojo_reserva = asyncio.Lock()


def _momento(dia: datetime.date, hora: tuple[int, int]) -> datetime.datetime:
    return datetime.datetime.combine(dia, datetime.time(hora[0], hora[1]), tzinfo=config.ZONA)


async def reponer_reserva(s, objetivo: int, maximo_nuevas: int | None = None) -> int:
    """Prepara publicaciones hasta tener `objetivo` en reserva por cada arte."""
    if _cerrojo_reserva.locked():
        return 0
    async with _cerrojo_reserva:
        nuevas = 0
        while maximo_nuevas is None or nuevas < maximo_nuevas:
            reserva = db.reserva_por_arte()
            faltan = [a for a in fuentes.ARTES if reserva.get(a, 0) < objetivo]
            if not faltan:
                break
            arte = min(faltan, key=lambda a: (reserva.get(a, 0), random.random()))
            try:
                pub_id = await redaccion.preparar(s, arte)
            except llm.SinModelo as e:
                log.warning("Reserva detenida: la IA no está disponible o se agotó el cupo (%s)", e)
                break
            except fuentes.NoEncontrado:
                log.warning("No se encontró material para %s", arte)
                pub_id = None
            if pub_id:
                nuevas += 1
            await asyncio.sleep(PAUSA_ENTRE_PREPARACIONES)
        log.info("Reserva: %d nuevas. Estado: %s", nuevas, db.reserva_por_arte())
        return nuevas


def elegir_arte() -> tuple[str, bool]:
    """Devuelve (arte, hay_en_reserva). Nunca repite un arte de hoy ni el de la franja anterior."""
    prohibidas = set(db.arte_publicado_hoy())
    ultima = db.ultima_publicada_arte()
    if ultima:
        prohibidas.add(ultima["arte"])
    permitidas = [a for a in fuentes.ARTES if a not in prohibidas] or list(fuentes.ARTES)
    reserva = db.reserva_por_arte()
    con_reserva = [a for a in permitidas if reserva.get(a, 0) > 0]
    if con_reserva:
        return random.choice(con_reserva), True
    return random.choice(permitidas), False


async def publicar_arte(bot, arte: str | None = None) -> int | None:
    if arte is None:
        arte, _ = elegir_arte()
    pub = db.sacar_de_reserva(arte)
    if not pub:
        pub_id = await redaccion.preparar(bot.sesion, arte)
        pub = db.por_id(pub_id) if pub_id else None
    if not pub:
        log.error("No se pudo preparar ninguna publicación de %s", arte)
        return None
    return await bot.enviar(pub)


async def publicar_newsletter(bot, dia: str) -> int | None:
    pub = db.newsletter_lista(dia)
    if not pub:
        pub_id = await noticias.preparar_newsletter(bot.sesion, dia)
        pub = db.por_id(pub_id) if pub_id else None
    if not pub:
        log.error("No hay newsletter para %s", dia)
        return None
    return await bot.enviar(pub)


async def _tarea(clave: str, coro) -> None:
    """Ejecuta una tarea una sola vez (aunque el bot se reinicie) y registra errores."""
    db.marcar_tarea(clave)
    try:
        await coro
    except Exception:  # noqa: BLE001
        log.exception("Error en la tarea %s", clave)


async def ciclo(bot) -> None:
    ahora = db.ahora()
    hoy = ahora.date()
    dia = hoy.isoformat()

    if ahora.weekday() != config.DIA_DESCANSO:
        hora_news = _momento(hoy, config.HORA_NEWSLETTER)
        clave = f"prep-news-{dia}"
        if hora_news - datetime.timedelta(hours=1) <= ahora < hora_news and not db.tarea_hecha(clave):
            await _tarea(clave, noticias.preparar_newsletter(bot.sesion, dia))
        clave = f"pub-news-{dia}"
        if hora_news <= ahora < hora_news + MARGEN and not db.tarea_hecha(clave):
            await _tarea(clave, publicar_newsletter(bot, dia))
        for h in config.HORAS_PUBLICACION:
            momento = _momento(hoy, h)
            clave = f"pub-arte-{dia}-{h[0]:02d}{h[1]:02d}"
            if momento <= ahora < momento + MARGEN and not db.tarea_hecha(clave):
                await _tarea(clave, publicar_arte(bot))
    clave = f"noche-{dia}"
    if _momento(hoy, (2, 30)) <= ahora < _momento(hoy, (6, 0)) and not db.tarea_hecha(clave):
        db.marcar_tarea(clave)
        asyncio.create_task(reponer_reserva(bot.sesion, config.RESERVA_POR_ARTE,
                                            maximo_nuevas=config.RESERVA_NOCHE))


async def bucle(bot) -> None:
    await bot.wait_until_ready()
    log.info("Programador en marcha (zona %s)", config.ZONA)
    while not bot.is_closed():
        try:
            await ciclo(bot)
        except Exception:  # noqa: BLE001
            log.exception("Error en el programador")
        await asyncio.sleep(30)
