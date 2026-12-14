"""
Diagnóstico antes de activar el bot.

    python probar_fuentes.py                     # IA + todas las fuentes de todas las artes
    python probar_fuentes.py ia                  # solo los proveedores de IA
    python probar_fuentes.py pintura musica      # solo esas artes
    python probar_fuentes.py generar pintura 3   # 3 publicaciones de prueba según los modos de tus canales
    python probar_fuentes.py generar musica 3 obra   # forzar modo «obra» (sin IA; en música, con YouTube)
    python probar_fuentes.py generar musica 3 dato   # forzar «Dato curioso» (con IA)

Con Docker:  docker compose run --rm bot python probar_fuentes.py
"""

import asyncio
import logging
import sys

import fuentes
import llm
import web

# Mostrar los motivos de descarte y las llamadas a la IA (no los mensajes internos de las librerías)
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("bot-arte").setLevel(logging.INFO)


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
            [{"role": "user", "content": "Busca en internet: ¿qué técnica usó Velázquez en Las meninas?"}], 300)
        print(f"  {'OK ' if urls else '-- '} Búsqueda web ({proveedor}, {len(urls)} enlaces): {texto[:140]}")
        if not urls:
            print("       (respondió sin buscar en internet: sin búsqueda web el bot casi nunca reunirá 3 fuentes;"
                  " configura BRAVE_API_KEY o revisa el plan de Groq)")
    except Exception as e:  # noqa: BLE001
        print(f"  ERR Búsqueda web: {llm._error(e)}")


async def probar_artes(s, artes: list[str]) -> None:
    generadores = [(f.__name__.replace("_desde_", ""), f) for f, _ in fuentes.GENERADORES]
    for arte in artes:
        print(f"\n=== {arte}")
        for nombre, f in generadores:
            for sujeto in ("obra", "tema"):
                try:
                    ficha = await f(s, arte, sujeto)
                except Exception as e:  # noqa: BLE001
                    print(f"  ERR {nombre:10} {sujeto:5} {type(e).__name__}: {str(e)[:120]}")
                    continue
                if ficha:
                    print(f"  OK  {nombre:10} {sujeto:5} {ficha['ficha'][:80]}  "
                          f"[{'con imagen' if ficha.get('imagen') else 'SIN IMAGEN'}; "
                          f"{', '.join(x['nombre'] for x in ficha['fuentes'])}]")


async def generar(s, arte: str, cuantas: int, forzar: str | None = None) -> None:
    import canales
    import db
    import redaccion
    fuentes.es_repetida = db.clave_usada
    con_ia = {"obra": False, "dato": True}.get(forzar, canales.hay_canales_dato())
    solo_obras = True if forzar == "obra" else (False if forzar == "dato" else canales.hay_canales_obra())
    fuentes.necesita_youtube = lambda: solo_obras
    print(f"\nPreparación {'con IA («Dato curioso»)' if con_ia else 'sin IA (solo la obra)'}"
          f"{' · solo obras, sin estilos' if solo_obras else ''}")
    for n in range(1, cuantas + 1):
        print(f"\n--- {n}/{cuantas} ({arte}) preparando…{' (unos 2 minutos)' if con_ia else ''}")
        try:
            pub_id = await redaccion.preparar(s, arte, con_ia=con_ia, solo_obras=solo_obras)
        except llm.SinModelo:
            print("\nParo: la IA no está disponible o se ha agotado el cupo diario de todos los proveedores.\n"
                  "Los cupos de Groq se recuperan poco a poco a lo largo de 24 horas; vuelve a probar más tarde.")
            break
        except fuentes.NoEncontrado:
            print("No se encontró material para ese arte.")
            continue
        pub = db.por_id(pub_id) if pub_id else None
        if not pub:
            print("No se pudo generar (arriba están los motivos de descarte).")
            continue
        e = pub["extra"]
        enlace = e.get("enlace") or fuentes.mejor_enlace(pub["fuentes"])
        print(f"\n[Modo «obra»]  #0000 · {fuentes.ARTES[arte]['nombre']}\n**{pub['ficha']}**\n"
              f"🔗 Más información: {enlace['nombre'] + ' ' + enlace['url'] if enlace else '—'}\n"
              f"🖼️ {pub['imagen'] or 'sin imagen'}"
              + (f"\n🎧 https://www.youtube.com/watch?v={e['youtube']}" if e.get("youtube") else ""))
        if pub["cuerpo"]:
            print(f"\n[Modo «dato»]  {redaccion.titulo_embed(arte, 0)}\n{pub['cuerpo']}\n"
                  f"{redaccion.ETIQUETAS[pub['verificacion']]}\n"
                  f"[{e.get('palabras')} palabras, {e.get('caracteres')} caracteres · curiosidad {e.get('curiosidad')}, "
                  f"rareza {e.get('rareza')} · {len(pub['fuentes'])} fuentes]")
            for f in pub["fuentes"]:
                print(f"  - {f['nombre']}: {f['url']}")
    uso = db.uso_hoy()
    if uso:
        print("\nUso de la IA hoy: " + " · ".join(f"{u['proveedor']}: {u['llamadas']} llamadas, {u['tokens']:,} tokens"
                                                  for u in uso))
    print("\n(Quedan guardadas en la reserva y se publicarán en una franja de ese arte.)")


async def main() -> None:
    args = sys.argv[1:]
    async with web.nueva_sesion() as s:
        if args[:1] == ["generar"]:
            arte = args[1] if len(args) > 1 else "pintura"
            cuantas = int(args[2]) if len(args) > 2 and args[2].isdigit() else 1
            forzar = next((a for a in args[2:] if a in ("obra", "dato")), None)
            await generar(s, arte, cuantas, forzar)
            return
        if not args or "ia" in args:
            await probar_ia(s)
        artes = [a for a in args if a in fuentes.ARTES] or ([] if args else list(fuentes.ARTES))
        if artes:
            await probar_artes(s, artes)


if __name__ == "__main__":
    asyncio.run(main())
