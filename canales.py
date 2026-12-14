"""
Canales donde publica el bot y el modo de cada uno (desde la v6):

  dato -> «Dato curioso»: ficha, texto corto, verificación, fuentes e imagen
  obra -> solo la obra: ficha, imagen, enlace «Más información» y, en música, el vídeo de YouTube

Salen del .env (CANALES=id:modo,...) y de los añadidos desde el canal gestor con /canal (base de datos).
Si un canal está en los dos sitios, manda el .env.
"""

import config
import db


def modos() -> dict[int, str]:
    """{id del canal: modo}, sin repetir."""
    salida = {int(c["canal_id"]): (c.get("modo") or "dato") for c in db.canales()}
    salida.update(config.MODOS_ENV)
    return salida


def hay_canales_dato() -> bool:
    """Si algún canal es «dato», las publicaciones necesitan texto (y la IA). Sin canales, se asume que sí."""
    m = modos()
    return not m or "dato" in m.values()


def hay_canales_obra() -> bool:
    return "obra" in modos().values()


NOMBRE_MODO = {"dato": "Dato curioso", "obra": "Obra"}
