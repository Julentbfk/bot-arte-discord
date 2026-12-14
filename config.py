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
MODOS = ("dato", "obra")  # dato = «Dato curioso» con texto · obra = solo la obra (ficha, imagen, enlace)


def _canales_con_modo(texto: str) -> dict[int, str]:
    """'111:dato, 222:obra, 333' -> {111: 'dato', 222: 'obra', 333: 'dato'} (sin modo = dato)."""
    salida = {}
    for trozo in re.split(r"[,;\s]+", texto or ""):
        canal, _, modo = trozo.strip().partition(":")
        if canal.isdigit():
            modo = modo.strip().lower()
            salida[int(canal)] = modo if modo in MODOS else "dato"
    return salida


# Canales donde publica: CANALES (varios, separados por comas, cada uno con :dato u :obra) y/o el antiguo CANAL_ID.
# Además, los administradores pueden añadir canales desde el canal gestor con /canal (se guardan en la base de datos).
MODOS_ENV = {**_canales_con_modo(os.getenv("CANAL_ID", "")), **_canales_con_modo(os.getenv("CANALES", ""))}
CANALES = list(MODOS_ENV)
# Canal(es) gestor: los comandos de administración solo funcionan ahí (uno por servidor, separados por comas)
CANAL_GESTOR = _ids(os.getenv("CANAL_GESTOR", ""))
# GUILD_ID ya no hace falta: los comandos se registran solos en cada servidor donde está el bot.

# Calendario (hora peninsular española; el cambio de hora es automático)
ZONA = ZoneInfo(os.getenv("ZONA_HORARIA", "Europe/Madrid"))
HORAS_PUBLICACION = _horas(os.getenv("HORAS_PUBLICACION", "13:00,18:00"))
DIA_DESCANSO = _int("DIA_DESCANSO", 6)          # 0 = lunes ... 6 = domingo
RESERVA_POR_ARTE = _int("RESERVA_POR_ARTE", 2)  # publicaciones preparadas por arte
RESERVA_NOCHE = _int("RESERVA_NOCHE", 4)        # cuántas prepara como máximo cada noche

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
