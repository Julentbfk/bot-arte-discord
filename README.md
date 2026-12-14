# Bot de arte y cultura para Discord

Publica automáticamente en un canal (hora peninsular española):

- **Lunes a sábado, 8:00:** newsletter con 3 noticias de actualidad artística (prioridad: videojuegos y cine; España, Madrid y Barcelona).
- **Lunes a sábado, 13:00 y 18:00:** publicaciones de arte de dos artes distintas: «¿Sabías que…?», «¿Conocías esta obra?» o «¿Conocías a este autor/a?».
- **Domingo:** no publica; prepara la reserva de la semana.

Artes: cine, música, teatro, arquitectura, pintura, fotografía, escultura, moda y videojuegos. Cada publicación lleva su ficha, una etiqueta de verificación (✅ / ℹ️ / ⚠️) y las fuentes con enlace.

Los miembros preguntan con `/pregunta id:147 pregunta:...` (3 preguntas por persona y publicación, respuestas visibles en el canal).

## Puesta en marcha rápida

```bash
cp .env.example .env      # rellena DISCORD_TOKEN, CANAL_ID, GUILD_ID y GROQ_API_KEY como mínimo
docker compose build
docker compose run --rm bot python probar_fuentes.py   # diagnóstico
docker compose up -d
docker compose logs -f bot
```

La guía completa (cuentas, servidor gratuito en Oracle Cloud, instalación, pruebas y mantenimiento) está en el documento que acompaña a este proyecto.

## Archivos

| Archivo | Qué hace |
|---|---|
| `bot.py` | Discord: publicaciones y comandos |
| `programador.py` | Calendario, reserva y reparto de artes |
| `redaccion.py` | Redacción y verificación de las publicaciones de arte |
| `noticias.py` + `feeds.json` | Newsletter (RSS y agenda de Madrid) |
| `fuentes.py` | Wikidata, Wikipedia, museos (AIC, Cleveland, V&A), IGDB, Europeana, búsqueda web |
| `llm.py` | IA gratuita con respaldo: Groq → Gemini → Groq rápido |
| `db.py` | Base de datos SQLite en `datos/bot.db` |
| `probar_fuentes.py` | Diagnóstico de IA, fuentes y noticias |

Comandos de administración: `/publicar-ahora`, `/reponer` y `/estado` (solo administradores).
