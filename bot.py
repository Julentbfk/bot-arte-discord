"""
Bot de Discord de arte (v6: modos por canal, sin preguntas).

Publica dos veces al día una obra en todos sus canales, cada uno con el formato de su modo:
  dato -> «Dato curioso»: ficha, texto corto, verificación, fuentes e imagen
  obra -> solo la obra: ficha, imagen, enlace «Más información» y, en música, el vídeo de YouTube (se reproduce
          dentro de Discord)

Comandos (solo administradores, y solo en el canal gestor, CANAL_GESTOR en el .env):
  /canal           -> añade, quita o cambia el modo de cualquier canal, o los lista
  /estado          -> reserva, canales con su modo y permisos, horario y uso de la IA
  /reponer         -> prepara ya publicaciones en reserva
  /publicar-ahora  -> publica ya, para pruebas

Al entrar en un servidor nuevo deja un mensaje de bienvenida con un botón «Elegir canal»: un administrador elige
el canal y el modo en privado, y el mensaje de bienvenida se borra.
"""

import asyncio
import logging
import re

import discord
from discord import app_commands

import canales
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
COLOR = discord.Color.from_rgb(176, 141, 87)
MODO_TEXTO = {"dato": "🧠 Dato curioso", "obra": "🖼️ Obra"}


def _enlace(f: dict) -> str:
    nombre = re.sub(r"[\[\]]", "", f["nombre"])
    url = f["url"].replace(" ", "%20").replace(")", "%29")
    return f"[{nombre}]({url})"


def _ficha_corta(pub: dict) -> str:
    return pub["ficha"] if len(pub["ficha"]) <= 110 else pub["ficha"][:108].rstrip(" ·—,") + "…"  # una línea


# ---------------------------------------------------------------- formato de las publicaciones
def embed_dato(pub: dict, numero: int) -> discord.Embed:
    """Modo «dato»: el «Dato curioso» completo."""
    apoyan = max(1, int(pub["extra"].get("apoyan", 1)))
    citadas, otras = pub["fuentes"][:apoyan], pub["fuentes"][apoyan:]
    partes = [f"**{_ficha_corta(pub)}**", pub["cuerpo"], "",
              redaccion.ETIQUETAS.get(pub["verificacion"], ""),
              "📚 **Fuente:** " + " · ".join(_enlace(f) for f in citadas)]
    if otras:
        partes.append("🔎 **Para saber más:** " + " · ".join(_enlace(f) for f in otras))
    embed = discord.Embed(title=redaccion.titulo_embed(pub["arte"], numero)[:256],
                          url=citadas[0]["url"] if citadas else None,
                          description="\n".join(partes)[:4000], color=COLOR)
    if pub.get("imagen"):
        embed.set_image(url=pub["imagen"])
    return embed


def enlace_obra(pub: dict) -> dict | None:
    return pub["extra"].get("enlace") or fuentes.mejor_enlace(pub["fuentes"])


def embed_obra(pub: dict, numero: int) -> discord.Embed:
    """Modo «obra»: solo la ficha, la imagen y un enlace para informarse."""
    info = fuentes.ARTES.get(pub["arte"], fuentes.GENERAL)
    enlace = enlace_obra(pub)
    partes = [f"**{_ficha_corta(pub)}**"]
    if enlace:
        partes.append(f"🔗 **Más información:** {_enlace(enlace)}")
    embed = discord.Embed(title=f"{info['emoji']} #{numero:04d} · {info['nombre']}"[:256],
                          url=enlace["url"] if enlace else None, description="\n".join(partes)[:4000], color=COLOR)
    if pub.get("imagen"):
        embed.set_image(url=pub["imagen"])
    return embed


def mensajes_para(pub: dict, numero: int, modo: str) -> list[dict]:
    """Lo que se envía a un canal según su modo: uno o dos mensajes (en música, el vídeo aparte para que Discord
    muestre el reproductor). Una publicación sin texto (preparada sin IA) siempre sale en formato «obra»."""
    if modo == "dato" and pub.get("cuerpo"):
        return [{"embed": embed_dato(pub, numero)}]
    salida = [{"embed": embed_obra(pub, numero)}]
    youtube = pub["extra"].get("youtube")
    if pub["arte"] == "musica" and youtube:
        salida.append({"content": f"🎧 {web.url_youtube(youtube)}"})
    return salida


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
        fuentes.necesita_youtube = canales.hay_canales_obra
        self.add_view(VistaBienvenida())  # el botón sigue funcionando aunque el bot se reinicie
        asyncio.create_task(programador.bucle(self))

    async def sincronizar(self, guild: discord.abc.Snowflake) -> None:
        """Registra los comandos en un servidor: aparecen al instante (los globales tardan hasta 1 hora).
        Los comandos que ya no existen (como /pregunta desde la v6) desaparecen del menú."""
        try:
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            self._sincronizados.add(guild.id)
        except Exception:  # noqa: BLE001
            log.exception("No se pudieron registrar los comandos en el servidor %s", guild.id)

    async def canal(self, canal_id: int) -> discord.abc.Messageable:
        return self.get_channel(canal_id) or await self.fetch_channel(canal_id)

    async def close(self) -> None:
        if self.sesion:
            await self.sesion.close()
        await super().close()

    async def enviar(self, pub: dict) -> int | None:
        """Publica en todos los canales con el mismo número (#0147), cada uno con el formato de su modo.
        Si falla en algún canal, sigue con los demás; si falla en todos, la publicación vuelve a la reserva."""
        destinos = canales.modos()
        if not destinos:
            raise RuntimeError("No hay ningún canal configurado: usa /canal en el canal gestor o CANALES en el .env")
        numero = db.marcar_publicada(pub["id"], None)
        try:
            por_modo = {m: mensajes_para(pub, numero, m) for m in set(destinos.values())}
        except Exception:
            db.revertir_a_reserva(pub["id"])
            raise
        enviados, errores = [], []
        for canal_id, modo in destinos.items():
            try:
                canal = await self.canal(canal_id)
                for i, m in enumerate(por_modo[modo]):
                    mensaje = await canal.send(**m)
                    if i == 0:
                        enviados.append(f"{canal_id}:{mensaje.id}")
            except Exception as e:  # noqa: BLE001
                log.warning("No se pudo publicar #%04d en el canal %s: %s", numero, canal_id, e)
                errores.append(f"{canal_id}: {type(e).__name__}: {e}")
        if not enviados:
            db.revertir_a_reserva(pub["id"])
            raise RuntimeError("No se pudo publicar en ningún canal. " + " · ".join(errores)[:500])
        db.actualizar_mensaje(pub["id"], ",".join(enviados))
        log.info("Publicada #%04d (%s %s) en %d de %d canales", numero, pub["tipo"], pub.get("arte") or "",
                 len(enviados), len(destinos))
        return numero


bot = BotArte()


# ---------------------------------------------------------------- canal gestor
async def fuera_del_gestor(interaction: discord.Interaction) -> bool:
    """Los comandos de administración solo funcionan en el canal gestor. Devuelve True si hay que pararse."""
    if not config.CANAL_GESTOR:
        await interaction.response.send_message(
            "Falta `CANAL_GESTOR` en el `.env`: pon el ID del canal de administración y reinicia el bot "
            "(`docker compose up -d`). Hasta entonces, los comandos de administración no funcionan.", ephemeral=True)
        return True
    if interaction.channel_id in config.CANAL_GESTOR:
        return False
    propio = next((c for c in config.CANAL_GESTOR if interaction.guild and interaction.guild.get_channel(c)), None)
    donde = f"<#{propio}>" if propio else "el canal gestor"
    await interaction.response.send_message(f"Usa este comando en {donde}.", ephemeral=True)
    return True


# ---------------------------------------------------------------- comandos de administración
OPCIONES_ARTE = [app_commands.Choice(name=f"{v['emoji']} {v['nombre']}", value=k) for k, v in fuentes.ARTES.items()]
OPCIONES_MODO = [app_commands.Choice(name="Dato curioso (ficha, texto, fuentes e imagen)", value="dato"),
                 app_commands.Choice(name="Obra (ficha, imagen y enlace; en música, YouTube)", value="obra")]


@bot.tree.command(name="publicar-ahora", description="(Admin) Publica ya en todos los canales, para pruebas")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
@app_commands.describe(arte="Arte concreto (si no, se elige como en las publicaciones automáticas)")
@app_commands.choices(arte=OPCIONES_ARTE)
async def cmd_publicar(interaction: discord.Interaction, arte: app_commands.Choice[str] | None = None) -> None:
    if await fuera_del_gestor(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        numero = await programador.publicar_arte(bot, arte.value if arte else None)
    except Exception as e:  # noqa: BLE001
        log.exception("Error en /publicar-ahora")
        await interaction.followup.send(f"Error: {type(e).__name__}: {str(e)[:300]}", ephemeral=True)
        return
    lista = ", ".join(f"<#{c}> ({m})" for c, m in canales.modos().items())
    await interaction.followup.send(f"Publicado #{numero:04d} en {lista}." if numero else
                                    "No se pudo publicar (mira los registros con `docker compose logs bot`).",
                                    ephemeral=True)


@bot.tree.command(name="reponer", description="(Admin) Prepara ya publicaciones en reserva")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
@app_commands.describe(cuantas="Cuántas preparar como máximo (por defecto 3)")
async def cmd_reponer(interaction: discord.Interaction, cuantas: app_commands.Range[int, 1, 30] = 3) -> None:
    if await fuera_del_gestor(interaction):
        return
    como = ("con IA, unos 2 minutos cada una" if canales.hay_canales_dato()
            else "sin IA (todos los canales son «obra»), unos segundos cada una")
    await interaction.response.send_message(f"Preparando hasta {cuantas} publicaciones en segundo plano ({como}). "
                                            "Consulta /estado en unos minutos.", ephemeral=True)
    asyncio.create_task(programador.reponer_reserva(bot.sesion, config.RESERVA_POR_ARTE, maximo_nuevas=cuantas))


@bot.tree.command(name="estado", description="(Admin) Reserva, canales y modos, horario y uso de la IA")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def cmd_estado(interaction: discord.Interaction) -> None:
    if await fuera_del_gestor(interaction):
        return
    # Discord da 3 segundos para contestar: primero «pensando…» y luego el resultado (hasta 15 minutos)
    await interaction.response.defer(ephemeral=True, thinking=True)
    con_ia = canales.hay_canales_dato()
    reserva = db.reserva_por_arte(con_ia)
    lineas = ["**Reserva por arte**"]
    lineas += [f"{v['emoji']} {v['nombre']}: {reserva.get(k, 0)}" for k, v in fuentes.ARTES.items()]
    horas = ", ".join(f"{h:02d}:{m:02d}" for h, m in config.HORAS_PUBLICACION)
    lineas += ["", f"**Horario:** {horas} · descanso: {DIAS[config.DIA_DESCANSO]} ({config.ZONA})",
               "**Preparación:** " + ("con IA (hay canales «dato»)" if con_ia else
                                       "sin IA (todos los canales son «obra»)"),
               f"**IA:** {llm.descripcion()}",
               "", "**Canales donde publica**", *lineas_canales()]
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
    salida = []
    for canal_id, modo in canales.modos().items():
        origen = ".env" if canal_id in config.MODOS_ENV else "/canal"
        etiqueta = MODO_TEXTO.get(modo, modo)
        canal = bot.get_channel(canal_id)
        if canal is None:
            salida.append(f"⚠️ `{canal_id}` · {etiqueta} ({origen}): el bot no lo ve (¿lo han borrado o no tiene acceso?)")
            continue
        faltan = permisos_que_faltan(canal)
        estado = "✅" if not faltan else "⚠️"
        aviso = f" · faltan permisos: {', '.join(faltan)}" if faltan else ""
        salida.append(f"{estado} <#{canal_id}> · {canal.guild.name} · {etiqueta} ({origen}){aviso}")
    return salida or ["Ninguno. Usa `/canal accion:Añadir` en el canal gestor."]


def activar_canal(canal: discord.TextChannel, usuario, modo: str) -> tuple[bool, str]:
    """Añade un canal con su modo, o le cambia el modo si ya estaba. Devuelve (quedó activo, texto)."""
    if canal.id in config.MODOS_ENV:
        return True, (f"<#{canal.id}> está en el `.env` en modo «{config.MODOS_ENV[canal.id]}». Para cambiarlo, "
                      "edita `CANALES` en el `.env` y ejecuta `docker compose up -d`.")
    faltan = permisos_que_faltan(canal)
    if faltan:
        return False, (f"No he activado <#{canal.id}>: al bot le faltan estos permisos ahí: {', '.join(faltan)}. "
                       "Dáselos en Editar canal → Permisos y vuelve a probar.")
    actual = canales.modos().get(canal.id)
    if actual == modo:
        return True, f"<#{canal.id}> ya estaba activo en modo {MODO_TEXTO[modo]}."
    if actual:
        db.cambiar_modo(canal.id, modo)
        log.info("Modo de %s (%s) cambiado a %s por %s", canal.id, canal.guild.name, modo, usuario)
        return True, f"✅ <#{canal.id}> pasa a modo {MODO_TEXTO[modo]} desde la próxima publicación."
    db.anadir_canal(canal.id, canal.guild.id, canal.name, canal.guild.name, str(usuario), modo)
    log.info("Canal añadido: %s (%s) en modo %s por %s", canal.id, canal.guild.name, modo, usuario)
    horas = " y ".join(f"{h}:{m:02d}" for h, m in config.HORAS_PUBLICACION)
    return True, (f"✅ Listo: publicaré en <#{canal.id}> en modo {MODO_TEXTO[modo]} a las {horas}, "
                  f"de lunes a sábado (hora de España).")


# ---------------------------------------------------------------- bienvenida al entrar en un servidor
def es_admin(interaction: discord.Interaction) -> bool:
    permisos = getattr(interaction.user, "guild_permissions", None)
    return bool(permisos and (permisos.administrator or permisos.manage_guild))


class VistaModo(discord.ui.View):
    """Segundo paso de la bienvenida: el modo del canal elegido."""

    def __init__(self, canal: discord.TextChannel, mensaje_bienvenida: discord.Message | None) -> None:
        super().__init__(timeout=600)
        self.canal = canal
        self.mensaje_bienvenida = mensaje_bienvenida

    async def _elegir(self, interaction: discord.Interaction, modo: str) -> None:
        if not es_admin(interaction):
            await interaction.response.send_message("Solo un administrador puede elegir el modo.", ephemeral=True)
            return
        activo, texto = activar_canal(self.canal, interaction.user, modo)
        await interaction.response.edit_message(content=texto, view=None if activo else self)
        if not activo:
            return
        self.stop()
        if self.mensaje_bienvenida:
            try:
                await self.mensaje_bienvenida.delete()  # deja el canal como estaba
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Dato curioso", emoji="🧠", style=discord.ButtonStyle.primary)
    async def dato(self, interaction: discord.Interaction, _boton: discord.ui.Button) -> None:
        await self._elegir(interaction, "dato")

    @discord.ui.button(label="Solo la obra", emoji="🖼️", style=discord.ButtonStyle.secondary)
    async def obra(self, interaction: discord.Interaction, _boton: discord.ui.Button) -> None:
        await self._elegir(interaction, "obra")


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
        faltan = permisos_que_faltan(canal)
        if faltan:  # se queda el desplegable para elegir otro o reintentar
            await interaction.response.edit_message(
                content=f"Al bot le faltan estos permisos en <#{canal.id}>: {', '.join(faltan)}. Dáselos o elige "
                        "otro canal.", view=self.view)
            return
        self.view.stop()
        await interaction.response.edit_message(
            content=f"¿Qué publico en <#{canal.id}>?\n"
                    "🧠 **Dato curioso:** la obra con un dato curioso corto, verificado y con fuentes.\n"
                    "🖼️ **Solo la obra:** la ficha, la imagen y un enlace; en música, el vídeo para escucharla.",
            view=VistaModo(canal, self.mensaje_bienvenida))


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
        log.info("Sin canal donde dejar la bienvenida en %s", guild.name)
        return
    embed = discord.Embed(
        title=f"👋 ¡Hola! Soy {bot.user.name}",
        description="Publico obras de arte a mediodía y por la tarde, de lunes a sábado: con un dato curioso o solo "
                    "la obra, según el canal.\n\n"
                    "Un administrador puede elegir el canal y el formato con el botón de abajo. "
                    "Este mensaje desaparecerá en cuanto esté configurado.",
        color=COLOR)
    try:
        await canal.send(embed=embed, view=VistaBienvenida())
    except discord.HTTPException as e:
        log.warning("No se pudo enviar la bienvenida en %s: %s", guild.name, e)


# ---------------------------------------------------------------- /canal
@bot.tree.command(name="canal", description="(Admin) Añade, quita o cambia el modo de un canal, o lista los canales")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
@app_commands.describe(accion="Qué hacer", canal="El canal (no hace falta para «Ver»)",
                       modo="Formato de las publicaciones en ese canal (para «Añadir» y «Cambiar modo»)")
@app_commands.choices(accion=[app_commands.Choice(name="Añadir", value="anadir"),
                              app_commands.Choice(name="Cambiar modo", value="modo"),
                              app_commands.Choice(name="Quitar", value="quitar"),
                              app_commands.Choice(name="Ver", value="ver")],
                      modo=OPCIONES_MODO)
async def cmd_canal(interaction: discord.Interaction, accion: app_commands.Choice[str],
                    canal: discord.TextChannel | None = None,
                    modo: app_commands.Choice[str] | None = None) -> None:
    if await fuera_del_gestor(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)  # ver cmd_estado
    if accion.value == "ver":
        await interaction.followup.send("\n".join(["**Canales donde publica**", *lineas_canales()])[:2000],
                                        ephemeral=True)
        return
    if canal is None:
        await interaction.followup.send("Indica el canal en la opción `canal`.", ephemeral=True)
        return
    if accion.value in ("anadir", "modo"):
        if modo is None:
            await interaction.followup.send("Indica el modo en la opción `modo` (Dato curioso u Obra).",
                                            ephemeral=True)
            return
        if accion.value == "modo" and canal.id not in canales.modos():
            texto = f"<#{canal.id}> no está en la lista. Usa `accion:Añadir`."
        else:
            _, texto = activar_canal(canal, interaction.user, modo.value)
    elif canal.id in config.MODOS_ENV:
        texto = (f"<#{canal.id}> está puesto en el archivo `.env` del servidor (CANALES). "
                 "Para quitarlo, bórralo de ahí y ejecuta `docker compose up -d`.")
    elif db.quitar_canal(canal.id):
        log.info("Canal quitado: %s por %s", canal.id, interaction.user)
        texto = f"Hecho: dejo de publicar en <#{canal.id}>. Las publicaciones antiguas se quedan."
    else:
        texto = f"<#{canal.id}> no estaba en la lista."
    await interaction.followup.send(texto, ephemeral=True)


# ---------------------------------------------------------------- eventos
@bot.event
async def on_ready() -> None:
    for guild in bot.guilds:
        if guild.id not in bot._sincronizados:
            await bot.sincronizar(guild)
    m = canales.modos()
    log.info("Conectado como %s · %d servidores · %d canales (%s) · IA: %s", bot.user, len(bot.guilds), len(m),
             ", ".join(f"{c}:{v}" for c, v in m.items()) or "ninguno", llm.descripcion())
    if not m:
        log.warning("No hay canales configurados: usa /canal en el canal gestor o pon CANALES en .env")
    if not config.CANAL_GESTOR:
        log.warning("Falta CANAL_GESTOR en .env: los comandos de administración no funcionarán")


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
        log.warning("No hay ninguna IA configurada: solo funcionarán los canales en modo «obra»")
    bot.run(config.DISCORD_TOKEN, log_handler=None)
