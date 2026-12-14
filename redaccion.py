"""
Prepara publicaciones de arte en cinco pasos:

  1. Elegir el tema (fuentes.obtener_ficha): Wikidata, museos, IGDB, Europeana...
  2. Investigar (fuentes.investigar): búsqueda web y lectura de 2-3 páginas fiables, además de Wikipedia.
  3. Analizar: el modelo extrae 4-8 hallazgos del material y los clasifica (significado, coste para el autor,
     repercusión, contexto, anécdota, técnica). Se puntúan y se elige el mejor y sus apoyos.
  4. Redactar: un texto de 4-6 frases construido alrededor del hallazgo principal.
  5. Verificar frase a frase: se quitan las frases que ninguna fuente confirma y se pone la etiqueta:
       ✅ Contrastado        -> cada frase la confirman 2 fuentes independientes
       ℹ️ Una fuente fiable  -> cada frase la confirma al menos una fuente de nivel 1 o 2
       ⚠️ Sin confirmar      -> alguna frase solo la confirma una fuente de nivel 3 (blogs, foros...)
     Si una fuente contradice el texto, o queda demasiado poco, se descarta y se prepara otra.
"""

import asyncio
import logging
import random
import re

import db
import fuentes
import llm

log = logging.getLogger("bot-arte.redaccion")

TIPOS = {"sabias": "¿Sabías que…?", "obra": "¿Conocías esta obra?", "autor": "¿Conocías a este autor/a?"}
OBRA_POR_ARTE = {"moda": "¿Conocías esta pieza?", "arquitectura": "¿Conocías este edificio?",
                 "videojuegos": "¿Conocías este juego?", "cine": "¿Conocías esta película?"}
ETIQUETAS = {"contrastado": "✅ Contrastado en varias fuentes", "una": "ℹ️ Basado en una fuente fiable",
             "sin_confirmar": "⚠️ Dato sin confirmar: tómalo con cautela"}
# Pausa entre llamadas a la IA: el plan gratuito de Groq admite unos 8.000 tokens por minuto
PAUSA_ENTRE_LLAMADAS = 20


def nombre_tipo(arte: str, tipo: str, sujeto: str | None = None, titulo: str = "") -> str:
    """El encabezado depende de qué trata la publicación: una persona, una obra, un evento o un tema."""
    sujeto = sujeto or {"autor": "persona", "obra": "obra"}.get(tipo, "tema")
    if sujeto == "persona":
        nombre = re.sub(r"\s*\(.*?\)", "", titulo).strip()  # «Richard Meier (arquitecto)» -> «Richard Meier»
        return f"¿Conocías a {nombre}?" if nombre and len(nombre) <= 45 else TIPOS["autor"]
    if sujeto == "obra":
        return OBRA_POR_ARTE.get(arte, TIPOS["obra"])
    if sujeto == "evento":
        return "¿Conocías este evento?"
    return TIPOS["sabias"]


# ----------------------------------------------------------------------------- 3. Análisis
SYSTEM_ANALISIS = """Eres crítico e historiador del arte. Lee el MATERIAL (fuentes numeradas) y extrae entre 4 y 8
HALLAZGOS: datos concretos que aparezcan en el material y ayuden a entender de verdad la obra, la persona o el tema.
Clasifica cada hallazgo en una categoría:
- "significado": qué representa, qué simboliza, qué transmite o qué quiso expresar.
- "coste": lo que le costó al autor: circunstancias vitales, dificultades, sacrificios, rechazo, pérdidas.
- "repercusion": cómo se recibió, a quién influyó, qué cambió, su legado hasta hoy.
- "contexto": el momento histórico o personal en que nació.
- "anecdota": una historia curiosa de su creación o de la vida del autor.
- "tecnica": cómo está hecha.
Indica las fuentes que dicen cada hallazgo y su interés para un público curioso del 1 al 5: más interés si es
revelador, emotivo o poco conocido; menos si es una obviedad o un dato de catálogo.
Responde en JSON: {"hallazgos": [{"dato": "...", "categoria": "...", "fuentes": [números], "interes": 1}]}"""

PESO_CATEGORIA = {"significado": 3, "coste": 3, "repercusion": 3, "contexto": 1, "anecdota": 1, "tecnica": 0}


def _puntuar(h: dict, ficha: dict) -> float:
    total = len(ficha["fuentes"])
    ns = [n for n in h.get("fuentes", []) if isinstance(n, int) and 1 <= n <= total]
    if not ns:
        return -1
    familias = {ficha["fuentes"][n - 1]["familia"] for n in ns}
    try:
        interes = max(1, min(5, int(h.get("interes", 3))))
    except (TypeError, ValueError):
        interes = 3
    puntos = interes * 2 + PESO_CATEGORIA.get(str(h.get("categoria", "")).lower(), 0)
    puntos += 3 if len(familias) >= 2 else 0          # lo confirman fuentes independientes
    puntos -= 1 if familias == {"wikipedia"} else 0    # preferir lo que no sale solo de Wikipedia
    return puntos


def elegir_hallazgos(analisis: dict, ficha: dict) -> list[dict]:
    """El mejor hallazgo y hasta dos de apoyo, de categorías distintas."""
    hallazgos = [h for h in analisis.get("hallazgos") or [] if isinstance(h, dict) and h.get("dato")]
    for h in hallazgos:
        h["fuentes"] = [n for n in (h.get("fuentes") or []) if isinstance(n, int)]
        h["puntos"] = _puntuar(h, ficha)
    hallazgos = sorted((h for h in hallazgos if h["puntos"] >= 0), key=lambda h: h["puntos"], reverse=True)
    if not hallazgos:
        return []
    elegidos, categorias = [hallazgos[0]], {hallazgos[0].get("categoria")}
    for h in hallazgos[1:]:
        if len(elegidos) >= 3:
            break
        if h.get("categoria") not in categorias and h.get("categoria") != "tecnica":
            elegidos.append(h)
            categorias.add(h.get("categoria"))
    return elegidos


# ----------------------------------------------------------------------------- 4. Redacción
_BASE = """Eres un divulgador de arte que escribe en español de España para un servidor de Discord.
Escribes como un buen guía de museo: cercano, con criterio y sin adornos vacíos.
Recibirás un MATERIAL con fuentes numeradas y los HALLAZGOS que debes usar.

Construye el texto poco a poco, en 4-6 frases (entre 90 y 140 palabras):
1. Una primera frase que sitúe al lector (qué es o quién es, y cuándo), sin copiar la ficha.
2. Desarrolla el HALLAZGO PRINCIPAL: qué representa y transmite, qué le costó al autor o qué repercusión tuvo.
   Explica el porqué, no solo el qué.
3. Usa los hallazgos de apoyo solo si enriquecen esa misma idea.
4. Cierra con una frase que haga mirar la obra (o a la persona) de otra manera.
Los detalles técnicos solo si sirven para entender el significado. Nada de datos de negocio, ventas ni marcas.

Reglas estrictas:
- Usa SOLO información que aparezca en el MATERIAL. No añadas fechas, cifras, nombres ni anécdotas que no estén.
- Si el material está en inglés, escribe igualmente en español.
- Sin listas ni títulos, como mucho un emoji.
Responde en JSON: {"texto": "...", "fuentes": [números de las fuentes usadas]}"""

ENFOQUE_POR_SUJETO = {
    "persona": "Habla de la persona a través de su obra: qué expresaba, qué le costó llegar ahí y qué dejó.",
    "obra": "Habla de la obra: qué representa y transmite, cómo y por qué nació, y qué huella dejó.",
    "evento": "Habla del evento: qué significó para el arte, quién lo hizo posible y qué cambió después.",
    "tema": "Habla del tema (un estilo, un movimiento, una técnica): qué buscaba expresar, quién lo impulsó "
            "y qué dejó en el arte.",
}
ENFOQUE_POR_ARTE = {
    "videojuegos": "En videojuegos, piensa en la dirección de arte, la música, el diseño y la interpretación como "
                   "formas de expresión. Nada de ventas, notas ni plataformas.",
    "moda": "En moda, trata el diseño como arte: qué expresaba, en qué contexto nació, qué cambió.",
    "cine": "En cine, piensa en la mirada del director, la fotografía, la interpretación o la música. Nada de taquilla.",
}

# ----------------------------------------------------------------------------- 5. Verificación
SYSTEM_VERIFICACION = """Eres un verificador de datos estricto. Recibirás FRASES numeradas y un MATERIAL con fuentes numeradas.
Para cada frase, indica qué fuentes la confirman (lo dicen claramente, no basta con que sea compatible)
y cuáles la contradicen. Una frase sin información comprobable (una reflexión de cierre o una invitación a mirar)
se confirma si no contradice al material; en ese caso usa las fuentes del resto del texto.
Responde en JSON: {"frases": [{"n": 1, "apoyan": [números], "contradicen": [números]}, ...]}"""


def _numeros(lista, maximo: int) -> list[int]:
    salida = []
    for n in lista or []:
        try:
            n = int(n)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= maximo and n not in salida:
            salida.append(n)
    return salida


def dividir_frases(texto: str) -> list[str]:
    """Divide en frases sin cortar en abreviaturas o cifras; los trozos muy cortos (un emoji) se unen al anterior."""
    trozos = re.split(r"(?<=[.!?…])\s+(?=[A-ZÁÉÍÓÚÑ¿¡\"«(])", texto.strip())
    frases: list[str] = []
    for t in trozos:
        t = t.strip()
        if not t:
            continue
        if frases and len(t) < 15:
            frases[-1] += " " + t
        else:
            frases.append(t)
    return frases


def _etiqueta(ficha: dict, apoyos: list[list[int]]) -> str:
    """apoyos: para cada frase conservada, los números de las fuentes que la confirman."""
    def familias(ns):
        return {ficha["fuentes"][n - 1]["familia"] for n in ns}

    def mejor_nivel(ns):
        return min(ficha["fuentes"][n - 1]["nivel"] for n in ns)

    if all(len(familias(ns)) >= 2 for ns in apoyos):
        return "contrastado"
    if all(mejor_nivel(ns) <= 2 for ns in apoyos):
        return "una"
    return "sin_confirmar"


def elegir_tipo() -> str:
    """Qué buscar: obra, persona o cualquiera (el encabezado final depende de lo que salga)."""
    return random.choices(["sabias", "obra", "autor"], weights=[40, 35, 25])[0]


# ----------------------------------------------------------------------------- Proceso completo
async def preparar(s, arte: str, tipo: str | None = None, intentos: int = 3) -> int | None:
    """Prepara una publicación de arte y la guarda en reserva. Devuelve su id o None."""
    for _ in range(intentos):
        t = tipo or elegir_tipo()
        sujeto_pedido = {"autor": "persona", "obra": "obra"}.get(t)
        # 1. Elegir el tema
        try:
            ficha = await fuentes.obtener_ficha(s, arte, sujeto_pedido)
        except fuentes.NoEncontrado:
            if not sujeto_pedido:
                raise
            ficha = await fuentes.obtener_ficha(s, arte, None)
        sujeto = ficha["sujeto"]
        t = {"persona": "autor", "obra": "obra"}.get(sujeto, "sabias")

        # 2. Investigar (búsqueda web y lectura de páginas); si no hay búsqueda de Groq, Brave si está configurado
        if await fuentes.investigar(s, ficha) == 0:
            await fuentes.anadir_fuentes_web(s, ficha)
        material = fuentes.material(ficha)
        total = len(ficha["fuentes"])

        try:
            # 3. Analizar
            await asyncio.sleep(PAUSA_ENTRE_LLAMADAS)
            analisis, _ = await llm.chat_json(s, SYSTEM_ANALISIS, [{"role": "user", "content": material}], 900, 0.3)
            elegidos = elegir_hallazgos(analisis, ficha)
            if not elegidos:
                raise ValueError("el análisis no encontró hallazgos con fuentes")
            hallazgos_txt = "\n".join(
                f"{'PRINCIPAL' if i == 0 else 'APOYO'} ({h.get('categoria')}): {h['dato']} [fuentes {h['fuentes']}]"
                for i, h in enumerate(elegidos))

            # 4. Redactar
            await asyncio.sleep(PAUSA_ENTRE_LLAMADAS)
            enfoque = ENFOQUE_POR_SUJETO.get(sujeto, "") + " " + ENFOQUE_POR_ARTE.get(arte, "")
            red, proveedor = await llm.chat_json(
                s, f"{_BASE}\n\nEnfoque: {enfoque.strip()}",
                [{"role": "user", "content": f"HALLAZGOS:\n{hallazgos_txt}\n\nMATERIAL:\n{material}"}], 600, 0.6)
            frases = dividir_frases(red.get("texto") or "")
            if len(frases) < 3:
                raise ValueError("texto demasiado corto")

            # 5. Verificar frase a frase
            await asyncio.sleep(PAUSA_ENTRE_LLAMADAS)
            lista = "\n".join(f"{i}. {f}" for i, f in enumerate(frases, 1))
            ver, _ = await llm.chat_json(s, SYSTEM_VERIFICACION, [{"role": "user", "content":
                                         f"FRASES:\n{lista}\n\nMATERIAL:\n{material}"}], 500, 0.0)
        except llm.SinModelo:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("Preparación fallida para %s: %s", ficha["clave"], e)
            db.descartar_clave(ficha["clave"])
            continue

        juicio = {}
        for item in ver.get("frases") or []:
            if isinstance(item, dict):
                try:
                    juicio[int(item.get("n"))] = item
                except (TypeError, ValueError):
                    continue
        conservadas, apoyos, contradicha = [], [], False
        for i, frase in enumerate(frases, 1):
            j = juicio.get(i, {})
            if _numeros(j.get("contradicen"), total):
                contradicha = True
                break
            ap = _numeros(j.get("apoyan"), total)
            if ap:
                conservadas.append(frase)
                apoyos.append(ap)
        if contradicha or len(conservadas) < 3 or frases[0] not in conservadas:
            log.info("Descartado %s: %s (%d de %d frases confirmadas)", ficha["clave"],
                     "contradicho" if contradicha else "poco verificado", len(conservadas), len(frases))
            db.descartar_clave(ficha["clave"])
            continue
        if len(conservadas) < len(frases):
            log.info("%s: quitadas %d frases no confirmadas", ficha["clave"], len(frases) - len(conservadas))

        etiqueta = _etiqueta(ficha, apoyos)
        usadas = []
        for ap in apoyos:
            usadas += [n for n in ap if n not in usadas]
        orden = usadas + [n for n in range(1, total + 1) if n not in usadas]
        pub_id = db.guardar_publicacion({
            "clase": "arte", "tipo": t, "arte": arte, "clave": ficha["clave"], "titulo": ficha["titulo"],
            "ficha": ficha["ficha"], "cuerpo": " ".join(conservadas), "verificacion": etiqueta,
            "fuentes": [ficha["fuentes"][n - 1] for n in orden], "imagen": ficha.get("imagen"),
            "extra": {"apoyan": len(usadas), "proveedor": proveedor, "sujeto": sujeto,
                      "hallazgo": elegidos[0].get("categoria"),
                      "frases_quitadas": len(frases) - len(conservadas)}})
        log.info("Preparada #%s %s/%s: %s (%s, hallazgo: %s, %d fuentes)", pub_id, arte, sujeto, ficha["titulo"],
                 etiqueta, elegidos[0].get("categoria"), total)
        return pub_id
    return None
