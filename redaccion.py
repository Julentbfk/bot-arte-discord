"""
Prepara las publicaciones de arte. Desde la v6 hay dos formas:

  · Sin IA (si todos los canales están en modo «obra»): ficha, imagen, enlace de «Más información» y, en música,
    el vídeo de YouTube. Se guarda con tipo 'obra' y sin texto.
  · Con IA (si algún canal está en modo «dato»): el «Dato curioso» completo, con tipo 'dato'. Sirve para los dos
    modos: los canales «obra» lo reciben sin el texto.

Si hay canales «obra», solo se eligen obras (no estilos ni técnicas) y la música necesita un vídeo de YouTube que
funcione (se comprueba con YouTube al preparar y otra vez al publicar).

El «Dato curioso» se prepara en seis pasos:

  1. Elegir el tema (fuentes.obtener_ficha): una OBRA (80 %) o un ESTILO / TÉCNICA (20 %). Nunca personas,
     eventos ni actualidad. Sin imagen no hay publicación (salvo en música, si ninguna imagen encaja).
  2. Investigar (fuentes.investigar): museos y páginas fiables además de Wikipedia. Hacen falta al menos
     3 fuentes de 2 orígenes distintos; si no, se descarta la obra.
  3. Curiosidades: el modelo propone 3 candidatas, «construidas» (cruzando fuentes) o «hechas» (una fuente
     ya la presenta como curiosidad). Se descartan las trilladas y se elige la mejor.
  4. Redactar: 2-3 frases, 75 palabras y 480 caracteres como máximo (unas 6 líneas de Discord en PC).
     Si es más largo o copia frases de las fuentes, se pide una corrección; si sigue mal, se descarta.
  5. Verificar frase a frase: si alguna frase no la confirma ninguna fuente, la contradice alguna o cuenta
     la vida del autor sin relación con la obra, se descarta la publicación entera y se prepara otra.
  6. Etiqueta:
       ✅ Contrastado        -> cada frase la confirman 2 fuentes independientes
       ℹ️ Una fuente fiable  -> cada frase la confirma al menos una fuente de nivel 1 o 2
       ⚠️ Sin confirmar      -> alguna frase solo la confirma una fuente de nivel 3 (blogs, foros...)
"""

import asyncio
import logging
import random
import re
from urllib.parse import unquote

import canales
import db
import fuentes
import llm
import web

log = logging.getLogger("bot-arte.redaccion")

ENCABEZADO = "Dato curioso"
ETIQUETAS = {"contrastado": "✅ Contrastado en varias fuentes", "una": "ℹ️ Basado en una fuente fiable",
             "sin_confirmar": "⚠️ Dato sin confirmar: tómalo con cautela"}
# Pausa entre llamadas a la IA: el plan gratuito de Groq admite unos 8.000 tokens por minuto
PAUSA_ENTRE_LLAMADAS = 20

# Longitud: unas 6 líneas de un embed de Discord en PC (~85 caracteres por línea)
MAX_PALABRAS = 75
MAX_CARACTERES = 480
MIN_FRASES = 2
# Material mínimo antes de escribir
MIN_FUENTES = 3
MIN_FAMILIAS = 2
# Palabras seguidas idénticas a una fuente que ya cuentan como copia
PALABRAS_COPIA = 8
# Reparto de sujetos
PESO_SUJETO = {"obra": 80, "tema": 20}


class Descartada(Exception):
    """La obra no sirve (sin imagen, poco material, nada interesante...): se marca y se prueba otra."""


def titulo_embed(arte: str, numero: int) -> str:
    info = fuentes.ARTES.get(arte, fuentes.GENERAL)
    return f"{info['emoji']} {ENCABEZADO} #{numero:04d} · {info['nombre']}"


# ----------------------------------------------------------------------------- utilidades de texto
def _palabras(texto: str) -> list[str]:
    return re.findall(r"\w+", (texto or "").lower())


def medida(texto: str) -> tuple[int, int]:
    """(palabras, caracteres) del texto."""
    return len(_palabras(texto)), len(texto.strip())


def demasiado_largo(texto: str) -> bool:
    palabras, caracteres = medida(texto)
    return palabras > MAX_PALABRAS or caracteres > MAX_CARACTERES


def copia_literal(texto: str, lista_fuentes: list[dict], n: int = PALABRAS_COPIA) -> str | None:
    """Devuelve el primer trozo de n palabras seguidas que coincide con alguna fuente, o None."""
    pt = _palabras(texto)
    if len(pt) < n:
        return None
    trozos = {tuple(pt[i:i + n]) for i in range(len(pt) - n + 1)}
    for f in lista_fuentes:
        pf = _palabras(f.get("texto", ""))
        for i in range(len(pf) - n + 1):
            if tuple(pf[i:i + n]) in trozos:
                return " ".join(pf[i:i + n])
    return None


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


def _entero(valor, defecto: int = 3) -> int:
    try:
        return max(1, min(5, int(valor)))
    except (TypeError, ValueError):
        return defecto


# ----------------------------------------------------------------------------- 3. Curiosidades
REGLA_AUTOR = """Regla del autor: se habla de la OBRA, no de la vida del autor. El autor solo puede aparecer
(a) para identificar la obra («los gatos de Louis Wain») o (b) para explicar algo que SE VE en la obra
(«sus gatos se vuelven caleidoscópicos a medida que avanza su enfermedad»). Un dato biográfico que no explique
nada de la obra («Louis Wain tuvo una infancia dura») está prohibido."""

SYSTEM_CURIOSIDADES = f"""Eres historiador del arte y buscas el dato que haga decir «¡no lo sabía!» a un público curioso.
Lee el MATERIAL (fuentes numeradas) sobre una OBRA o sobre un ESTILO / TÉCNICA artística.

Primero decide si el TEMA es apto. Es apto si es una obra artística concreta (cuadro, escultura, edificio,
fotografía, composición musical, obra de teatro...) o un estilo, etapa o técnica artística (el gótico, el
claroscuro, el contrapunto...). NO es apto si es una persona, un lugar que no es una obra, un evento (festival,
exposición, estreno, gira), una película, un videojuego, una banda sonora o algo de moda.

Si es apto, propón 3 CURIOSIDADES candidatas. Cada una de uno de estos tipos:
- "construida": una conclusión que sacas tú CRUZANDO al menos dos fuentes y que ninguna dice tal cual. Ejemplo:
  una fuente fecha la obra, otra cuenta qué le pasaba al autor ese año y otra describe el cambio de estilo: la
  curiosidad es la relación entre las tres. Cada hecho que la compone tiene que estar en alguna fuente.
- "hecha": un dato curioso que una fuente ya presenta como tal (una ficha de museo, una sección de curiosidades).
Si el tema es un estilo o técnica, la curiosidad debe contar cómo se ve o se oye en las obras.

{REGLA_AUTOR}

Descarta también:
- Datos trillados que conoce casi todo el mundo (que a Van Gogh le faltaba una oreja, que la Gioconda no tiene
  cejas, que la torre Eiffel iba a ser provisional...).
- Datos de catálogo (medidas, fecha, museo), de mercado (precio, subastas, ventas) y de actualidad o eventos.

Para cada candidata:
- "sorpresa": del 1 al 5, cuánto sorprende.
- "rareza": del 1 al 5 (1 = lo sabe casi todo el mundo, 5 = casi nadie lo conoce).
- "fuentes": números de las fuentes que respaldan sus hechos.
- "autor": si menciona al autor, qué rasgo de la obra explica ese dato; si no lo menciona, "".
Responde en JSON:
{{"apto": true, "motivo": "", "curiosidades": [{{"dato": "...", "tipo": "construida", "fuentes": [1, 3],
"sorpresa": 4, "rareza": 4, "autor": ""}}]}}"""


def puntuar(c: dict, ficha: dict) -> float:
    """Puntuación de una curiosidad candidata; negativa si no vale."""
    ns = _numeros(c.get("fuentes"), len(ficha["fuentes"]))
    if not ns:
        return -1
    tipo = str(c.get("tipo", "")).lower()
    if tipo == "construida" and len(ns) < 2:
        return -1  # una curiosidad construida tiene que cruzar al menos dos fuentes
    rareza, sorpresa = _entero(c.get("rareza")), _entero(c.get("sorpresa"))
    if rareza <= 2:
        return -1  # trillada
    elegidas = [ficha["fuentes"][n - 1] for n in ns]
    familias = {f["familia"] for f in elegidas}
    puntos = sorpresa * 2 + rareza * 2
    puntos += 3 if len(familias) >= 2 else 0                                       # fuentes independientes
    puntos += 2 if any(f["nivel"] == 1 and f["familia"] != "wikipedia" for f in elegidas) else 0  # museos
    puntos -= 2 if familias == {"wikipedia"} else 0
    return puntos


def elegir_curiosidad(analisis: dict, ficha: dict) -> dict | None:
    candidatas = [c for c in analisis.get("curiosidades") or [] if isinstance(c, dict) and c.get("dato")]
    for c in candidatas:
        c["fuentes"] = _numeros(c.get("fuentes"), len(ficha["fuentes"]))
        c["puntos"] = puntuar(c, ficha)
    candidatas = sorted((c for c in candidatas if c["puntos"] >= 0), key=lambda c: c["puntos"], reverse=True)
    return candidatas[0] if candidatas else None


# ----------------------------------------------------------------------------- 4. Redacción
SYSTEM_REDACCION = f"""Eres un divulgador de arte que escribe en español de España para un canal de Discord.
Escribes como un buen guía de museo: cercano, con criterio y sin adornos vacíos.
Recibirás una CURIOSIDAD ya elegida y el MATERIAL con fuentes numeradas.

Escribe un texto de 2 o 3 frases, entre 55 y {MAX_PALABRAS} palabras (nunca más de {MAX_PALABRAS} palabras
ni de {MAX_CARACTERES} caracteres):
1. Empieza directamente con la curiosidad, de forma que enganche. No empieces con «¿Sabías que…?»:
   el encabezado ya lo dice.
2. Explica el porqué: qué la causó, cómo se nota en la obra o qué significa.
3. Si cabe, una frase breve que haga mirar la obra de otra manera.

{REGLA_AUTOR}

Reglas estrictas:
- Escribe con tus palabras. NO copies ni traduzcas literalmente frases del material.
- Usa SOLO información del MATERIAL. No añadas fechas, cifras, nombres ni anécdotas que no estén.
- Nada de precios, ventas, marcas ni actualidad.
- Si el material está en inglés, escribe igualmente en español.
- Sin listas ni títulos, como mucho un emoji.
Responde en JSON: {{"texto": "...", "fuentes": [números de las fuentes usadas]}}"""

PREGUNTA_IMAGEN = """
También hay una IMAGEN disponible (nombre del archivo abajo). Solo para música: indica en "imagen_encaja" si esa
imagen muestra algo directamente relacionado con el dato (el instrumento, la sala, el manuscrito de esta obra,
una obra de arte que el texto menciona...). Una partitura cualquiera, un retrato o algo genérico no encaja.
Añade al JSON: "imagen_encaja": true o false."""

SYSTEM_CORRECCION = f"""Eres corrector de un divulgador de arte. Reescribe el TEXTO en español de España para
corregir el PROBLEMA indicado, sin cambiar los hechos ni añadir información nueva.
Debe quedar en 2 o 3 frases, {MAX_PALABRAS} palabras y {MAX_CARACTERES} caracteres como máximo, y con palabras
propias (ninguna frase copiada ni traducida literalmente del material).
Responde en JSON: {{"texto": "..."}}"""


def _nombre_imagen(url: str) -> str:
    """Nombre legible del archivo de una imagen (en Commons suele describir lo que muestra)."""
    nombre = unquote(url.split("?")[0].rsplit("/", 1)[-1])
    return re.sub(r"^\d+px-", "", nombre).replace("_", " ")


def problemas_texto(texto: str, ficha: dict) -> str | None:
    """Describe qué hay que corregir (largo o copia literal), o None si está bien."""
    problemas = []
    palabras, caracteres = medida(texto)
    if demasiado_largo(texto):
        problemas.append(f"es demasiado largo ({palabras} palabras, {caracteres} caracteres): acórtalo, "
                         f"quédate con lo esencial de la curiosidad")
    copia = copia_literal(texto, ficha["fuentes"])
    if copia:
        problemas.append(f"copia literalmente del material el fragmento «{copia}»: dilo con tus palabras")
    return "; ".join(problemas) or None


# ----------------------------------------------------------------------------- 5. Verificación
SYSTEM_VERIFICACION = f"""Eres un verificador de datos estricto. Recibirás FRASES numeradas y un MATERIAL con
fuentes numeradas. Para cada frase indica:
- "apoyan": qué fuentes la confirman (lo dicen claramente, no basta con que sea compatible). Si la frase combina
  varios hechos, cada hecho debe estar en alguna fuente; pon todas las que aportan alguno. La relación entre
  hechos que saca el redactor está permitida si cada hecho está confirmado. Una frase sin información comprobable
  (una reflexión de cierre) se confirma si no contradice al material; en ese caso usa las fuentes del resto.
- "contradicen": qué fuentes la contradicen.
- "biografia_suelta": true si cuenta algo de la vida del autor que no explica nada de la obra; si no, false.
{REGLA_AUTOR}
Responde en JSON: {{"frases": [{{"n": 1, "apoyan": [números], "contradicen": [números],
"biografia_suelta": false}}, ...]}}"""


def _etiqueta(ficha: dict, apoyos: list[list[int]]) -> str:
    """apoyos: para cada frase, los números de las fuentes que la confirman."""
    def familias(ns):
        return {ficha["fuentes"][n - 1]["familia"] for n in ns}

    def mejor_nivel(ns):
        return min(ficha["fuentes"][n - 1]["nivel"] for n in ns)

    if all(len(familias(ns)) >= 2 for ns in apoyos):
        return "contrastado"
    if all(mejor_nivel(ns) <= 2 for ns in apoyos):
        return "una"
    return "sin_confirmar"


def juzgar(ver: dict, frases: list[str], total: int) -> tuple[list[list[int]] | None, str]:
    """Aplica el veredicto del verificador. Devuelve (apoyos por frase, motivo); apoyos None = descartar."""
    juicio = {}
    for item in ver.get("frases") or []:
        if isinstance(item, dict):
            try:
                juicio[int(item.get("n"))] = item
            except (TypeError, ValueError):
                continue
    apoyos = []
    for i in range(1, len(frases) + 1):
        j = juicio.get(i, {})
        if _numeros(j.get("contradicen"), total):
            return None, f"la frase {i} la contradice una fuente"
        if j.get("biografia_suelta") is True:
            return None, f"la frase {i} cuenta la vida del autor sin relación con la obra"
        ap = _numeros(j.get("apoyan"), total)
        if not ap:
            return None, f"la frase {i} no la confirma ninguna fuente"
        apoyos.append(ap)
    return apoyos, ""


# ----------------------------------------------------------------------------- Proceso completo
def elegir_sujeto(solo_obras: bool = False) -> str:
    if solo_obras:
        return "obra"
    return random.choices(list(PESO_SUJETO), weights=list(PESO_SUJETO.values()))[0]


async def _imagen(s, ficha: dict) -> str | None:
    """La imagen de la ficha o, si no tiene, la de su artículo de Wikipedia (solo si es el mismo artículo)."""
    if ficha.get("imagen"):
        return ficha["imagen"]
    try:
        img = await fuentes.imagen_de(s, ficha["titulo"])
    except Exception:  # noqa: BLE001
        img = None
    if img and img["titulo"].strip().lower() == ficha["titulo"].strip().lower():
        return img["imagen"]
    return None


async def _redactar(s, ficha: dict, curiosidad: dict, material: str, imagen: str | None) -> tuple[str, str, bool]:
    """Devuelve (texto, proveedor, imagen_encaja)."""
    es_musica = ficha["arte"] == "musica" and imagen
    system = SYSTEM_REDACCION + (PREGUNTA_IMAGEN if es_musica else "")
    contenido = (f"CURIOSIDAD ({curiosidad.get('tipo')}): {curiosidad['dato']} [fuentes {curiosidad['fuentes']}]\n"
                 + (f"IMAGEN: {_nombre_imagen(imagen)}\n" if es_musica else "")
                 + f"\nMATERIAL:\n{material}")
    red, proveedor = await llm.chat_json(s, system, [{"role": "user", "content": contenido}], 500, 0.6)
    texto = (red.get("texto") or "").strip()
    encaja = bool(red.get("imagen_encaja")) if es_musica else bool(imagen)

    problema = problemas_texto(texto, ficha)
    if problema:  # una corrección como mucho
        await asyncio.sleep(PAUSA_ENTRE_LLAMADAS)
        corr, _ = await llm.chat_json(s, SYSTEM_CORRECCION, [{"role": "user", "content":
                                      f"PROBLEMA: {problema}\n\nTEXTO:\n{texto}"}], 400, 0.4)
        texto = (corr.get("texto") or "").strip()
        problema = problemas_texto(texto, ficha)
        if problema:
            raise Descartada(f"texto inválido tras corregir: {problema}")
    return texto, proveedor, encaja


def _guardar_obra(ficha: dict, imagen: str | None, youtube: str | None) -> int:
    """Publicación sin IA (modo «obra»): ficha, imagen, enlace y vídeo."""
    enlace = fuentes.mejor_enlace(ficha["fuentes"])
    pub_id = db.guardar_publicacion({
        "clase": "arte", "tipo": "obra", "arte": ficha["arte"], "clave": ficha["clave"], "titulo": ficha["titulo"],
        "ficha": ficha["ficha"], "cuerpo": "", "verificacion": None,
        "fuentes": [enlace] if enlace else [], "imagen": imagen,
        "extra": {"sujeto": ficha["sujeto"], "youtube": youtube, "enlace": enlace, "sin_ia": True}})
    log.info("Preparada sin IA #%s %s: %s%s", pub_id, ficha["arte"], ficha["titulo"],
             f" (YouTube {youtube})" if youtube else "")
    return pub_id


async def _preparar_una(s, arte: str, sujeto_pedido: str, con_ia: bool = True, solo_obras: bool = False) -> int:
    # 1. Elegir el tema
    try:
        ficha = await fuentes.obtener_ficha(s, arte, sujeto_pedido)
    except fuentes.NoEncontrado:
        if sujeto_pedido == "obra":
            raise
        ficha = await fuentes.obtener_ficha(s, arte, None)
    clave = ficha["clave"]
    youtube = None
    try:
        if solo_obras and ficha["sujeto"] != "obra":
            raise Descartada("solo se publican obras mientras haya canales «obra»")
        imagen = await _imagen(s, ficha)
        if not imagen and arte != "musica":
            raise Descartada("sin imagen libre")
        if arte == "musica" and solo_obras:
            # Con canales «obra», la música tiene que poder escucharse dentro de Discord: solo YouTube, comprobado
            youtube = ficha.get("youtube")
            if not youtube:
                raise Descartada("música sin vídeo de YouTube en Wikidata")
            if not await web.youtube_funciona(s, youtube):
                raise Descartada(f"el vídeo de YouTube {youtube} no se puede reproducir en Discord")
        if not con_ia:
            return _guardar_obra(ficha, imagen, youtube)

        # 2. Investigar (búsqueda web y lectura de páginas); si no hay búsqueda de Groq, Brave si está configurado
        if await fuentes.investigar(s, ficha) == 0:
            await fuentes.anadir_fuentes_web(s, ficha)
        total = len(ficha["fuentes"])
        familias = {f["familia"] for f in ficha["fuentes"]}
        if total < MIN_FUENTES or len(familias) < MIN_FAMILIAS:
            raise Descartada(f"poco material ({total} fuentes, {len(familias)} orígenes)")
        material = fuentes.material(ficha)

        # 3. Curiosidades
        await asyncio.sleep(PAUSA_ENTRE_LLAMADAS)
        analisis, _ = await llm.chat_json(s, SYSTEM_CURIOSIDADES, [{"role": "user", "content": material}], 900, 0.5)
        if analisis.get("apto") is False:
            raise Descartada(f"tema no apto: {analisis.get('motivo') or 'sin motivo'}")
        curiosidad = elegir_curiosidad(analisis, ficha)
        if not curiosidad:
            raise Descartada("ninguna curiosidad suficientemente buena y respaldada")

        # 4. Redactar (con una corrección si hace falta)
        await asyncio.sleep(PAUSA_ENTRE_LLAMADAS)
        texto, proveedor, imagen_encaja = await _redactar(s, ficha, curiosidad, material, imagen)
        frases = dividir_frases(texto)
        if len(frases) < MIN_FRASES:
            raise Descartada("texto demasiado corto")
        if arte == "musica" and not imagen_encaja:
            imagen = None  # en música se publica sin imagen antes que con una que no pinta nada

        # 5. Verificar frase a frase: cualquier fallo descarta la publicación entera
        await asyncio.sleep(PAUSA_ENTRE_LLAMADAS)
        lista = "\n".join(f"{i}. {f}" for i, f in enumerate(frases, 1))
        ver, _ = await llm.chat_json(s, SYSTEM_VERIFICACION, [{"role": "user", "content":
                                     f"FRASES:\n{lista}\n\nMATERIAL:\n{material}"}], 500, 0.0)
        apoyos, motivo = juzgar(ver, frases, total)
        if apoyos is None:
            raise Descartada(motivo)
    except llm.SinModelo:
        raise
    except Exception as e:  # noqa: BLE001  (Descartada o un fallo de la IA o de una fuente)
        log.info("Descartado %s (%s): %s", clave, arte, e)
        db.descartar_clave(clave)
        raise Descartada(str(e)) from e

    # 6. Etiqueta y guardado
    etiqueta = _etiqueta(ficha, apoyos)
    usadas = []
    for ap in apoyos:
        usadas += [n for n in ap if n not in usadas]
    orden = usadas + [n for n in range(1, total + 1) if n not in usadas]
    palabras, caracteres = medida(texto)
    pub_id = db.guardar_publicacion({
        "clase": "arte", "tipo": "dato", "arte": arte, "clave": clave, "titulo": ficha["titulo"],
        "ficha": ficha["ficha"], "cuerpo": " ".join(frases), "verificacion": etiqueta,
        "fuentes": [ficha["fuentes"][n - 1] for n in orden], "imagen": imagen,
        "extra": {"apoyan": len(usadas), "proveedor": proveedor, "sujeto": ficha["sujeto"],
                  "youtube": youtube, "enlace": fuentes.mejor_enlace(ficha["fuentes"]),
                  "curiosidad": curiosidad.get("tipo"), "rareza": _entero(curiosidad.get("rareza")),
                  "palabras": palabras, "caracteres": caracteres}})
    log.info("Preparada #%s %s/%s: %s (%s, curiosidad %s, %d palabras, %d fuentes)", pub_id, arte,
             ficha["sujeto"], ficha["titulo"], etiqueta, curiosidad.get("tipo"), palabras, total)
    return pub_id


async def preparar(s, arte: str, intentos: int = 4, con_ia: bool | None = None,
                   solo_obras: bool | None = None) -> int | None:
    """
    Prepara una publicación de arte y la guarda en reserva. Devuelve su id o None.
    Por defecto decide según los canales: con IA si hay alguno «dato»; solo obras si hay alguno «obra».
    """
    con_ia = canales.hay_canales_dato() if con_ia is None else con_ia
    solo_obras = canales.hay_canales_obra() if solo_obras is None else solo_obras
    # sin IA cada intento es barato (solo Wikipedia/Wikidata/YouTube): se permiten más
    for _ in range(intentos if con_ia else intentos * 2):
        try:
            return await _preparar_una(s, arte, elegir_sujeto(solo_obras), con_ia, solo_obras)
        except Descartada:
            continue
    return None
