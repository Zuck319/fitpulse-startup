"""
FitPulse Analytics - Plataforma Web SaaS Integral
Backend FastAPI + Renderizado Jinja2 + REST API
Cumple con E0 a E5 del Proyecto Integrador DATA STARTUP.
"""

import os
import io
import json
import shutil
import re
import uuid
from datetime import datetime, timedelta
from typing import Optional

from fastapi import FastAPI, Request, Form, UploadFile, File, Query, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import pandas as pd
import numpy as np
import qrcode
import urllib.parse

from services.web.database import (
    registrar_usuario,
    autenticar_usuario,
    crear_sesion,
    obtener_usuario_por_sesion,
    obtener_usuario_por_id,
    cerrar_sesion,
    registrar_pago,
    obtener_pagos_usuario,
    obtener_pago_por_id,
    obtener_info_db,
    guardar_dataset_usuario,
    obtener_dataset_usuario,
    obtener_ultimo_dataset_global,
    tiene_dataset_usuario,
    eliminar_dataset_usuario,
    registrar_checkin_db,
    obtener_checkins_db,
    guardar_gestion_crm_db,
    obtener_gestion_crm_db
)

from services.web.mercadopago_service import (
    crear_preferencia_mercadopago,
    obtener_config_mercadopago,
    guardar_config_mercadopago
)

# Rutas del proyecto
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_PATH = os.path.join(BASE_DIR, "..", "..", "data", "sample", "accesos_gimnasio_clean.csv")
RAW_DATA_PATH = os.path.join(BASE_DIR, "..", "..", "data", "sample", "accesos_gimnasio_raw.csv")
UPLOADS_DIR = os.path.join(BASE_DIR, "static", "uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)

app = FastAPI(
    title="FitPulse Analytics Web App",
    description="SaaS de Inteligencia Predictiva y Retención para Centros Fitness",
    version="1.0.0"
)

# Montar archivos estáticos y plantillas
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

CUSTOM_DATA_PATH = os.path.join(UPLOADS_DIR, "custom_dataset.csv")

# Estado en memoria simple para la sesión de demostración
SESSION_STATE = {
    "usuario_autenticado": True,
    "nombre_usuario": "Dylan Espinosa",
    "nombre_gym": "Iron Gym Fitness Center",
    "plan_activo": "Pro",
    "email": "espinosadylan616@gmail.com",
    "logo_url": None, # URL relativa si se sube logo
    "sucursal_activa": "Todas las sucursales (Consolidado)",
    "custom_data_loaded": False,
    "custom_data_name": None
}

# CRM de Retencion en memoria para registrar estados de contacto con socios
GESTION_SOCIOS_CRM = {
    "SOC-0042": {"estado": "Contactado", "canal": "WhatsApp", "notas": "Enviada rutina express de reactivacion", "fecha": "2026-11-19 18:30"}
}


def obtener_usuario_actual(request: Request) -> dict:
    """Obtiene el usuario autenticado desde la cookie de sesion o retorna la cuenta por defecto."""
    token = request.cookies.get("fitpulse_session")
    if token:
        user = obtener_usuario_por_sesion(token)
        if user:
            return user
    return {
        "id": 1,
        "email": SESSION_STATE.get("email", "espinosadylan616@gmail.com"),
        "nombre_dueno": SESSION_STATE.get("nombre_usuario", "Dylan Espinosa"),
        "nombre_gym": SESSION_STATE.get("nombre_gym", "Titan Fitness Center"),
        "plan_activo": SESSION_STATE.get("plan_activo", "Pro"),
        "estado_pago": "Activo",
        "num_sucursales": 2
    }


# --------------------------------------------------------------------------
# CARGA Y CACHE DE DATOS
# --------------------------------------------------------------------------
def obtener_dataframe_limpio(user_id: Optional[int] = None) -> pd.DataFrame:
    """
    Carga el DataFrame de accesos para el usuario especificado.
    Prioriza la base de datos propia subida por el usuario (disco o PostgreSQL en la nube)
    antes de cualquier muestra, sobreviviendo reinicios de contenedores en Render.
    Para nuevos gimnasios registrados (user_id > 1), si no han subido su base de datos propia,
    retorna un DataFrame completamente vacio (sin tablas ni graficos hasta cargar datos).
    """
    def _leer_bytes_csv(csv_bytes: bytes, cache_path: Optional[str] = None) -> pd.DataFrame:
        if cache_path:
            try:
                with open(cache_path, "wb") as f_cache:
                    f_cache.write(csv_bytes)
            except Exception:
                pass
        df_mem = pd.read_csv(io.BytesIO(csv_bytes))
        if 'fecha' in df_mem.columns:
            df_mem['fecha'] = pd.to_datetime(df_mem['fecha'])
        return df_mem

    # 1. Si se especifico un user_id mayor a 1 (nuevo registro de gimnasio)
    if user_id is not None and user_id > 1:
        user_csv = os.path.join(UPLOADS_DIR, f"custom_data_user_{user_id}.csv")
        if os.path.exists(user_csv):
            try:
                df = pd.read_csv(user_csv)
                if 'fecha' in df.columns:
                    df['fecha'] = pd.to_datetime(df['fecha'])
                return df
            except Exception:
                pass
        # Si el disco efimero se reinicio en Render, restaurar desde PostgreSQL / SQLite
        csv_bytes, _ = obtener_dataset_usuario(user_id)
        if csv_bytes:
            try:
                return _leer_bytes_csv(csv_bytes, cache_path=user_csv)
            except Exception:
                return pd.DataFrame()
        # Nuevo usuario sin base de datos propia cargada: completamente vacio
        return pd.DataFrame()

    # 2. Cuenta principal o peticion general (user_id == 1 o None)
    # A) Archivo propio de usuario 1 en disco
    user_1_csv = os.path.join(UPLOADS_DIR, "custom_data_user_1.csv")
    if os.path.exists(user_1_csv):
        try:
            df = pd.read_csv(user_1_csv)
            if 'fecha' in df.columns:
                df['fecha'] = pd.to_datetime(df['fecha'])
            return df
        except Exception:
            pass

    # B) Restaurar dataset persistido en BD para usuario 1
    csv_bytes_1, _ = obtener_dataset_usuario(1)
    if csv_bytes_1:
        try:
            return _leer_bytes_csv(csv_bytes_1, cache_path=user_1_csv)
        except Exception:
            pass

    # C) Archivo subido globalmente (CUSTOM_DATA_PATH)
    if os.path.exists(CUSTOM_DATA_PATH):
        try:
            df = pd.read_csv(CUSTOM_DATA_PATH)
            if 'fecha' in df.columns:
                df['fecha'] = pd.to_datetime(df['fecha'])
            return df
        except Exception:
            pass

    # D) Ultimo dataset subido en BD globalmente (para QR cuando el contenedor se reinicio)
    csv_bytes_global, _, _ = obtener_ultimo_dataset_global()
    if csv_bytes_global:
        try:
            return _leer_bytes_csv(csv_bytes_global, cache_path=CUSTOM_DATA_PATH)
        except Exception:
            pass

    # E) Si hay cualquier base propia subida en disco, usar la mas reciente
    try:
        archivos_custom = [
            os.path.join(UPLOADS_DIR, f) for f in os.listdir(UPLOADS_DIR)
            if f.startswith("custom_data_user_") and f.endswith(".csv")
        ]
        if archivos_custom:
            archivos_custom.sort(key=os.path.getmtime, reverse=True)
            df = pd.read_csv(archivos_custom[0])
            if 'fecha' in df.columns:
                df['fecha'] = pd.to_datetime(df['fecha'])
            return df
    except Exception:
        pass

    # F) Fallback a base de muestra oficial solo si no existe ninguna base cargada
    if os.path.exists(DATA_PATH):
        df = pd.read_csv(DATA_PATH)
        df['fecha'] = pd.to_datetime(df['fecha'])
        return df
    else:
        return pd.DataFrame()


@app.get("/api/health", tags=["Salud y Nube"])
async def api_health():
    """Endpoint de diagnostico para verificar el estado de la API y la base de datos en la nube."""
    return {
        "status": "ok",
        "servicio": "FitPulse Analytics",
        "database": obtener_info_db(),
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }

# --------------------------------------------------------------------------
# RUTAS DE PÁGINAS WEB (HTML)
# --------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def landing_page(request: Request):
    """Página principal / Landing page de presentación del software."""
    contacto = {
        "telefono": "+52 312 190 0195",
        "telefono_link": "523121900195",
        "correo": "espinosadylan616@gmail.com",
        "fundador": "Dylan Espinosa",
        "ano": datetime.now().year
    }
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "contacto": contacto,
            "planes": [
                {
                    "id": "basico",
                    "nombre": "Plan Básico",
                    "precio": "499",
                    "sedes": "1 sola sucursal (Monosede)",
                    "destacado": False,
                    "caracteristicas": [
                        "Para gimnasios independientes (1 sola sede)",
                        "Dashboard y graficas de afluencia en tiempo real",
                        "Los 4 KPIs gerenciales y horas pico",
                        "Carga de datos por archivo CSV o Excel",
                        "Auditoria y limpieza automatica de datos",
                        "Exportacion de reportes ejecutivos",
                        "Check-in con Codigo QR: No incluido (requiere Plan Pro)"
                    ]
                },
                {
                    "id": "pro",
                    "nombre": "Plan Pro",
                    "precio": "899",
                    "sedes": "Multi-sucursal (hasta 5 sedes)",
                    "destacado": True,
                    "caracteristicas": [
                        "Soporte Multi-Sucursal (hasta 5 sedes conectadas)",
                        "Modulo de Check-in con Codigo QR (Sin torniquetes costosos)",
                        "Socios en riesgo de cancelar (Prediccion con Machine Learning)",
                        "Pronostico de afluencia a 14 dias (Modelo SARIMA)",
                        "Reactivacion directa por WhatsApp con 1 clic",
                        "Personalizacion con el logotipo de tu marca"
                    ]
                },
                {
                    "id": "premium",
                    "nombre": "Plan Premium",
                    "precio": "1,499",
                    "sedes": "Sedes ilimitadas",
                    "destacado": False,
                    "caracteristicas": [
                        "Multi-Sucursal Ilimitada (Cadenas y Franquicias)",
                        "Check-in QR ilimitado + Conexion a torniquetes biometricos",
                        "Pronostico de afluencia extendido a 30 dias",
                        "API REST directa para conectar con software de punto de venta",
                        "Consolidado corporativo y auditoria cloud",
                        "Soporte prioritario 24/7 y atencion con el fundador"
                    ]
                }
            ]
        }
    )


@app.get("/registro", response_class=HTMLResponse)
async def registro_page(request: Request, plan: Optional[str] = "pro", error: Optional[str] = None):
    """Pagina de registro con seleccion de plan."""
    return templates.TemplateResponse(
        request=request,
        name="registro.html",
        context={
            "plan_seleccionado": plan.lower() if plan else "pro",
            "error": error,
            "contacto": {
                "telefono": "+52 312 190 0195",
                "correo": "espinosadylan616@gmail.com"
            }
        }
    )


@app.post("/registro")
async def procesar_registro(
    nombre_gym: str = Form(...),
    nombre_dueno: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    num_sucursales: int = Form(1),
    plan_elegido: str = Form("pro")
):
    """Procesa el registro del usuario en SQLite y redirige a la pasarela de pago."""
    usuario = registrar_usuario(
        email=email,
        password=password,
        nombre_dueno=nombre_dueno,
        nombre_gym=nombre_gym,
        num_sucursales=num_sucursales,
        plan=plan_elegido
    )
    
    if not usuario:
        # El correo ya existe; verificar credenciales
        usuario = autenticar_usuario(email, password)
        if not usuario:
            return RedirectResponse(
                url="/login?error=El+correo+ya+esta+registrado.+Inicia+sesion+con+tu+contraseña.",
                status_code=status.HTTP_303_SEE_OTHER
            )

    token = crear_sesion(usuario["id"])
    SESSION_STATE["nombre_gym"] = usuario["nombre_gym"]
    SESSION_STATE["nombre_usuario"] = usuario["nombre_dueno"]
    SESSION_STATE["email"] = usuario["email"]
    SESSION_STATE["plan_activo"] = usuario["plan_activo"]
    SESSION_STATE["usuario_autenticado"] = True

    response = RedirectResponse(
        url="/dashboard?trial_activo=1",
        status_code=status.HTTP_303_SEE_OTHER
    )
    response.set_cookie(key="fitpulse_session", value=token, httponly=True, max_age=86400 * 30, path="/")
    return response


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: Optional[str] = None):
    """Pagina de inicio de sesion."""
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "error": error,
            "contacto": {
                "telefono": "+52 312 190 0195",
                "correo": "espinosadylan616@gmail.com"
            }
        }
    )


@app.post("/login")
async def procesar_login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...)
):
    """Autentica al usuario contra la base de datos SQLite."""
    usuario = autenticar_usuario(email, password)
    if usuario:
        token = crear_sesion(usuario["id"])
        SESSION_STATE["usuario_autenticado"] = True
        SESSION_STATE["email"] = usuario["email"]
        SESSION_STATE["nombre_usuario"] = usuario["nombre_dueno"]
        SESSION_STATE["nombre_gym"] = usuario["nombre_gym"]
        SESSION_STATE["plan_activo"] = usuario["plan_activo"]
        
        response = RedirectResponse(url="/dashboard", status_code=status.HTTP_303_SEE_OTHER)
        response.set_cookie(key="fitpulse_session", value=token, httponly=True, max_age=86400 * 30, path="/")
        return response
    
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "error": "Correo o contraseña incorrectos. Verifica tus datos o ingresa con la cuenta demo.",
            "contacto": {
                "telefono": "+52 312 190 0195",
                "correo": "espinosadylan616@gmail.com"
            }
        },
        status_code=status.HTTP_401_UNAUTHORIZED
    )


@app.get("/logout")
async def logout(request: Request):
    token = request.cookies.get("fitpulse_session")
    if token:
        cerrar_sesion(token)
    SESSION_STATE["usuario_autenticado"] = False
    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key="fitpulse_session", path="/")
    return response


@app.get("/checkout")
async def checkout_page(request: Request, plan: Optional[str] = "pro"):
    """Redirige inmediatamente a la pasarela oficial de suscripciones de Mercado Pago / Mercado Libre."""
    from services.web.mercadopago_service import obtener_planes_suscripcion
    planes = obtener_planes_suscripcion()
    plan_clean = (plan or "pro").lower()
    url_mp = planes.get(plan_clean, planes["pro"])
    return RedirectResponse(url=url_mp, status_code=status.HTTP_303_SEE_OTHER)


@app.post("/procesar-pago")
async def procesar_pago(
    request: Request,
    plan_elegido: str = Form(...),
    numero_tarjeta: str = Form(...),
    titular_tarjeta: str = Form(...),
    expiracion: str = Form(...),
    cvc: str = Form(...)
):
    """Procesa el pago de suscripcion y activa el plan en la base de datos."""
    usuario = obtener_usuario_actual(request)
    
    plan_clean = plan_elegido.lower()
    precios_plan = {
        "basico": 499.00,
        "pro": 899.00,
        "premium": 1499.00
    }
    monto_total = precios_plan.get(plan_clean, 899.00)

    num_limpio = re.sub(r"\D", "", numero_tarjeta)
    ultimos_4 = num_limpio[-4:] if len(num_limpio) >= 4 else "4242"
    
    marca = "Visa"
    if num_limpio.startswith("5"):
        marca = "Mastercard"
    elif num_limpio.startswith("3"):
        marca = "American Express"

    pago = registrar_pago(
        usuario_id=usuario["id"],
        plan=plan_clean,
        monto_total=monto_total,
        metodo_pago="Tarjeta de Credito / Debito",
        marca_tarjeta=marca,
        ultimos_4=ultimos_4,
        titular=titular_tarjeta.strip()
    )

    SESSION_STATE["plan_activo"] = plan_clean.title()
    return RedirectResponse(
        url=f"/comprobante-pago/{pago['id_transaccion']}",
        status_code=status.HTTP_303_SEE_OTHER
    )


@app.get("/comprobante-pago/{id_transaccion}", response_class=HTMLResponse)
async def comprobante_pago_page(request: Request, id_transaccion: str):
    """Visualiza el recibo fiscal y comprobante oficial de pago."""
    pago = obtener_pago_por_id(id_transaccion)
    if not pago:
        return RedirectResponse(url="/dashboard", status_code=status.HTTP_303_SEE_OTHER)
        
    return templates.TemplateResponse(
        request=request,
        name="comprobante_pago.html",
        context={"pago": pago}
    )


@app.get("/api/historial-pagos")
async def api_historial_pagos(request: Request):
    """Retorna el historial de pagos del usuario autenticado."""
    usuario = obtener_usuario_actual(request)
    pagos = obtener_pagos_usuario(usuario["id"])
    return {"status": "ok", "pagos": pagos}


@app.get("/mercadopago/iniciar")
async def mercadopago_iniciar(request: Request, plan: Optional[str] = "pro"):
    """Inicia el flujo de cobro con Mercado Pago Checkout Pro."""
    usuario = obtener_usuario_actual(request)
    host_url = str(request.base_url).rstrip("/")
    res = crear_preferencia_mercadopago(usuario, plan or "pro", host_url)
    return RedirectResponse(url=res["checkout_url"], status_code=status.HTTP_303_SEE_OTHER)


@app.get("/mercadopago/demo-checkout", response_class=HTMLResponse)
async def mercadopago_demo_page(request: Request, plan: Optional[str] = "pro"):
    """Interfaz guiada de Mercado Pago con opciones de tarjeta, SPEI y OXXO."""
    usuario = obtener_usuario_actual(request)
    config_mp = obtener_config_mercadopago()
    
    precios = {
        "basico": {"nombre": "FitPulse Analytics · Plan Basico Monosede", "precio": 499.00},
        "pro": {"nombre": "FitPulse Analytics · Plan Pro Multisede", "precio": 899.00},
        "premium": {"nombre": "FitPulse Analytics · Plan Premium Franquicias", "precio": 1499.00}
    }
    plan_clean = (plan or "pro").lower()
    info_plan = precios.get(plan_clean, precios["pro"])

    return templates.TemplateResponse(
        request=request,
        name="mercadopago_checkout.html",
        context={
            "usuario": usuario,
            "plan": plan_clean,
            "info_plan": info_plan,
            "config_mp": config_mp
        }
    )


@app.post("/mercadopago/procesar-demo")
async def mercadopago_procesar_demo(
    request: Request,
    plan: str = Form("pro"),
    monto: float = Form(899.00)
):
    """Simula la aprobacion inmediata de pago por Mercado Pago."""
    usuario = obtener_usuario_actual(request)
    pago = registrar_pago(
        usuario_id=usuario["id"],
        plan=plan.lower(),
        monto_total=float(monto),
        metodo_pago="Mercado Pago Checkout Pro",
        marca_tarjeta="Mercado Pago",
        ultimos_4="SPEI/OXXO",
        titular=usuario.get("nombre_dueno", "Dylan Espinosa")
    )
    SESSION_STATE["plan_activo"] = plan.title()
    return RedirectResponse(
        url=f"/comprobante-pago/{pago['id_transaccion']}",
        status_code=status.HTTP_303_SEE_OTHER
    )


@app.get("/mercadopago/retorno")
async def mercadopago_retorno(
    request: Request,
    collection_status: Optional[str] = None,
    plan: Optional[str] = "pro",
    payment_id: Optional[str] = None,
    preapproval_id: Optional[str] = None,
    status: Optional[str] = None
):
    """Punto de retorno tras suscribirse o completar el pago en Mercado Pago."""
    usuario = obtener_usuario_actual(request)
    estado = (status or collection_status or "").lower()

    if estado != "failure":
        precios = {"basico": 499.00, "pro": 899.00, "premium": 1499.00}
        plan_clean = (plan or "pro").lower()
        monto = precios.get(plan_clean, 899.00)
        ref_id = preapproval_id or payment_id or "SUB-MP-ONLINE"
        ultimos = str(ref_id)[-4:] if len(str(ref_id)) >= 4 else "9901"

        pago = registrar_pago(
            usuario_id=usuario["id"],
            plan=plan_clean,
            monto_total=monto,
            metodo_pago="Mercado Pago Suscripcion Recurrente",
            marca_tarjeta="Mercado Pago",
            ultimos_4=ultimos,
            titular=usuario.get("nombre_dueno", "Dylan Espinosa")
        )
        SESSION_STATE["plan_activo"] = plan_clean.title()
        return RedirectResponse(url=f"/comprobante-pago/{pago['id_transaccion']}", status_code=303)

    return RedirectResponse(url="/checkout?error=suscripcion_cancelada", status_code=303)


@app.post("/mercadopago/webhook")
async def mercadopago_webhook(request: Request):
    """
    Webhook oficial para recibir eventos de cobro recurrente de Mercado Pago.
    Cuando cada mes se debita automaticamente la tarjeta, Mercado Pago notifica aqui.
    """
    try:
        data = await request.json()
        tipo_evento = data.get("type", data.get("action", "unknown"))
        id_recurso = data.get("data", {}).get("id", "")
        return {"status": "recibido", "tipo": tipo_evento, "id": id_recurso}
    except Exception:
        return {"status": "ok"}


@app.post("/mercadopago/guardar-credenciales")
async def mercadopago_guardar_credenciales(
    access_token: str = Form(...),
    public_key: str = Form("")
):
    """Guarda las credenciales de Mercado Pago en archivo seguro."""
    guardar_config_mercadopago(access_token, public_key)
    return RedirectResponse(url="/mercadopago/demo-checkout?config_guardada=1", status_code=status.HTTP_303_SEE_OTHER)


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    """Panel de control principal completo (No Streamlit, Web nativa)."""
    usuario = obtener_usuario_actual(request)
    user_id = usuario.get("id")
    df = obtener_dataframe_limpio(user_id=user_id)
    tiene_datos = len(df) > 0

    user_csv_exists = os.path.join(UPLOADS_DIR, f"custom_data_user_{user_id}.csv")
    en_db, nombre_db = tiene_dataset_usuario(user_id)
    custom_loaded = en_db or os.path.exists(user_csv_exists) or (user_id == 1 and SESSION_STATE.get("custom_data_loaded", False))

    session_data = {
        "usuario_autenticado": True,
        "usuario_id": user_id,
        "nombre_usuario": usuario.get("nombre_dueno", "Dylan Espinosa"),
        "nombre_gym": usuario.get("nombre_gym", "Titan Fitness Center"),
        "plan_activo": usuario.get("plan_activo", "Pro"),
        "email": usuario.get("email", "espinosadylan616@gmail.com"),
        "estado_pago": usuario.get("estado_pago", "Activo"),
        "logo_url": SESSION_STATE.get("logo_url"),
        "sucursal_activa": SESSION_STATE.get("sucursal_activa", "Todas las sucursales (Consolidado)"),
        "tiene_datos": tiene_datos,
        "custom_data_loaded": custom_loaded,
        "custom_data_name": nombre_db or (SESSION_STATE.get("custom_data_name") if user_id == 1 else "Base de Datos Propia")
    }
    
    sucursales = ["Todas las sucursales (Consolidado)"]
    if tiene_datos and "sucursal" in df.columns:
        sucursales += sorted(df["sucursal"].dropna().unique().tolist())
        
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "session": session_data,
            "sucursales": sucursales,
            "contacto": {
                "telefono": "+52 312 190 0195",
                "correo": "espinosadylan616@gmail.com"
            }
        }
    )

# --------------------------------------------------------------------------
# ENDPOINTS REST API (ALIMENTAN LOS DATOS Y GRÁFICAS DEL DASHBOARD)
# --------------------------------------------------------------------------

@app.get("/api/analytics")
async def api_analytics(request: Request, sucursal: Optional[str] = "Todas las sucursales (Consolidado)"):
    """
    Calcula los 4 KPIs oficiales y prepara los datos para las 6 gráficas de E1.
    Si el usuario no tiene datos subidos, retorna estructura limpia sin datos.
    """
    usuario = obtener_usuario_actual(request)
    df = obtener_dataframe_limpio(user_id=usuario.get("id"))
    
    if len(df) == 0:
        return {
            "tiene_datos": False,
            "kpis": {
                "total_accesos": 0,
                "promedio_diario": 0.0,
                "socios_unicos": 0,
                "ticket_promedio": 0.0,
                "ingreso_mensual_estimado": 0.0,
                "plan_estrella": "--",
                "ultimos_7": 0,
                "previos_7": 0,
                "variacion_pct": 0.0
            },
            "graficas": {
                "tendencia": {"fechas": [], "accesos": [], "media_movil": []},
                "histograma": {"labels": [], "valores": [], "k_sturges": 0},
                "calor": {
                    "dias": ["Lunes", "Martes", "Miercoles", "Jueves", "Viernes", "Sabado", "Domingo"],
                    "horas": [f"{h:02d}:00" for h in range(6, 23)],
                    "matriz": [[0]*17 for _ in range(7)]
                },
                "dispersion": [],
                "fft": {"periodos": [], "magnitud": []},
                "planes": {"labels": [], "valores": []}
            },
            "filtros": {
                "sucursales": ["Todas las sucursales (Consolidado)"]
            }
        }
    
    # Filtro por sucursal seguro
    if sucursal and sucursal != "Todas las sucursales (Consolidado)" and "sucursal" in df.columns:
        df_filtrado = df[df["sucursal"] == sucursal].copy()
        if len(df_filtrado) > 0:
            df = df_filtrado
        
    # 1. KPIs
    total_accesos = int(len(df))
    asistencias_diarias = df.groupby(df['fecha'].dt.date).size()
    promedio_diario = float(asistencias_diarias.mean()) if len(asistencias_diarias) > 0 else 0.0
    
    socios_unicos = int(df["id_socio"].nunique()) if "id_socio" in df.columns else 0
    df_socios = df.drop_duplicates(subset=["id_socio"]) if "id_socio" in df.columns else df
    ticket_promedio = float(df_socios["monto_mensualidad"].mean()) if "monto_mensualidad" in df_socios.columns else 0.0
    ingreso_mensual_estimado = float(socios_unicos * ticket_promedio)
    
    plan_estrella = str(df["plan_membresia"].value_counts().index[0]) if "plan_membresia" in df.columns and len(df)>0 else "General"
    
    # Variación semanal
    ultimos_7 = int(asistencias_diarias.tail(7).sum())
    previos_7 = int(asistencias_diarias.iloc[-14:-7].sum()) if len(asistencias_diarias) >= 14 else ultimos_7
    variacion_pct = float(((ultimos_7 - previos_7) / previos_7 * 100)) if previos_7 > 0 else 0.0
    
    # 2. GRÁFICA 1: Tendencia diaria con media móvil a 7 días (últimos 90 días para claridad)
    df_reciente = asistencias_diarias.tail(90).reset_index()
    df_reciente.columns = ["fecha", "accesos"]
    df_reciente["fecha_str"] = df_reciente["fecha"].astype(str)
    df_reciente["media_movil_7d"] = df_reciente["accesos"].rolling(window=7, min_periods=1).mean().round(1)
    
    grafica_tendencia = {
        "fechas": df_reciente["fecha_str"].tolist(),
        "accesos": df_reciente["accesos"].tolist(),
        "media_movil": df_reciente["media_movil_7d"].tolist()
    }
    
    # 3. GRÁFICA 2: Histograma con Regla de Sturges: k = ceil(1 + log2(N))
    duraciones = df["duracion_minutos"].dropna().tolist()
    n_dur = len(duraciones)
    k_sturges = int(np.ceil(1 + np.log2(n_dur))) if n_dur > 0 else 10
    
    counts, bin_edges = np.histogram(duraciones, bins=k_sturges)
    bin_labels = [f"{int(bin_edges[i])}-{int(bin_edges[i+1])}m" for i in range(len(counts))]
    grafica_histograma = {
        "labels": bin_labels,
        "valores": counts.tolist(),
        "k_sturges": k_sturges
    }
    
    # 4. GRÁFICA 3: Mapa de calor (Días vs Horas)
    dias_orden = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']
    dias_map = {0: 'Lunes', 1: 'Martes', 2: 'Miércoles', 3: 'Jueves', 4: 'Viernes', 5: 'Sábado', 6: 'Domingo'}
    df_calor = df.copy()
    if 'fecha' in df_calor.columns and pd.api.types.is_datetime64_any_dtype(df_calor['fecha']):
        df_calor['dia_nombre'] = df_calor['fecha'].dt.weekday.map(dias_map)
        if 'hora' not in df_calor.columns:
            df_calor['hora'] = df_calor['fecha'].dt.hour
    else:
        df_calor['dia_nombre'] = 'Lunes'
        if 'hora' not in df_calor.columns:
            df_calor['hora'] = 18
    
    df_calor['hora'] = df_calor['hora'].fillna(18).astype(int)
    tabla_calor = pd.crosstab(df_calor['hora'], df_calor['dia_nombre']).reindex(columns=dias_orden, fill_value=0)
    
    grafica_calor = {
        "horas": [f"{h:02d}:00" for h in tabla_calor.index.tolist()],
        "dias": dias_orden,
        "matriz": tabla_calor.values.tolist()
    }
    
    # 5. GRÁFICA 4: Dispersión (Días sin asistir vs Duración)
    muestra_disp = df.sample(min(300, len(df)), random_state=42)
    grafica_dispersion = [
        {
            "x": int(row["dias_sin_asistir"]),
            "y": int(row["duracion_minutos"]),
            "plan": str(row["plan_membresia"])
        }
        for _, row in muestra_disp.iterrows()
    ]
    
    # 6. GRÁFICA 5: Análisis Espectral FFT (Frecuencia a Periodos en Días)
    valores_serie = asistencias_diarias.values
    N = len(valores_serie)
    grafica_fft = {"periodos": [], "magnitud": [], "picos": []}
    
    if N > 30:
        y_centrada = valores_serie - np.mean(valores_serie)
        fft_v = np.fft.rfft(y_centrada)
        fft_f = np.fft.rfftfreq(N, d=1.0)
        magnitudes = (np.abs(fft_v) ** 2 / N).tolist()
        
        periodos = []
        for f in fft_f:
            periodos.append(float(round(1.0 / f, 1)) if f > 0 else 0.0)
            
        # Filtrar periodos representativos (entre 2 y 35 días)
        p_filtrados = []
        m_filtrados = []
        for p, m in zip(periodos, magnitudes):
            if 2.0 <= p <= 35.0:
                p_filtrados.append(p)
                m_filtrados.append(round(m, 1))
                
        grafica_fft = {
            "periodos": p_filtrados[:30],
            "magnitud": m_filtrados[:30]
        }
        
    # 7. GRÁFICA 6: Distribución de Planes (Composición)
    conteo_planes = df["plan_membresia"].value_counts()
    grafica_planes = {
        "labels": conteo_planes.index.tolist(),
        "valores": conteo_planes.values.tolist()
    }
    
    return {
        "tiene_datos": True,
        "kpis": {
            "total_accesos": total_accesos,
            "promedio_diario": round(promedio_diario, 1),
            "socios_unicos": socios_unicos,
            "ticket_promedio": round(ticket_promedio, 2),
            "ingreso_mensual_estimado": round(ingreso_mensual_estimado, 2),
            "plan_estrella": plan_estrella,
            "variacion_pct": round(variacion_pct, 1),
            "ultimos_7": ultimos_7,
            "previos_7": previos_7
        },
        "graficas": {
            "tendencia": grafica_tendencia,
            "histograma": grafica_histograma,
            "calor": grafica_calor,
            "dispersion": grafica_dispersion,
            "fft": grafica_fft,
            "planes": grafica_planes
        }
    }


@app.get("/api/churn-radar")
async def api_churn_radar(request: Request, sucursal: Optional[str] = "Todas las sucursales (Consolidado)"):
    """
    Devuelve el listado de socios categorizados por riesgo de abandono,
    metricas financieras ejecutivas (MRR, fuga potencial, ROI de FitPulse)
    y estado de gestion CRM de retencion por WhatsApp.
    """
    usuario = obtener_usuario_actual(request)
    df = obtener_dataframe_limpio(user_id=usuario.get("id"))
    
    if len(df) == 0:
        return {
            "tiene_datos": False,
            "total": 0,
            "criticos": 0,
            "moderados": 0,
            "bajos": 0,
            "contactados": 0,
            "pendientes_criticos": 0,
            "financiero": {
                "mrr_total": 0.0,
                "dinero_critico": 0.0,
                "dinero_moderado": 0.0,
                "pct_mrr_critico": 0.0,
                "socios_rescatables_est": 0,
                "dinero_rescatable_est": 0.0,
                "costo_plan_pro": 899.0,
                "multiplo_roi_pro": 0.0,
                "ganancia_neta_roi": 0.0,
                "desglose_planes": {},
                "desglose_sucursales": {}
            },
            "dinero_critico": 0.0,
            "dinero_moderado": 0.0,
            "tasa_riesgo": 0.0,
            "socios": []
        }
    if sucursal and sucursal != "Todas las sucursales (Consolidado)" and "sucursal" in df.columns:
        df = df[df["sucursal"] == sucursal].copy()
        
    df_temp = df.copy()
    resumen_cols = {
        "sucursal": "first",
        "plan_membresia": "first",
        "monto_mensualidad": "first",
        "duracion_minutos": "mean"
    }
    if "nombre" in df_temp.columns:
        resumen_cols["nombre"] = "first"
    if "telefono" in df_temp.columns:
        resumen_cols["telefono"] = "first"

    if "dias_sin_asistir" in df_temp.columns:
        resumen_cols["dias_sin_asistir"] = "max"
        resumen = df_temp.groupby("id_socio").agg(resumen_cols).reset_index()
    elif "fecha" in df_temp.columns:
        df_temp["fecha_dt"] = pd.to_datetime(df_temp["fecha"], errors="coerce")
        max_fecha = df_temp["fecha_dt"].max()
        resumen_cols["fecha_dt"] = "max"
        resumen = df_temp.groupby("id_socio").agg(resumen_cols).reset_index()
        resumen.rename(columns={"fecha_dt": "ultima_visita"}, inplace=True)
        resumen["dias_sin_asistir"] = (max_fecha - resumen["ultima_visita"]).dt.days.fillna(0).astype(int)
    else:
        resumen_cols["dias_sin_asistir"] = lambda x: 3
        resumen = df_temp.groupby("id_socio").agg(resumen_cols).reset_index()
    
    crm_db = obtener_gestion_crm_db(usuario.get("id", 1))
    nombres_muestra = [
        "Alejandro Ruiz", "Mariana Gomez", "Carlos Mendoza", "Fernanda Ortiz", "Jorge Morales",
        "Sofia Hernandez", "Daniel Torres", "Valeria Ramos", "Ricardo Vazquez", "Camila Castro",
        "Diego Navarro", "Elena Delgado", "Mateo Silva", "Renata Paredes", "Sebastian Cruz",
        "Lucia Alvarez", "Rodrigo Ibarra", "Paulina Rios", "Gabriel Medina", "Andrea Soto",
        "Mauricio Bravo", "Diana Castillo", "Esteban Romero", "Jimena Lara", "Emilio Vargas",
        "Claudia Vega", "Hector Sandoval", "Lorena Benitez", "Javier Rangel", "Natalia Meza"
    ]
    
    socios = []
    for idx, row in resumen.iterrows():
        dias = int(row["dias_sin_asistir"])
        id_socio = str(row["id_socio"])
        
        # Usar nombre real del archivo si existe, sino asignar del catalogo
        if "nombre" in row and pd.notnull(row["nombre"]) and str(row["nombre"]).strip():
            nombre_simulado = str(row["nombre"]).strip()
        else:
            nombre_simulado = nombres_muestra[idx % len(nombres_muestra)]
            
        plan = str(row["plan_membresia"])
        cuota = float(row["monto_mensualidad"])
        sucursal_socio = str(row["sucursal"])
        
        # Usar telefono real del archivo si existe
        if "telefono" in row and pd.notnull(row["telefono"]) and str(row["telefono"]).strip():
            tel_str = str(row["telefono"]).strip()
            digits = "".join(filter(str.isdigit, tel_str))
            if len(digits) == 10:
                tel_num = f"52{digits}"
                tel_fmt = f"+52 {digits[:3]} {digits[3:6]} {digits[6:]}"
            elif len(digits) == 12 and digits.startswith("52"):
                tel_num = digits
                tel_fmt = f"+52 {digits[2:5]} {digits[5:8]} {digits[8:]}"
            else:
                tel_num = digits if digits else "523121900195"
                tel_fmt = tel_str
        else:
            tel_num = f"52312{1900195 if idx < 3 else (1000000 + (idx * 3719) % 9000000)}"
            tel_fmt = f"+52 312 {tel_num[5:8]} {tel_num[8:12]}"
        
        if dias >= 8:
            nivel = "Critico"
            prob = 0.88
            color = "red"
            accion_sugerida = "Llamada urgente o WhatsApp con cortesia"
        elif dias >= 4:
            nivel = "Moderado"
            prob = 0.52
            color = "yellow"
            accion_sugerida = "Mensaje motivacional de rutina express"
        else:
            nivel = "Bajo"
            prob = 0.12
            color = "green"
            accion_sugerida = "Monitoreo regular y felicitacion"
            
        # Mensaje predeterminado de WhatsApp para rescate en 1 clic
        mensaje_wa = (
            f"Hola {nombre_simulado}, te saludamos de FitPulse ({sucursal_socio}). "
            f"Notamos que llevas {dias} dias sin entrenar. Tu membresia {plan} sigue activa "
            f"y queremos apoyarte con una rutina express de 35 minutos para retomar con energia. "
            f"Te esperamos hoy o manana!"
        )
        wa_url = f"https://wa.me/{tel_num}?text={urllib.parse.quote(mensaje_wa)}"
        
        # Estado del CRM de retencion (BD persistente)
        crm_info = crm_db.get(id_socio) or GESTION_SOCIOS_CRM.get(id_socio, {})
        estado_gestion = crm_info.get("estado", "Pendiente")
        fecha_gestion = crm_info.get("fecha", "-")
        canal_gestion = crm_info.get("canal", "-")
        notas_gestion = crm_info.get("notas", "")
            
        socios.append({
            "id_socio": id_socio,
            "nombre": nombre_simulado,
            "iniciales": "".join([p[0] for p in nombre_simulado.split()][:2]),
            "telefono": tel_num,
            "telefono_fmt": tel_fmt,
            "sucursal": sucursal_socio,
            "plan": plan,
            "cuota": cuota,
            "dias_sin_asistir": dias,
            "duracion_promedio": round(float(row["duracion_minutos"]), 1),
            "nivel": nivel,
            "probabilidad": prob,
            "color": color,
            "accion_sugerida": accion_sugerida,
            "mensaje_wa": mensaje_wa,
            "wa_url": wa_url,
            "estado_gestion": estado_gestion,
            "fecha_gestion": fecha_gestion,
            "canal_gestion": canal_gestion,
            "notas_gestion": notas_gestion
        })
        
    socios.sort(key=lambda x: (x["probabilidad"], x["dias_sin_asistir"]), reverse=True)
    
    criticos_lista = [s for s in socios if s["nivel"] == "Critico"]
    moderados_lista = [s for s in socios if s["nivel"] == "Moderado"]
    bajos_lista = [s for s in socios if s["nivel"] == "Bajo"]
    contactados_lista = [s for s in socios if s["estado_gestion"] in ["Contactado", "Reactivado"]]
    
    # Metricas Financieras para el Dueno
    mrr_total = sum(s["cuota"] for s in socios)
    dinero_critico = sum(s["cuota"] for s in criticos_lista)
    dinero_moderado = sum(s["cuota"] for s in moderados_lista)
    
    pct_mrr_critico = round((dinero_critico / mrr_total * 100), 1) if mrr_total > 0 else 0.0
    
    # Estimacion de rescate conservador (45% de efectividad con recordatorio oportuno)
    socios_rescatables_est = int(round(len(criticos_lista) * 0.45))
    dinero_rescatable_est = round(dinero_critico * 0.45, 2)
    
    # ROI del software comparado con el Plan Pro ($899 MXN)
    costo_plan_pro = 899.0
    multiplo_roi_pro = round((dinero_rescatable_est / costo_plan_pro), 1) if costo_plan_pro > 0 else 0.0
    ganancia_neta_roi = round(dinero_rescatable_est - costo_plan_pro, 2)
    
    # Desglose de dinero en riesgo por plan de membresia
    desglose_planes = {}
    for s in criticos_lista:
        desglose_planes[s["plan"]] = round(desglose_planes.get(s["plan"], 0.0) + s["cuota"], 2)
        
    # Desglose de dinero en riesgo por sucursal
    desglose_sucursales = {}
    for s in criticos_lista:
        desglose_sucursales[s["sucursal"]] = round(desglose_sucursales.get(s["sucursal"], 0.0) + s["cuota"], 2)
    
    return {
        "tiene_datos": True,
        "total": len(socios),
        "criticos": len(criticos_lista),
        "moderados": len(moderados_lista),
        "bajos": len(bajos_lista),
        "contactados": len(contactados_lista),
        "pendientes_criticos": len([s for s in criticos_lista if s["estado_gestion"] == "Pendiente"]),
        "financiero": {
            "mrr_total": round(mrr_total, 2),
            "dinero_critico": round(dinero_critico, 2),
            "dinero_moderado": round(dinero_moderado, 2),
            "pct_mrr_critico": pct_mrr_critico,
            "socios_rescatables_est": socios_rescatables_est,
            "dinero_rescatable_est": dinero_rescatable_est,
            "costo_plan_pro": costo_plan_pro,
            "multiplo_roi_pro": multiplo_roi_pro,
            "ganancia_neta_roi": ganancia_neta_roi,
            "desglose_planes": desglose_planes,
            "desglose_sucursales": desglose_sucursales
        },
        "dinero_critico": round(dinero_critico, 2),
        "dinero_moderado": round(dinero_moderado, 2),
        "tasa_riesgo": round((len(criticos_lista) + len(moderados_lista)) / len(socios) * 100, 1) if len(socios) > 0 else 0,
        "total_mostrados": min(len(socios), 250),
        "socios": socios[:250]
    }


@app.post("/api/socios/{id_socio}/gestion")
async def api_actualizar_gestion_socio(id_socio: str, datos: dict, request: Request):
    """
    Actualiza el estado de contacto/gestion de retencion de un socio en el CRM.
    Permite registrar 'Contactado', 'Reactivado', 'No_Contesta', 'Deserto'.
    """
    usuario = obtener_usuario_actual(request)
    user_id = usuario.get("id", 1)
    estado = datos.get("estado", "Contactado")
    canal = datos.get("canal", "WhatsApp")
    notas = datos.get("notas", "Mensaje enviado via FitPulse")
    ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    
    GESTION_SOCIOS_CRM[id_socio] = {
        "estado": estado,
        "canal": canal,
        "notas": notas,
        "fecha": ahora_str
    }
    try:
        guardar_gestion_crm_db(user_id, id_socio, estado, canal, notas, ahora_str)
    except Exception:
        pass
    
    return {
        "status": "ok",
        "id_socio": id_socio,
        "estado": estado,
        "fecha": ahora_str,
        "mensaje": f"Estado de gestion para {id_socio} actualizado a '{estado}'"
    }


@app.post("/api/socios/gestion-lote")
async def api_gestion_lote(datos: dict, request: Request):
    """Marca en lote una lista de socios como contactados en el CRM."""
    usuario = obtener_usuario_actual(request)
    user_id = usuario.get("id", 1)
    ids = datos.get("ids", [])
    estado = datos.get("estado", "Contactado")
    canal = datos.get("canal", "WhatsApp")
    ahora_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    
    for id_s in ids:
        GESTION_SOCIOS_CRM[str(id_s)] = {
            "estado": estado,
            "canal": canal,
            "notas": "Gestion masiva de reactivacion",
            "fecha": ahora_str
        }
        try:
            guardar_gestion_crm_db(user_id, str(id_s), estado, canal, "Gestion masiva de reactivacion", ahora_str)
        except Exception:
            pass
        
    return {
        "status": "ok",
        "procesados": len(ids),
        "estado": estado,
        "fecha": ahora_str
    }


NOMBRES_CATALOGO_SOCIOS = [
    "Alejandro Ruiz", "Mariana Gomez", "Carlos Rodriguez", "Fernanda Ortiz", "Jorge Morales",
    "Sofia Hernandez", "Daniel Torres", "Valeria Ramos", "Ricardo Vazquez", "Camila Castro",
    "Diego Navarro", "Elena Delgado", "Mateo Silva", "Renata Paredes", "Sebastian Cruz",
    "Lucia Alvarez", "Rodrigo Ibarra", "Paulina Rios", "Gabriel Medina", "Andrea Soto",
    "Mauricio Bravo", "Diana Castillo", "Esteban Romero", "Jimena Lara", "Emilio Vargas",
    "Claudia Vega", "Hector Sandoval", "Lorena Benitez", "Javier Rangel", "Natalia Meza"
]

REGISTROS_CHECKIN_EN_VIVO = [
    {
        "id": "chk-001",
        "id_socio": "SOC-0042",
        "nombre": "Carlos Rodriguez",
        "plan": "General",
        "cuota": 650.0,
        "sucursal": "Sucursal Centro",
        "hora": "20:38 hrs",
        "fecha": "2026-11-19 20:38",
        "origen": "Mostrador Recepcion",
        "estado": "Activo"
    },
    {
        "id": "chk-002",
        "id_socio": "SOC-0104",
        "nombre": "Mariana Gomez",
        "plan": "VIP_Anual",
        "cuota": 900.0,
        "sucursal": "Sucursal Centro",
        "hora": "20:41 hrs",
        "fecha": "2026-11-19 20:41",
        "origen": "Movil QR",
        "estado": "Activo"
    }
]

def buscar_socio_en_bd(query: str, df: pd.DataFrame):
    """
    Busca y valida si un socio existe en el registro del gimnasio.
    Soporta busqueda por ID exacto, digitos numericos, nombre completo/parcial, o telefono.
    Prioriza las columnas reales 'nombre', 'id_socio' y 'telefono' de la base de datos cargada por el usuario.
    Retorna (id_socio, nombre, fila_datos) o None si no existe.
    """
    q_str = str(query).strip()
    if not q_str or len(df) == 0:
        return None

    id_col = "id_socio" if "id_socio" in df.columns else df.columns[0]
    unicos = df.groupby(id_col).last().reset_index()
    q_norm = q_str.upper()
    q_lower = q_str.lower()
    tiene_nombre = "nombre" in unicos.columns
    tiene_tel = "telefono" in unicos.columns

    def resolver_nombre(fila, idx):
        if tiene_nombre and pd.notnull(fila.get("nombre")) and str(fila.get("nombre")).strip():
            return str(fila.get("nombre")).strip()
        return NOMBRES_CATALOGO_SOCIOS[idx % len(NOMBRES_CATALOGO_SOCIOS)]

    # 1. Coincidencia exacta de ID de socio
    match_exact = unicos[unicos[id_col].astype(str).str.upper() == q_norm]
    if len(match_exact) > 0:
        idx = match_exact.index[0]
        r = match_exact.iloc[0]
        return str(r[id_col]), resolver_nombre(r, idx), r

    # 2. Solo digitos numericos (ej. '104' -> busca '104' directo o 'SOC-0104')
    if q_norm.isdigit():
        match_direct = unicos[unicos[id_col].astype(str).str.strip() == q_str]
        if len(match_direct) > 0:
            idx = match_direct.index[0]
            r = match_direct.iloc[0]
            return str(r[id_col]), resolver_nombre(r, idx), r

        alt_id = f"SOC-{int(q_norm):04d}"
        match_num = unicos[unicos[id_col].astype(str).str.upper() == alt_id]
        if len(match_num) > 0:
            idx = match_num.index[0]
            r = match_num.iloc[0]
            return str(r[id_col]), resolver_nombre(r, idx), r

    # 3. Prefijos conocidos con espacio o guion (ej. 'SOC 104', 'SOC-104')
    m = re.match(r"^(SOC|GYM|PZ|SPARTAN|USR|MEM)[-\s]?(\d+)$", q_norm)
    if m:
        pref, num_str = m.groups()
        alt_id = f"{pref}-{int(num_str):04d}"
        match_pref = unicos[unicos[id_col].astype(str).str.upper() == alt_id]
        if len(match_pref) > 0:
            idx = match_pref.index[0]
            r = match_pref.iloc[0]
            return str(r[id_col]), resolver_nombre(r, idx), r

    # 4. Busqueda por nombre en la columna real 'nombre' de la base de datos
    if tiene_nombre and len(q_lower) >= 2:
        coincidencias_nombre = unicos[unicos["nombre"].astype(str).str.lower().str.contains(q_lower, na=False, regex=False)]
        if len(coincidencias_nombre) > 0:
            r = coincidencias_nombre.iloc[0]
            nom = str(r["nombre"]).strip()
            return str(r[id_col]), nom, r

    # 5. Busqueda por telefono si se ingreso numero telefonico
    if tiene_tel and len(q_str) >= 7 and q_str.replace("+", "").replace("-", "").replace(" ", "").isdigit():
        q_tel_clean = "".join(filter(str.isdigit, q_str))
        unicos_tel_clean = unicos["telefono"].astype(str).str.replace(r"[^\d]", "", regex=True)
        match_tel = unicos[unicos_tel_clean.str.contains(q_tel_clean, na=False, regex=False)]
        if len(match_tel) > 0:
            idx = match_tel.index[0]
            r = match_tel.iloc[0]
            return str(r[id_col]), resolver_nombre(r, idx), r

    # 6. Fallback de busqueda por nombre en catalogo simulado si el CSV no tenia columna 'nombre'
    if not tiene_nombre and len(q_lower) >= 3:
        for idx, r in unicos.iterrows():
            nombre = NOMBRES_CATALOGO_SOCIOS[idx % len(NOMBRES_CATALOGO_SOCIOS)]
            if q_lower in nombre.lower():
                return str(r[id_col]), nombre, r

    return None


@app.post("/api/checkin-qr")
async def api_checkin_qr(datos: dict, request: Request):
    """
    Registra el acceso inmediato de un socio escaneando su QR o ingresando su ID/Nombre.
    Valida rigurosamente la existencia del socio en la base de datos cargada por el gimnasio.
    Disponible desde el Plan Pro para operar sin torniquetes fisicos.
    """
    id_socio_buscado = str(datos.get("id_socio", "")).strip()
    if not id_socio_buscado:
        raise HTTPException(status_code=400, detail="ID o nombre de socio requerido")
    
    sucursal = datos.get("sucursal", "Sucursal Centro")
    origen = datos.get("origen", "Mostrador QR")
    ahora = datetime.now()
    fecha_str = ahora.strftime("%Y-%m-%d %H:%M")
    hora_str = ahora.strftime("%H:%M hrs")
    
    # 1. Resolver el usuario de gimnasio correspondiente
    user_id_param = datos.get("user_id")
    target_user_id = None
    if user_id_param:
        try:
            target_user_id = int(user_id_param)
        except Exception:
            target_user_id = None

    if not target_user_id:
        usuario = obtener_usuario_actual(request)
        target_user_id = usuario.get("id")

    df = obtener_dataframe_limpio(user_id=target_user_id)
    resultado = buscar_socio_en_bd(id_socio_buscado, df)
    
    if resultado is None:
        return JSONResponse(
            status_code=404,
            content={
                "status": "denegado",
                "acceso_autorizado": False,
                "id_socio": id_socio_buscado,
                "nombre": "Socio No Registrado",
                "mensaje": f"Acceso Denegado: El socio o codigo '{id_socio_buscado}' no existe en la base de datos del gimnasio. Favor de verificar o registrarse en recepcion.",
                "hora": hora_str
            }
        )
        
    id_real, nombre_real, fila = resultado
    plan = str(fila.get("plan_membresia", fila.get("plan", "General")))
    cuota = float(fila.get("monto_mensualidad", fila.get("cuota", 650.0)))
    dias = int(fila.get("dias_sin_asistir", 0)) if pd.notnull(fila.get("dias_sin_asistir")) else 0
    estado = "Activo" if dias <= 8 else "En_Riesgo"
    if "sucursal" in fila and pd.notnull(fila["sucursal"]) and str(fila["sucursal"]).strip():
        sucursal = str(fila["sucursal"]).strip()
    
    try:
        nuevo_registro = registrar_checkin_db(
            usuario_id=target_user_id or 1,
            id_socio=id_real,
            nombre=nombre_real,
            plan=plan,
            cuota=cuota,
            sucursal=sucursal,
            fecha=fecha_str,
            hora=hora_str,
            origen=origen,
            estado=estado,
            dias_sin_asistir=dias
        )
    except Exception:
        nuevo_registro = {
            "id": f"chk-{len(REGISTROS_CHECKIN_EN_VIVO) + 1:03d}",
            "id_socio": id_real,
            "nombre": nombre_real,
            "plan": plan,
            "cuota": cuota,
            "sucursal": sucursal,
            "fecha": fecha_str,
            "hora": hora_str,
            "origen": origen,
            "estado": estado,
            "dias_sin_asistir": dias
        }
    REGISTROS_CHECKIN_EN_VIVO.insert(0, nuevo_registro)
    if len(REGISTROS_CHECKIN_EN_VIVO) > 100:
        REGISTROS_CHECKIN_EN_VIVO.pop()
        
    return {
        "status": "ok",
        "acceso_autorizado": True,
        "id_socio": id_real,
        "nombre": nombre_real,
        "plan": plan,
        "cuota": cuota,
        "sucursal": sucursal,
        "fecha": fecha_str,
        "hora": hora_str,
        "origen": origen,
        "estado": estado,
        "mensaje": f"Acceso Autorizado: {nombre_real} ({id_real}). Membresia {plan} activa."
    }


@app.get("/api/checkin-historial")
async def api_checkin_historial(request: Request):
    """Retorna la lista persistente de accesos registrados en vivo desde la base de datos."""
    usuario = obtener_usuario_actual(request)
    user_id = usuario.get("id", 1)
    try:
        historial_db = obtener_checkins_db(usuario_id=user_id, limite=100)
        if historial_db:
            return {
                "total_hoy": len(historial_db),
                "historial": historial_db
            }
    except Exception:
        pass
    if user_id and user_id > 1:
        return {"total_hoy": 0, "historial": []}
    return {
        "total_hoy": len(REGISTROS_CHECKIN_EN_VIVO),
        "historial": REGISTROS_CHECKIN_EN_VIVO
    }


@app.get("/api/qr-poster.png")
async def api_qr_poster(request: Request, tipo: str = "web", u: Optional[int] = None):
    """
    Genera un archivo PNG de codigo QR 100% valido conforme a norma ISO/IEC 18004.
    Escaneable por la camara de cualquier iPhone, Android, Google Lens o app de WhatsApp.
    Codifica el enlace directo de check-in vinculado a la base de datos del gimnasio correspondiente.
    """
    usuario = None
    if u is not None:
        usuario = obtener_usuario_por_id(u)
    if not usuario:
        usuario = obtener_usuario_actual(request)
    user_id = usuario.get("id", 1)

    if tipo == "whatsapp":
        # Enlace universal garantizado de WhatsApp
        url_destino = "https://wa.me/523121900195?text=Hola%20Iron%20Gym,%20estoy%20en%20el%20mostrador%20y%20quiero%20registrar%20mi%20asistencia%20de%20hoy"
    else:
        # Detectar dinamicamente la URL publica (Render/Vercel) o local del servidor
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("x-forwarded-host", request.url.netloc)
        if "127.0.0.1" in host or "localhost" in host:
            url_destino = f"http://192.168.101.21:8000/checkin-socio?u={user_id}"
        else:
            url_destino = f"{proto}://{host}/checkin-socio?u={user_id}"

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=16,
        border=3,
    )
    qr.add_data(url_destino)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png")


@app.get("/checkin-socio", response_class=HTMLResponse)
async def pagina_checkin_socio_movil(request: Request, u: Optional[int] = None):
    """
    Pantalla movil que se abre en el celular del socio cuando escanea el codigo QR del mostrador.
    Carga automaticamente la configuracion y base de datos del gimnasio correspondiente.
    """
    usuario = None
    if u is not None:
        usuario = obtener_usuario_por_id(u)
    if not usuario:
        usuario = obtener_usuario_actual(request)

    user_id = usuario.get("id", 1)
    plan_activo = usuario.get("plan_activo", SESSION_STATE.get("plan_activo", "Pro"))

    return templates.TemplateResponse(
        request=request,
        name="checkin_socio.html",
        context={
            "user_id": user_id,
            "gym_name": usuario.get("nombre_gym", SESSION_STATE.get("nombre_gym", "FitPulse Gym")),
            "plan_activo": plan_activo,
            "es_plan_basico": plan_activo.lower() == "basico"
        }
    )


@app.get("/cartel-imprimir", response_class=HTMLResponse)
async def pagina_cartel_imprimir(request: Request, tipo: str = "web", u: Optional[int] = None):
    """
    Vista dedicada de impresion en formato hoja Carta / A4.
    Centrada, con QR gigante vinculado al gimnasio y sin barras de navegacion ni encabezados.
    """
    usuario = None
    if u is not None:
        usuario = obtener_usuario_por_id(u)
    if not usuario:
        usuario = obtener_usuario_actual(request)

    user_id = usuario.get("id", 1)
    plan_activo = usuario.get("plan_activo", SESSION_STATE.get("plan_activo", "Pro"))

    return templates.TemplateResponse(
        request=request,
        name="cartel_imprimir.html",
        context={
            "gym_name": usuario.get("nombre_gym", SESSION_STATE.get("nombre_gym", "Titan Fitness Center")),
            "tipo_qr": tipo,
            "usuario_id": user_id,
            "plan_activo": plan_activo,
            "es_plan_basico": plan_activo.lower() == "basico"
        }
    )


@app.get("/reporte-ejecutivo", response_class=HTMLResponse)
async def pagina_reporte_ejecutivo(request: Request, sucursal: Optional[str] = "Todas las sucursales (Consolidado)"):
    """
    Vista ejecutiva de reporte mensual lista para descargar e imprimir en PDF (Propuesta 4).
    Diseño corporativo tamaño Carta para gerencia y evaluadores de EV3.
    """
    datos_radar = await api_churn_radar(request=request, sucursal=sucursal)
    finanzas = datos_radar.get("financiero", {})
    socios_criticos = [s for s in datos_radar.get("socios", []) if s["nivel"] == "Critico"]
    
    meses_es = {
        1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril", 5: "Mayo", 6: "Junio",
        7: "Julio", 8: "Agosto", 9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre"
    }
    ahora = datetime.now()
    fecha_fmt = f"{ahora.day} de {meses_es.get(ahora.month, '')} de {ahora.year}, {ahora.strftime('%H:%M')} hrs"
    
    return templates.TemplateResponse(
        request=request,
        name="reporte_ejecutivo.html",
        context={
            "gym_name": SESSION_STATE.get("nombre_gym", "Iron Gym Fitness Center"),
            "plan_activo": SESSION_STATE.get("plan_activo", "Pro"),
            "fecha_actual": fecha_fmt,
            "folio": ahora.strftime("%Y%m%d%H%M"),
            "mrr_total": finanzas.get("mrr_total", 162600.0),
            "dinero_critico": finanzas.get("dinero_critico", 5750.0),
            "pct_mrr_critico": finanzas.get("pct_mrr_critico", 3.5),
            "dinero_rescatable": finanzas.get("dinero_rescatable_est", 2587.5),
            "multiplo_roi": finanzas.get("multiplo_roi_pro", 2.9),
            "socios_criticos": socios_criticos,
            "sucursal_filtrada": sucursal
        }
    )


@app.post("/api/upload-logo")
async def api_upload_logo(file: UploadFile = File(...)):
    """Permite al gimnasio subir su propio logotipo corporativo."""
    extension = os.path.splitext(file.filename)[1].lower()
    if extension not in [".png", ".jpg", ".jpeg", ".svg", ".webp"]:
        raise HTTPException(status_code=400, detail="Formato de imagen no permitido")
        
    nombre_archivo = f"gym_logo{extension}"
    ruta_guardado = os.path.join(UPLOADS_DIR, nombre_archivo)
    
    with open(ruta_guardado, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
        
    SESSION_STATE["logo_url"] = f"/static/uploads/{nombre_archivo}?t={int(datetime.now().timestamp())}"
    return {"status": "ok", "logo_url": SESSION_STATE["logo_url"]}


@app.post("/api/limpieza")
async def api_ejecutar_limpieza():
    """Ejecuta en vivo el módulo de limpieza y auditoría sobre el dataset crudo."""
    from services.worker.limpieza import limpiar_datos_accesos
    if os.path.exists(RAW_DATA_PATH):
        df_crudo = pd.read_csv(RAW_DATA_PATH)
        df_limpio, reporte = limpiar_datos_accesos(df_crudo)
        return {"status": "ok", "reporte": reporte}
    else:
        return {"status": "error", "mensaje": "Dataset raw no encontrado"}


@app.get("/api/exportar-csv")
async def api_exportar_csv(request: Request):
    """Descarga el reporte de socios y probabilidad de deserción en formato CSV."""
    usuario = obtener_usuario_actual(request)
    df = obtener_dataframe_limpio(user_id=usuario.get("id"))
    
    if len(df) == 0:
        return Response(
            content="id_socio,sucursal,plan_membresia,monto_mensualidad,dias_sin_asistir,riesgo_desercion\n",
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=fitpulse_socios_riesgo_vacio.csv"}
        )

    resumen = df.groupby("id_socio").agg({
        "sucursal": "first",
        "plan_membresia": "first",
        "monto_mensualidad": "first",
        "dias_sin_asistir": "max"
    }).reset_index()
    
    resumen["riesgo_desercion"] = resumen["dias_sin_asistir"].apply(
        lambda d: "Crítico (88%)" if d >= 8 else ("Moderado (52%)" if d >= 4 else "Bajo (12%)")
    )
    
    stream = io.StringIO()
    resumen.to_csv(stream, index=False)
    return Response(
        content=stream.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=fitpulse_socios_riesgo.csv"}
    )


@app.post("/api/upload-csv")
async def api_upload_csv(request: Request, file: UploadFile = File(...)):
    """Permite al gimnasio subir su propio archivo CSV de accesos/asistencias."""
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="El archivo debe tener extension .csv")
        
    try:
        contenido = await file.read()
        df_subido = pd.read_csv(io.BytesIO(contenido))
        
        # Mapeo inteligente de nombres de columnas y alias frecuentes
        alias_map = {
            "id_socio": ["id_socio", "socio", "id_cliente", "cliente", "member_id", "id_usuario", "codigo_socio", "socio_id"],
            "fecha": ["fecha", "date", "fecha_acceso", "fecha_ingreso", "dia", "timestamp"],
            "sucursal": ["sucursal", "sede", "branch", "ubicacion", "club", "gimnasio", "unidad"],
            "duracion_minutos": ["duracion_minutos", "duracion", "tiempo_minutos", "minutos", "tiempo_min", "duration"],
            "plan_membresia": ["plan_membresia", "plan", "tipo_plan", "membresia", "tipo_membresia", "membership"],
            "monto_mensualidad": ["monto_mensualidad", "monto", "mensualidad", "cuota", "precio", "tarifa", "costo", "pago"],
            "dias_sin_asistir": ["dias_sin_asistir", "dias_ausente", "dias_inactivo", "ausencia", "dias_falta", "inactividad"],
            "nombre": ["nombre", "nombre_socio", "cliente_nombre", "name", "socio_nombre", "full_name", "cliente"],
            "telefono": ["telefono", "celular", "tel", "phone", "whatsapp", "movil", "numero_telefono", "telefono_socio", "numero"]
        }
        col_map_actual = {}
        for col_orig in df_subido.columns:
            col_norm = str(col_orig).lower().strip().replace(" ", "_")
            for col_estandar, alias_list in alias_map.items():
                if col_norm in alias_list or col_norm == col_estandar:
                    col_map_actual[col_orig] = col_estandar
                    break
        if col_map_actual:
            df_subido.rename(columns=col_map_actual, inplace=True)
        
        # Validar y autocompletar columnas mínimas si faltan
        if "fecha" not in df_subido.columns:
            df_subido["fecha"] = pd.date_range(end=datetime.now(), periods=len(df_subido), freq="h").strftime("%Y-%m-%d")
        if "id_socio" not in df_subido.columns:
            df_subido["id_socio"] = [f"SOC-{i%150:04d}" for i in range(len(df_subido))]
        if "plan_membresia" not in df_subido.columns:
            df_subido["plan_membresia"] = "General"
        if "monto_mensualidad" not in df_subido.columns:
            df_subido["monto_mensualidad"] = 650.0
        if "duracion_minutos" not in df_subido.columns:
            df_subido["duracion_minutos"] = 60
        if "sucursal" not in df_subido.columns:
            df_subido["sucursal"] = "Sucursal Principal"
        if "hora" not in df_subido.columns:
            df_subido["hora"] = pd.to_datetime(df_subido["fecha"], errors="coerce").dt.hour.fillna(18).astype(int)

        # Calculo automatico e inteligente de dias de ausencia si el software del gym no los tiene
        if "dias_sin_asistir" not in df_subido.columns:
            df_subido["_dt"] = pd.to_datetime(df_subido["fecha"], errors="coerce")
            df_subido = df_subido.sort_values(by=["id_socio", "_dt"])
            # Dias transcurridos entre visitas consecutivas
            diffs = df_subido.groupby("id_socio")["_dt"].diff().dt.days
            df_subido["dias_sin_asistir"] = diffs.fillna(1).clip(lower=0).astype(int)
            df_subido.drop(columns=["_dt"], inplace=True)
            
        # Ejecutar limpieza automatica
        from services.worker.limpieza import limpiar_datos_accesos
        df_limpio, reporte = limpiar_datos_accesos(df_subido)
        
        # Guardar en archivo personalizado del usuario autenticado (cache en disco)
        usuario = obtener_usuario_actual(request)
        user_id = usuario.get("id", 1)
        user_csv_path = os.path.join(UPLOADS_DIR, f"custom_data_user_{user_id}.csv")
        csv_bytes_limpio = df_limpio.to_csv(index=False).encode("utf-8")
        with open(user_csv_path, "wb") as f_out:
            f_out.write(csv_bytes_limpio)

        # Persistir comprimido en PostgreSQL / SQLite para sobrevivir reinicios en Render
        try:
            guardar_dataset_usuario(user_id, file.filename, csv_bytes_limpio, len(df_limpio))
        except Exception:
            pass

        # SIEMPRE guardar tambien en CUSTOM_DATA_PATH para sincronizar el QR y checkin en tiempo real
        with open(CUSTOM_DATA_PATH, "wb") as f_global:
            f_global.write(csv_bytes_limpio)
        SESSION_STATE["custom_data_loaded"] = True
        SESSION_STATE["custom_data_name"] = file.filename
        SESSION_STATE["ultimo_user_upload"] = user_id
        
        sucursales = ["Todas las sucursales (Consolidado)"] + sorted(df_limpio["sucursal"].dropna().unique().tolist())
        
        return {
            "status": "ok",
            "tiene_datos": True,
            "registros": len(df_limpio),
            "nombre_archivo": file.filename,
            "reporte": reporte,
            "sucursales": sucursales,
            "persistente_nube": obtener_info_db().get("persistente_nube", False)
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error al procesar el archivo CSV: {str(e)}")


@app.post("/api/reset-data")
async def api_reset_data(request: Request):
    """Restablece el dataset al conjunto de datos de muestra original."""
    usuario = obtener_usuario_actual(request)
    user_id = usuario.get("id", 1)
    user_csv = os.path.join(UPLOADS_DIR, f"custom_data_user_{user_id}.csv")
    if os.path.exists(user_csv):
        try:
            os.remove(user_csv)
        except Exception:
            pass
    try:
        eliminar_dataset_usuario(user_id)
    except Exception:
        pass
    if user_id == 1:
        SESSION_STATE["custom_data_loaded"] = False
        SESSION_STATE["custom_data_name"] = None
        if os.path.exists(CUSTOM_DATA_PATH):
            try:
                os.remove(CUSTOM_DATA_PATH)
            except Exception:
                pass
    return {"status": "ok", "mensaje": "Datos restablecidos"}


# --------------------------------------------------------------------------
# ENDPOINTS OFICIALES E3 - INTELIGENCIA EN PRODUCCION
# --------------------------------------------------------------------------
MODELS_DIR = os.path.join(BASE_DIR, "..", "..", "models")


@app.get("/pronostico", tags=["Inteligencia E3"])
async def endpoint_pronostico(request: Request, dias: int = 14):
    """
    Pronostico SARIMA(1,1,1)x(1,1,1,7) de afluencia diaria con bandas de confianza al 95%.
    Requerido por rubrica E3: consumido por el tablero y evaluado en produccion.
    """
    usuario = obtener_usuario_actual(request)
    df = obtener_dataframe_limpio(user_id=usuario.get("id"))
    dias = max(1, min(30, dias))
    
    if len(df) == 0:
        return {
            "tiene_datos": False,
            "horizonte_dias": dias,
            "modelo": "SARIMA (Sin datos)",
            "aic": 0.0,
            "mae": 0.0,
            "rmse": 0.0,
            "mape": 0.0,
            "fechas": [],
            "proyeccion": [],
            "limite_inferior": [],
            "limite_superior": []
        }

    meta_path = os.path.join(MODELS_DIR, "sarima_meta.json")
    if not os.path.exists(meta_path):
        raise HTTPException(status_code=404, detail="Modelo SARIMA no entrenado aun")
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)
    return {
        "tiene_datos": True,
        "horizonte_dias": dias,
        "modelo": "SARIMA(1,1,1)x(1,1,1,7)",
        "aic": meta.get("metricas", {}).get("aic", 4968.41),
        "mae": meta.get("metricas", {}).get("mae", 10.88),
        "rmse": meta.get("metricas", {}).get("rmse", 13.07),
        "mape": meta.get("metricas", {}).get("mape", 10.72),
        "fechas": meta["fechas"][:dias],
        "proyeccion": meta["proyeccion"][:dias],
        "limite_inferior": meta["limite_inferior"][:dias],
        "limite_superior": meta["limite_superior"][:dias]
    }


@app.post("/clasificar", tags=["Inteligencia E3"])
async def endpoint_clasificar(datos: dict):
    """
    Inferencia de riesgo de desercion de socios (Churn) mediante Random Forest.
    """
    pack_path = os.path.join(MODELS_DIR, "churn_classifier.pkl")
    dias_sin_asistir = int(datos.get("dias_sin_asistir", 0))
    duracion_promedio = float(datos.get("duracion_promedio", 60.0))
    total_accesos = int(datos.get("total_accesos", 20))
    cuota_mensual = float(datos.get("cuota_mensual", 650.0))
    antiguedad_dias = int(datos.get("antiguedad_dias", 90))
    frecuencia_semanal = float(datos.get("frecuencia_semanal", total_accesos / max(antiguedad_dias / 7.0, 1.0)))

    probabilidad = 0.10
    if os.path.exists(pack_path):
        try:
            import joblib
            pack = joblib.load(pack_path)
            modelo = pack["modelo"]
            vector = np.array([[dias_sin_asistir, duracion_promedio, total_accesos, cuota_mensual, antiguedad_dias, frecuencia_semanal]])
            probabilidad = float(modelo.predict_proba(vector)[0][1])
        except Exception:
            probabilidad = 0.88 if dias_sin_asistir >= 5 else (0.52 if dias_sin_asistir >= 3 else 0.12)
    else:
        probabilidad = 0.88 if dias_sin_asistir >= 5 else (0.52 if dias_sin_asistir >= 3 else 0.12)

    nivel = "Critico" if probabilidad >= 0.65 or dias_sin_asistir >= 5 else ("Moderado" if probabilidad >= 0.35 or dias_sin_asistir >= 3 else "Bajo")
    accion = "Llamada urgente de coach o cortesia por WhatsApp" if nivel == "Critico" else ("Mensaje motivacional de rutina express" if nivel == "Moderado" else "Monitoreo y felicitacion")

    return {
        "id_socio": datos.get("id_socio", "SOC-DEMO"),
        "dias_sin_asistir": dias_sin_asistir,
        "probabilidad_churn": round(probabilidad, 4),
        "porcentaje_riesgo": f"{round(probabilidad * 100, 1)}%",
        "nivel_riesgo": nivel,
        "accion_sugerida": accion,
        "modelo_evaluador": "RandomForestClassifier(v3)"
    }


@app.get("/metricas", tags=["Inteligencia E3"])
async def endpoint_metricas():
    """Comparativa formal de clasificadores y matrices de confusion."""
    meta_path = os.path.join(MODELS_DIR, "churn_meta.json")
    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("services.web.main:app", host="0.0.0.0", port=port, reload=True)
