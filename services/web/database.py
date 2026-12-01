"""
Modulo de Base de Datos Dual (PostgreSQL en la Nube / SQLite Local) para FitPulse Analytics.
Gestiona usuarios, sesiones persistentes, pasarela de pagos, datasets CSV comprimidos,
check-ins QR en vivo y gestion CRM de retencion.
Presupuesto FinOps: $0 MXN (PostgreSQL gratuito en Neon/Supabase o SQLite local).
"""

import os
import gzip
import base64
import sqlite3
import hashlib
import secrets
from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
    PSYCOPG2_AVAILABLE = True
except ImportError:
    psycopg2 = None
    RealDictCursor = None
    PSYCOPG2_AVAILABLE = False

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "fitpulse_auth.db")


def _get_database_url() -> str:
    """Obtiene la URL de PostgreSQL desde variables de entorno si esta configurada."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def _is_postgres() -> bool:
    """Indica si el sistema esta conectado a PostgreSQL en la nube."""
    return bool(_get_database_url()) and PSYCOPG2_AVAILABLE


def obtener_info_db() -> Dict[str, Any]:
    """Retorna informacion del motor de base de datos activo para diagnostico y Demo Day."""
    if _is_postgres():
        return {
            "motor": "PostgreSQL (Nube)",
            "persistente_nube": True,
            "estado": "conectado"
        }
    return {
        "motor": "SQLite (Local)",
        "persistente_nube": False,
        "estado": "conectado"
    }


def _adapt_sql(sql: str) -> str:
    """Convierte placeholders '?' de SQLite a '%s' para PostgreSQL cuando aplica."""
    if _is_postgres():
        return sql.replace("?", "%s")
    return sql


def get_connection():
    """Obtiene una conexion a PostgreSQL (si existe DATABASE_URL) o SQLite local."""
    if _is_postgres():
        url = _get_database_url()
        if "sslmode=" not in url:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}sslmode=require"
        return psycopg2.connect(url, cursor_factory=RealDictCursor)

    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _execute(cursor, sql: str, params: tuple = ()):
    """Ejecuta una consulta adaptando los placeholders al motor activo."""
    cursor.execute(_adapt_sql(sql), params)


def hash_password(password: str) -> str:
    """Genera un hash SHA-256 seguro con sal estatica para contraseñas."""
    salt = "fitpulse_finops_2026_salt"
    return hashlib.sha256(f"{salt}{password}".encode("utf-8")).hexdigest()


def init_db():
    """Inicializa todas las tablas de FitPulse en PostgreSQL o SQLite si no existen."""
    conn = get_connection()
    cursor = conn.cursor()
    es_pg = _is_postgres()

    id_pk = "SERIAL PRIMARY KEY" if es_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    real_type = "DOUBLE PRECISION" if es_pg else "REAL"

    # 1. Tabla de Usuarios
    cursor.execute(f"""
    CREATE TABLE IF NOT EXISTS usuarios (
        id {id_pk},
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        nombre_dueno TEXT NOT NULL,
        nombre_gym TEXT NOT NULL,
        num_sucursales INTEGER DEFAULT 1,
        plan_activo TEXT DEFAULT 'Pro',
        estado_pago TEXT DEFAULT 'Activo',
        fecha_registro TEXT NOT NULL,
        ultimo_acceso TEXT
    );
    """)

    # 2. Tabla de Sesiones Activas
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sesiones (
        token TEXT PRIMARY KEY,
        usuario_id INTEGER NOT NULL,
        fecha_creacion TEXT NOT NULL,
        FOREIGN KEY (usuario_id) REFERENCES usuarios (id) ON DELETE CASCADE
    );
    """)

    # 3. Tabla de Pagos y Transacciones
    cursor.execute(f"""
    CREATE TABLE IF NOT EXISTS pagos (
        id {id_pk},
        id_transaccion TEXT UNIQUE NOT NULL,
        usuario_id INTEGER NOT NULL,
        plan TEXT NOT NULL,
        monto_subtotal {real_type} NOT NULL,
        monto_iva {real_type} NOT NULL,
        monto_total {real_type} NOT NULL,
        moneda TEXT DEFAULT 'MXN',
        metodo_pago TEXT NOT NULL,
        marca_tarjeta TEXT,
        ultimos_4 TEXT,
        titular TEXT,
        estado TEXT NOT NULL,
        folio_fiscal TEXT NOT NULL,
        fecha TEXT NOT NULL,
        FOREIGN KEY (usuario_id) REFERENCES usuarios (id)
    );
    """)

    # 4. Tabla Persistente de Bases de Datos CSV Subidas (comprimidas en gzip+base64)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS datasets_usuario (
        usuario_id INTEGER PRIMARY KEY,
        nombre_archivo TEXT NOT NULL,
        registros INTEGER NOT NULL DEFAULT 0,
        contenido_gzip_b64 TEXT NOT NULL,
        fecha_actualizacion TEXT NOT NULL,
        FOREIGN KEY (usuario_id) REFERENCES usuarios (id) ON DELETE CASCADE
    );
    """)

    # 5. Tabla Persistente de Check-ins QR en Vivo
    cursor.execute(f"""
    CREATE TABLE IF NOT EXISTS checkins (
        id {id_pk},
        usuario_id INTEGER NOT NULL DEFAULT 1,
        id_socio TEXT NOT NULL,
        nombre TEXT NOT NULL,
        plan TEXT NOT NULL,
        cuota {real_type} NOT NULL DEFAULT 650.0,
        sucursal TEXT NOT NULL,
        fecha TEXT NOT NULL,
        hora TEXT NOT NULL,
        origen TEXT NOT NULL,
        estado TEXT NOT NULL,
        dias_sin_asistir INTEGER NOT NULL DEFAULT 0
    );
    """)

    # 6. Tabla Persistente de Gestion CRM de Retencion
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS gestion_crm (
        usuario_id INTEGER NOT NULL DEFAULT 1,
        id_socio TEXT NOT NULL,
        estado TEXT NOT NULL,
        canal TEXT NOT NULL,
        notas TEXT,
        fecha TEXT NOT NULL,
        PRIMARY KEY (usuario_id, id_socio)
    );
    """)

    conn.commit()

    # Sembrar usuario por defecto (Dylan Espinosa) si no existe
    _execute(cursor, "SELECT id FROM usuarios WHERE email = ?", ("espinosadylan616@gmail.com",))
    if not cursor.fetchone():
        fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        sql_insert_user = """
        INSERT INTO usuarios (email, password_hash, nombre_dueno, nombre_gym, num_sucursales, plan_activo, estado_pago, fecha_registro, ultimo_acceso)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        if es_pg:
            sql_insert_user += " RETURNING id"

        _execute(cursor, sql_insert_user, (
            "espinosadylan616@gmail.com",
            hash_password("fitpulse123"),
            "Dylan Espinosa",
            "Titan Fitness Center",
            2,
            "Pro",
            "Activo",
            fecha_ahora,
            fecha_ahora
        ))
        user_id = cursor.fetchone()["id"] if es_pg else cursor.lastrowid

        # Registrar un pago inicial de ejemplo
        _execute(cursor, """
        INSERT INTO pagos (id_transaccion, usuario_id, plan, monto_subtotal, monto_iva, monto_total, moneda, metodo_pago, marca_tarjeta, ultimos_4, titular, estado, folio_fiscal, fecha)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "FP-TXN-2026-00104",
            user_id,
            "Pro",
            775.00,
            124.00,
            899.00,
            "MXN",
            "Tarjeta de Credito / Debito",
            "Visa",
            "4242",
            "Dylan Espinosa",
            "Aprobado",
            "CFDI-FP-9901428",
            fecha_ahora
        ))
        conn.commit()

    conn.close()


# --------------------------------------------------------------------------
# USUARIOS Y SESIONES
# --------------------------------------------------------------------------

def registrar_usuario(
    email: str,
    password: str,
    nombre_dueno: str,
    nombre_gym: str,
    num_sucursales: int,
    plan: str,
    estado_pago: str = "Prueba Gratuita (7 dias)"
) -> Optional[Dict[str, Any]]:
    """Registra un nuevo usuario en la base de datos con periodo de prueba o estado activo."""
    conn = get_connection()
    cursor = conn.cursor()
    es_pg = _is_postgres()
    fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    p_hash = hash_password(password)

    try:
        sql = """
        INSERT INTO usuarios (email, password_hash, nombre_dueno, nombre_gym, num_sucursales, plan_activo, estado_pago, fecha_registro, ultimo_acceso)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        if es_pg:
            sql += " RETURNING id"

        _execute(cursor, sql, (
            email.strip().lower(), p_hash, nombre_dueno.strip(), nombre_gym.strip(),
            num_sucursales, plan.title(), estado_pago, fecha_ahora, fecha_ahora
        ))
        user_id = cursor.fetchone()["id"] if es_pg else cursor.lastrowid
        conn.commit()

        _execute(cursor, "SELECT * FROM usuarios WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None
    except Exception:
        conn.rollback()
        return None
    finally:
        conn.close()


def autenticar_usuario(email: str, password: str) -> Optional[Dict[str, Any]]:
    """Verifica credenciales y retorna el usuario si son correctas."""
    conn = get_connection()
    cursor = conn.cursor()
    p_hash = hash_password(password)

    _execute(cursor, "SELECT * FROM usuarios WHERE email = ? AND password_hash = ?", (email.strip().lower(), p_hash))
    row = cursor.fetchone()

    if row:
        usuario = dict(row)
        fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _execute(cursor, "UPDATE usuarios SET ultimo_acceso = ? WHERE id = ?", (fecha_ahora, usuario["id"]))
        conn.commit()
        conn.close()
        return usuario

    conn.close()
    return None


def crear_sesion(usuario_id: int) -> str:
    """Crea un token de sesion unico para el usuario."""
    token = secrets.token_hex(24)
    conn = get_connection()
    cursor = conn.cursor()
    fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    _execute(cursor, "INSERT INTO sesiones (token, usuario_id, fecha_creacion) VALUES (?, ?, ?)", (token, usuario_id, fecha_ahora))
    conn.commit()
    conn.close()
    return token


def obtener_usuario_por_sesion(token: str) -> Optional[Dict[str, Any]]:
    """Obtiene los datos del usuario a partir de su token de sesion."""
    if not token:
        return None
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, """
    SELECT u.* FROM usuarios u
    JOIN sesiones s ON u.id = s.usuario_id
    WHERE s.token = ?
    """, (token,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def obtener_usuario_por_id(user_id: int) -> Optional[Dict[str, Any]]:
    """Obtiene los datos del usuario a partir de su ID numerico."""
    if not user_id:
        return None
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, "SELECT * FROM usuarios WHERE id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def cerrar_sesion(token: str):
    """Elimina el token de sesion de la base de datos."""
    if not token:
        return
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, "DELETE FROM sesiones WHERE token = ?", (token,))
    conn.commit()
    conn.close()


# --------------------------------------------------------------------------
# PAGOS Y FACTURACION
# --------------------------------------------------------------------------

def registrar_pago(
    usuario_id: int,
    plan: str,
    monto_total: float,
    metodo_pago: str,
    marca_tarjeta: str,
    ultimos_4: str,
    titular: str
) -> Dict[str, Any]:
    """Registra una transaccion exitosa y actualiza el plan y estado de suscripcion del usuario."""
    conn = get_connection()
    cursor = conn.cursor()

    subtotal = round(monto_total / 1.16, 2)
    iva = round(monto_total - subtotal, 2)

    fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    id_transaccion = f"FP-TXN-{datetime.now().strftime('%Y%m')}-{secrets.randbelow(89999) + 10000}"
    folio_fiscal = f"CFDI-FP-{secrets.randbelow(8999999) + 1000000}"

    _execute(cursor, """
    INSERT INTO pagos (
        id_transaccion, usuario_id, plan, monto_subtotal, monto_iva, monto_total,
        moneda, metodo_pago, marca_tarjeta, ultimos_4, titular, estado, folio_fiscal, fecha
    ) VALUES (?, ?, ?, ?, ?, ?, 'MXN', ?, ?, ?, ?, 'Aprobado', ?, ?)
    """, (
        id_transaccion, usuario_id, plan.title(), subtotal, iva, monto_total,
        metodo_pago, marca_tarjeta, ultimos_4, titular, folio_fiscal, fecha_ahora
    ))

    _execute(cursor, """
    UPDATE usuarios
    SET plan_activo = ?, estado_pago = 'Activo'
    WHERE id = ?
    """, (plan.title(), usuario_id))

    conn.commit()

    _execute(cursor, "SELECT * FROM pagos WHERE id_transaccion = ?", (id_transaccion,))
    pago = dict(cursor.fetchone())
    conn.close()
    return pago


def obtener_pagos_usuario(usuario_id: int) -> List[Dict[str, Any]]:
    """Obtiene el historial de transacciones de un usuario."""
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, "SELECT * FROM pagos WHERE usuario_id = ? ORDER BY id DESC", (usuario_id,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def obtener_pago_por_id(id_transaccion: str) -> Optional[Dict[str, Any]]:
    """Obtiene el detalle de un comprobante de pago."""
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, """
    SELECT p.*, u.nombre_gym, u.nombre_dueno, u.email
    FROM pagos p
    JOIN usuarios u ON p.usuario_id = u.id
    WHERE p.id_transaccion = ?
    """, (id_transaccion,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


# --------------------------------------------------------------------------
# DATASETS PERSISTENTES EN LA NUBE (CSV COMPRIMIDO CON GZIP)
# --------------------------------------------------------------------------

def guardar_dataset_usuario(usuario_id: int, nombre_archivo: str, csv_bytes: bytes, registros: int) -> None:
    """Guarda el CSV limpio del usuario comprimido en gzip+base64 en la base de datos."""
    comprimido = gzip.compress(csv_bytes, compresslevel=6)
    b64_str = base64.b64encode(comprimido).decode("ascii")
    fecha_ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, """
    INSERT INTO datasets_usuario (usuario_id, nombre_archivo, registros, contenido_gzip_b64, fecha_actualizacion)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(usuario_id) DO UPDATE SET
        nombre_archivo = excluded.nombre_archivo,
        registros = excluded.registros,
        contenido_gzip_b64 = excluded.contenido_gzip_b64,
        fecha_actualizacion = excluded.fecha_actualizacion
    """, (usuario_id, nombre_archivo, int(registros), b64_str, fecha_ahora))
    conn.commit()
    conn.close()


def obtener_dataset_usuario(usuario_id: int) -> Tuple[Optional[bytes], Optional[str]]:
    """Recupera y descomprime el CSV persistido en la base de datos para un usuario."""
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, "SELECT nombre_archivo, contenido_gzip_b64 FROM datasets_usuario WHERE usuario_id = ?", (usuario_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None, None
    try:
        raw_gz = base64.b64decode(row["contenido_gzip_b64"].encode("ascii"))
        return gzip.decompress(raw_gz), row["nombre_archivo"]
    except Exception:
        return None, None


def obtener_ultimo_dataset_global() -> Tuple[Optional[bytes], Optional[str], Optional[int]]:
    """Recupera el CSV mas reciente subido por cualquier usuario (para sincronizacion QR)."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT usuario_id, nombre_archivo, contenido_gzip_b64 FROM datasets_usuario ORDER BY fecha_actualizacion DESC LIMIT 1")
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None, None, None
    try:
        raw_gz = base64.b64decode(row["contenido_gzip_b64"].encode("ascii"))
        return gzip.decompress(raw_gz), row["nombre_archivo"], row["usuario_id"]
    except Exception:
        return None, None, None


def tiene_dataset_usuario(usuario_id: int) -> Tuple[bool, Optional[str]]:
    """Verifica rapidamente si el usuario tiene un dataset persistido en BD."""
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, "SELECT nombre_archivo FROM datasets_usuario WHERE usuario_id = ?", (usuario_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return True, row["nombre_archivo"]
    return False, None


def eliminar_dataset_usuario(usuario_id: int) -> None:
    """Elimina el dataset personalizado del usuario en la base de datos."""
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, "DELETE FROM datasets_usuario WHERE usuario_id = ?", (usuario_id,))
    conn.commit()
    conn.close()


# --------------------------------------------------------------------------
# CHECK-INS QR PERSISTENTES
# --------------------------------------------------------------------------

def registrar_checkin_db(
    usuario_id: int,
    id_socio: str,
    nombre: str,
    plan: str,
    cuota: float,
    sucursal: str,
    fecha: str,
    hora: str,
    origen: str,
    estado: str,
    dias_sin_asistir: int
) -> Dict[str, Any]:
    """Persiste un nuevo registro de check-in QR o recepcion en la base de datos."""
    conn = get_connection()
    cursor = conn.cursor()
    es_pg = _is_postgres()

    sql = """
    INSERT INTO checkins (usuario_id, id_socio, nombre, plan, cuota, sucursal, fecha, hora, origen, estado, dias_sin_asistir)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    if es_pg:
        sql += " RETURNING id"

    _execute(cursor, sql, (
        usuario_id, id_socio, nombre, plan, float(cuota), sucursal,
        fecha, hora, origen, estado, int(dias_sin_asistir)
    ))
    chk_id = cursor.fetchone()["id"] if es_pg else cursor.lastrowid
    conn.commit()
    conn.close()

    return {
        "id": f"chk-{chk_id:03d}",
        "id_socio": id_socio,
        "nombre": nombre,
        "plan": plan,
        "cuota": float(cuota),
        "sucursal": sucursal,
        "fecha": fecha,
        "hora": hora,
        "origen": origen,
        "estado": estado,
        "dias_sin_asistir": int(dias_sin_asistir)
    }


def obtener_checkins_db(usuario_id: Optional[int] = None, limite: int = 100) -> List[Dict[str, Any]]:
    """Obtiene los check-ins mas recientes desde la base de datos."""
    conn = get_connection()
    cursor = conn.cursor()
    if usuario_id is not None:
        _execute(cursor, "SELECT * FROM checkins WHERE usuario_id = ? ORDER BY id DESC LIMIT ?", (usuario_id, limite))
    else:
        _execute(cursor, "SELECT * FROM checkins ORDER BY id DESC LIMIT ?", (limite,))
    rows = cursor.fetchall()
    conn.close()

    resultado = []
    for r in rows:
        item = dict(r)
        item["id"] = f"chk-{item['id']:03d}"
        resultado.append(item)
    return resultado


# --------------------------------------------------------------------------
# GESTION CRM PERSISTENTE
# --------------------------------------------------------------------------

def guardar_gestion_crm_db(
    usuario_id: int,
    id_socio: str,
    estado: str,
    canal: str,
    notas: str,
    fecha: str
) -> None:
    """Guarda o actualiza el estado de contacto CRM de un socio en la base de datos."""
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, """
    INSERT INTO gestion_crm (usuario_id, id_socio, estado, canal, notas, fecha)
    VALUES (?, ?, ?, ?, ?, ?)
    ON CONFLICT(usuario_id, id_socio) DO UPDATE SET
        estado = excluded.estado,
        canal = excluded.canal,
        notas = excluded.notas,
        fecha = excluded.fecha
    """, (usuario_id, str(id_socio), estado, canal, notas, fecha))
    conn.commit()
    conn.close()


def obtener_gestion_crm_db(usuario_id: int) -> Dict[str, Dict[str, Any]]:
    """Obtiene el diccionario de gestiones CRM del gimnasio desde la base de datos."""
    conn = get_connection()
    cursor = conn.cursor()
    _execute(cursor, "SELECT id_socio, estado, canal, notas, fecha FROM gestion_crm WHERE usuario_id = ?", (usuario_id,))
    rows = cursor.fetchall()
    conn.close()
    return {
        str(r["id_socio"]): {
            "estado": r["estado"],
            "canal": r["canal"],
            "notas": r["notas"] or "",
            "fecha": r["fecha"]
        }
        for r in rows
    }


# Inicializar DB al importar
init_db()
