# Bot de arte para Discord · v6

Publica obras de arte en uno o varios canales, de uno o varios servidores (hora peninsular española):

- **Lunes a sábado, 13:00 y 18:00:** una obra de dos artes distintas. Se envía a todos los canales con el mismo
  número, y cada canal la recibe con el formato de su **modo**.
- **Domingo:** no publica. Cada noche prepara publicaciones para la reserva.

Artes (6): música, teatro, arquitectura, pintura, fotografía y escultura. Nunca personas, eventos ni actualidad.

## Modos por canal (nuevo en la v6)

| | Modo «dato» | Modo «obra» |
|---|---|---|
| Ficha (obra — autor · año · lugar) | Sí | Sí |
| Dato curioso (2-3 frases verificadas) | Sí | No |
| Fuentes | Fuente y «Para saber más» | Un enlace «Más información» (museo o Wikipedia) |
| Imagen | Sí | Sí |
| Música | — | Vídeo de YouTube que se reproduce dentro de Discord |

Un servidor puede tener, por ejemplo, un canal galería en modo «obra» y otro de datos en modo «dato» con la misma
publicación. Si todos los canales son «obra», el bot prepara las publicaciones **sin IA**.

No hay `/pregunta`: se quitó en la v6.

## Configuración

En `.env`:

```
CANALES=111111111111111111:dato,222222222222222222:obra   # sin «:modo», el canal es «dato»
CANAL_GESTOR=333333333333333333                            # obligatorio para los comandos de administración
```

Comandos (solo administradores, y solo en el canal gestor):

- `/canal accion:Añadir canal:#arte modo:Obra` · `accion:Cambiar modo` · `accion:Quitar` · `accion:Ver`
- `/estado` · `/reponer` · `/publicar-ahora`

## Puesta en marcha rápida

```bash
cp .env.example .env      # rellena DISCORD_TOKEN, CANALES, CANAL_GESTOR y GROQ_API_KEY
docker compose build
docker compose run --rm bot python probar_fuentes.py ia                  # diagnóstico de la IA
docker compose run --rm bot python probar_fuentes.py generar musica 2 obra  # obras de prueba sin IA (con YouTube)
docker compose run --rm bot python probar_fuentes.py generar pintura 2      # según los modos de tus canales
docker compose up -d
docker compose logs -f bot
```

La guía completa (cuentas, servidor gratuito en Google Cloud, actualizaciones e historial de versiones) está en el
documento que acompaña a este proyecto.

## Archivos

| Archivo | Qué hace |
|---|---|
| `bot.py` | Discord: formatos de cada modo, comandos del canal gestor y bienvenida |
| `canales.py` | Canales y su modo (`.env` + `/canal`) |
| `programador.py` | Calendario, reserva y reparto de artes |
| `redaccion.py` | Preparación: sin IA (modo obra) o «Dato curioso» con IA |
| `fuentes.py` | Wikidata (incluido el vídeo de YouTube), Wikipedia, museos (AIC, Cleveland, V&A), Europeana, búsqueda web |
| `web.py` | Descargas, fiabilidad de las webs y comprobación de los vídeos de YouTube |
| `llm.py` | IA gratuita con respaldo: Groq → Gemini → Groq rápido |
| `db.py` | Base de datos SQLite en `datos/bot.db` |
| `probar_fuentes.py` | Diagnóstico de IA y fuentes, y publicaciones de prueba |
