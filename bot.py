"""
Bot de Discord de cultura y arte.

Publicaciones automáticas (ver programador.py) y comandos:
  /pregunta id pregunta   -> conversación sobre una publicación (3 preguntas por persona y publicación)
  /publicar-ahora         -> (administradores) publica ya un dato de arte o el newsletter, para pruebas
  /reponer                -> (administradores) prepara ya publicaciones en reserva
  /estado                 -> (administradores) reserva, canales, próximas horas y uso de la IA
  /canal                  -> (administradores) añade o quita el canal actual de los canales donde publica

Al entrar en un servidor nuevo deja un mensaje de bienvenida con un botón «Elegir canal». Un administrador lo pulsa,
elige el canal en un desplegable que solo ve él, recibe la confirmación en privado y el mensaje de bienvenida se borra.

Puede estar en varios servidores y publicar en varios canales a la vez: cada publicación se envía a todos
los canales configurados con el mismo número (#0147), así que /pregunta funciona igual en cualquiera.
"""

import asyncio
import logging
import re

import discord
from discord import app_commands

import config
import db
import fuentes
import llm
import programador
import redaccion
import web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("discord").setLevel(logging.WARNING)
log = logging.getLogger("bot-arte")

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]
COLOR = discord.Color.from_rgb(176, 141, 87)


def _enlace(f: dict) -> str:
    nombre = re.sub(r"[\[\]]", "", f["nombre"])
    url = f["url"].replace(" ", "%20").replace(")", "%29")
    return f"[{nombre}]({url})"


def trocear(texto: str, limite: int = 1900) -> list[str]:
    trozos = []
    while len(texto) > limite:
        corte = texto.rfind("\n", 0, limite)
        if corte < limite // 2:
            corte = texto.rfind(" ", 0, limite)
        trozos.append(texto[:corte if corte > 0 else limite])
        texto = texto[corte if corte > 0 else limite:].lstrip()
    return trozos + ([texto] if texto else [])


# ---------------------------------------------------------------- formato de las publicaciones
def embed_arte(pub: dict, numero: int) -> discord.Embed:
    info = fuentes.ARTES.get(pub["arte"], fuentes.GENERAL)
    apoyan = max(1, int(pub["extra"].get("apoyan", 1)))
    citadas, otras = pub["fuentes"][:apoyan], pub["fuentes"][apoyan:]
    partes = [f"**{pub['ficha']}**", pub["cuerpo"], "",
              redaccion.ETIQUETAS.get(pub["verificacion"], ""),
              "📚 **Fuente:** " + " · ".join(_enlace(f) for f in citadas)]
    if otras:
        partes.append("🔎 **Para saber más:** " + " · ".join(_enlace(f) for f in otras))
    embed = discord.Embed(title=f"#{numero:04d} · {info['emoji']} {info['nombre']} · "
                                f"{redaccion.nombre_tipo(pub['arte'], pub['tipo'], pub['extra'].get('sujeto'), pub['titulo'])}"[:256],
                          url=citadas[0]["url"] if citadas else None,
                          description="\n".join(partes)[:4000], color=COLOR)
    if pub.get("imagen"):
        embed.set_image(url=pub["imagen"])
    embed.set_footer(text=f"¿Quieres saber más? Usa /pregunta id:{numero}")
    return embed


def embed_newsletter(pub: dict, numero: int) -> discord.Embed:
    fecha = db.ahora()
    titulo = f"📰 #{numero:04d} · Newsletter cultural · {DIAS[fecha.weekday()]} {fecha.day} de {MESES[fecha.month - 1]}"
    bloques = []
    for it in pub["extra"].get("items", []):
        bloques.append(f"{it['emoji']} **{it['titular']}**\n{it['texto']}\n🔗 {_enlace({'nombre': it['fuente'], 'url': it['url']})}")
    embed = discord.Embed(title=titulo[:256], description="\n\n".join(bloques)[:4000], color=COLOR)
    embed.set_footer(text=f"¿Dudas sobre alguna noticia? Usa /pregunta id:{numero}")
    return embed


# ---------------------------------------------------------------- bot
class BotArte(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.default())  # solo comandos: no necesita leer mensajes
        self.tree = app_commands.CommandTree(self)
        self.sesion = None
        self._sincronizados: set[int] = set()

    async def setup_hook(self) -> None:
        self.sesion = web.nueva_sesion()
        fuentes.es_repetida = db.clave_usada
        self.add_view(VistaBienvenida())  # el botón sigue funcionando aunque el bot se reinicie
        asyncio.create_task(programador.bucle(self))

    async def sincronizar(self, guild: discord.abc.Snowflake) -> None:
        """Registra los comandos en un servidor: aparecen al instante (los globales tardan hasta 1 hora)."""
        try:
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            self._sincronizados.add(guild.id)
        except Exception:  # noqa: BLE001
            log.exception("No se pudieron registrar los comandos en el servidor %s", guild.id)

    # ------------------------------------------------------------ canales
    @staticmethod
    def ids_canales() -> list[int]:
        """Canales del .env (CANALES / CANAL_ID) más los añadidos con /canal, sin repetir."""
        return list(dict.fromkeys(config.CANALES + [int(c["canal_id"]) for c in db.canales()]))

    async def canal(self, canal_id: int) -> discord.abc.Messageable:
        return self.get_channel(canal_id) or await self.fetch_channel(canal_id)

    async def close(self) -> None:
        if self.sesion:
            await self.sesion.close()
        await super().close()

    async def enviar(self, pub: dict) -> int | None:
        """Publica en todos los canales con el mismo número (#0147). Devuelve ese número.
        Si falla en algún canal, sigue con los demás; si falla en todos, la publicación vuelve a la reserva."""
        destinos = self.ids_canales()
        if not destinos:
            raise RuntimeError("No hay ningún canal configurado: usa /canal en el canal donde quieras publicar")
        numero = db.marcar_publicada(pub["id"], None)
        enviados, errores = [], []
        try:
            embed = embed_newsletter(pub, numero) if pub["clase"] == "newsletter" else embed_arte(pub, numero)
        except Exception:
            db.revertir_a_reserva(pub["id"])
            raise
        for canal_id in destinos:
            try:
                mensaje = await (await self.canal(canal_id)).send(embed=embed)
                enviados.append(f"{canal_id}:{mensaje.id}")
            except Exception as e:  # noqa: BLE001
                log.warning("No se pudo publicar #%04d en el canal %s: %s", numero, canal_id, e)
                errores.append(f"{canal_id}: {type(e).__name__}: {e}")
        if not enviados:
            db.revertir_a_reserva(pub["id"])
            raise RuntimeError("No se pudo publicar en ningún canal. " + " · ".join(errores)[:500])
        db.actualizar_mensaje(pub["id"], ",".join(enviados))
        log.info("Publicada #%04d (%s %s) en %d de %d canales", numero, pub["clase"], pub.get("arte") or "",
                 len(enviados), len(destinos))
        return numero


bot = BotArte()


# ---------------------------------------------------------------- /pregunta
def system_pregunta(pub: dict) -> str:
    if pub["clase"] == "newsletter":
        publicado = "\n".join(f"- {it['titular']}: {it['texto']}" for it in pub["extra"].get("items", []))
    else:
        publicado = f"{pub['ficha']}\n{pub['cuerpo']}"
    material = "\n\n".join(f"[{i}] {f['nombre']}\n{f['texto']}" for i, f in enumerate(pub["fuentes"], 1))
    return f"""Eres un experto en arte y cultura (cine, música, teatro, arquitectura, pintura, fotografía, escultura, moda y videojuegos) que responde preguntas en un canal de Discord.
Responde en el idioma de la pregunta (normalmente español de España), de forma clara y amena, en menos de 170 palabras.

LO QUE SE PUBLICÓ:
{publicado}

FUENTES DE LA PUBLICACIÓN:
{material}

Cómo responder:
1. Si la respuesta está en las FUENTES DE LA PUBLICACIÓN, úsalas y cita cada dato con su número, por ejemplo [1].
2. Si no está, o si te piden buscar algo, usa la búsqueda web. Prefiere fuentes fiables: museos, instituciones,
   enciclopedias y medios conocidos. Cita esos datos como [web] e indica el nombre del sitio, por ejemplo "según The Guardian [web]".
   Si un dato solo aparece en blogs o foros, añade "(sin confirmar)".
3. Puedes tratar temas polémicos o escándalos si están documentados; cuéntalos con rigor, sin sensacionalismo.
4. Nunca inventes fechas, cifras, precios, citas ni enlaces. No escribas URLs: el bot añade los enlaces.
5. Si después de buscar sigues sin poder responder, empieza tu respuesta EXACTAMENTE con [SIN_RESPUESTA] y explica brevemente por qué.
6. Si la pregunta no tiene que ver con la publicación, respóndela brevemente si es cultural, o reconduce con amabilidad.
7. IMÁGENES: el bot puede mostrar imágenes. Si te piden una foto o imagen, o si ver una obra concreta ayuda mucho
   a entender la respuesta, añade AL FINAL una línea por imagen con este formato exacto (máximo 3):
   [IMAGEN: nombre de la obra o persona tal como se buscaría en Wikipedia]
   Por ejemplo: [IMAGEN: Getty Center]. Nunca digas que no puedes mostrar imágenes ni pongas enlaces a imágenes.
Los mensajes anteriores de la conversación son preguntas de la misma persona sobre esta publicación."""


def _enlaces_web(urls: set[str], fuentes_pub: list[dict], maximo: int = 4) -> list[str]:
    """Enlaces de la búsqueda web (los ha visto el buscador, no los ha escrito el modelo), mejores primero."""
    ya = {web.dominio(f["url"]) for f in fuentes_pub}
    vistos, salida = set(), []
    for u in sorted(urls, key=lambda u: (web.nivel_de(u), len(u))):
        d = web.dominio(u)
        if not d or d in ya or d in vistos or web.excluido(u):
            continue
        vistos.add(d)
        etiqueta = "" if web.nivel_de(u) <= 2 else " (sin confirmar)"
        salida.append(f"-# 🌐 {d}{etiqueta}: <{u}>")
        if len(salida) >= maximo:
            break
    return salida


@bot.tree.command(name="pregunta", description="Pregunta sobre una publicación del bot (usa su número)")
@app_commands.describe(id="Número de la publicación, por ejemplo 147", pregunta="Tu pregunta")
async def cmd_pregunta(interaction: discord.Interaction, id: int, pregunta: str) -> None:
    pub = db.por_numero(id)
    if not pub or pub["estado"] != "publicada":
        await interaction.response.send_message(f"No encuentro la publicación #{id:04d}.", ephemeral=True)
        return
    anteriores = db.preguntas_de(pub["id"], interaction.user.id)
    usadas = sum(1 for a in anteriores if a.get("contada", 1))
    if usadas >= config.PREGUNTAS_POR_PERSONA:
        await interaction.response.send_message(
            f"Ya has hecho {config.PREGUNTAS_POR_PERSONA} preguntas sobre la #{id:04d}. ¡Prueba con otra publicación!",
            ephemeral=True)
        return
    if db.preguntas_hoy() >= config.PREGUNTAS_MAX_DIA:
        await interaction.response.send_message("Hoy ya se ha alcanzado el máximo de preguntas del servidor. "
                                                "¡Vuelve mañana!", ephemeral=True)
        return
    await interaction.response.defer(thinking=True)
    mensajes = []
    for a in anteriores[-4:]:
        mensajes += [{"role": "user", "content": a["pregunta"]}, {"role": "assistant", "content": a["respuesta"]}]
    mensajes.append({"role": "user", "content": pregunta[:800]})
    try:
        respuesta, _, urls = await llm.chat_con_busqueda(bot.sesion, system_pregunta(pub), mensajes, 600)
    except Exception:  # noqa: BLE001
        log.exception("Error respondiendo a una pregunta")
        await interaction.followup.send("Ahora mismo no puedo responder (la IA no está disponible). "
                                        "Inténtalo en un rato; no se ha gastado tu pregunta.")
        return

    sin_respuesta = respuesta.lstrip().startswith("[SIN_RESPUESTA]")
    respuesta = respuesta.replace("[SIN_RESPUESTA]", "").strip()
    pedidas = [m.strip() for m in _MARCA_IMAGEN.findall(respuesta)][:3]
    respuesta = _MARCA_IMAGEN.sub("", respuesta).strip()
    db.guardar_pregunta(pub["id"], interaction.user.id, interaction.user.display_name, pregunta, respuesta,
                        contada=not sin_respuesta)

    citadas = sorted({int(n) for n in re.findall(r"\[(\d+)\]", respuesta) if 1 <= int(n) <= len(pub["fuentes"])})
    lineas = [f"-# [{n}] {pub['fuentes'][n - 1]['nombre']}: <{pub['fuentes'][n - 1]['url']}>" for n in citadas]
    if "[web]" in respuesta.lower() or urls:
        lineas += _enlaces_web(urls, pub["fuentes"])
    quedan = config.PREGUNTAS_POR_PERSONA - usadas - (0 if sin_respuesta else 1)
    pie = ("-# Esta pregunta no se ha descontado porque no he encontrado la respuesta." if sin_respuesta else
           f"-# Te {'queda' if quedan == 1 else 'quedan'} {quedan} {'pregunta' if quedan == 1 else 'preguntas'}"
           f" sobre esta publicación.")
    texto = (f"💬 **{interaction.user.display_name}** sobre **#{id:04d} · {pub['titulo']}**\n> {pregunta[:300]}\n\n"
             f"{respuesta}\n" + "\n".join(lineas) + f"\n{pie}")
    for trozo in trocear(texto):
        await interaction.followup.send(trozo, suppress_embeds=True)
    if pedidas:
        await enviar_imagenes(interaction, pedidas)


_MARCA_IMAGEN = re.compile(r"\[\s*IMAGEN\s*:\s*([^\]\n]{2,120})\]", re.I)


async def enviar_imagenes(interaction: discord.Interaction, titulos: list[str]) -> None:
    """Busca cada obra en Wikipedia/Wikimedia Commons y envía sus imágenes (libres) con enlace a su página."""
    embeds, sin_imagen, vistas = [], [], set()
    for titulo in titulos:
        try:
            img = await fuentes.imagen_de(bot.sesion, titulo)
        except Exception:  # noqa: BLE001
            img = None
        if not img or img["imagen"] in vistas:
            sin_imagen.append(titulo)
            continue
        vistas.add(img["imagen"])
        e = discord.Embed(title=img["titulo"][:256], url=img["url"] or None, color=COLOR)
        e.set_image(url=img["imagen"])
        e.set_footer(text="Imagen: Wikipedia / Wikimedia Commons")
        embeds.append(e)
    if embeds:
        await interaction.followup.send(embeds=embeds)
    if sin_imagen:
        await interaction.followup.send(f"-# No he encontrado una imagen libre de: {', '.join(sin_imagen)}.")


@cmd_pregunta.autocomplete("id")
async def autocompletar_id(interaction: discord.Interaction, actual: str) -> list[app_commands.Choice[int]]:
    filas = db.ultimas_publicadas(25, actual.strip().lstrip("#").lstrip("0"))
    return [app_commands.Choice(name=f"#{f['numero']:04d} · {(f['titulo'] or '')[:85]}", value=f["numero"])
            for f in filas]


# ---------------------------------------------------------------- comandos de administración
OPCIONES_ARTE = [app_commands.Choice(name=f"{v['emoji']} {v['nombre']}", value=k) for k, v in fuentes.ARTES.items()]


@bot.tree.command(name="publicar-ahora", description="(Admin) Publica ya en el canal, para pruebas")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
@app_commands.describe(que="Qué publicar", arte="Arte concreto (solo para publicaciones de arte)")
@app_commands.choices(que=[app_commands.Choice(name="Publicación de arte", value="arte"),
                           app_commands.Choice(name="Newsletter", value="newsletter")], arte=OPCIONES_ARTE)
async def cmd_publicar(interaction: discord.Interaction, que: app_commands.Choice[str],
                       arte: app_commands.Choice[str] | None = None) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        if que.value == "newsletter":
            numero = await programador.publicar_newsletter(bot, db.ahora().date().isoformat())
        else:
            numero = await programador.publicar_arte(bot, arte.value if arte else None)
    except Exception as e:  # noqa: BLE001
        log.exception("Error en /publicar-ahora")
        await interaction.followup.send(f"Error: {type(e).__name__}: {str(e)[:300]}", ephemeral=True)
        return
    canales = ", ".join(f"<#{c}>" for c in bot.ids_canales())
    await interaction.followup.send(f"Publicado #{numero:04d} en {canales}." if numero else
                                    "No se pudo publicar (mira los registros con `docker compose logs bot`).",
                                    ephemeral=True)


@bot.tree.command(name="reponer", description="(Admin) Prepara ya publicaciones en reserva")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
@app_commands.describe(cuantas="Cuántas preparar como máximo (por defecto 3)")
async def cmd_reponer(interaction: discord.Interaction, cuantas: app_commands.Range[int, 1, 20] = 3) -> None:
    await interaction.response.send_message(f"Preparando hasta {cuantas} publicaciones en segundo plano. "
                                            "Consulta /estado en unos minutos.", ephemeral=True)
    asyncio.create_task(programador.reponer_reserva(bot.sesion, config.RESERVA_POR_ARTE, maximo_nuevas=cuantas))


@bot.tree.command(name="estado", description="(Admin) Reserva, horarios y uso de la IA")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def cmd_estado(interaction: discord.Interaction) -> None:
    # Discord da 3 segundos para contestar: primero «pensando…» y luego el resultado (hasta 15 minutos)
    await interaction.response.defer(ephemeral=True, thinking=True)
    reserva = db.reserva_por_arte()
    lineas = ["**Reserva por arte**"]
    lineas += [f"{v['emoji']} {v['nombre']}: {reserva.get(k, 0)}" for k, v in fuentes.ARTES.items()]
    hn = config.HORA_NEWSLETTER
    horas = ", ".join(f"{h:02d}:{m:02d}" for h, m in config.HORAS_PUBLICACION)
    lineas += ["", f"**Horario:** newsletter {hn[0]:02d}:{hn[1]:02d} · arte {horas} · descanso: "
                   f"{DIAS[config.DIA_DESCANSO]} ({config.ZONA})",
               f"**IA:** {llm.descripcion()}",
               "", "**Canales donde publica**", *lineas_canales(),
               "",
               f"**Preguntas hoy:** {db.preguntas_hoy()} / {config.PREGUNTAS_MAX_DIA}"]
    uso = db.uso_hoy()
    if uso:
        lineas.append("**Uso de la IA hoy:** " + " · ".join(f"{u['proveedor']}: {u['llamadas']} llamadas, "
                                                             f"{u['tokens']:,} tokens" for u in uso))
    await interaction.followup.send("\n".join(lineas)[:2000], ephemeral=True)


NECESARIOS = ("view_channel", "send_messages", "embed_links")
NOMBRES_PERMISO = {"view_channel": "Ver canal", "send_messages": "Enviar mensajes", "embed_links": "Insertar enlaces"}


def permisos_que_faltan(canal) -> list[str]:
    guild = getattr(canal, "guild", None)
    if guild is None or guild.me is None:
        return []
    permisos = canal.permissions_for(guild.me)
    return [NOMBRES_PERMISO[p] for p in NECESARIOS if not getattr(permisos, p)]


def lineas_canales() -> list[str]:
    en_env = set(config.CANALES)
    salida = []
    for canal_id in bot.ids_canales():
        origen = ".env" if canal_id in en_env else "/canal"
        canal = bot.get_channel(canal_id)
        if canal is None:
            salida.append(f"⚠️ `{canal_id}` ({origen}): el bot no lo ve (¿lo han borrado o no tiene acceso?)")
            continue
        faltan = permisos_que_faltan(canal)
        estado = "✅" if not faltan else "⚠️ faltan permisos: " + ", ".join(faltan)
        salida.append(f"{estado} <#{canal_id}> · {canal.guild.name} ({origen})")
    return salida or ["Ninguno. Usa `/canal accion:Añadir este canal` en el canal donde quieras que publique."]


def activar_canal(canal: discord.TextChannel, usuario) -> tuple[bool, str]:
    """Añade un canal a la lista. Devuelve (quedó activo, texto para el administrador)."""
    faltan = permisos_que_faltan(canal)
    if faltan:
        return False, (f"No he activado <#{canal.id}>: al bot le faltan estos permisos ahí: {', '.join(faltan)}. "
                       "Dáselos en Editar canal → Permisos y vuelve a probar.")
    if canal.id in config.CANALES or not db.anadir_canal(canal.id, canal.guild.id, canal.name, canal.guild.name,
                                                        str(usuario)):
        return True, f"<#{canal.id}> ya estaba activo."
    log.info("Canal añadido: %s (%s) por %s", canal.id, canal.guild.name, usuario)
    hn = config.HORA_NEWSLETTER
    horas = " y ".join(f"{h}:{m:02d}" for h, m in config.HORAS_PUBLICACION)
    return True, (f"✅ Listo: publicaré en <#{canal.id}> el newsletter a las {hn[0]}:{hn[1]:02d} y arte a las {horas}, "
                  f"de lunes a sábado (hora de España). Cualquiera puede preguntar sobre una publicación con "
                  f"`/pregunta`. Para cambiar de canal más adelante, usa `/canal`.")


# ---------------------------------------------------------------- bienvenida al entrar en un servidor
def es_admin(interaction: discord.Interaction) -> bool:
    permisos = getattr(interaction.user, "guild_permissions", None)
    return bool(permisos and (permisos.administrator or permisos.manage_guild))


class ElegirCanal(discord.ui.ChannelSelect):
    def __init__(self, mensaje_bienvenida: discord.Message | None) -> None:
        super().__init__(placeholder="Elige el canal donde publicaré…",
                         channel_types=[discord.ChannelType.text, discord.ChannelType.news])
        self.mensaje_bienvenida = mensaje_bienvenida

    async def callback(self, interaction: discord.Interaction) -> None:
        if not es_admin(interaction):
            await interaction.response.send_message("Solo un administrador puede elegir el canal.", ephemeral=True)
            return
        canal = interaction.guild.get_channel(self.values[0].id)
        if not isinstance(canal, discord.TextChannel):
            await interaction.response.edit_message(content="No encuentro ese canal. Prueba con otro.", view=self.view)
            return
        activo, texto = activar_canal(canal, interaction.user)
        if not activo:  # faltan permisos: se queda el desplegable para elegir otro o reintentar
            await interaction.response.edit_message(content=texto, view=self.view)
            return
        await interaction.response.edit_message(content=texto, view=None)
        self.view.stop()
        if self.mensaje_bienvenida:
            try:
                await self.mensaje_bienvenida.delete()  # deja el canal como estaba
            except discord.HTTPException:
                pass


class VistaElegir(discord.ui.View):
    def __init__(self, mensaje_bienvenida: discord.Message | None) -> None:
        super().__init__(timeout=600)
        self.add_item(ElegirCanal(mensaje_bienvenida))


class VistaBienvenida(discord.ui.View):
    """Botón del mensaje de bienvenida. Es persistente: funciona aunque el bot se haya reiniciado."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Elegir canal", emoji="⚙️", style=discord.ButtonStyle.primary,
                       custom_id="bienvenida:elegir-canal")
    async def elegir(self, interaction: discord.Interaction, _boton: discord.ui.Button) -> None:
        if not es_admin(interaction):
            await interaction.response.send_message("Solo un administrador del servidor puede elegir el canal.",
                                                    ephemeral=True)
            return
        await interaction.response.send_message("¿En qué canal quieres que publique?", ephemeral=True,
                                                view=VistaElegir(interaction.message))


def canal_para_bienvenida(guild: discord.Guild) -> discord.TextChannel | None:
    """El canal de mensajes del sistema si el bot puede escribir ahí; si no, el primero donde pueda."""
    candidatos = ([guild.system_channel] if guild.system_channel else []) + \
        sorted(guild.text_channels, key=lambda c: c.position)
    return next((c for c in candidatos if not permisos_que_faltan(c)), None)


async def enviar_bienvenida(guild: discord.Guild) -> None:
    if any(int(c["guild_id"] or 0) == guild.id for c in db.canales()):
        return  # ya tenía canal (por ejemplo, el bot se fue y ha vuelto)
    canal = canal_para_bienvenida(guild)
    if canal is None:
        log.info("Sin canal donde dejar la bienvenida en %s: tendrán que usar /canal", guild.name)
        return
    embed = discord.Embed(
        title=f"👋 ¡Hola! Soy {bot.user.name}",
        description="Publico un newsletter cultural por la mañana y datos de arte por la tarde, de lunes a sábado.\n\n"
                    "Un administrador puede elegir el canal donde publicaré con el botón de abajo. "
                    "Este mensaje desaparecerá en cuanto esté configurado.",
        color=COLOR)
    try:
        await canal.send(embed=embed, view=VistaBienvenida())
    except discord.HTTPException as e:
        log.warning("No se pudo enviar la bienvenida en %s: %s", guild.name, e)


@bot.tree.command(name="canal", description="(Admin) Añade o quita este canal de los canales donde publica el bot")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
@app_commands.describe(accion="Qué hacer con el canal actual")
@app_commands.choices(accion=[app_commands.Choice(name="Añadir este canal", value="anadir"),
                              app_commands.Choice(name="Quitar este canal", value="quitar")])
async def cmd_canal(interaction: discord.Interaction, accion: app_commands.Choice[str]) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)  # ver cmd_estado
    canal = interaction.channel
    if accion.value == "anadir":
        if not isinstance(canal, discord.TextChannel):
            await interaction.followup.send("Usa este comando dentro de un canal de texto.", ephemeral=True)
            return
        _, texto = activar_canal(canal, interaction.user)
    else:
        if canal.id in config.CANALES:
            texto = (f"<#{canal.id}> está puesto en el archivo `.env` del servidor (CANALES o CANAL_ID). "
                     "Para quitarlo, bórralo de ahí y ejecuta `docker compose up -d`.")
        elif db.quitar_canal(canal.id):
            log.info("Canal quitado: %s por %s", canal.id, interaction.user)
            texto = f"Hecho: dejo de publicar en <#{canal.id}>. Las publicaciones antiguas se quedan."
        else:
            texto = f"<#{canal.id}> no estaba en la lista."
    await interaction.followup.send(texto, ephemeral=True)


@bot.event
async def on_ready() -> None:
    for guild in bot.guilds:
        if guild.id not in bot._sincronizados:
            await bot.sincronizar(guild)
    canales = bot.ids_canales()
    log.info("Conectado como %s · %d servidores · %d canales · IA: %s", bot.user, len(bot.guilds), len(canales),
             llm.descripcion())
    if not canales:
        log.warning("No hay canales configurados: usa /canal en Discord o pon CANALES en .env")


@bot.event
async def on_guild_join(guild: discord.Guild) -> None:
    log.info("Añadido al servidor %s (%s)", guild.name, guild.id)
    await bot.sincronizar(guild)
    await enviar_bienvenida(guild)


@bot.event
async def on_guild_remove(guild: discord.Guild) -> None:
    bot._sincronizados.discard(guild.id)
    log.info("Expulsado del servidor %s (%s)", guild.name, guild.id)


if __name__ == "__main__":
    if not config.DISCORD_TOKEN:
        raise SystemExit("Faltan variables en .env: DISCORD_TOKEN")
    if not llm.PROVEEDORES:
        raise SystemExit("No hay ninguna IA configurada: pon al menos GROQ_API_KEY o GEMINI_API_KEY en .env")
    bot.run(config.DISCORD_TOKEN, log_handler=None)
