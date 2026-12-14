"""Base de datos SQLite: publicaciones, preguntas, tareas hechas, canales y uso de la IA."""

import datetime
import json
import sqlite3

import config

_con = sqlite3.connect(config.ARCHIVO_DB, check_same_thread=False)
_con.row_factory = sqlite3.Row
_con.executescript("""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS publicaciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero INTEGER UNIQUE,            -- número visible (#0147), se asigna al publicar
    clase TEXT NOT NULL,              -- 'arte' ('newsletter' en versiones anteriores a la v5)
    tipo TEXT NOT NULL,               -- 'dato' (v5); 'sabias' | 'obra' | 'autor' | 'newsletter' antes
    arte TEXT,
    estado TEXT NOT NULL,             -- 'lista' | 'publicada' | 'descartada'
    clave TEXT UNIQUE,                -- identificador de la obra/tema para no repetir
    titulo TEXT, ficha TEXT, cuerpo TEXT, verificacion TEXT,
    fuentes TEXT,                     -- JSON: [{nombre, url, texto, nivel, familia}]
    imagen TEXT, extra TEXT,
    creada TEXT, publicada TEXT, mensaje_id TEXT
);
CREATE TABLE IF NOT EXISTS preguntas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pub_id INTEGER, usuario_id TEXT, usuario TEXT,
    pregunta TEXT, respuesta TEXT, fecha TEXT
);
CREATE TABLE IF NOT EXISTS noticias_vistas (url TEXT PRIMARY KEY, fecha TEXT);  -- sin uso desde la v5
CREATE TABLE IF NOT EXISTS tareas (clave TEXT PRIMARY KEY, fecha TEXT);
CREATE TABLE IF NOT EXISTS uso_llm (
    dia TEXT, proveedor TEXT, llamadas INTEGER DEFAULT 0, tokens INTEGER DEFAULT 0,
    PRIMARY KEY (dia, proveedor)
);
CREATE TABLE IF NOT EXISTS canales (    -- canales añadidos desde Discord con /canal
    canal_id TEXT PRIMARY KEY, guild_id TEXT, nombre TEXT, servidor TEXT, anadido_por TEXT, fecha TEXT
);
""")
_con.commit()
try:  # migración: marcar qué preguntas cuentan para el límite (las que el bot no supo responder, no)
    _con.execute("ALTER TABLE preguntas ADD COLUMN contada INTEGER DEFAULT 1")
    _con.commit()
except sqlite3.OperationalError:
    pass
try:  # migración v5: preguntas rechazadas por no tener que ver con la publicación
    _con.execute("ALTER TABLE preguntas ADD COLUMN rechazada INTEGER DEFAULT 0")
    _con.commit()
except sqlite3.OperationalError:
    pass
# Migración v5: la reserva preparada con el formato anterior (textos largos, autores, videojuegos, cine, moda,
# newsletter) no se publica. Se borra (no tiene número) para que esas obras puedan volver a prepararse.
_borradas = _con.execute("DELETE FROM publicaciones WHERE estado='lista' AND tipo != 'dato'").rowcount
_con.commit()
if _borradas:
    print(f"Migración v5: {_borradas} publicaciones de la reserva anterior eliminadas")


def ahora() -> datetime.datetime:
    return datetime.datetime.now(config.ZONA)


def _hoy() -> str:
    return ahora().date().isoformat()


def _fila(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    d["fuentes"] = json.loads(d["fuentes"] or "[]")
    d["extra"] = json.loads(d["extra"] or "{}")
    return d


# ---------------------------------------------------------------- publicaciones
def clave_usada(clave: str) -> bool:
    return _con.execute("SELECT 1 FROM publicaciones WHERE clave = ?", (clave,)).fetchone() is not None


def guardar_publicacion(p: dict, estado: str = "lista") -> int:
    cur = _con.execute(
        """INSERT INTO publicaciones (clase, tipo, arte, estado, clave, titulo, ficha, cuerpo,
           verificacion, fuentes, imagen, extra, creada) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (p["clase"], p["tipo"], p.get("arte"), estado, p.get("clave"), p.get("titulo"), p.get("ficha"),
         p.get("cuerpo"), p.get("verificacion"), json.dumps(p.get("fuentes", []), ensure_ascii=False),
         p.get("imagen"), json.dumps(p.get("extra", {}), ensure_ascii=False), ahora().isoformat()),
    )
    _con.commit()
    return cur.lastrowid


def descartar_clave(clave: str) -> None:
    """Marca una obra como usada aunque se haya descartado, para no volver a intentarla."""
    _con.execute("INSERT OR IGNORE INTO publicaciones (clase, tipo, estado, clave, creada) "
                 "VALUES ('arte', 'descartada', 'descartada', ?, ?)", (clave, ahora().isoformat()))
    _con.commit()


def reserva_por_arte() -> dict[str, int]:
    filas = _con.execute("SELECT arte, COUNT(*) n FROM publicaciones WHERE estado='lista' AND clase='arte' "
                         "GROUP BY arte").fetchall()
    return {f["arte"]: f["n"] for f in filas}


def sacar_de_reserva(arte: str) -> dict | None:
    return _fila(_con.execute("SELECT * FROM publicaciones WHERE estado='lista' AND clase='arte' AND arte=? "
                              "ORDER BY id LIMIT 1", (arte,)).fetchone())


def marcar_publicada(pub_id: int, mensaje_id: int | None) -> int:
    numero = (_con.execute("SELECT COALESCE(MAX(numero), 0) FROM publicaciones").fetchone()[0]) + 1
    _con.execute("UPDATE publicaciones SET estado='publicada', numero=?, publicada=?, mensaje_id=? WHERE id=?",
                 (numero, ahora().isoformat(), str(mensaje_id or ""), pub_id))
    _con.commit()
    return numero


def revertir_a_reserva(pub_id: int) -> None:
    """Si falla el envío a Discord, la publicación vuelve a la reserva."""
    _con.execute("UPDATE publicaciones SET estado='lista', numero=NULL, publicada=NULL WHERE id=?", (pub_id,))
    _con.commit()


def por_id(pub_id: int) -> dict | None:
    return _fila(_con.execute("SELECT * FROM publicaciones WHERE id=?", (pub_id,)).fetchone())


def actualizar_mensaje(pub_id: int, mensaje_id: int) -> None:
    _con.execute("UPDATE publicaciones SET mensaje_id=? WHERE id=?", (str(mensaje_id), pub_id))
    _con.commit()


def por_numero(numero: int) -> dict | None:
    return _fila(_con.execute("SELECT * FROM publicaciones WHERE numero=?", (numero,)).fetchone())


def ultimas_publicadas(n: int = 25, texto: str = "") -> list[dict]:
    filas = _con.execute(
        "SELECT numero, titulo, arte, tipo FROM publicaciones WHERE estado='publicada' "
        "AND (titulo LIKE ? OR CAST(numero AS TEXT) LIKE ?) ORDER BY numero DESC LIMIT ?",
        (f"%{texto}%", f"%{texto}%", n)).fetchall()
    return [dict(f) for f in filas]


def ultima_publicada_arte() -> dict | None:
    return _fila(_con.execute("SELECT * FROM publicaciones WHERE estado='publicada' AND clase='arte' "
                              "ORDER BY numero DESC LIMIT 1").fetchone())


def arte_publicado_hoy() -> list[str]:
    filas = _con.execute("SELECT arte FROM publicaciones WHERE estado='publicada' AND clase='arte' "
                         "AND substr(publicada, 1, 10) = ?", (_hoy(),)).fetchall()
    return [f["arte"] for f in filas]


# ---------------------------------------------------------------- preguntas
def preguntas_usadas(pub_id: int, usuario_id: int) -> int:
    """Preguntas que cuentan para el límite: respondidas, ni rechazadas ni sin respuesta."""
    return _con.execute("SELECT COUNT(*) FROM preguntas WHERE pub_id=? AND usuario_id=? AND contada=1 "
                        "AND COALESCE(rechazada, 0)=0", (pub_id, str(usuario_id))).fetchone()[0]


def preguntas_hoy() -> int:
    """Preguntas respondidas hoy (las rechazadas no gastan el cupo del servidor)."""
    return _con.execute("SELECT COUNT(*) FROM preguntas WHERE substr(fecha, 1, 10) = ? AND COALESCE(rechazada, 0)=0",
                        (_hoy(),)).fetchone()[0]


def rechazos_hoy(usuario_id: int | None = None) -> int:
    """Preguntas rechazadas hoy por no tener que ver con la publicación (de una persona o de todo el servidor)."""
    if usuario_id is None:
        return _con.execute("SELECT COUNT(*) FROM preguntas WHERE substr(fecha, 1, 10) = ? AND rechazada=1",
                            (_hoy(),)).fetchone()[0]
    return _con.execute("SELECT COUNT(*) FROM preguntas WHERE substr(fecha, 1, 10) = ? AND rechazada=1 "
                        "AND usuario_id=?", (_hoy(), str(usuario_id))).fetchone()[0]


def ultimos_rechazos(n: int = 5) -> list[dict]:
    filas = _con.execute("SELECT p.usuario, p.pregunta, pub.numero FROM preguntas p "
                         "LEFT JOIN publicaciones pub ON pub.id = p.pub_id WHERE substr(p.fecha, 1, 10) = ? "
                         "AND p.rechazada=1 ORDER BY p.id DESC LIMIT ?", (_hoy(), n)).fetchall()
    return [dict(f) for f in filas]


def guardar_pregunta(pub_id: int, usuario_id: int, usuario: str, pregunta: str, respuesta: str,
                     contada: bool = True, rechazada: bool = False) -> None:
    _con.execute("INSERT INTO preguntas (pub_id, usuario_id, usuario, pregunta, respuesta, fecha, contada, "
                 "rechazada) VALUES (?,?,?,?,?,?,?,?)",
                 (pub_id, str(usuario_id), usuario, pregunta, respuesta, ahora().isoformat(), int(contada),
                  int(rechazada)))
    _con.commit()


# ---------------------------------------------------------------- tareas


def tarea_hecha(clave: str) -> bool:
    return _con.execute("SELECT 1 FROM tareas WHERE clave=?", (clave,)).fetchone() is not None


def marcar_tarea(clave: str) -> None:
    _con.execute("INSERT OR IGNORE INTO tareas VALUES (?, ?)", (clave, ahora().isoformat()))
    _con.commit()


# ---------------------------------------------------------------- canales
def canales() -> list[dict]:
    return [dict(f) for f in _con.execute("SELECT * FROM canales ORDER BY fecha").fetchall()]


def anadir_canal(canal_id: int, guild_id: int, nombre: str, servidor: str, por: str) -> bool:
    """Devuelve False si ya estaba."""
    cur = _con.execute("INSERT OR IGNORE INTO canales VALUES (?,?,?,?,?,?)",
                       (str(canal_id), str(guild_id), nombre, servidor, por, ahora().isoformat()))
    _con.commit()
    return cur.rowcount > 0


def quitar_canal(canal_id: int) -> bool:
    cur = _con.execute("DELETE FROM canales WHERE canal_id=?", (str(canal_id),))
    _con.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------- uso de la IA
def anotar_uso(proveedor: str, tokens: int) -> None:
    _con.execute("INSERT INTO uso_llm (dia, proveedor, llamadas, tokens) VALUES (?, ?, 1, ?) "
                 "ON CONFLICT(dia, proveedor) DO UPDATE SET llamadas = llamadas + 1, tokens = tokens + ?",
                 (_hoy(), proveedor, tokens, tokens))
    _con.commit()


def uso_hoy() -> list[dict]:
    return [dict(f) for f in _con.execute("SELECT proveedor, llamadas, tokens FROM uso_llm WHERE dia=?",
                                          (_hoy(),)).fetchall()]
