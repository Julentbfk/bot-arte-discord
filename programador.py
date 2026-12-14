"""
Calendario del bot (hora peninsular española):

  Lunes a sábado  13:00 y 18:00 publica una obra (artes distintas, sin repetir la franja anterior), en cada canal
                  con el formato de su modo: «Dato curioso» u «Obra»
  Domingo         no publica
  Cada noche      02:30 prepara publicaciones para la reserva, hasta tener RESERVA_POR_ARTE por arte.
                  Con canales «dato» se usa la IA: RESERVA_NOCHE como máximo (unos 2 minutos cada una), para no
                  agotar el cupo diario. Si todos los canales son «obra», no se usa IA y se llena entera.

Si el bot se reinicia, una publicación pendiente se hace igualmente si no han pasado 90 minutos.
"""

import asyncio
import datetime
import logging
import random

import canales
import config
import db
import fuentes
import llm
import redaccion
import web

log = logging.getLogger("bot-arte.programador")
MARGEN = datetime.timedelta(minutes=90)
PAUSA_ENTRE_PREPARACIONES = 30  # segundos (con IA)
PAUSA_SIN_IA = 3
_cerrojo_reserva = asyncio.Lock()


def _momento(dia: datetime.date, hora: tuple[int, int]) -> datetime.datetime:
    return datetime.datetime.combine(dia, datetime.time(hora[0], hora[1]), tzinfo=config.ZONA)


async def reponer_reserva(s, objetivo: int, maximo_nuevas: int | None = None) -> int:
    """Prepara publicaciones hasta tener `objetivo` en reserva por cada arte."""
    if _cerrojo_reserva.locked():
        return 0
    async with _cerrojo_reserva:
        con_ia = canales.hay_canales_dato()
        if maximo_nuevas is None:
            maximo_nuevas = objetivo * len(fuentes.ARTES)
        nuevas, intentos = 0, 0
        while nuevas < maximo_nuevas and intentos < maximo_nuevas * 3:
            intentos += 1
            reserva = db.reserva_por_arte(con_ia)
            faltan = [a for a in fuentes.ARTES if reserva.get(a, 0) < objetivo]
            if not faltan:
                break
            arte = min(faltan, key=lambda a: (reserva.get(a, 0), random.random()))
            try:
                pub_id = await redaccion.preparar(s, arte, con_ia=con_ia)
            except llm.SinModelo as e:
                log.warning("Reserva detenida: la IA no está disponible o se agotó el cupo (%s)", e)
                break
            except fuentes.NoEncontrado:
                log.warning("No se encontró material para %s", arte)
                pub_id = None
            if pub_id:
                nuevas += 1
            await asyncio.sleep(PAUSA_ENTRE_PREPARACIONES if con_ia else PAUSA_SIN_IA)
        log.info("Reserva (%s): %d nuevas. Estado: %s", "con IA" if con_ia else "sin IA", nuevas,
                 db.reserva_por_arte(con_ia))
        return nuevas


def elegir_arte() -> tuple[str, bool]:
    """Devuelve (arte, hay_en_reserva). Nunca repite un arte de hoy ni el de la franja anterior."""
    prohibidas = set(db.arte_publicado_hoy())
    ultima = db.ultima_publicada_arte()
    if ultima:
        prohibidas.add(ultima["arte"])
    permitidas = [a for a in fuentes.ARTES if a not in prohibidas] or list(fuentes.ARTES)
    reserva = db.reserva_por_arte(canales.hay_canales_dato())
    con_reserva = [a for a in permitidas if reserva.get(a, 0) > 0]
    if con_reserva:
        return random.choice(con_reserva), True
    return random.choice(permitidas), False


async def _sacar_publicable(s, arte: str, con_texto: bool) -> dict | None:
    """La primera de la reserva que se pueda publicar. En música vuelve a comprobar el vídeo de YouTube:
    si ha dejado de funcionar mientras esperaba en la reserva, se descarta y se prueba la siguiente."""
    saltar: tuple = ()
    for _ in range(5):
        pub = db.sacar_de_reserva(arte, con_texto, saltar)
        if not pub:
            return None
        youtube = pub["extra"].get("youtube")
        if pub["arte"] == "musica" and canales.hay_canales_obra() and not await web.youtube_funciona(s, youtube):
            log.warning("Descartada #%s (%s): su vídeo de YouTube ya no funciona", pub["id"], pub["titulo"])
            db.descartar_publicacion(pub["id"])
            saltar += (pub["id"],)
            continue
        return pub
    return None


async def publicar_arte(bot, arte: str | None = None) -> int | None:
    if arte is None:
        arte, _ = elegir_arte()
    con_texto = canales.hay_canales_dato()
    pub = await _sacar_publicable(bot.sesion, arte, con_texto)
    if not pub:
        pub_id = await redaccion.preparar(bot.sesion, arte)
        pub = db.por_id(pub_id) if pub_id else None
    if not pub:
        log.error("No se pudo preparar ninguna publicación de %s", arte)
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
        for h in config.HORAS_PUBLICACION:
            momento = _momento(hoy, h)
            clave = f"pub-arte-{dia}-{h[0]:02d}{h[1]:02d}"
            if momento <= ahora < momento + MARGEN and not db.tarea_hecha(clave):
                await _tarea(clave, publicar_arte(bot))
    clave = f"noche-{dia}"
    if _momento(hoy, (2, 30)) <= ahora < _momento(hoy, (6, 0)) and not db.tarea_hecha(clave):
        db.marcar_tarea(clave)
        # con IA, pocas por noche (cupo diario); sin IA (todos los canales «obra»), hasta llenar la reserva
        maximo = config.RESERVA_NOCHE if canales.hay_canales_dato() else None
        asyncio.create_task(reponer_reserva(bot.sesion, config.RESERVA_POR_ARTE, maximo_nuevas=maximo))


async def bucle(bot) -> None:
    await bot.wait_until_ready()
    log.info("Programador en marcha (zona %s)", config.ZONA)
    while not bot.is_closed():
        try:
            await ciclo(bot)
        except Exception:  # noqa: BLE001
            log.exception("Error en el programador")
        await asyncio.sleep(30)
