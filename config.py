"""Configuración leída del archivo .env (ver .env.example)."""

import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _int(nombre: str, defecto: int) -> int:
    valor = os.getenv(nombre, "").strip()
    return int(valor) if valor else defecto


def _horas(texto: str) -> list[tuple[int, int]]:
    return [tuple(int(x) for x in h.strip().split(":")) for h in texto.split(",") if h.strip()]


def _ids(texto: str) -> list[int]:
    return [int(x) for x in re.split(r"[,;\s]+", texto or "") if x.strip().isdigit()]


# Discord
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
# Canales donde publica: CANALES (varios, separados por comas) y/o el antiguo CANAL_ID.
# Además, los administradores pueden añadir canales desde Discord con /canal (se guardan en la base de datos).
CANALES = list(dict.fromkeys(_ids(os.getenv("CANALES", "")) + _ids(os.getenv("CANAL_ID", ""))))
# GUILD_ID ya no hace falta: los comandos se registran solos en cada servidor donde está el bot.

# Calendario (hora peninsular española; el cambio de hora es automático)
ZONA = ZoneInfo(os.getenv("ZONA_HORARIA", "Europe/Madrid"))
HORAS_PUBLICACION = _horas(os.getenv("HORAS_PUBLICACION", "13:00,18:00"))
DIA_DESCANSO = _int("DIA_DESCANSO", 6)          # 0 = lunes ... 6 = domingo
RESERVA_POR_ARTE = _int("RESERVA_POR_ARTE", 2)  # publicaciones preparadas por arte
RESERVA_NOCHE = _int("RESERVA_NOCHE", 4)        # cuántas prepara como máximo cada noche

# Preguntas
PREGUNTAS_POR_PERSONA = _int("PREGUNTAS_POR_PERSONA", 1)   # por persona y publicación
RECHAZOS_MAX_DIA = _int("RECHAZOS_MAX_DIA", 3)             # preguntas fuera de tema por persona y día
PREGUNTAS_MAX_DIA = _int("PREGUNTAS_MAX_DIA", 150)         # total del servidor

# IA (proveedores gratuitos, en orden de preferencia)
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODELO = os.getenv("GROQ_MODELO", "openai/gpt-oss-120b")
GROQ_MODELO_RAPIDO = os.getenv("GROQ_MODELO_RAPIDO", "openai/gpt-oss-20b")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODELO = os.getenv("GEMINI_MODELO", "gemini-3.5-flash-lite")
GEMINI_RAZONAMIENTO = os.getenv("GEMINI_RAZONAMIENTO", "low").strip()
# Si el proveedor pide esperar menos de estos segundos (límite por minuto), se espera y se reintenta
ESPERA_MAX_LIMITE = _int("ESPERA_MAX_LIMITE", 30)
OLLAMA_URL = os.getenv("OLLAMA_URL", "").strip()
OLLAMA_MODELO = os.getenv("OLLAMA_MODELO", "qwen3.5:4b")

# Fuentes opcionales
CONTACTO = os.getenv("CONTACTO", "").strip() or "sin-contacto"
EUROPEANA_API_KEY = os.getenv("EUROPEANA_API_KEY", "").strip()
BRAVE_API_KEY = os.getenv("BRAVE_API_KEY", "").strip()

# Datos
CARPETA_DATOS = Path(os.getenv("DATOS_DIR", Path(__file__).parent / "datos"))
CARPETA_DATOS.mkdir(parents=True, exist_ok=True)
ARCHIVO_DB = CARPETA_DATOS / "bot.db"
