"""
Fuentes de obras, artistas y temas de las 9 artes.

obtener_ficha() devuelve:
{
  "clave": "wd:Q12418",          # para no repetir nunca la misma obra
  "arte": "pintura",
  "sujeto": "obra" | "persona" | "evento" | "tema",
  "titulo": "Las meninas",
  "ficha": "Las meninas — cuadro de Diego Velázquez · 1656 · Museo del Prado",   # datos estructurados
  "imagen": "https://..." | None,
  "fuentes": [{"nombre", "url", "texto", "nivel", "familia"}]
}
El texto de "fuentes" es el ÚNICO material que recibe el modelo; los enlaces los pone el código.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from urllib.parse import quote, unquote

import config
import llm
import web

log = logging.getLogger("bot-arte.fuentes")

LARGO_ES, LARGO_EN, LARGO_MUSEO, LARGO_WEB = 3500, 1600, 2500, 2500
TIMEOUT_SPARQL = 70  # el servicio de Wikidata corta a los 60 s
CACHE_SEGUNDOS = 24 * 3600


class NoEncontrado(Exception):
    pass


# Se sustituye desde el bot por la consulta a la base de datos (no repetir obras ya usadas)
es_repetida = lambda clave: False  # noqa: E731

# ----------------------------------------------------------------------------- Artes
# wikidata: (sujeto, propiedad, [clases], mínimo de Wikipedias en otros idiomas)
#   P31 = es un/una · P106 = ocupación · P452 = sector
ARTES: dict[str, dict] = {
    "cine": {
        "nombre": "Cine", "emoji": "🎬",
        "wikidata": [("obra", "P31", ["Q11424"], 60), ("persona", "P106", ["Q2526255"], 45),
                     ("persona", "P106", ["Q33999"], 90)],
        "busquedas": ["película muda", "cine de animación", "película de ciencia ficción", "nouvelle vague",
                      "neorrealismo italiano", "expresionismo alemán cine", "cine negro", "western",
                      "cine español", "efectos especiales cine", "banda sonora de película"],
        "museos": {},
    },
    "musica": {
        "nombre": "Música", "emoji": "🎼",
        "wikidata": [("obra", "P31", ["Q105543609", "Q207628", "Q1344"], 15),
                     ("obra", "P31", ["Q482994", "Q134556", "Q7366"], 35),
                     ("persona", "P106", ["Q36834"], 30), ("obra", "P31", ["Q34379"], 30)],
        "busquedas": ["ópera italiana", "sinfonía", "álbum de rock", "instrumento musical", "compositor barroco",
                      "flamenco", "jazz", "zarzuela", "música electrónica", "música medieval", "bolero"],
        "museos": {},
    },
    "teatro": {
        "nombre": "Teatro", "emoji": "🎭",
        "wikidata": [("obra", "P31", ["Q25379", "Q2743"], 15), ("persona", "P106", ["Q214917"], 30),
                     ("obra", "P31", ["Q24354"], 15)],
        "busquedas": ["teatro griego", "teatro del Siglo de Oro", "teatro del absurdo", "commedia dell'arte",
                      "teatro isabelino", "teatro kabuki", "teatro musical", "Broadway", "dramaturgo"],
        "museos": {"vam": "theatre costume stage design"},
    },
    "arquitectura": {
        "nombre": "Arquitectura", "emoji": "🏛️",
        "wikidata": [("obra", "P31", ["Q16970", "Q2977", "Q23413", "Q16560", "Q11303", "Q12280", "Q33506",
                                      "Q44539", "Q32815", "Q4989906", "Q57821"], 25),
                     ("persona", "P106", ["Q42973"], 25)],
        "busquedas": ["catedral gótica", "arquitectura modernista", "rascacielos", "arquitectura islámica",
                      "palacio barroco", "arquitectura brutalista", "templo romano", "arquitectura románica",
                      "puente histórico", "arquitectura japonesa", "Bauhaus", "arquitectura mudéjar"],
        "museos": {},
    },
    "pintura": {
        "nombre": "Pintura", "emoji": "🖼️",
        "wikidata": [("obra", "P31", ["Q3305213"], 12), ("persona", "P106", ["Q1028181"], 45)],
        "busquedas": ["pintura barroca", "retrato renacentista", "pintura impresionista",
                      "cuadro del Museo del Prado", "pintura flamenca", "fresco renacentista",
                      "pintura surrealista", "expresionismo abstracto", "ukiyo-e", "bodegón", "muralismo mexicano"],
        "museos": {"aic": "Painting", "cleveland": "Painting"},
    },
    "fotografia": {
        "nombre": "Fotografía", "emoji": "📷",
        "wikidata": [("obra", "P31", ["Q125191"], 5), ("persona", "P106", ["Q33231"], 25)],
        "busquedas": ["fotografía histórica", "fotoperiodismo", "daguerrotipo", "fotografía de guerra",
                      "fotógrafo documental", "fotografía artística", "fotografía de moda"],
        "museos": {"aic": "Photograph", "cleveland": "Photograph"},
    },
    "escultura": {
        "nombre": "Escultura", "emoji": "🗿",
        "wikidata": [("obra", "P31", ["Q860861"], 8), ("persona", "P106", ["Q1281618"], 30)],
        "busquedas": ["escultura griega", "escultura románica", "escultura barroca", "escultura de bronce",
                      "escultura moderna", "imaginería española", "escultura monumental", "escultura egipcia"],
        "museos": {"aic": "Sculpture", "cleveland": "Sculpture"},
    },
    "moda": {
        "nombre": "Moda", "emoji": "👗",
        "wikidata": [("persona", "P106", ["Q3501317"], 20)],  # diseñadores; sin marcas ni empresas
        "busquedas": ["alta costura", "historia del traje", "Cristóbal Balenciaga", "Madeleine Vionnet",
                      "Elsa Schiaparelli", "corsé", "vestuario teatral", "moda de los años 20", "indumentaria",
                      "miriñaque", "moda japonesa", "bordado", "Mariano Fortuny y Madrazo"],
        "museos": {"vam": "dress"},
    },
    "videojuegos": {
        "nombre": "Videojuegos", "emoji": "🎮",
        "wikidata": [("obra", "P31", ["Q7889"], 40), ("persona", "P106", ["Q3630699"], 15)],
        "busquedas": ["diseño de videojuegos", "arte conceptual videojuego", "música de videojuegos",
                      "videojuego independiente", "pixel art", "dirección de arte videojuego",
                      "captura de movimiento", "actor de voz videojuego", "motor de videojuego",
                      "compositor de videojuegos", "diseñador de videojuegos"],
        "museos": {"igdb": True},
    },
}

GENERAL = {"nombre": "Arte", "emoji": "🎨"}

# Clases de Wikidata que indican un evento (festival, exposición, concierto, estreno...)
CLASES_EVENTO = {"Q1656682", "Q132241", "Q868557", "Q464980", "Q182832", "Q1190554", "Q27968055", "Q57305"}
# Clases que son claramente obras aunque no tengan autor ni fecha en Wikidata
CLASES_OBRA = {q for a in ARTES.values() for s_, p, qs, _ in a["wikidata"] if s_ == "obra" and p == "P31" for q in qs}
# Profesión -> arte, para no publicar a un arquitecto como escultor
ARTE_DE_OCUPACION = {q: arte for arte, a in ARTES.items() for s_, p, qs, _ in a["wikidata"]
                     if s_ == "persona" and p == "P106" for q in qs}
ARTE_DE_OCUPACION.update({"Q639669": "musica", "Q177220": "musica", "Q33999": "cine", "Q2259451": "teatro",
                          "Q3282637": "cine", "Q1323191": "moda"})


def arte_principal(ocupaciones: list[str]) -> str | None:
    """El arte de la primera profesión reconocible (Wikidata suele poner primero la principal)."""
    for q in ocupaciones:
        if q in ARTE_DE_OCUPACION:
            return ARTE_DE_OCUPACION[q]
    return None
_pools: dict[str, tuple[float, list]] = {}


def _fuente(nombre: str, url: str, texto: str, nivel: int, familia: str) -> dict:
    return {"nombre": nombre, "url": url, "texto": texto, "nivel": nivel, "familia": familia}


# ----------------------------------------------------------------------------- Wikipedia
async def _wikipedia(s, lang: str, titulo: str, maximo: int) -> dict | None:
    params = {"action": "query", "format": "json", "formatversion": "2", "redirects": "1",
              "prop": "extracts|pageimages|info|pageprops", "inprop": "url", "ppprop": "wikibase_item",
              "explaintext": "1", "exsectionformat": "wiki", "piprop": "thumbnail", "pithumbsize": "800",
              "titles": titulo}
    datos = await web.get_json(s, f"https://{lang}.wikipedia.org/w/api.php", params)
    paginas = datos.get("query", {}).get("pages", [])
    if not paginas or paginas[0].get("missing"):
        return None
    p = paginas[0]
    texto = ordenar_secciones(p.get("extract") or "", maximo)
    if len(texto) < 200:
        return None
    return {"titulo": p.get("title", titulo), "url": p.get("fullurl", ""), "texto": texto,
            "imagen": (p.get("thumbnail") or {}).get("source"),
            "qid": (p.get("pageprops") or {}).get("wikibase_item")}


_SECCION = re.compile(r"\n(={2,}\s*[^=\n]+?\s*={2,})\n")
_SIN_INTERES = re.compile(r"referencias|notas|bibliograf|enlaces externos|véase también|fuentes|galería|"
                          r"references|notes|bibliography|external links|see also|further reading|sources|gallery|"
                          r"citations|footnotes", re.I)
_ARTISTICAS = re.compile(r"desarroll|producci|diseñ|arte|art\b|artistic|música|music|banda sonora|soundtrack|"
                         r"técnica|techni|estilo|style|composici|composition|creaci|creation|descripci|description|"
                         r"análisis|analysis|iconograf|simbol|symbol|interpreta|reparto|cast|rodaje|filming|"
                         r"fotograf|cinematograph|arquitect|architect|construcci|construction|legado|legacy|"
                         r"influencia|influence|obra|works|carrera|career|historia|history|curiosidad|trivia|"
                         r"materiales|materials|restauraci|restoration|temas|themes|animaci|animation", re.I)
_COMERCIALES = re.compile(r"recepci|reception|ventas|sales|taquilla|box office|premios|awards|comercial|"
                          r"commercial|negocio|business|empresa|corporat|marketing|financ|propiedad|ownership|"
                          r"controversia|polémica|litigio|lawsuit", re.I)


def ordenar_secciones(texto: str, maximo: int) -> str:
    """Introducción + secciones artísticas primero; las comerciales y polémicas al final; sin bibliografía."""
    partes = _SECCION.split("\n" + texto)
    intro, resto = partes[0].strip(), partes[1:]
    artisticas, otras, comerciales = [], [], []
    for i in range(0, len(resto) - 1, 2):
        titulo = resto[i].strip("= ").strip()
        cuerpo = resto[i + 1].strip()
        if not cuerpo or _SIN_INTERES.search(titulo):
            continue
        bloque = f"{titulo}:\n{cuerpo}"
        if _COMERCIALES.search(titulo):
            comerciales.append(bloque)
        elif _ARTISTICAS.search(titulo):
            artisticas.append(bloque)
        else:
            otras.append(bloque)
    return web.recortar("\n\n".join([intro, *artisticas, *otras, *comerciales]), maximo)


async def _buscar_wikipedia(s, consulta: str, desde: int = 0, n: int = 20) -> list[str]:
    params = {"action": "query", "format": "json", "formatversion": "2", "list": "search", "srsearch": consulta,
              "srlimit": str(n), "sroffset": str(desde), "srnamespace": "0"}
    datos = await web.get_json(s, "https://es.wikipedia.org/w/api.php", params)
    return [r["title"] for r in datos.get("query", {}).get("search", [])]


async def _titulo_en(s, titulo_es: str) -> str | None:
    params = {"action": "query", "format": "json", "formatversion": "2", "redirects": "1",
              "prop": "langlinks", "lllang": "en", "titles": titulo_es}
    datos = await web.get_json(s, "https://es.wikipedia.org/w/api.php", params)
    paginas = datos.get("query", {}).get("pages", [])
    enlaces = paginas[0].get("langlinks", []) if paginas else []
    return enlaces[0].get("title") if enlaces else None


# ----------------------------------------------------------------------------- Wikidata (ficha estructurada)
def _valores(claims: dict, prop: str) -> list:
    salida = []
    for c in claims.get(prop, []):
        snak = c.get("mainsnak", {})
        if snak.get("snaktype") == "value":
            salida.append(snak.get("datavalue", {}).get("value"))
    return salida


def _anio(valor) -> str:
    if not isinstance(valor, dict) or "time" not in valor:
        return ""
    t = valor["time"]
    try:
        anio = int(t[:t.index("-", 1)])
    except ValueError:
        return ""
    return f"{-anio} a. C." if anio < 0 else str(anio)


def _etiqueta(entidad: dict) -> str:
    etiquetas = entidad.get("labels", {})
    return (etiquetas.get("es") or etiquetas.get("en") or {}).get("value", "")


async def ficha_wikidata(s, qid: str, titulo: str = "") -> dict:
    """Línea de ficha, si es persona y una imagen de Wikimedia Commons, a partir de Wikidata."""
    url = "https://www.wikidata.org/w/api.php"
    datos = await web.get_json(s, url, {"action": "wbgetentities", "ids": qid, "format": "json",
                                        "props": "labels|descriptions|claims", "languages": "es|en"})
    e = datos.get("entities", {}).get(qid, {})
    claims = e.get("claims", {})
    es_persona = any(v.get("id") == "Q5" for v in _valores(claims, "P31") if isinstance(v, dict))

    def ids(*props, n=3):
        salida = []
        for p in props:
            salida += [v["id"] for v in _valores(claims, p) if isinstance(v, dict) and "id" in v]
        return salida[:n]

    autores = ids("P170", "P86", "P57", "P84", "P50", "P178", "P287", "P175", n=2)
    sitio = ids("P195", "P276", "P131", n=1)
    obras = ids("P800", n=3) if es_persona else []
    etiquetas = {}
    if autores + sitio + obras:
        d2 = await web.get_json(s, url, {"action": "wbgetentities", "ids": "|".join(autores + sitio + obras),
                                         "format": "json", "props": "labels", "languages": "es|en"})
        etiquetas = {k: _etiqueta(v) for k, v in d2.get("entities", {}).items()}

    nombre = (e.get("labels", {}).get("es") or {}).get("value") or titulo or _etiqueta(e)
    desc = (e.get("descriptions", {}).get("es") or {}).get("value", "")  # solo en español
    if es_persona:
        nac = _anio((_valores(claims, "P569") or [None])[0])
        fal = _anio((_valores(claims, "P570") or [None])[0])
        vida = f" ({nac}–{fal})" if nac and fal else (f" (n. {nac})" if nac else "")
        if nac and nac in desc:
            vida = ""  # la descripción ya incluye los años
        linea = f"{nombre}{vida}" + (f" — {desc}" if desc else "")
        nombres_obras = [etiquetas[o] for o in obras if etiquetas.get(o)]
        if nombres_obras:
            linea += " · Obras destacadas: " + ", ".join(nombres_obras)
    else:
        partes = [f"{nombre} — {desc}" if desc else nombre]
        nombres_autores = [etiquetas[a] for a in autores if etiquetas.get(a)]
        if nombres_autores and not any(a in desc for a in nombres_autores):
            partes.append(", ".join(nombres_autores))
        anio = _anio((_valores(claims, "P571") or _valores(claims, "P577") or _valores(claims, "P1191") or [None])[0])
        if anio and anio not in desc:
            partes.append(anio)
        if sitio and etiquetas.get(sitio[0]):
            partes.append(etiquetas[sitio[0]])
        linea = " · ".join(p for p in partes if p)

    imagen = None
    fotos = _valores(claims, "P18")
    if fotos and isinstance(fotos[0], str):
        imagen = f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(fotos[0].replace(' ', '_'))}?width=800"
    tipos = {v.get("id") for v in _valores(claims, "P31") if isinstance(v, dict)}
    if es_persona:
        clase = "persona"
    elif tipos & CLASES_EVENTO or (_valores(claims, "P585") and not autores):
        clase = "evento"
    elif autores or _valores(claims, "P571") or _valores(claims, "P577") or _valores(claims, "P1191") \
            or tipos & CLASES_OBRA:
        clase = "obra"
    else:
        clase = "tema"  # un estilo, un movimiento, una técnica, un lugar...
    return {"linea": linea, "persona": es_persona, "clase": clase, "imagen": imagen,
            "ocupaciones": ids("P106", n=6) if es_persona else []}


async def _ficha_desde_wikipedia(s, arte: str, titulo_es: str, titulo_en: str | None = None,
                                 qid: str | None = None) -> dict | None:
    if titulo_en is None:
        try:
            titulo_en = await _titulo_en(s, titulo_es)
        except Exception:  # noqa: BLE001
            titulo_en = None
    tareas = [_wikipedia(s, "es", titulo_es, LARGO_ES)]
    if titulo_en:
        tareas.append(_wikipedia(s, "en", titulo_en, LARGO_EN))
    res = await asyncio.gather(*tareas, return_exceptions=True)
    es = res[0] if isinstance(res[0], dict) else None
    en = res[1] if len(res) > 1 and isinstance(res[1], dict) else None
    if not es and not en:
        return None
    principal = es or en
    qid = qid or principal.get("qid") or (en or {}).get("qid")
    clave = f"wd:{qid}" if qid else f"wp:{principal['titulo']}"
    if es_repetida(clave):
        return None
    fuentes = []
    if es:
        fuentes.append(_fuente("Wikipedia (español)", es["url"], es["texto"], 1, "wikipedia"))
    if en:
        fuentes.append(_fuente("Wikipedia (inglés)", en["url"], en["texto"], 1, "wikipedia"))
    ficha = {"linea": principal["titulo"], "persona": False, "clase": "tema", "imagen": None, "ocupaciones": []}
    if qid:
        try:
            ficha = await ficha_wikidata(s, qid, principal["titulo"])
        except Exception as e:  # noqa: BLE001
            log.info("Sin ficha de Wikidata para %s: %s", qid, e)
    principal_arte = arte_principal(ficha.get("ocupaciones", []))
    if ficha["persona"] and principal_arte and principal_arte != arte:
        log.info("Descartado %s para %s: su profesión principal es de %s", principal["titulo"], arte, principal_arte)
        return None
    return {"clave": clave, "arte": arte, "sujeto": ficha["clase"],
            "titulo": principal["titulo"], "ficha": ficha["linea"] or principal["titulo"],
            "imagen": principal.get("imagen") or ficha["imagen"] or (en or {}).get("imagen"),
            "fuentes": fuentes}


def _consulta_sparql(prop: str, clases: list[str], minimo: int, limite: int = 1000) -> str:
    valores = " ".join(f"wd:{q}" for q in clases)
    return f"""
SELECT ?item ?es ?en WHERE {{
  VALUES ?clase {{ {valores} }}
  ?item wdt:{prop} ?clase ; wikibase:sitelinks ?n .
  FILTER(?n >= {minimo})
  ?es schema:about ?item ; schema:isPartOf <https://es.wikipedia.org/> .
  OPTIONAL {{ ?en schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> . }}
}} LIMIT {limite}"""


def _titulo_de_url(url: str) -> str:
    return unquote(url.rsplit("/wiki/", 1)[-1]).replace("_", " ")


async def _desde_wikidata(s, arte: str, sujeto: str | None) -> dict | None:
    consultas = [(i, c) for i, c in enumerate(ARTES[arte]["wikidata"]) if sujeto in (None, c[0])]
    if not consultas:
        return None
    i, (_, prop, clases, minimo) = random.choice(consultas)
    clave_pool = f"{arte}:{i}"
    cache = _pools.get(clave_pool)
    if not cache or time.time() - cache[0] > CACHE_SEGUNDOS:
        try:
            datos = await web.get_json(s, "https://query.wikidata.org/sparql",
                                       {"query": _consulta_sparql(prop, clases, minimo), "format": "json"},
                                       headers={"Accept": "application/sparql-results+json"},
                                       timeout=web.aiohttp.ClientTimeout(total=TIMEOUT_SPARQL))
        except Exception:
            _pools[clave_pool] = (time.time() - CACHE_SEGUNDOS + 3600, [])  # no reintentar en 1 hora
            raise
        pool = []
        for f in datos.get("results", {}).get("bindings", []):
            pool.append((f["item"]["value"].rsplit("/", 1)[-1], _titulo_de_url(f["es"]["value"]),
                         _titulo_de_url(f["en"]["value"]) if "en" in f else None))
        _pools[clave_pool] = (time.time(), pool)
        log.info("Wikidata %s: %d elementos", clave_pool, len(pool))
    candidatos = [p for p in _pools[clave_pool][1] if not es_repetida(f"wd:{p[0]}")]
    random.shuffle(candidatos)
    for qid, titulo_es, titulo_en in candidatos[:3]:
        ficha = await _ficha_desde_wikipedia(s, arte, titulo_es, titulo_en, qid)
        if ficha:
            return ficha
    return None


async def _desde_busqueda(s, arte: str, sujeto: str | None) -> dict | None:
    semilla = random.choice(ARTES[arte]["busquedas"])
    titulos = await _buscar_wikipedia(s, semilla, random.choice([0, 0, 20, 40]))
    if not titulos:
        titulos = await _buscar_wikipedia(s, semilla)
    titulos = [t for t in titulos if not t.startswith(("Lista", "Anexo"))]
    random.shuffle(titulos)
    for t in titulos[:3]:
        ficha = await _ficha_desde_wikipedia(s, arte, t)
        if ficha and sujeto in (None, ficha["sujeto"]):
            return ficha
    return None


# ----------------------------------------------------------------------------- Museos y bases de datos
async def _desde_aic(s, arte: str, sujeto: str | None) -> dict | None:
    tipo = ARTES[arte]["museos"].get("aic")
    if not tipo or sujeto == "persona":
        return None
    filtros = [{"term": {"is_public_domain": True}}, {"exists": {"field": "image_id"}},
               {"exists": {"field": "description"}}, {"match": {"artwork_type_title": tipo}}]
    campos = "id,title,artist_display,date_display,medium_display,place_of_origin,style_title,description,image_id"
    for pagina in (random.randint(1, 10), 1):
        cuerpo = {"fields": campos, "limit": 50, "page": pagina, "query": {"bool": {"must": filtros}}}
        async with s.post("https://api.artic.edu/api/v1/artworks/search", json=cuerpo, timeout=web.TIMEOUT) as r:
            r.raise_for_status()
            datos = await r.json(content_type=None)
        candidatos = [o for o in datos.get("data", []) if o.get("image_id")
                      and len(web.limpiar(o.get("description"))) > 150 and not es_repetida(f"aic:{o['id']}")]
        if candidatos:
            break
    else:
        return None
    o = random.choice(candidatos)
    artista = (o.get("artist_display") or "").split("\n")[0]
    texto = "\n".join(filter(None, [
        f"Título: {o.get('title')}", f"Artista: {o.get('artist_display')}" if artista else "",
        f"Fecha: {o.get('date_display')}" if o.get("date_display") else "",
        f"Técnica: {o.get('medium_display')}" if o.get("medium_display") else "",
        f"Origen: {o.get('place_of_origin')}" if o.get("place_of_origin") else "", "",
        web.recortar(web.limpiar(o.get("description")), LARGO_MUSEO)]))
    return {"clave": f"aic:{o['id']}", "arte": arte, "sujeto": "obra", "titulo": o.get("title") or "Sin título",
            "ficha": " · ".join(filter(None, [o.get("title"), artista, o.get("date_display"),
                                              "Art Institute of Chicago"])),
            "imagen": f"https://www.artic.edu/iiif/2/{o['image_id']}/full/843,/0/default.jpg",
            "fuentes": [_fuente("Art Institute of Chicago", f"https://www.artic.edu/artworks/{o['id']}",
                                texto, 1, "aic")]}


_totales_cleveland: dict[str, int] = {}
CLEVELAND = "https://openaccess-api.clevelandart.org/api/artworks/"


async def _desde_cleveland(s, arte: str, sujeto: str | None) -> dict | None:
    tipo = ARTES[arte]["museos"].get("cleveland")
    if not tipo or sujeto == "persona":
        return None
    base = {"has_image": "1", "limit": "50", "type": tipo}
    if tipo not in _totales_cleveland:
        datos = await web.get_json(s, CLEVELAND, {**base, "limit": "1"})
        _totales_cleveland[tipo] = int(datos.get("info", {}).get("total", 0))
    salto = random.randint(0, max(0, _totales_cleveland[tipo] - 50))
    datos = await web.get_json(s, CLEVELAND, {**base, "skip": str(salto)})
    candidatos = [o for o in datos.get("data", [])
                  if ((o.get("images") or {}).get("web") or {}).get("url")
                  and (o.get("did_you_know") or len(web.limpiar(o.get("description"))) > 150)
                  and not es_repetida(f"cma:{o.get('id')}")]
    if not candidatos:
        return None
    o = random.choice([c for c in candidatos if c.get("did_you_know")] or candidatos)
    autores = "; ".join(c.get("description", "") for c in (o.get("creators") or []) if c.get("description"))
    texto = "\n".join(filter(None, [
        f"Ficha: {web.limpiar(o.get('tombstone'))}" if o.get("tombstone") else f"Título: {o.get('title')}",
        f"Autoría: {autores}" if autores else "", f"Técnica: {o.get('technique')}" if o.get("technique") else "",
        "", web.recortar(web.limpiar(o.get("description")), LARGO_MUSEO),
        f"\nDato del museo («¿Sabías que...?»): {web.limpiar(o.get('did_you_know'))}" if o.get("did_you_know") else ""]))
    return {"clave": f"cma:{o.get('id')}", "arte": arte, "sujeto": "obra", "titulo": o.get("title") or "Sin título",
            "ficha": " · ".join(filter(None, [o.get("title"), autores.split(" (")[0], o.get("creation_date"),
                                              "Cleveland Museum of Art"])),
            "imagen": o["images"]["web"]["url"],
            "fuentes": [_fuente("Cleveland Museum of Art", o.get("url") or "https://www.clevelandart.org",
                                texto, 1, "cleveland")]}


async def _desde_vam(s, arte: str, sujeto: str | None) -> dict | None:
    """Victoria and Albert Museum (Londres): moda y artes escénicas."""
    consulta = ARTES[arte]["museos"].get("vam")
    if not consulta or sujeto == "persona":
        return None
    params = {"q": consulta, "images_exist": "1", "page_size": "45", "page": str(random.randint(1, 60))}
    if arte == "moda":
        params["id_category"] = "THES48957"  # categoría «Fashion»
    datos = await web.get_json(s, "https://api.vam.ac.uk/v2/objects/search", params)
    registros = [r for r in datos.get("records", []) if not es_repetida(f"vam:{r.get('systemNumber')}")]
    random.shuffle(registros)
    for r in registros[:6]:
        numero = r.get("systemNumber")
        detalle = await web.get_json(s, f"https://api.vam.ac.uk/v2/object/{numero}")
        rec = detalle.get("record", detalle)
        partes = [rec.get("summaryDescription"), rec.get("physicalDescription"), rec.get("objectHistory"),
                  rec.get("historicalContext")]
        cuerpo = web.limpiar("\n\n".join(p for p in partes if p))
        if len(cuerpo) < 200:
            continue
        creador = (r.get("_primaryMaker") or {}).get("name", "")
        titulo = r.get("_primaryTitle") or r.get("objectType") or "Pieza del V&A"
        texto = "\n".join(filter(None, [
            f"Objeto: {r.get('objectType')}", f"Título: {r.get('_primaryTitle')}" if r.get("_primaryTitle") else "",
            f"Autoría: {creador}" if creador else "", f"Fecha: {r.get('_primaryDate')}" if r.get("_primaryDate") else "",
            f"Lugar: {r.get('_primaryPlace')}" if r.get("_primaryPlace") else "", "",
            web.recortar(cuerpo, LARGO_MUSEO)]))
        base_iiif = (r.get("_images") or {}).get("_iiif_image_base_url")
        return {"clave": f"vam:{numero}", "arte": arte, "sujeto": "obra", "titulo": titulo,
                "ficha": " · ".join(filter(None, [titulo, creador, r.get("_primaryDate"), r.get("_primaryPlace"),
                                                  "Victoria and Albert Museum"])),
                "imagen": f"{base_iiif}full/!800,800/0/default.jpg" if base_iiif else None,
                "fuentes": [_fuente("Victoria and Albert Museum", f"https://collections.vam.ac.uk/item/{numero}/",
                                    texto, 1, "vam")]}
    return None


_token_twitch: dict = {"valor": "", "caduca": 0.0}


async def _token_igdb(s) -> str:
    if _token_twitch["valor"] and _token_twitch["caduca"] > time.time() + 60:
        return _token_twitch["valor"]
    async with s.post("https://id.twitch.tv/oauth2/token", params={
            "client_id": config.TWITCH_CLIENT_ID, "client_secret": config.TWITCH_CLIENT_SECRET,
            "grant_type": "client_credentials"}, timeout=web.TIMEOUT) as r:
        r.raise_for_status()
        datos = await r.json()
    _token_twitch.update(valor=datos["access_token"], caduca=time.time() + int(datos.get("expires_in", 3600)))
    return _token_twitch["valor"]


async def _desde_igdb(s, arte: str, sujeto: str | None) -> dict | None:
    """IGDB (Twitch): videojuegos conocidos, con su resumen; se añade Wikipedia si existe el artículo."""
    if not ARTES[arte]["museos"].get("igdb") or sujeto == "persona" or not config.TWITCH_CLIENT_ID:
        return None
    token = await _token_igdb(s)
    consulta = ("fields name,summary,storyline,first_release_date,url,cover.image_id,"
                "involved_companies.company.name,involved_companies.developer,genres.name; "
                "where total_rating_count > 150 & summary != null; sort total_rating_count desc; "
                f"limit 50; offset {random.randint(0, 900)};")
    async with s.post("https://api.igdb.com/v4/games", data=consulta, timeout=web.TIMEOUT,
                      headers={"Client-ID": config.TWITCH_CLIENT_ID, "Authorization": f"Bearer {token}"}) as r:
        r.raise_for_status()
        juegos = await r.json(content_type=None)
    juegos = [j for j in juegos if not es_repetida(f"igdb:{j.get('id')}")]
    if not juegos:
        return None
    j = random.choice(juegos)
    estudios = [c["company"]["name"] for c in j.get("involved_companies", [])
                if c.get("developer") and isinstance(c.get("company"), dict)]
    anio = time.gmtime(j["first_release_date"]).tm_year if j.get("first_release_date") else None
    texto = "\n".join(filter(None, [
        f"Videojuego: {j.get('name')}", f"Estudio: {', '.join(estudios)}" if estudios else "",
        f"Año: {anio}" if anio else "", f"Géneros: {', '.join(g['name'] for g in j.get('genres', []))}"
        if j.get("genres") else "", "", j.get("summary", ""), j.get("storyline", "")]))
    ficha = {"clave": f"igdb:{j.get('id')}", "arte": arte, "sujeto": "obra", "titulo": j.get("name"),
             "ficha": " · ".join(filter(None, [j.get("name"), "videojuego", ", ".join(estudios[:2]),
                                               str(anio) if anio else ""])),
             "imagen": (f"https://images.igdb.com/igdb/image/upload/t_cover_big/{j['cover']['image_id']}.jpg"
                        if isinstance(j.get("cover"), dict) else None),
             "fuentes": [_fuente("IGDB", j.get("url") or "https://www.igdb.com",
                                 web.recortar(texto, LARGO_MUSEO), 1, "igdb")]}
    # segunda fuente independiente: el artículo de Wikipedia del juego, si existe
    try:
        titulos = await _buscar_wikipedia(s, f"{j.get('name')} videojuego", 0, 3)
        nombre = (j.get("name") or "").lower()
        for t in titulos:
            if nombre and nombre.split(":")[0] in t.lower():
                wp = await _wikipedia(s, "es", t, LARGO_ES)
                if wp:
                    ficha["fuentes"].append(_fuente("Wikipedia (español)", wp["url"], wp["texto"], 1, "wikipedia"))
                break
    except Exception:  # noqa: BLE001
        pass
    return ficha


async def _desde_europeana(s, arte: str, sujeto: str | None) -> dict | None:
    if not config.EUROPEANA_API_KEY or sujeto == "persona":
        return None
    params = {"wskey": config.EUROPEANA_API_KEY, "query": random.choice(ARTES[arte]["busquedas"]),
              "rows": "50", "profile": "rich", "reusability": "open", "media": "true", "thumbnail": "true"}
    datos = await web.get_json(s, "https://api.europeana.eu/record/v2/search.json", params)
    candidatos = [o for o in datos.get("items", []) if len(web.limpiar(o.get("dcDescription"))) > 150
                  and not es_repetida(f"eu:{o.get('id')}")]
    if not candidatos:
        return None
    o = random.choice(candidatos)
    titulo = web.limpiar((o.get("title") or ["Sin título"])[0])
    autor = web.limpiar((o.get("dcCreator") or [""])[0])
    anio = web.limpiar((o.get("year") or [""])[0])
    proveedor = web.limpiar((o.get("dataProvider") or [""])[0])
    url = (o.get("edmIsShownAt") or [o.get("guid") or "https://www.europeana.eu"])[0]
    texto = "\n".join(filter(None, [f"Título: {titulo}", f"Autoría: {autor}" if autor else "",
                                    f"Año: {anio}" if anio else "", f"Institución: {proveedor}" if proveedor else "",
                                    "", web.recortar(web.limpiar(o.get("dcDescription")), LARGO_MUSEO)]))
    return {"clave": f"eu:{o.get('id')}", "arte": arte, "sujeto": "obra", "titulo": titulo,
            "ficha": " · ".join(filter(None, [titulo, autor, anio, proveedor])),
            "imagen": (o.get("edmIsShownBy") or o.get("edmPreview") or [None])[0],
            "fuentes": [_fuente(f"Europeana · {proveedor}" if proveedor else "Europeana", url, texto, 1, "europeana")]}


# ----------------------------------------------------------------------------- Imágenes para las respuestas
async def imagen_de(s, titulo: str) -> dict | None:
    """Busca en Wikipedia (español y luego inglés) la página de una obra y devuelve su imagen principal."""
    for lang in ("es", "en"):
        params = {"action": "query", "format": "json", "formatversion": "2", "generator": "search",
                  "gsrsearch": titulo, "gsrlimit": "3", "gsrnamespace": "0", "prop": "pageimages|info",
                  "inprop": "url", "piprop": "thumbnail", "pithumbsize": "900"}
        try:
            datos = await web.get_json(s, f"https://{lang}.wikipedia.org/w/api.php", params)
        except Exception as e:  # noqa: BLE001
            log.info("Sin imagen para %s (%s): %s", titulo, lang, e)
            continue
        paginas = sorted(datos.get("query", {}).get("pages", []), key=lambda p: p.get("index", 99))
        for p in paginas:
            imagen = (p.get("thumbnail") or {}).get("source")
            if imagen:
                return {"titulo": p.get("title", titulo), "url": p.get("fullurl", ""), "imagen": imagen}
    return None


# ----------------------------------------------------------------------------- Investigación
SYSTEM_INVESTIGACION = """Eres documentalista de arte. Usa la búsqueda web para encontrar entre 3 y 5 páginas FIABLES,
distintas de Wikipedia, sobre el tema indicado: webs de museos o instituciones, prensa cultural, revistas de arte,
artículos de fondo o ensayos. Prioriza las que expliquen qué significa o transmite, el contexto vital del autor,
lo que le costó crearla y su repercusión o legado. Evita tiendas, webs de deberes, foros, redes sociales y webs de citas.
Responde SOLO con JSON: {"paginas": [{"url": "https://...", "aporta": "qué aporta, en una frase"}]}"""


def _relevante(texto: str, titulo: str) -> bool:
    """La página habla del tema: contiene alguna palabra significativa del título."""
    palabras = [p for p in re.findall(r"\w{4,}", titulo.lower()) if p not in {"para", "with", "from", "sobre"}]
    bajo = texto.lower()
    return not palabras or any(p in bajo for p in palabras)


async def investigar(s, ficha: dict, maximo: int = 3) -> int:
    """
    Busca en internet (buscador integrado de Groq) páginas fiables sobre el tema, las descarga y las LEE enteras
    (no se fía del resumen del buscador). Las añade como fuentes. Devuelve cuántas añadió.
    """
    if not llm.puede_buscar():
        return 0
    arte = ARTES.get(ficha["arte"], GENERAL)["nombre"]
    consulta = f"Tema: {ficha['titulo']}\nFicha: {ficha['ficha']}\nArte: {arte}"
    try:
        texto, _, vistas = await llm.chat_con_busqueda(s, SYSTEM_INVESTIGACION,
                                                      [{"role": "user", "content": consulta}], 500)
    except Exception as e:  # noqa: BLE001
        log.info("Investigación fallida para %s: %s", ficha["titulo"], e)
        return 0
    propuestas = []
    try:
        propuestas = [p.get("url", "") for p in llm.extraer_json(texto).get("paginas", []) if isinstance(p, dict)]
    except Exception:  # noqa: BLE001
        pass
    # primero las que propone el modelo; luego las que vio el buscador, las más fiables antes.
    # Una URL inventada no se puede descargar, así que se descarta sola.
    candidatas = [u for u in propuestas if u.startswith("http")] + sorted(vistas, key=web.nivel_de)
    ya = {web.dominio(f["url"]) for f in ficha["fuentes"]}
    anadidas = 0
    for url in candidatas:
        d = web.dominio(url)
        if anadidas >= maximo or not d or d in ya or web.excluido(url):
            continue
        ya.add(d)
        contenido = await web.texto_de_pagina(s, url, LARGO_WEB)
        if len(contenido) < 400 or not _relevante(contenido, ficha["titulo"]):
            continue
        ficha["fuentes"].append(_fuente(d, url, contenido, web.nivel_de(url), f"web:{d}"))
        anadidas += 1
    log.info("Investigación de %s: %d páginas añadidas", ficha["titulo"], anadidas)
    return anadidas


# ----------------------------------------------------------------------------- Contraste en la web
async def anadir_fuentes_web(s, ficha: dict, maximo: int = 2) -> None:
    """Busca el tema en la web (Brave) y añade hasta 2 páginas de otros sitios como fuentes extra."""
    if not config.BRAVE_API_KEY:
        return
    try:
        resultados = await web.buscar_web(s, f"\"{ficha['titulo']}\" {ARTES.get(ficha['arte'], GENERAL)['nombre']}")
    except Exception as e:  # noqa: BLE001
        log.info("Búsqueda web fallida: %s", e)
        return
    ya = {web.dominio(f["url"]) for f in ficha["fuentes"]}
    anadidas = 0
    for r in sorted(resultados, key=lambda r: web.nivel_de(r["url"])):
        d = web.dominio(r["url"])
        if anadidas >= maximo or web.excluido(r["url"]) or d in ya:
            continue
        texto = await web.texto_de_pagina(s, r["url"], 2500)
        if len(texto) < 300:
            continue
        nivel = web.nivel_de(r["url"])
        nombre = (r["titulo"][:60] or d) + f" ({d})"
        ficha["fuentes"].append(_fuente(nombre, r["url"], texto, nivel, f"web:{d}"))
        ya.add(d)
        anadidas += 1


# ----------------------------------------------------------------------------- Entrada principal
GENERADORES = [(_desde_wikidata, 3), (_desde_busqueda, 1), (_desde_aic, 3), (_desde_cleveland, 3),
               (_desde_vam, 3), (_desde_igdb, 3), (_desde_europeana, 4)]


def _orden_ponderado(opciones: list[tuple]) -> list:
    restantes, orden = list(opciones), []
    while restantes:
        elegido = random.choices(restantes, weights=[p for _, p in restantes])[0]
        restantes.remove(elegido)
        orden.append(elegido[0])
    return orden


async def obtener_ficha(s, arte: str, sujeto: str | None = None) -> dict:
    """sujeto pedido: 'obra', 'persona' o None (cualquiera; puede salir también un evento o un tema)."""
    for funcion in _orden_ponderado(GENERADORES):
        try:
            ficha = await funcion(s, arte, sujeto)
        except Exception as e:  # noqa: BLE001
            log.warning("Fuente %s (%s) falló: %s: %s", funcion.__name__, arte, type(e).__name__, e)
            continue
        if ficha and ficha.get("fuentes") and not es_repetida(ficha["clave"]):
            return ficha
    raise NoEncontrado(f"{arte}/{sujeto}")


def material(ficha: dict) -> str:
    partes = [f"TEMA: {ficha['titulo']}", f"FICHA (datos estructurados): {ficha['ficha']}"]
    for i, f in enumerate(ficha["fuentes"], 1):
        partes.append(f"[{i}] {f['nombre']}\n{f['texto']}")
    return "\n\n".join(partes)
