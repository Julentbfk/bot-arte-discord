# Bot de arte y cultura para Discord

Publica automáticamente en uno o varios canales, de uno o varios servidores (hora peninsular española):

- **Lunes a sábado, 13:00 y 18:00:** un «Dato curioso» sobre una obra de arte (o un estilo o técnica vistos en las obras), de dos artes distintas. Sin newsletter ni noticias.
- **Domingo:** no publica. Cada noche prepara unas pocas publicaciones para la reserva.

Artes (6): música, teatro, arquitectura, pintura, fotografía y escultura. Nunca personas, eventos ni actualidad.
Cada publicación lleva la ficha de la obra, un texto de 2-3 frases (75 palabras como máximo, unas 6 líneas en PC),
una etiqueta de verificación (✅ / ℹ️ / ⚠️), las fuentes con enlace y la imagen de la obra.

Los miembros preguntan con `/pregunta id:147 pregunta:...`: una pregunta por persona y publicación, solo sobre esa
publicación. Las que no tienen nada que ver se rechazan en privado. Las respuestas son visibles en el canal.

## Puesta en marcha rápida

```bash
cp .env.example .env      # rellena DISCORD_TOKEN y GROQ_API_KEY como mínimo (y CANALES, o usa /canal)
docker compose build
docker compose run --rm bot python probar_fuentes.py ia               # diagnóstico de la IA
docker compose run --rm bot python probar_fuentes.py generar pintura 3  # 3 publicaciones de prueba
docker compose run --rm bot python probar_fuentes.py filtro           # prueba del filtro de /pregunta
docker compose up -d
docker compose logs -f bot
```

La guía completa (cuentas, servidor gratuito en Google Cloud, actualización a la v5, instalación, pruebas y mantenimiento) está en el documento que acompaña a este proyecto.

## Archivos

| Archivo | Qué hace |
|---|---|
| `bot.py` | Discord: publicaciones y comandos |
| `programador.py` | Calendario, reserva y reparto de artes |
| `redaccion.py` | «Dato curioso»: curiosidad, redacción corta, control de copia y verificación |
| `fuentes.py` | Wikidata, Wikipedia, museos (AIC, Cleveland, V&A), Europeana, búsqueda web |
| `llm.py` | IA gratuita con respaldo: Groq → Gemini → Groq rápido |
| `db.py` | Base de datos SQLite en `datos/bot.db` |
| `probar_fuentes.py` | Diagnóstico de IA y fuentes, publicaciones de prueba y prueba del filtro de preguntas |

Comandos de administración: `/canal`, `/publicar-ahora`, `/reponer` y `/estado` (solo administradores).

## Varios servidores y canales

1. Invita al bot al otro servidor con la misma URL de invitación (scopes `bot` y `applications.commands`).
   Los comandos `/` aparecen solos en cuanto entra.
2. Al entrar, el bot deja un mensaje de bienvenida con el botón **Elegir canal**. Un administrador lo pulsa,
   elige el canal en un desplegable que solo ve él y el mensaje de bienvenida se borra solo.
   También se puede usar `/canal accion:Añadir este canal` dentro del canal, y `/canal accion:Quitar este canal` para dejar de publicar.

Cada publicación se envía a todos los canales con el mismo número, así que `/pregunta id:147` funciona en cualquiera.
Los límites de preguntas son comunes a todos los servidores (protegen el cupo gratuito de la IA).
También puedes poner los canales en `.env` (`CANALES=id1,id2`).
