"""
Diagnóstico antes de activar el bot.

    python probar_fuentes.py               # IA + todas las fuentes de todas las artes + noticias
    python probar_fuentes.py ia            # solo los proveedores de IA
    python probar_fuentes.py noticias      # solo los RSS y la agenda de Madrid
    python probar_fuentes.py moda cine     # solo esas artes
    python probar_fuentes.py generar pintura   # genera una publicación completa de prueba (sin publicarla)

Con Docker:  docker compose run --rm bot python probar_fuentes.py
"""

import asyncio
import json
import sys

import config
import fuentes
import llm
import noticias
import web


async def probar_ia(s) -> None:
    print(f"\n=== IA: {llm.descripcion()}")
    for p in llm.PROVEEDORES:
        try:
            texto, _ = await llm._llamar(s, p, [{"role": "user", "content": "¿Quién pintó Las meninas? Una frase."}],
                                         60, 0.2, False)
            print(f"  OK  {p['nombre']}: {texto[:100]}")
        except Exception as e:  # noqa: BLE001
            print(f"  ERR {p['nombre']}: {llm._error(e)}")
    try:
        texto, proveedor, urls = await llm.chat_con_busqueda(
            s, "Responde en dos frases, en español.",
            [{"role": "user", "content": "Busca en internet: ¿qué exposición temporal hay ahora en el Museo del Prado?"}], 300)
        print(f"  {'OK ' if urls else '-- '} Búsqueda web ({proveedor}, {len(urls)} enlaces): {texto[:140]}")
        if not urls:
            print("       (respondió sin buscar en internet: la búsqueda web puede no estar disponible en tu plan)")
    except Exception as e:  # noqa: BLE001
        print(f"  ERR Búsqueda web: {llm._error(e)}")


async def probar_artes(s, artes: list[str]) -> None:
    generadores = [(f.__name__.replace("_desde_", ""), f) for f, _ in fuentes.GENERADORES]
    for arte in artes:
        print(f"\n=== {arte}")
        for nombre, f in generadores:
            for sujeto in ("obra", "persona"):
                try:
                    ficha = await f(s, arte, sujeto)
                except Exception as e:  # noqa: BLE001
                    print(f"  ERR {nombre:10} {sujeto:8} {type(e).__name__}: {str(e)[:120]}")
                    continue
                if ficha:
                    print(f"  OK  {nombre:10} {sujeto:8} {ficha['ficha'][:90]}  "
                          f"[{', '.join(x['nombre'] for x in ficha['fuentes'])}]")


async def probar_noticias(s) -> None:
    cfg = json.loads(config.ARCHIVO_FEEDS.read_text(encoding="utf-8"))
    print("\n=== Noticias (últimas 48 h)")
    for feed in cfg["feeds"]:
        items = await noticias._leer_feed(s, feed)
        print(f"  {'OK ' if items else '-- '} {feed['nombre']:24} {len(items)} noticias")
    agenda = await noticias._agenda_madrid(s, cfg.get("agenda_madrid", ""))
    print(f"  {'OK ' if agenda else '-- '} {'Agenda de Madrid':24} {len(agenda)} eventos próximos")


async def generar(s, arte: str) -> None:
    import db
    import redaccion
    fuentes.es_repetida = db.clave_usada
    pub_id = await redaccion.preparar(s, arte)
    pub = db.por_id(pub_id) if pub_id else None
    if not pub:
        print("No se pudo generar.")
        return
    print(f"\n{redaccion.TIPOS[pub['tipo']]}\n{pub['ficha']}\n\n{pub['cuerpo']}\n\n"
          f"{redaccion.ETIQUETAS[pub['verificacion']]}")
    for f in pub["fuentes"]:
        print(f"  - {f['nombre']}: {f['url']}")
    print("\n(Queda guardada en la reserva y se publicará en una franja de ese arte.)")


async def main() -> None:
    args = sys.argv[1:]
    async with web.nueva_sesion() as s:
        if args[:1] == ["generar"]:
            await generar(s, args[1] if len(args) > 1 else "pintura")
            return
        if not args or "ia" in args:
            await probar_ia(s)
        artes = [a for a in args if a in fuentes.ARTES] or ([] if args else list(fuentes.ARTES))
        if artes:
            await probar_artes(s, artes)
        if not args or "noticias" in args:
            await probar_noticias(s)


if __name__ == "__main__":
    asyncio.run(main())
