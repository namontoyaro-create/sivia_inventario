"""Aplicación web local de SIVIA."""

from contextlib import asynccontextmanager
import base64
from datetime import datetime
import hmac
import logging
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import time
from uuid import uuid4

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from sivia_inventario.base_datos import RAIZ, inicializar_base_datos
from sivia_inventario.categorias import CATALOGO
from sivia_inventario.preparacion_v2 import (
    GALERIA_PENDIENTES,
    PROPUESTAS_PENDIENTES,
    actualizar_rectangulos_propuesta,
    auditar_imagenes_nuevas,
    generar_galeria_pendiente,
    plan_mejora_dataset,
    propuestas_pendientes,
    rechazar_propuesta,
    registrar_correccion_verificacion,
    registrar_procedencia_imagen,
    registrar_aprobaciones,
)
from sivia_inventario.repositorio_inventario import (MovimientoNoDisponible, actualizar_producto, buscar_productos_global, buscar_productos_voz, confirmar_movimiento, crear_producto, crear_solicitud_movimiento, eliminar_producto, guardar_verificacion, hay_verificaciones_simuladas, listar_alertas, listar_alertas_discrepancia_recurrente_ia, listar_alertas_salida_inusual, listar_categorias, listar_movimientos, listar_presentaciones, listar_productos, listar_productos_por_clase, listar_sesiones_verificacion, obtener_sesion_verificacion, obtener_producto, resumen_dashboard, stock_por_categoria, actividad_dashboard)
from sivia_inventario.asistente_voz_logica import interpretar_instruccion, normalizar
from sivia_inventario.repositorio_inventario import guardar_conteo_voz, cancelar_solicitud_movimiento
from sivia_inventario.voz import ErrorAudio, FORMATOS_AUDIO, transcribir_audio, validar_audio
from sivia_inventario.imagenes import validar_contenido_imagen
from sivia_inventario.seguridad_archivos import resolver_ruta_controlada
from sivia_inventario.postgres import usa_postgres
from sivia_inventario.autenticacion import (
    NOMBRES_ROL, ROLES, autenticar, cambiar_contrasena, crear_primer_administrador,
    crear_usuario, existen_usuarios, listar_solicitudes_cuenta, listar_usuarios,
    obtener_usuario, restablecer_contrasena_con_codigo, solicitar_cuenta,
)

REGISTRO = logging.getLogger(__name__)

PLANTILLAS = RAIZ / "src" / "sivia_inventario" / "plantillas"
ESTATICOS = RAIZ / "src" / "sivia_inventario" / "estaticos"
CARPETA_PRODUCTOS = RAIZ / "datos" / "productos"
CARPETA_EVIDENCIAS = RAIZ / "datos" / "evidencias"
CARPETA_IMAGENES = RAIZ / "datos" / "imagenes"
EXTENSIONES_IMAGEN = {".jpg", ".jpeg", ".png", ".webp"}
MAXIMO_IMAGEN_BYTES = 5 * 1024 * 1024
MAXIMO_RECTANGULOS_POR_PROPUESTA = 100
MAXIMO_INTENTOS_LOGIN = 5
VENTANA_INTENTOS_LOGIN_SEGUNDOS = 15 * 60
INTENTOS_LOGIN: dict[str, list[float]] = {}
RUTA_SECRETO_SESION_LOCAL = RAIZ / "datos" / ".sivia_sesion_secreta"
DURACION_SESION_LOCAL_SEGUNDOS = 8 * 60 * 60
DURACION_CSRF_LOGIN_SEGUNDOS = 15 * 60
DURACION_REVISION_PENDIENTE_SEGUNDOS = 15 * 60
# Estado efímero de una evidencia recién analizada. Las rutas internas nunca
# salen de este diccionario: el navegador solo recibe un identificador firmado.
REVISIONES_PENDIENTES: dict[str, dict[str, object]] = {}


def preparar_directorios_web(raiz: Path | None = None) -> tuple[Path, ...]:
    """Crea solo directorios operativos vacíos requeridos por los montajes.

    Las galerías, evidencias y fotos subidas son datos generados localmente e
    ignorados por Git. En un despliegue limpio deben existir antes de crear
    StaticFiles. No crea plantillas ni estáticos fuente: su ausencia sigue
    siendo un error de empaquetado que debe hacerse visible.
    """
    base = Path(raiz or RAIZ)
    rutas = (
        base / "datos" / "productos",
        base / "datos" / "evidencias",
        base / "datos" / "imagenes",
        base / "resultados" / "revision_anotaciones_pendientes",
    )
    for ruta in rutas:
        ruta.mkdir(parents=True, exist_ok=True)
    return rutas


preparar_directorios_web()


def contexto_voz(request: Request, **extra):
    # El historial disponible incluye movimientos de todos los orígenes.
    recientes = listar_movimientos()[:3]
    return plantillas.TemplateResponse(
        request,
        "asistente_voz.html",
        {"pagina": "voz", "movimientos_recientes_voz": recientes, **extra},
    )


def nombre_para_cantidad(producto, cantidad: int) -> str:
    nombre = producto.producto.lower()
    presentacion = producto.presentacion.lower()
    if presentacion in {"bolsa", "caja"}:
        envase = presentacion if cantidad == 1 else presentacion + "s"
        return f"{envase} de {nombre}"
    return nombre if cantidad == 1 or nombre.endswith("s") else f"{nombre}s"


@asynccontextmanager
async def ciclo_vida(app: FastAPI):
    inicializar_base_datos()
    yield


app = FastAPI(title="SIVIA", lifespan=ciclo_vida)
app.mount("/static", StaticFiles(directory=ESTATICOS), name="static")
app.mount("/productos", StaticFiles(directory=CARPETA_PRODUCTOS), name="productos")
app.mount("/evidencias", StaticFiles(directory=CARPETA_EVIDENCIAS), name="evidencias")
app.mount("/revision-pendiente", StaticFiles(directory=GALERIA_PENDIENTES), name="revision-pendiente")
app.mount("/imagenes", StaticFiles(directory=CARPETA_IMAGENES), name="imagenes")

def contexto_global(request: Request) -> dict:
    usuario = request.session.get("usuario")
    if not usuario and os.getenv("SIVIA_SIN_AUTENTICACION") == "1":
        usuario = {"usuario": "pruebas", "nombre": "Modo de pruebas", "rol": "administrador", "rol_nombre": "Administrador"}
    rol = usuario.get("rol") if usuario else None
    token_csrf = request.session.get("csrf_token")
    if not isinstance(token_csrf, str) or len(token_csrf) < 32:
        token_csrf = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token_csrf
    return {
        "usuario_actual": usuario,
        "puede_administrar": rol == "administrador",
        "puede_operar": rol in {"administrador", "operador"},
        "es_auditor": rol == "auditor",
        "csrf_token": token_csrf,
    }


plantillas = Jinja2Templates(directory=PLANTILLAS, context_processors=[contexto_global])

RUTAS_PUBLICAS = {"/", "/bienvenida", "/login", "/configurar-acceso", "/cerrar-sesion", "/recuperar-contrasena", "/recuperar-acceso", "/solicitar-cuenta"}
# Hojas de estilo y JavaScript son públicos para mostrar el inicio; las fotos,
# evidencias y anotaciones requieren una sesión válida.
PREFIJOS_ESTATICOS = ("/static/",)


def respuesta_sin_permiso(request: Request, mensaje: str, estado: int = 403):
    if request.url.path.startswith("/asistente-voz/transcribir"):
        return JSONResponse({"ok": False, "error": mensaje}, status_code=estado)
    return plantillas.TemplateResponse(request, "acceso_denegado.html", {"pagina": "", "mensaje": mensaje}, status_code=estado)


@app.middleware("http")
async def proteger_aplicacion(request: Request, call_next):
    ruta = request.url.path
    if os.getenv("SIVIA_SIN_AUTENTICACION") == "1" or ruta in RUTAS_PUBLICAS or ruta.startswith(PREFIJOS_ESTATICOS):
        return await call_next(request)
    if not existen_usuarios():
        return RedirectResponse("/login", status_code=303)
    datos = request.session.get("usuario")
    usuario = obtener_usuario(str(datos.get("usuario", ""))) if isinstance(datos, dict) else None
    if not usuario or not usuario.activo:
        request.session.clear()
        if ruta.startswith("/asistente-voz/transcribir"):
            return JSONResponse({"ok": False, "error": "Tu sesión terminó. Inicia sesión nuevamente."}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    request.session["usuario"] = usuario.contexto()
    rol = usuario.rol
    solo_administrador = ruta.startswith(("/usuarios", "/entrenamiento-ia", "/verificar/tecnico"))
    escritura_inventario = ruta.startswith("/inventario/") and request.method != "GET"
    confirmar_movimiento = ruta in {"/asistente-voz/confirmar", "/asistente-voz/cancelar-movimiento"}
    if rol != "administrador" and (solo_administrador or escritura_inventario or confirmar_movimiento):
        return respuesta_sin_permiso(request, "Tu perfil no tiene permiso para realizar esta acción.")
    if rol == "auditor" and request.method != "GET":
        return respuesta_sin_permiso(request, "El perfil de auditoría solo permite consultar información.")
    return await call_next(request)


# Se agrega después del middleware de permisos para que la sesión esté creada
# antes de consultar request.session en cada solicitud.
def _leer_o_crear_secreto_local(ruta: Path = RUTA_SECRETO_SESION_LOCAL) -> str:
    """Conserva la firma de sesiones locales entre reinicios de Uvicorn.

    No se usa en producción. El archivo es local, se excluye de Git y se crea
    de forma exclusiva para no sobrescribir una clave ya utilizada por un
    navegador con una sesión activa.
    """
    try:
        secreto = ruta.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        generado = secrets.token_urlsafe(48)
        try:
            with ruta.open("x", encoding="utf-8") as archivo:
                archivo.write(generado)
            try:
                ruta.chmod(0o600)
            except OSError:
                # Windows puede no aplicar permisos POSIX; el archivo queda
                # dentro del directorio local de datos, fuera de Git.
                pass
            secreto = generado
        except FileExistsError:
            secreto = ruta.read_text(encoding="utf-8").strip()
    if not 32 <= len(secreto) <= 256:
        raise RuntimeError("El secreto local de sesión no es válido.")
    return secreto


def secreto_sesion() -> str:
    """Obtiene una clave estable para firmar cookies de sesión."""
    secreto = os.getenv("SIVIA_SESION_SECRETA")
    if secreto:
        if len(secreto) < 32:
            raise RuntimeError("SIVIA_SESION_SECRETA debe tener al menos 32 caracteres.")
        return secreto
    if os.getenv("SIVIA_ENTORNO", "local").lower() == "produccion":
        raise RuntimeError("Configura SIVIA_SESION_SECRETA antes de iniciar SIVIA en producción.")
    return _leer_o_crear_secreto_local()


def configuracion_cookies_sesion() -> dict[str, int | bool | str]:
    """Configura cookies seguras sin romper HTTP durante una demostración local."""
    produccion = os.getenv("SIVIA_ENTORNO", "local").lower() == "produccion"
    try:
        duracion = int(os.getenv("SIVIA_DURACION_SESION_SEGUNDOS", str(DURACION_SESION_LOCAL_SEGUNDOS)))
    except ValueError as error:
        raise RuntimeError("SIVIA_DURACION_SESION_SEGUNDOS debe ser un entero positivo.") from error
    if not 300 <= duracion <= 7 * 24 * 60 * 60:
        raise RuntimeError("La duración de sesión debe estar entre 300 segundos y 7 días.")
    return {
        "session_cookie": "sivia_sesion",
        "same_site": "lax",
        "https_only": produccion and os.getenv("SIVIA_HTTPS_ONLY", "1") == "1",
        "max_age": duracion,
    }


SECRETO_SESION = secreto_sesion()
SERIALIZADOR_CSRF_LOGIN = URLSafeTimedSerializer(SECRETO_SESION, salt="sivia-login-csrf-v1")
SERIALIZADOR_REVISION_PENDIENTE = URLSafeTimedSerializer(
    SECRETO_SESION,
    salt="sivia-revision-pendiente-v1",
)


def _identidad_revision(request: Request) -> str | None:
    """Obtiene la identidad de la sesión sin exponer datos en el formulario."""
    usuario = request.session.get("usuario")
    if not isinstance(usuario, dict):
        return None
    identificador = usuario.get("usuario")
    return str(identificador) if identificador else None


def _limpiar_revisiones_pendientes() -> None:
    limite = time.monotonic() - DURACION_REVISION_PENDIENTE_SEGUNDOS
    expiradas = [
        identificador
        for identificador, revision in REVISIONES_PENDIENTES.items()
        if not isinstance(revision.get("creada_en"), float) or revision["creada_en"] < limite
    ]
    for identificador in expiradas:
        REVISIONES_PENDIENTES.pop(identificador, None)


def crear_revision_pendiente(
    evidencia_ruta: str,
    resultado_ruta: str,
    detector: str,
    procedencia: str,
    propietario: str | None = None,
) -> str:
    """Guarda rutas internas temporalmente y devuelve un token sin rutas."""
    _limpiar_revisiones_pendientes()
    identificador = uuid4().hex
    REVISIONES_PENDIENTES[identificador] = {
        "evidencia_ruta": evidencia_ruta,
        "resultado_ruta": resultado_ruta,
        "detector": detector,
        "procedencia": procedencia,
        "propietario": propietario,
        "creada_en": time.monotonic(),
    }
    return SERIALIZADOR_REVISION_PENDIENTE.dumps(
        {"proposito": "revision_verificacion", "id": identificador}
    )


def obtener_revision_pendiente(request: Request, token: str) -> tuple[str, dict[str, object]] | None:
    """Verifica el token y devuelve solo la revisión pendiente de su propietario."""
    try:
        contenido = SERIALIZADOR_REVISION_PENDIENTE.loads(
            token,
            max_age=DURACION_REVISION_PENDIENTE_SEGUNDOS,
        )
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(contenido, dict) or contenido.get("proposito") != "revision_verificacion":
        return None
    identificador = contenido.get("id")
    if not isinstance(identificador, str):
        return None
    _limpiar_revisiones_pendientes()
    revision = REVISIONES_PENDIENTES.get(identificador)
    if revision is None:
        return None
    propietario = revision.get("propietario")
    if propietario is not None and not hmac.compare_digest(str(propietario), _identidad_revision(request) or ""):
        return None
    return identificador, revision

app.add_middleware(
    SessionMiddleware,
    secret_key=SECRETO_SESION,
    **configuracion_cookies_sesion(),
)


def csrf_valido(request: Request, recibido: str) -> bool:
    """Verifica el token de un formulario sin revelar el valor de sesión."""
    esperado = request.session.get("csrf_token")
    return (
        isinstance(esperado, str)
        and isinstance(recibido, str)
        and hmac.compare_digest(esperado, recibido)
    )


def crear_token_csrf_login() -> str:
    """Crea un token CSRF temporal para el formulario público de acceso.

    El inicio de sesión se presenta antes de que exista una sesión autenticada.
    El token firmado conserva la protección CSRF incluso si una cookie anónima
    todavía no ha sido devuelta por un navegador o dispositivo móvil.
    """
    return SERIALIZADOR_CSRF_LOGIN.dumps({"proposito": "inicio_sesion", "nonce": secrets.token_urlsafe(16)})


def csrf_login_valido(request: Request, recibido: str) -> bool:
    """Valida CSRF de login por sesión o por token firmado de corta duración."""
    if csrf_valido(request, recibido):
        return True
    try:
        contenido = SERIALIZADOR_CSRF_LOGIN.loads(recibido, max_age=DURACION_CSRF_LOGIN_SEGUNDOS)
    except (BadSignature, SignatureExpired):
        return False
    return isinstance(contenido, dict) and contenido.get("proposito") == "inicio_sesion"


def respuesta_csrf_invalido(request: Request, plantilla: str, contexto: dict | None = None):
    datos = {"pagina": "", "error": "La sesión del formulario venció. Actualiza la página e inténtalo nuevamente."}
    if plantilla == "login.html":
        # El formulario que se re-renderiza debe quedar listo para un nuevo
        # intento sin forzar al usuario a recargar la página.
        datos["csrf_login_token"] = crear_token_csrf_login()
    if contexto:
        datos.update(contexto)
    respuesta = plantillas.TemplateResponse(request, plantilla, datos, status_code=403)
    if plantilla == "login.html":
        respuesta.headers["Cache-Control"] = "no-store, max-age=0"
    return respuesta


def respuesta_login(request: Request, contexto: dict, estado: int = 200):
    """Renderiza el acceso sin permitir que el navegador reutilice un formulario viejo."""
    respuesta = plantillas.TemplateResponse(request, "login.html", contexto, status_code=estado)
    respuesta.headers["Cache-Control"] = "no-store, max-age=0"
    return respuesta


def clave_intento_login(request: Request, usuario: str) -> str:
    host = request.client.host if request.client else "desconocido"
    return f"{host}:{usuario.strip().lower()[:80]}"


def limite_intentos_superado(clave: str) -> bool:
    ahora = time.monotonic()
    intentos = [instante for instante in INTENTOS_LOGIN.get(clave, []) if ahora - instante < VENTANA_INTENTOS_LOGIN_SEGUNDOS]
    if intentos:
        INTENTOS_LOGIN[clave] = intentos
    else:
        INTENTOS_LOGIN.pop(clave, None)
    return len(intentos) >= MAXIMO_INTENTOS_LOGIN


def registrar_intento_fallido(clave: str) -> None:
    INTENTOS_LOGIN.setdefault(clave, []).append(time.monotonic())


def url_imagen(ruta: str | None) -> str | None:
    """Convierte rutas locales permitidas en URL servida por FastAPI."""
    if not ruta:
        return None
    if ruta.startswith("data:image/"):
        # Solo imágenes generadas por el servidor; nunca interpretar como HTML.
        cabecera, separador, datos = ruta.partition(",")
        if separador and cabecera in {"data:image/jpeg;base64", "data:image/png;base64", "data:image/webp;base64"} and len(datos) <= 7_000_000:
            try:
                base64.b64decode(datos, validate=True)
                return ruta
            except ValueError:
                return None
        return None
    for directorio, prefijo in (("datos/productos", "/productos"), ("datos/imagenes", "/imagenes")):
        try:
            archivo = resolver_ruta_controlada(
                str(ruta).replace("\\", "/"),
                RAIZ,
                directorio,
                extensiones=EXTENSIONES_IMAGEN,
            )
        except (OSError, ValueError):
            continue
        if not archivo.is_file():
            return None
        raiz_autorizada = (RAIZ / directorio).resolve()
        try:
            relativo = archivo.relative_to(raiz_autorizada).as_posix()
        except ValueError:
            return None
        return f"{prefijo}/{relativo}"
    return None


def producto_contexto(producto):
    return {**producto.__dict__, "imagen_url": url_imagen(producto.imagen_ruta)}


async def guardar_imagen(archivo: UploadFile | None) -> str | None:
    if archivo is None or not archivo.filename:
        return None
    extension = Path(archivo.filename).suffix.lower()
    if extension not in EXTENSIONES_IMAGEN:
        raise ValueError("La fotografía debe ser JPG, JPEG, PNG o WEBP.")
    contenido = await archivo.read()
    if not contenido:
        raise ValueError("La fotografía seleccionada está vacía.")
    if len(contenido) > MAXIMO_IMAGEN_BYTES:
        raise ValueError("La fotografía no puede superar 5 MB.")
    validar_contenido_imagen(contenido)
    if usa_postgres():
        if contenido.startswith(b"\xff\xd8\xff"):
            tipo = "jpeg"
        elif contenido.startswith(b"\x89PNG\r\n\x1a\n"):
            tipo = "png"
        elif contenido.startswith(b"RIFF") and contenido[8:12] == b"WEBP":
            tipo = "webp"
        else:
            raise ValueError("La fotografía debe ser JPG, PNG o WEBP.")
        return f"data:image/{tipo};base64," + base64.b64encode(contenido).decode("ascii")
    nombre = f"{uuid4().hex}{extension}"
    (CARPETA_PRODUCTOS / nombre).write_bytes(contenido)
    return f"datos/productos/{nombre}"


async def guardar_evidencia(archivo: UploadFile | None) -> tuple[str, str]:
    if archivo is None or not archivo.filename:
        raise ValueError("Selecciona o captura una imagen para verificar.")
    extension = Path(archivo.filename).suffix.lower() or ".jpg"
    if extension not in EXTENSIONES_IMAGEN:
        raise ValueError("La evidencia debe ser JPG, JPEG, PNG o WEBP.")
    contenido = await archivo.read()
    if not contenido or len(contenido) > MAXIMO_IMAGEN_BYTES:
        raise ValueError("La evidencia está vacía o supera 5 MB.")
    validar_contenido_imagen(contenido)
    nombre = f"{uuid4().hex}{extension}"
    (CARPETA_EVIDENCIAS / nombre).write_bytes(contenido)
    return f"datos/evidencias/{nombre}", f"/evidencias/{nombre}"


def detectores_contexto() -> list[dict]:
    from sivia_inventario.deteccion import detectores_disponibles
    return [
        {"id": identificador, **datos, "disponible": datos["ruta"].is_file()}
        for identificador, datos in detectores_disponibles().items()
    ]


def detector_activo_contexto() -> dict:
    from sivia_inventario.deteccion import detector_activo
    identificador, datos = detector_activo()
    return {"id": identificador, **datos}


def contexto_detector_no_disponible() -> dict:
    """Contexto seguro cuando el despliegue no incluye pesos YOLO."""
    return {
        "pagina": "verificar",
        "modelo_activo": {
            "id": "no_disponible",
            "nombre": "Detector no disponible",
            "experimental": True,
            "disponible": False,
        },
        "detector_disponible": False,
        "error": (
            "El detector YOLO no está disponible en este servidor. La página "
            "puede consultarse, pero no se analizarán imágenes hasta instalar "
            "los pesos del modelo y sus dependencias."
        ),
    }


def guardar_resultado_anotado(ruta_resultado: str | Path) -> tuple[str, str]:
    """Conserva una copia de las cajas YOLO junto a la evidencia original."""
    nombre = f"resultado_{uuid4().hex}.jpg"
    destino = CARPETA_EVIDENCIAS / nombre
    shutil.copy2(Path(ruta_resultado), destino)
    return f"datos/evidencias/{nombre}", f"/evidencias/{nombre}"


def crear_audio_temporal(contenido: bytes, extension: str) -> Path:
    """Escribe audio temporal fuera del ciclo asíncrono de la solicitud."""
    with tempfile.NamedTemporaryFile(suffix=extension, delete=False) as temporal:
        temporal.write(contenido)
        return Path(temporal.name)


def eliminar_audio_temporal(ruta: Path) -> None:
    """Elimina evidencia temporal incluso después de un error de transcripción."""
    ruta.unlink(missing_ok=True)


@app.get("/configurar-acceso", response_class=HTMLResponse)
def configurar_acceso(request: Request):
    if existen_usuarios():
        return RedirectResponse("/login", status_code=303)
    return plantillas.TemplateResponse(
        request,
        "configurar_acceso.html",
        {"pagina": "", "valores": {}, "bootstrap_configurado": bool(os.getenv("SIVIA_BOOTSTRAP_TOKEN"))},
    )


@app.post("/configurar-acceso", response_class=HTMLResponse)
def guardar_configuracion_acceso(
    request: Request,
    usuario: str = Form(""),
    nombre: str = Form(""),
    contrasena: str = Form(""),
    confirmar_contrasena: str = Form(""),
    codigo_configuracion: str = Form(""),
    csrf_token: str = Form(""),
):
    if existen_usuarios():
        return RedirectResponse("/login", status_code=303)
    valores = {"usuario": usuario, "nombre": nombre}
    if not csrf_valido(request, csrf_token):
        return respuesta_csrf_invalido(request, "configurar_acceso.html", {"valores": valores})
    token_bootstrap = os.getenv("SIVIA_BOOTSTRAP_TOKEN", "")
    if not token_bootstrap or not hmac.compare_digest(token_bootstrap, codigo_configuracion):
        return plantillas.TemplateResponse(
            request, "configurar_acceso.html",
            {"pagina": "", "error": "El código de configuración no es válido.", "valores": valores, "bootstrap_configurado": bool(token_bootstrap)},
            status_code=403,
        )
    if contrasena != confirmar_contrasena:
        return plantillas.TemplateResponse(request, "configurar_acceso.html", {"pagina": "", "error": "Las contraseñas no coinciden.", "valores": valores, "bootstrap_configurado": True}, status_code=400)
    try:
        primer_usuario = crear_primer_administrador(usuario, nombre, contrasena)
    except ValueError as error:
        return plantillas.TemplateResponse(request, "configurar_acceso.html", {"pagina": "", "error": str(error), "valores": valores, "bootstrap_configurado": True}, status_code=400)
    request.session["usuario"] = primer_usuario.contexto()
    return RedirectResponse("/panel", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login(request: Request):
    return respuesta_login(request, {
        "pagina": "", "configuracion_pendiente": not existen_usuarios(),
        "csrf_login_token": crear_token_csrf_login(),
    })


@app.post("/login", response_class=HTMLResponse)
def iniciar_sesion(request: Request, usuario: str = Form(""), contrasena: str = Form(""), csrf_token: str = Form("")):
    contexto = {
        "pagina": "", "usuario_ingresado": usuario,
        "configuracion_pendiente": not existen_usuarios(),
        # Cualquier pantalla de error conserva un formulario listo para el
        # siguiente intento, sin token vacío ni necesidad de recargar.
        "csrf_login_token": crear_token_csrf_login(),
    }
    if not csrf_login_valido(request, csrf_token):
        return respuesta_csrf_invalido(request, "login.html", contexto)
    if not existen_usuarios():
        contexto["error"] = "Aún no hay una cuenta activa. Una persona autorizada debe completar la configuración inicial."
        return respuesta_login(request, contexto, 403)
    clave = clave_intento_login(request, usuario)
    if limite_intentos_superado(clave):
        contexto["error"] = "Demasiados intentos. Espera unos minutos antes de volver a intentarlo."
        return respuesta_login(request, contexto, 429)
    cuenta = autenticar(usuario, contrasena)
    if not cuenta:
        registrar_intento_fallido(clave)
        contexto["error"] = "Usuario o contraseña incorrectos."
        return respuesta_login(request, contexto, 401)
    INTENTOS_LOGIN.pop(clave, None)
    request.session.clear()
    request.session["usuario"] = cuenta.contexto()
    return RedirectResponse("/panel", status_code=303)


@app.get("/recuperar-acceso", response_class=HTMLResponse)
def recuperar_acceso(request: Request):
    return plantillas.TemplateResponse(request, "recuperar_acceso.html", {"pagina": ""})


@app.get("/recuperar-contrasena")
def redirigir_recuperacion_anterior():
    """Mantiene enlaces existentes, pero usa la pantalla de acceso unificada."""
    return RedirectResponse("/recuperar-acceso", status_code=303)


@app.post("/recuperar-acceso", response_class=HTMLResponse)
@app.post("/recuperar-contrasena", response_class=HTMLResponse)
def guardar_contrasena_recuperada(
    request: Request,
    codigo_recuperacion: str = Form(""),
    nueva_contrasena: str = Form(""),
    confirmar_contrasena: str = Form(""),
    csrf_token: str = Form(""),
):
    if not csrf_valido(request, csrf_token):
        return respuesta_csrf_invalido(request, "recuperar_acceso.html")
    if nueva_contrasena != confirmar_contrasena:
        return plantillas.TemplateResponse(
            request, "recuperar_acceso.html",
            {"pagina": "", "error": "Las contraseñas nuevas no coinciden."},
            status_code=400,
        )
    try:
        restablecer_contrasena_con_codigo(codigo_recuperacion, nueva_contrasena)
    except ValueError as error:
        REGISTRO.warning("Restablecimiento de contraseña rechazado para un usuario local: %s", error)
        return plantillas.TemplateResponse(
            request, "recuperar_acceso.html",
            {"pagina": "", "error": str(error)}, status_code=400,
        )
    request.session.clear()
    return plantillas.TemplateResponse(
        request, "recuperar_acceso.html",
        {"pagina": "", "mensaje": "Contraseña restablecida. Ya puedes iniciar sesión con tu nueva contraseña."},
    )


@app.post("/cerrar-sesion")
def cerrar_sesion(request: Request):
    # Cerrar la propia sesión es una operación idempotente y no cambia datos.
    # Mantenerla sin token evita que una sesión expirada bloquee el cierre.
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/solicitar-cuenta", response_class=HTMLResponse)
def mostrar_solicitud_cuenta(request: Request):
    return plantillas.TemplateResponse(request, "solicitar_cuenta.html", {"pagina": "", "valores": {}})


@app.post("/solicitar-cuenta", response_class=HTMLResponse)
def guardar_solicitud_cuenta(
    request: Request,
    usuario: str = Form(""),
    nombre: str = Form(""),
    motivo: str = Form(""),
    csrf_token: str = Form(""),
):
    valores = {"usuario": usuario, "nombre": nombre, "motivo": motivo}
    if not csrf_valido(request, csrf_token):
        return respuesta_csrf_invalido(request, "solicitar_cuenta.html", {"valores": valores})
    try:
        solicitar_cuenta(usuario, nombre, motivo)
    except ValueError as error:
        return plantillas.TemplateResponse(request, "solicitar_cuenta.html", {"pagina": "", "error": str(error), "valores": valores}, status_code=400)
    return plantillas.TemplateResponse(request, "solicitar_cuenta.html", {"pagina": "", "mensaje": "Solicitud registrada. Un administrador debe autorizar y crear tu cuenta.", "valores": {}})


@app.get("/usuarios", response_class=HTMLResponse)
def usuarios(request: Request):
    return plantillas.TemplateResponse(request, "usuarios.html", contexto_usuarios())


def contexto_usuarios(**extra) -> dict:
    return {
        "pagina": "usuarios",
        "usuarios": [item.contexto() | {"activo": item.activo} for item in listar_usuarios()],
        "solicitudes_pendientes": listar_solicitudes_cuenta(),
        "roles": ROLES,
        "nombres_rol": NOMBRES_ROL,
        "valores": {},
        **extra,
    }


@app.post("/usuarios", response_class=HTMLResponse)
def guardar_usuario(request: Request, usuario: str = Form(""), nombre: str = Form(""), rol: str = Form(""), contrasena: str = Form(""), confirmar_contrasena: str = Form(""), csrf_token: str = Form("")):
    valores = {"usuario": usuario, "nombre": nombre, "rol": rol}
    if not csrf_valido(request, csrf_token):
        return respuesta_csrf_invalido(request, "usuarios.html", contexto_usuarios(valores=valores))
    if contrasena != confirmar_contrasena:
        return plantillas.TemplateResponse(request, "usuarios.html", contexto_usuarios(error="Las contraseñas no coinciden.", valores=valores), status_code=400)
    try:
        crear_usuario(usuario, nombre, rol, contrasena)
    except ValueError as error:
        return plantillas.TemplateResponse(request, "usuarios.html", contexto_usuarios(error=str(error), valores=valores), status_code=400)
    return RedirectResponse("/usuarios?mensaje=creado", status_code=303)


@app.get("/mi-cuenta", response_class=HTMLResponse)
def mi_cuenta(request: Request):
    return plantillas.TemplateResponse(request, "mi_cuenta.html", {"pagina": ""})


@app.post("/mi-cuenta", response_class=HTMLResponse)
def actualizar_mi_contrasena(request: Request, contrasena_actual: str = Form(""), nueva_contrasena: str = Form(""), confirmar_contrasena: str = Form(""), csrf_token: str = Form("")):
    if not csrf_valido(request, csrf_token):
        return respuesta_csrf_invalido(request, "mi_cuenta.html")
    if nueva_contrasena != confirmar_contrasena:
        return plantillas.TemplateResponse(request, "mi_cuenta.html", {"pagina": "", "error": "Las contraseñas nuevas no coinciden."}, status_code=400)
    datos = request.session.get("usuario") or {}
    try:
        cambiar_contrasena(str(datos.get("usuario", "")), contrasena_actual, nueva_contrasena)
    except ValueError as error:
        return plantillas.TemplateResponse(request, "mi_cuenta.html", {"pagina": "", "error": str(error)}, status_code=400)
    return plantillas.TemplateResponse(request, "mi_cuenta.html", {"pagina": "", "mensaje": "La contraseña se actualizó correctamente."})


@app.get("/panel", response_class=HTMLResponse)
def inicio(request: Request):
    productos = listar_productos()
    resumen = resumen_dashboard()
    resumen["stock_bajo"] = sum(p.stock_registrado <= p.stock_minimo for p in productos)
    resumen["agotados"] = sum(p.stock_registrado == 0 for p in productos)
    categorias_stock = stock_por_categoria()
    actividad = actividad_dashboard()
    total_stock = resumen["stock_registrado"]
    colores = ("#2387f4", "#18b979", "#ffbd27", "#fb6969", "#9a71e8", "#41bbd0")
    acumulado = 0.0
    segmentos = []
    for indice, fila in enumerate(categorias_stock):
        porcentaje = (float(fila["cantidad"]) * 100 / total_stock) if total_stock else 0
        inicio = acumulado
        acumulado += porcentaje
        fila["porcentaje"] = porcentaje
        fila["color"] = colores[indice % len(colores)]
        segmentos.append(f"{fila['color']} {inicio:.2f}% {acumulado:.2f}%")
    donut = ", ".join(segmentos) if segmentos else "#e8eff8 0 100%"
    for grupo in (actividad["recientes"], actividad["mayores"], actividad["alertas_stock"]):
        for fila in grupo:
            fila["imagen_url"] = url_imagen(fila.get("imagen_ruta"))
    maximo_movimiento = max((max(f["entradas"], f["salidas"]) for f in actividad["por_fecha"]), default=0)
    return plantillas.TemplateResponse(request, "inicio.html", {
        "pagina": "inicio", "resumen": resumen, "categorias_stock": categorias_stock,
        "movimientos_fecha": actividad["por_fecha"], "movimientos_recientes": actividad["recientes"],
        "productos_mayor_movimiento": actividad["mayores"], "alertas_stock": actividad["alertas_stock"],
        "maximo_movimiento": maximo_movimiento, "donut": donut,
        "verificaciones_simuladas": hay_verificaciones_simuladas(),
    })


@app.get("/buscar", response_class=HTMLResponse)
def busqueda_global(request: Request, q: str = ""):
    consulta = q.strip()[:100]
    resultados = [producto_contexto(producto) for producto in buscar_productos_global(consulta)]
    return plantillas.TemplateResponse(request, "busqueda_global.html", {
        "pagina": "", "consulta": consulta, "resultados": resultados,
    })


@app.get("/inventario", response_class=HTMLResponse)
def inventario(request: Request, mensaje: str | None = None):
    productos = [producto_contexto(p) for p in listar_productos()]
    return plantillas.TemplateResponse(request, "inventario.html", {"pagina": "inventario", "productos": productos, "total_stock": sum(p["stock_registrado"] for p in productos), "categorias": len(listar_categorias()), "stock_bajo": sum(p["stock_registrado"] <= p["stock_minimo"] for p in productos), "categorias_lista": listar_categorias(), "presentaciones_lista": listar_presentaciones(), "mensaje": mensaje})


def formulario(request, titulo, accion, valores=None, error=None, bloqueado=False):
    valores = valores or {}
    valores.setdefault("imagen_url", url_imagen(valores.get("imagen_ruta")))
    return plantillas.TemplateResponse(request, "producto_formulario.html", {"pagina": "inventario", "titulo_formulario": titulo, "accion": accion, "valores": valores, "error": error, "bloqueado": bloqueado, "clases_ia": [p.clase_ia for p in CATALOGO]}, status_code=400 if error else 200)


@app.get("/inventario/nuevo")
def nuevo(request: Request):
    return formulario(request, "Nuevo producto", "/inventario/nuevo")


@app.get("/inventario/buscar-codigo-barras")
def buscar_codigo_barras(codigo: str = ""):
    if not codigo.isascii() or not codigo.isdigit() or not 8 <= len(codigo) <= 14:
        return JSONResponse({"error": "Introduce un código de barras de 8 a 14 dígitos."}, status_code=400)
    producto = next((p for p in listar_productos() if p.codigo_barras == codigo), None)
    if not producto:
        return JSONResponse({"encontrado": False})
    return JSONResponse({"encontrado": True, "producto": {
        "id": producto.id, "nombre": producto.producto, "categoria": producto.familia,
        "presentacion": producto.presentacion, "proveedor": producto.proveedor,
        "precio_compra": producto.precio_compra, "precio_venta": producto.precio_venta,
    }})


@app.post("/inventario/nuevo")
async def guardar_nuevo(request: Request, codigo: str = Form(), producto: str = Form(), categoria: str = Form(), categoria_ia: str = Form(), presentacion: str = Form(), stock_registrado: str = Form(), descripcion: str = Form(""), fotografia: UploadFile | None = File(None), sku: str = Form(""), marca: str = Form(""), modelo: str = Form(""), tamano: str = Form(""), codigo_producto: str = Form(""), codigo_barras: str = Form(""), proveedor: str = Form(""), precio_compra: str = Form("0"), precio_venta: str = Form("0"), stock_minimo: str = Form("0"), unidad_medida: str = Form("unidad"), estado_producto: str = Form("activo")):
    valores = {"codigo": codigo, "producto": producto, "categoria": categoria, "categoria_ia": categoria_ia,
               "presentacion": presentacion, "stock_registrado": stock_registrado, "descripcion": descripcion,
               "sku": sku, "marca": marca, "modelo": modelo, "tamano": tamano,
               "codigo_producto": codigo_producto, "codigo_barras": codigo_barras, "proveedor": proveedor,
               "precio_compra": precio_compra, "precio_venta": precio_venta, "stock_minimo": stock_minimo,
               "unidad_medida": unidad_medida, "estado_producto": estado_producto}
    try:
        imagen_ruta = await guardar_imagen(fotografia)
        crear_producto(codigo, producto, categoria, categoria_ia, presentacion, int(stock_registrado),
                       descripcion=descripcion, imagen_ruta=imagen_ruta, sku=sku, marca=marca, modelo=modelo,
                       tamano=tamano, codigo_producto=codigo_producto, codigo_barras=codigo_barras,
                       proveedor=proveedor, precio_compra=float(precio_compra), precio_venta=float(precio_venta),
                       stock_minimo=int(stock_minimo), unidad_medida=unidad_medida, estado_producto=estado_producto)
    except (ValueError, TypeError) as error:
        return formulario(request, "Nuevo producto", "/inventario/nuevo", valores, str(error))
    return RedirectResponse("/inventario?mensaje=creado", 303)


@app.get("/inventario/{codigo}/editar")
def editar(request: Request, codigo: str):
    producto = obtener_producto(codigo)
    if not producto:
        return HTMLResponse("Producto no encontrado", 404)
    valores = producto_contexto(producto)
    valores.update(codigo=producto.id, categoria=producto.familia)
    return formulario(request, "Editar producto", f"/inventario/{producto.id}/editar", valores, bloqueado=True)


@app.get("/inventario/{codigo}", response_class=HTMLResponse)
def detalle_producto(request: Request, codigo: str):
    producto = obtener_producto(codigo)
    if not producto:
        return HTMLResponse("Producto no encontrado", 404)
    return plantillas.TemplateResponse(
        request,
        "detalle_producto.html",
        {"pagina": "inventario", "producto": producto_contexto(producto)},
    )


@app.post("/inventario/{codigo}/editar")
async def guardar_edicion(request: Request, codigo: str, producto: str = Form(), categoria: str = Form(), categoria_ia: str = Form(), presentacion: str = Form(), descripcion: str = Form(""), fotografia: UploadFile | None = File(None), sku: str = Form(""), marca: str = Form(""), modelo: str = Form(""), tamano: str = Form(""), codigo_producto: str = Form(""), codigo_barras: str = Form(""), proveedor: str = Form(""), precio_compra: str = Form("0"), precio_venta: str = Form("0"), stock_minimo: str = Form("0"), unidad_medida: str = Form("unidad"), estado_producto: str = Form("activo")):
    existente = obtener_producto(codigo)
    if not existente:
        return HTMLResponse("Producto no encontrado", 404)
    valores = {"codigo": codigo, "producto": producto, "categoria": categoria, "categoria_ia": categoria_ia,
               "presentacion": presentacion, "stock_registrado": existente.stock_registrado,
               "descripcion": descripcion, "imagen_ruta": existente.imagen_ruta,
               "imagen_url": url_imagen(existente.imagen_ruta), "sku": sku, "marca": marca,
               "modelo": modelo, "tamano": tamano, "codigo_producto": codigo_producto,
               "codigo_barras": codigo_barras, "proveedor": proveedor, "precio_compra": precio_compra,
               "precio_venta": precio_venta, "stock_minimo": stock_minimo,
               "unidad_medida": unidad_medida, "estado_producto": estado_producto}
    try:
        imagen_ruta = await guardar_imagen(fotografia)
        actualizar_producto(codigo, producto, categoria, categoria_ia, presentacion,
                            existente.stock_registrado, descripcion=descripcion, imagen_ruta=imagen_ruta,
                            sku=sku, marca=marca, modelo=modelo, tamano=tamano,
                            codigo_producto=codigo_producto, codigo_barras=codigo_barras, proveedor=proveedor,
                            precio_compra=float(precio_compra), precio_venta=float(precio_venta),
                            stock_minimo=int(stock_minimo), unidad_medida=unidad_medida,
                            estado_producto=estado_producto)
    except (ValueError, TypeError) as error:
        return formulario(request, "Editar producto", f"/inventario/{codigo}/editar", valores, str(error), True)
    return RedirectResponse("/inventario?mensaje=actualizado", 303)


@app.get("/inventario/{codigo}/eliminar", response_class=HTMLResponse)
def confirmar_eliminacion(request: Request, codigo: str):
    producto = obtener_producto(codigo)
    if not producto:
        return HTMLResponse("Producto no encontrado", 404)
    return plantillas.TemplateResponse(request, "confirmar_eliminacion.html", {"pagina": "inventario", "producto": producto_contexto(producto)})


@app.post("/inventario/{codigo}/eliminar")
def borrar_producto(codigo: str):
    try:
        eliminar_producto(codigo)
    except ValueError:
        return HTMLResponse("Producto no encontrado", 404)
    return RedirectResponse("/inventario?mensaje=eliminado", 303)


@app.get("/verificar", response_class=HTMLResponse)
def verificar(request: Request):
    try:
        activo = detector_activo_contexto()
    except FileNotFoundError:
        # Los pesos .pt no se versionan en Git. Render puede iniciar sin ellos;
        # la interfaz debe informar el estado y no responder con un error 500.
        return plantillas.TemplateResponse(request, "verificar.html", contexto_detector_no_disponible())
    return plantillas.TemplateResponse(request, "verificar.html", {
        "pagina": "verificar", "modelo_activo": activo, "detector_disponible": True,
    })


@app.get("/verificar/tecnico", response_class=HTMLResponse)
def verificar_tecnico(request: Request):
    return plantillas.TemplateResponse(request, "verificar_tecnico.html", {"pagina": "verificar", "detectores": detectores_contexto()})


@app.get("/asistente-voz", response_class=HTMLResponse)
def asistente_voz(request: Request):
    return contexto_voz(request)


@app.post("/asistente-voz/transcribir", response_class=JSONResponse)
async def transcribir_instruccion_voz(request: Request, audio: UploadFile | None = File(None)):
    if audio is None or not audio.filename:
        return JSONResponse({"ok": False, "error": "Selecciona o graba un archivo de audio."}, 400)
    extension = Path(audio.filename).suffix.lower()
    if extension not in FORMATOS_AUDIO:
        return JSONResponse({"ok": False, "error": "Formato no admitido. Usa WAV, MP3, M4A, WEBM u OGG."}, 400)
    contenido = await audio.read()
    ruta_temporal = None
    try:
        # No registrar nombre, MIME ni extensión: proceden del cliente.
        REGISTRO.info("Audio recibido para transcripción: bytes=%d", len(contenido))
        ruta_temporal = await run_in_threadpool(crear_audio_temporal, contenido, extension)
        validar_audio(ruta_temporal, len(contenido))
        texto = await run_in_threadpool(transcribir_audio, ruta_temporal)
        interpretacion = interpretar_instruccion(texto)
        return JSONResponse({"ok": True, "transcripcion": texto, "es_consulta": interpretacion.tipo in {"consulta", "consulta_detalle", "consulta_general"}, "requiere_aclaracion_tipo": interpretacion.tipo == "registro_ambiguo"})
    except ErrorAudio as error:
        # El detalle puede contener texto proveniente del decodificador o archivo.
        REGISTRO.warning("Audio no transcrito por validación o decodificación.")
        return JSONResponse({"ok": False, "error": str(error)}, 400)
    except Exception:
        REGISTRO.exception("Error inesperado durante la transcripción de audio")
        return JSONResponse({"ok": False, "error": "No se pudo procesar el audio. Intenta nuevamente."}, 500)
    finally:
        if ruta_temporal:
            await run_in_threadpool(eliminar_audio_temporal, ruta_temporal)


@app.get("/", response_class=HTMLResponse)
@app.get("/bienvenida", response_class=HTMLResponse)
def bienvenida(request: Request):
    return plantillas.TemplateResponse(request, "bienvenida.html", {"sesion_activa": bool(request.session.get("usuario"))})


@app.post("/asistente-voz/interpretar", response_class=HTMLResponse)
def interpretar_voz(request: Request, transcripcion: str = Form("")):
    interpretacion = interpretar_instruccion(transcripcion)
    if interpretacion.tipo == "registro_ambiguo":
        return contexto_voz(request, transcripcion=transcripcion, elegir_tipo=True, respuesta="¿Es una entrada, una salida o un conteo de verificación?")
    if interpretacion.tipo == "aclaracion":
        return contexto_voz(request, transcripcion=transcripcion, respuesta=interpretacion.mensaje)
    if interpretacion.tipo == "consulta_general":
        if interpretacion.operacion == "ayuda":
            return contexto_voz(request, transcripcion=transcripcion, respuesta="Puedo consultar el catálogo, el stock, las alertas y los movimientos, y preparar entradas y salidas para tu confirmación.")
        if interpretacion.operacion == "mayor_movimiento":
            mayores = actividad_dashboard()["mayores"]
            if mayores:
                detalles = "; ".join(f"{m['producto']}, {m['total']} unidades{' incluyendo actividad simulada' if m.get('simulado') else ''}" for m in mayores[:3])
                respuesta = f"En todo el historial, los productos con mayor movimiento son: {detalles}."
            else:
                respuesta = "No hay movimientos confirmados en el historial."
            return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta)
        if interpretacion.operacion in {"movimientos", "entradas", "salidas"}:
            movimientos = listar_movimientos()
            if interpretacion.operacion in {"entradas", "salidas"}:
                tipo = "entrada" if interpretacion.operacion == "entradas" else "salida"
                movimientos = [m for m in movimientos if m["operacion"] == tipo]
            if not movimientos:
                respuesta = "No hay movimientos registrados."
            else:
                detalles = "; ".join(f"{'movimiento simulado: ' if m.get('simulado') else ''}{m['operacion']} de {m['cantidad']} de {m['producto']}, fecha {m['confirmado_en']}" for m in movimientos[:3])
                respuesta = f"Hay {len(movimientos)} movimientos. Los más recientes: {detalles}."
            return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta, consulta_movimientos=movimientos[:5])
        if interpretacion.operacion == "verificaciones":
            sesiones = listar_sesiones_verificacion()
            if not sesiones:
                respuesta = "No hay verificaciones registradas."
            else:
                codigos = ", ".join(str(s["codigo"]) + (" simulada" if str(s["codigo"]).startswith("SIM-DEMO-") else "") for s in sesiones[:3])
                respuesta = f"Hay {len(sesiones)} verificaciones registradas. Las más recientes: {codigos}. Una captura no representa necesariamente todo el stock."
            return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta, consulta_verificaciones=sesiones[:5])
        if interpretacion.operacion == "alertas":
            productos = listar_productos()
            bajos = sum(0 < p.stock_registrado <= p.stock_minimo for p in productos)
            agotados = sum(p.stock_registrado == 0 for p in productos)
            diferencias = len(listar_alertas())
            respuesta = f"Hay {bajos} productos con stock bajo, {agotados} agotados y {diferencias} diferencias de alcance confirmado."
            return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta)
        productos = listar_productos()
        if interpretacion.operacion == "productos":
            cantidad = len(productos)
            unidades = sum(producto.stock_registrado for producto in productos)
            respuesta = f"Hay {cantidad} productos activos registrados en el catálogo y {unidades} unidades de stock en total."
        elif interpretacion.operacion == "unidades":
            cantidad = sum(producto.stock_registrado for producto in productos)
            respuesta = f"Hay {cantidad} unidades registradas en total."
        elif interpretacion.operacion == "categorias":
            categorias = sorted({producto.familia for producto in productos if producto.familia})
            if categorias:
                respuesta = f"Hay {len(categorias)} categorías activas: " + ", ".join(categorias[:5]) + "."
            else:
                respuesta = "No hay categorías de productos activos registradas."
        elif interpretacion.operacion == "catalogo":
            if productos:
                nombres = "; ".join(f"{p.producto} ({p.id})" for p in productos[:5])
                respuesta = f"Hay {len(productos)} productos activos. " + ("Los primeros son: " if len(productos) > 5 else "Son: ") + nombres + "."
            else:
                respuesta = "No hay productos activos registrados en el catálogo."
            return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta, consulta_productos=productos)
        else:
            agotados = interpretacion.operacion == "agotados"
            seleccion = [producto for producto in productos if (
                producto.stock_registrado == 0 if agotados
                else 0 < producto.stock_registrado <= producto.stock_minimo
            )]
            etiqueta = "agotados" if agotados else "con stock bajo"
            if seleccion:
                detalles = "; ".join(
                    f"{p.producto}, código {p.id}, {p.stock_registrado} unidades" for p in seleccion[:5]
                )
                respuesta = f"Productos {etiqueta}: {detalles}." + (f" Hay {len(seleccion)} en total." if len(seleccion) > 5 else "")
            else:
                respuesta = f"No hay productos activos {etiqueta}."
            return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta, consulta_productos=seleccion)
        return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta)
    coincidencias = buscar_productos_voz(interpretacion.termino_producto or "")
    if not coincidencias:
        import re
        limpio = normalizar(transcripcion)
        encontrado = re.search(r"(?:cuantos|cuantas|cuanto|cuanta)\s+(?:de\s+)?([a-z]+)", limpio)
        nombre = encontrado.group(1).rstrip("s") if encontrado and encontrado.group(1) not in {"producto", "productos", "stock", "unidad", "unidades"} else "ese producto"
        return contexto_voz(request, transcripcion=transcripcion, respuesta=f"No encontré {nombre} en el catálogo.")
    if interpretacion.tipo == "consulta_detalle":
        if len(coincidencias) != 1:
            return contexto_voz(request, transcripcion=transcripcion, respuesta=f"Hay {len(coincidencias)} productos coincidentes. Indica el código o SKU para consultar los detalles de uno.", consulta_productos=coincidencias)
        producto = coincidencias[0]
        caracteristicas = [f"categoría {producto.familia}", f"presentación {producto.presentacion}"]
        for nombre, valor in (("marca", producto.marca), ("modelo", producto.modelo), ("tamaño", producto.tamano)):
            if valor:
                caracteristicas.append(f"{nombre} {valor}")
        respuesta = f"{producto.producto}, código {producto.id}: " + ", ".join(caracteristicas) + f". Precio de venta: S/ {producto.precio_venta:.2f}."
        return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta, consulta_productos=coincidencias)
    if interpretacion.tipo == "consulta":
        if len(coincidencias) == 1:
            producto = coincidencias[0]
            if producto.stock_registrado == 0:
                respuesta = f"{producto.producto}, presentación {producto.presentacion}, tiene 0 unidades en stock."
            else:
                respuesta = f"Actualmente tienes {producto.stock_registrado} {nombre_para_cantidad(producto, producto.stock_registrado)} registrados. Presentación: {producto.presentacion}."
        else:
            respuesta = "Se encontraron varios productos coincidentes. Revisa las existencias por separado."
        return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta, consulta_productos=coincidencias)
    if interpretacion.tipo == "registro":
        if len(coincidencias) > 1:
            return contexto_voz(request, transcripcion=transcripcion, seleccion_productos=coincidencias, operacion="conteo", cantidad=interpretacion.cantidad)
        return preparar_conteo_voz(request, transcripcion, coincidencias[0], interpretacion.cantidad)
    if len(coincidencias) > 1:
        return contexto_voz(request, transcripcion=transcripcion, respuesta="Selecciona el producto exacto antes de continuar.", seleccion_productos=coincidencias, operacion=interpretacion.operacion, cantidad=interpretacion.cantidad)
    return preparar_movimiento_voz(request, transcripcion, interpretacion.operacion or "", interpretacion.cantidad or 0, coincidencias[0].id)


@app.post("/asistente-voz/tipo", response_class=HTMLResponse)
def elegir_tipo_voz(request: Request, transcripcion: str = Form(""), tipo: str = Form("")):
    interpretacion = interpretar_instruccion(transcripcion)
    if interpretacion.tipo != "registro_ambiguo" or tipo not in {"entrada", "salida", "conteo"}:
        return contexto_voz(request, transcripcion=transcripcion, respuesta="No se pudo preparar ese registro. Revisa la instrucción.")
    return interpretar_voz(request, transcripcion=f"{transcripcion} {tipo}")


def preparar_conteo_voz(request: Request, transcripcion: str, producto, cantidad: int):
    token = SERIALIZADOR_REVISION_PENDIENTE.dumps({
        "proposito": "conteo_voz", "id": uuid4().hex, "producto": producto.id,
        "cantidad": cantidad, "propietario": _identidad_revision(request),
    })
    return contexto_voz(request, transcripcion=transcripcion, conteo_voz={"token": token, "producto": producto, "cantidad": cantidad})


@app.post("/asistente-voz/confirmar-conteo", response_class=HTMLResponse)
def confirmar_conteo_voz(request: Request, token: str = Form("")):
    try:
        contenido = SERIALIZADOR_REVISION_PENDIENTE.loads(token, max_age=900)
        if not isinstance(contenido, dict) or contenido.get("proposito") != "conteo_voz":
            raise ValueError
        if contenido.get("propietario") != _identidad_revision(request):
            raise ValueError
        if contenido.get("id") in request.session.get("conteos_cancelados", []):
            raise ValueError
        codigo = guardar_conteo_voz(contenido["producto"], contenido["cantidad"], contenido["id"])
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        return contexto_voz(request, respuesta="No se pudo confirmar el conteo. Revisa la instrucción e inténtalo nuevamente.")
    return contexto_voz(request, respuesta=f"Conteo manual registrado en {codigo}. El stock no cambió.")


@app.post("/asistente-voz/cancelar-conteo", response_class=HTMLResponse)
def cancelar_conteo_voz(request: Request, token: str = Form("")):
    try:
        contenido = SERIALIZADOR_REVISION_PENDIENTE.loads(token, max_age=900)
        if contenido.get("proposito") != "conteo_voz" or contenido.get("propietario") != _identidad_revision(request):
            raise ValueError
        cancelados = request.session.get("conteos_cancelados", [])[-19:]
        request.session["conteos_cancelados"] = cancelados + [contenido["id"]]
    except (BadSignature, SignatureExpired, AttributeError, KeyError, TypeError, ValueError):
        return contexto_voz(request, respuesta="No se pudo cancelar el conteo.")
    return contexto_voz(request, respuesta="Conteo cancelado. El stock no cambió.")


@app.post("/asistente-voz/cancelar-movimiento", response_class=HTMLResponse)
def cancelar_movimiento_voz(request: Request, token: str = Form("")):
    cancelada = cancelar_solicitud_movimiento(token)
    return contexto_voz(request, respuesta="Movimiento cancelado. El stock no cambió." if cancelada else "La solicitud ya no está pendiente.")


@app.post("/asistente-voz/preparar", response_class=HTMLResponse)
def preparar_movimiento_seleccionado(request: Request, transcripcion: str = Form(""), operacion: str = Form(""), cantidad: int = Form(0), producto_id: str = Form("")):
    interpretacion = interpretar_instruccion(transcripcion)
    candidatos = buscar_productos_voz(interpretacion.termino_producto or "")
    if interpretacion.tipo not in {"movimiento", "registro"} or operacion != interpretacion.operacion or cantidad != interpretacion.cantidad or producto_id not in {producto.id for producto in candidatos}:
        return contexto_voz(request, transcripcion=transcripcion, respuesta="La selección no coincide con la instrucción. Corrige el texto e inténtalo nuevamente.")
    if operacion == "conteo":
        return preparar_conteo_voz(request, transcripcion, next(p for p in candidatos if p.id == producto_id), cantidad)
    return preparar_movimiento_voz(request, transcripcion, operacion, cantidad, producto_id)


def preparar_movimiento_voz(request: Request, transcripcion: str, operacion: str, cantidad: int, producto_id: str):
    try:
        solicitud = crear_solicitud_movimiento(transcripcion, operacion, cantidad, producto_id)
    except MovimientoNoDisponible as error:
        return contexto_voz(request, transcripcion=transcripcion, respuesta=str(error))
    except ValueError as error:
        return contexto_voz(request, transcripcion=transcripcion, respuesta=str(error))
    verbo = "entrada" if operacion == "entrada" else "salida"
    respuesta = f"Confirma la {verbo} de {cantidad} {nombre_para_cantidad(solicitud['producto'], cantidad)}."
    return contexto_voz(request, transcripcion=transcripcion, respuesta=respuesta, solicitud=solicitud)


@app.post("/asistente-voz/confirmar", response_class=HTMLResponse)
def confirmar_movimiento_voz(request: Request, token: str = Form("")):
    try:
        comprobante = confirmar_movimiento(token)
    except MovimientoNoDisponible as error:
        return contexto_voz(request, respuesta=str(error))
    if comprobante["duplicado"]:
        respuesta = f"El movimiento {comprobante['codigo_movimiento']} ya estaba registrado."
    else:
        nombre = comprobante["producto"].lower()
        if comprobante["cantidad"] != 1 and not nombre.endswith("s"):
            nombre += "s"
        respuesta = f"La {comprobante['operacion']} de {comprobante['cantidad']} {nombre} se registró correctamente."
    return contexto_voz(request, respuesta=respuesta, comprobante=comprobante)


@app.get("/movimientos", response_class=HTMLResponse)
def movimientos(request: Request):
    return plantillas.TemplateResponse(request, "movimientos.html", {"pagina": "movimientos", "movimientos": listar_movimientos()})


@app.get("/entrenamiento-ia", response_class=HTMLResponse)
def entrenamiento_ia(request: Request, mensaje: str | None = None):
    generar_galeria_pendiente()
    propuestas = propuestas_pendientes()
    for indice, propuesta in enumerate(propuestas):
        propuesta["imagen_url"] = "/imagenes/" + propuesta["archivo"].removeprefix("datos/imagenes/")
        propuesta["revision_url"] = f"/revision-pendiente/propuesta_{indice:03d}.jpg"
    auditoria = auditar_imagenes_nuevas()
    return plantillas.TemplateResponse(request, "entrenamiento_ia.html", {"pagina": "entrenamiento", "propuestas": propuestas, "nuevas": auditoria["nuevas_pendientes_revision"], "duplicados": auditoria["duplicados_exactos"], "plan_mejora": plan_mejora_dataset(), "mensaje": mensaje})


@app.post("/entrenamiento-ia/procedencia")
async def guardar_procedencia_entrenamiento(archivo: str = Form(), origen: str = Form(), grupo_escena: str = Form(), split_propuesto: str = Form()):
    try:
        registrar_procedencia_imagen(archivo, origen, grupo_escena, split_propuesto)
    except ValueError as error:
        return HTMLResponse(str(error), 400)
    return RedirectResponse("/entrenamiento-ia?mensaje=procedencia", 303)


@app.get("/entrenamiento-ia/corregir", response_class=HTMLResponse)
def corregir_anotacion(request: Request, archivo: str):
    propuesta = next((item for item in propuestas_pendientes() if item["archivo"] == archivo), None)
    if not propuesta:
        return HTMLResponse("Propuesta pendiente no encontrada", 404)
    propuesta["imagen_url"] = "/imagenes/" + archivo.removeprefix("datos/imagenes/")
    return plantillas.TemplateResponse(request, "corregir_anotacion.html", {
        "pagina": "entrenamiento",
        "propuesta": propuesta,
        "clases_ia": sorted({producto.clase_ia for producto in CATALOGO}),
    })


@app.post("/entrenamiento-ia/corregir")
async def guardar_correccion_anotacion(
    request: Request,
    archivo: str = Form(),
    total: int = Form(),
    split_propuesto: str = Form(),
):
    if not isinstance(total, int) or isinstance(total, bool) or not 1 <= total <= MAXIMO_RECTANGULOS_POR_PROPUESTA:
        return HTMLResponse("La cantidad de rectángulos no es válida.", 400)
    formulario = await request.form()
    try:
        objetos = [{
            "clase": str(formulario.get(f"clase_{indice}", "")),
            "xyxy": [float(formulario[f"{campo}_{indice}"]) for campo in ("x1", "y1", "x2", "y2")],
        } for indice in range(total)]
        actualizar_rectangulos_propuesta(archivo, objetos, split_propuesto)
    except (KeyError, TypeError, ValueError):
        return HTMLResponse("Las coordenadas deben estar entre 0 y 1 y formar rectángulos válidos.", 400)
    return RedirectResponse("/entrenamiento-ia?mensaje=corregida", 303)


@app.post("/entrenamiento-ia/decision")
async def decidir_anotacion(archivo: str = Form(), decision: str = Form(), motivo: str = Form("")):
    try:
        if decision == "aprobar":
            registrar_aprobaciones({archivo})
            mensaje = "aprobada"
        elif decision == "rechazar":
            rechazar_propuesta(archivo, motivo)
            mensaje = "rechazada"
        else:
            return HTMLResponse("Decisión no válida.", 400)
    except ValueError as error:
        return HTMLResponse(str(error), 400)
    return RedirectResponse(f"/entrenamiento-ia?mensaje={mensaje}", 303)


@app.post("/verificar/analizar", response_class=HTMLResponse)
async def analizar_verificacion(request: Request, evidencia: UploadFile | None = File(None), detector: str | None = Form(None), procedencia: str = Form("prueba_fisica"), comparar_v1_v2: str | None = Form(None), modo_tecnico: str | None = Form(None)):
    # Se comprueba el modelo antes de persistir la evidencia. Así, Render no
    # guarda cargas ni responde con una página de error si los pesos no fueron
    # instalados en el servicio.
    if modo_tecnico != "si":
        try:
            detector = detector_activo_contexto()["id"]
        except FileNotFoundError:
            return plantillas.TemplateResponse(
                request,
                "verificar.html",
                contexto_detector_no_disponible(),
                status_code=503,
            )
        comparar_v1_v2 = None
    if procedencia not in {"internet", "prueba_fisica", "distribuidora_atencio"}:
        return HTMLResponse("La procedencia seleccionada no es válida.", 400)
    try:
        evidencia_ruta, evidencia_url = await guardar_evidencia(evidencia)
    except ValueError as error:
        return plantillas.TemplateResponse(request, "verificar.html", {"pagina": "verificar", "modelo_activo": detector_activo_contexto(), "error": str(error)}, status_code=400)
    detectores = {item["id"]: item for item in detectores_contexto()}
    if modo_tecnico != "si":
        try:
            detector = detector_activo_contexto()["id"]
        except FileNotFoundError as error:
            return HTMLResponse(str(error), 503)
        comparar_v1_v2 = None
    if detector not in detectores or not detectores[detector]["disponible"]:
        return HTMLResponse("El detector seleccionado no está disponible.", 400)
    try:
        from sivia_inventario.deteccion import procesar_imagen
        resultado = procesar_imagen(RAIZ / evidencia_ruta, modelo_path=detectores[detector]["ruta"], confianza=0.40)
        resultado_bajo = None
        if not resultado["detecciones"]:
            # Solo diagnóstico: estas predicciones no participan en conteo ni guardado.
            resultado_bajo = procesar_imagen(RAIZ / evidencia_ruta, modelo_path=detectores[detector]["ruta"], confianza=0.05)
        comparacion_modelos = []
        if comparar_v1_v2 == "si":
            for identificador in ("piloto_sivia", "piloto_sivia_v2"):
                datos_detector = detectores.get(identificador)
                if not datos_detector or not datos_detector["disponible"]:
                    continue
                resultado_comparado = resultado if identificador == detector else procesar_imagen(
                    RAIZ / evidencia_ruta, modelo_path=datos_detector["ruta"], confianza=0.40
                )
                bajas_comparadas = []
                if not resultado_comparado["detecciones"]:
                    diagnostico = resultado_bajo if identificador == detector else procesar_imagen(
                        RAIZ / evidencia_ruta, modelo_path=datos_detector["ruta"], confianza=0.05
                    )
                    bajas_comparadas = [{"clase": item["clase"], "confianza": item["confianza"]} for item in diagnostico["detecciones"]]
                comparacion_modelos.append({"id": identificador, "nombre": datos_detector["nombre"], "conteos": resultado_comparado["conteos"], "total": resultado_comparado["total"], "bajas": bajas_comparadas})
    except Exception:
        REGISTRO.exception("Error inesperado al ejecutar el detector")
        plantilla = "verificar_tecnico.html" if modo_tecnico == "si" else "verificar.html"
        contexto = {"pagina": "verificar", "error": "No se pudo ejecutar el detector. Revisa el registro técnico del servidor."}
        if modo_tecnico == "si":
            contexto["detectores"] = detectores_contexto()
        else:
            contexto["modelo_activo"] = detector_activo_contexto()
        return plantillas.TemplateResponse(request, plantilla, contexto, status_code=500)
    por_clase: dict[str, list[float]] = {}
    dudas: dict[str, int] = {}
    for deteccion in resultado["detecciones"]:
        por_clase.setdefault(deteccion["clase"], []).append(deteccion["confianza"])
        if deteccion.get("dudosa") or deteccion.get("conflicto"):
            dudas[deteccion["clase"]] = dudas.get(deteccion["clase"], 0) + 1
    confianzas = {clase: sum(valores) / len(valores) for clase, valores in por_clase.items()}
    visual = resultado_bajo or resultado
    resultado_ruta, resultado_url = guardar_resultado_anotado(visual["imagen_resultado"])
    productos_activos = listar_productos()
    catalogo = {p.clase_ia for p in productos_activos}
    detectados = []
    for numero, deteccion in enumerate(resultado["detecciones"], start=1):
        clase = deteccion["clase"]
        if clase not in catalogo:
            continue
        compatibles = [producto_contexto(producto) for producto in listar_productos_por_clase(clase)]
        detectados.append({
            "id": numero,
            "clase_ia": clase,
            "confianza": deteccion["confianza"],
            "dudosa": bool(deteccion.get("dudosa") or deteccion.get("conflicto")),
            "recuadro_anormal": bool(deteccion.get("recuadro_anormal")),
            "cobertura_imagen": deteccion.get("cobertura_imagen", 0.0),
            "compatibles": compatibles,
        })
    desconocidas = {clase: cantidad for clase, cantidad in resultado["conteos"].items() if clase not in catalogo}
    bajas = [{"clase": item["clase"], "confianza": item["confianza"], "xyxy": item["xyxy"]} for item in (resultado_bajo or {"detecciones": []})["detecciones"]]
    resumen_yolo = []
    for clase, confianzas_clase in sorted(por_clase.items()):
        compatibles = [producto_contexto(producto) for producto in listar_productos_por_clase(clase)]
        resumen_yolo.append({
            "clase_ia": clase,
            "cantidad": len(confianzas_clase),
            "confianzas": confianzas_clase,
            "confianza_promedio": sum(confianzas_clase) / len(confianzas_clase),
            # Es una referencia del catálogo, no una selección automática del producto.
            "referencia_catalogo": compatibles[0] if compatibles else None,
            "dudosas": dudas.get(clase, 0),
        })
    estado_resultado = "detectado" if detectados else ("fuera_catalogo" if desconocidas else ("baja_confianza" if bajas else "sin_deteccion"))
    revision_token = crear_revision_pendiente(
        evidencia_ruta,
        resultado_ruta,
        detector,
        procedencia,
        _identidad_revision(request),
    )
    contexto_revision = {"pagina": "verificar", "detectados": detectados, "desconocidas": desconocidas, "detecciones_bajas": bajas, "estado_resultado": estado_resultado, "evidencia_url": evidencia_url, "resultado_url": resultado_url, "revision_token": revision_token, "detector_nombre": detectores[detector]["nombre"], "procedencia": procedencia, "comparacion_modelos": comparacion_modelos, "resumen_yolo": resumen_yolo, "total_yolo": sum(item["cantidad"] for item in resumen_yolo), "conteo_requiere_revision": any(d.get("solapamiento_revision") or d.get("conflicto") for d in resultado["detecciones"]), "productos_catalogo": [producto_contexto(producto) for producto in productos_activos], "aviso": "Predicciones reales del detector seleccionado. Las detecciones de baja confianza no se cuentan."}
    REVISIONES_PENDIENTES[SERIALIZADOR_REVISION_PENDIENTE.loads(revision_token)["id"]]["contexto"] = contexto_revision
    return plantillas.TemplateResponse(request, "revision_verificacion.html", contexto_revision)


@app.get("/verificar/revision", response_class=HTMLResponse)
def mostrar_revision_pendiente(request: Request, token: str):
    pendiente = obtener_revision_pendiente(request, token)
    revision = pendiente[1] if pendiente else {}
    contexto = dict(revision.get("contexto") or {})
    if not contexto:
        return plantillas.TemplateResponse(request, "error_verificacion.html", {"pagina": "verificar", "error": "La revision ya no esta disponible. Analiza la evidencia nuevamente."}, status_code=400)
    contexto.update({"valores_revision": revision.get("valores_revision", {}), "error_manual": revision.get("error_manual", "")})
    return plantillas.TemplateResponse(request, "revision_verificacion.html", contexto)


@app.post("/verificar/guardar")
async def guardar_revision(request: Request, revision_token: str = Form(), alcance: str = Form("captura parcial revisada por usuario"), alcance_confirmado: str | None = Form(None), revision_confirmada: str | None = Form(None)):
    revision_pendiente = obtener_revision_pendiente(request, revision_token)
    if revision_pendiente is None:
        return HTMLResponse("La revisión ya no está disponible. Analiza la evidencia nuevamente.", 400)
    if revision_confirmada != "si":
        return HTMLResponse("Confirma que revisaste las detecciones antes de guardar.", 400)
    identificador_revision, revision = revision_pendiente
    if revision.get("guardada"):
        return RedirectResponse("/historial?mensaje=guardado", 303)
    evidencia_ruta = str(revision["evidencia_ruta"])
    resultado_ruta = str(revision["resultado_ruta"])
    detector = str(revision["detector"])
    procedencia = str(revision["procedencia"])
    try:
        resolver_ruta_controlada(
            evidencia_ruta,
            RAIZ,
            "datos/evidencias",
            extensiones=EXTENSIONES_IMAGEN,
        )
    except ValueError:
        return HTMLResponse("La evidencia de la verificación no es válida.", 400)
    formulario = await request.form()
    if revision.get("guardada"):
        return RedirectResponse("/historial", 303)
    conteos: dict[str, int] = {}
    conteos_yolo: dict[str, int] = {}
    suma_confianzas: dict[str, float] = {}
    cantidad_confianzas: dict[str, int] = {}
    clases_corregidas: set[str] = set()
    hay_correccion_humana = False
    if procedencia not in {"internet", "prueba_fisica", "distribuidora_atencio"}:
        return HTMLResponse("La procedencia de la evidencia no es válida.", 400)
    try:
        for identificador in formulario.getlist("deteccion_id"):
            clase_ia = str(formulario.get(f"clase_{identificador}", "")).strip()
            originales = listar_productos_por_clase(clase_ia)
            if not originales:
                return HTMLResponse("La clase original de YOLO no pertenece al catálogo activo.", 400)
            confianza = float(str(formulario.get(f"confianza_{identificador}", "0")))
            if not 0 <= confianza <= 1:
                raise ValueError
            # El conteo original queda ligado a la clase predicha, aun si el
            # usuario la reclasifica o la descarta como falso positivo.
            # Si hay variantes de la misma clase no se atribuye la predicción
            # a una de ellas al azar. El resultado visual conserva la clase.
            if len(originales) == 1:
                producto_yolo = originales[0].id
                conteos_yolo[producto_yolo] = conteos_yolo.get(producto_yolo, 0) + 1
            producto_id = str(formulario.get(f"producto_{identificador}", "")).strip()
            if not producto_id:
                continue
            producto_confirmado = obtener_producto(producto_id)
            if producto_confirmado is None:
                return HTMLResponse("El producto confirmado no existe o no está activo.", 400)
            clases_corregidas.add(producto_confirmado.clase_ia)
            if producto_confirmado.clase_ia != clase_ia:
                hay_correccion_humana = True
            if len(originales) == 1 and producto_confirmado.id != originales[0].id:
                hay_correccion_humana = True
            conteos[producto_id] = conteos.get(producto_id, 0) + 1
            suma_confianzas[producto_id] = suma_confianzas.get(producto_id, 0.0) + confianza
            cantidad_confianzas[producto_id] = cantidad_confianzas.get(producto_id, 0) + 1

        producto_manual = str(formulario.get("producto_manual", "")).strip()
        cantidad_manual = str(formulario.get("cantidad_manual", "")).strip()
        if producto_manual or cantidad_manual:
            if not producto_manual or not cantidad_manual:
                revision["valores_revision"] = dict(formulario)
                revision["error_manual"] = "Selecciona un producto." if not producto_manual else "Indica la cantidad."
                from urllib.parse import urlencode
                return RedirectResponse("/verificar/revision?" + urlencode({"token": revision_token}), 303)
            cantidad = int(cantidad_manual)
            if not 1 <= cantidad <= 1000:
                return HTMLResponse("La cantidad manual debe estar entre 1 y 1000.", 400)
            if obtener_producto(producto_manual) is None:
                return HTMLResponse("El producto agregado manualmente no existe o no está activo.", 400)
            clases_corregidas.add(obtener_producto(producto_manual).clase_ia)
            hay_correccion_humana = True
            conteos[producto_manual] = cantidad
    except ValueError:
        return HTMLResponse("Cada cantidad manual debe ser un entero entre 1 y 1000.", 400)
    if not conteos:
        return HTMLResponse("Confirma al menos un producto o agrega una corrección manual antes de guardar.", 400)
    try:
        confianzas = {
            clave: suma_confianzas[clave] / cantidad_confianzas[clave]
            for clave in conteos if clave in suma_confianzas
        }
        codigo_verificacion = guardar_verificacion(
            "Verificacion experimental desde imagen", evidencia_ruta, conteos, confianzas,
            conteos_yolo=conteos_yolo, detector=detector, alcance=alcance,
            alcance_confirmado=alcance_confirmado == "si", evidencia_resultado=resultado_ruta or None,
            procedencia=procedencia,
        )
    except ValueError:
        return plantillas.TemplateResponse(request, "error_verificacion.html", {
            "pagina": "verificar",
            "error": "No hay productos detectados y confirmados para guardar.",
        }, status_code=400)
    hay_correccion_humana = hay_correccion_humana or any(
        conteos.get(producto_id, 0) != conteos_yolo.get(producto_id, 0)
        for producto_id in set(conteos) | set(conteos_yolo)
    )
    if hay_correccion_humana:
        try:
            registrar_correccion_verificacion(evidencia_ruta, clases_corregidas)
        except Exception:
            REGISTRO.exception(
                "No se pudo enviar la corrección humana a Entrenamiento IA: verificación=%s",
                codigo_verificacion,
            )
    revision["guardada"] = True
    request.session["verificacion_guardada"] = codigo_verificacion
    return RedirectResponse("/historial?mensaje=guardado", 303)

    try:
        guardar_verificacion("Verificación desde imagen", evidencia_ruta, conteos)
    except ValueError:
        return HTMLResponse("No hay productos detectados y confirmados para guardar.", 400)
    return RedirectResponse("/historial?mensaje=guardado", 303)


def fecha_historial(valor: str, etiqueta: str) -> str | None:
    if not valor:
        return None
    try:
        return datetime.strptime(valor, "%Y-%m-%d").date().isoformat()
    except ValueError as error:
        raise ValueError(f"{etiqueta} no tiene un formato de fecha válido.") from error


@app.get("/historial", response_class=HTMLResponse)
def historial(request: Request, fecha_desde: str = "", fecha_hasta: str = "", producto_id: str = "", mensaje: str = ""):
    try:
        desde = fecha_historial(fecha_desde, "La fecha inicial")
        hasta = fecha_historial(fecha_hasta, "La fecha final")
        if desde and hasta and desde > hasta:
            raise ValueError("La fecha inicial no puede ser posterior a la fecha final.")
    except ValueError as error:
        return plantillas.TemplateResponse(request, "historial.html", {
            "pagina": "historial", "verificaciones": [], "productos_filtro": listar_productos(),
            "filtros": {"fecha_desde": fecha_desde, "fecha_hasta": fecha_hasta, "producto_id": producto_id},
            "error": str(error),
        }, status_code=400)
    if mensaje == "guardado" and not request.session.pop("verificacion_guardada", None):
        mensaje = None
    return plantillas.TemplateResponse(request, "historial.html", {
        "pagina": "historial",
        "mensaje": mensaje,
        "verificaciones": listar_sesiones_verificacion(
            fecha_desde=desde, fecha_hasta=hasta, producto_id=producto_id.strip() or None,
        ),
        "productos_filtro": listar_productos(),
        "filtros": {"fecha_desde": desde or "", "fecha_hasta": hasta or "", "producto_id": producto_id},
    })


@app.get("/historial/{codigo}", response_class=HTMLResponse)
def detalle_historial(request: Request, codigo: str):
    sesion = obtener_sesion_verificacion(codigo)
    if not sesion:
        return HTMLResponse("Verificación no encontrada", 404)
    return plantillas.TemplateResponse(request, "detalle_verificacion.html", {"pagina": "historial", "sesion": sesion})


@app.get("/historial/{codigo}/evidencia/{tipo}")
def evidencia_historial(request: Request, codigo: str, tipo: str):
    if tipo not in {"original", "resultado"}:
        return HTMLResponse("Evidencia no disponible.", 404)
    sesion = obtener_sesion_verificacion(codigo)
    valor = sesion.get("ruta_evidencia" if tipo == "original" else "ruta_resultado") if sesion else None
    if not valor:
        return HTMLResponse("Evidencia no disponible.", 404)
    if valor.startswith("data:image/"):
        try:
            cabecera, contenido = valor.split(",", 1)
            tipo_imagen = cabecera.removeprefix("data:").removesuffix(";base64")
            if tipo_imagen not in {"image/jpeg", "image/png", "image/webp"} or not cabecera.endswith(";base64"):
                raise ValueError
            return Response(base64.b64decode(contenido, validate=True), media_type=tipo_imagen, headers={"X-Content-Type-Options": "nosniff"})
        except (ValueError, TypeError):
            return HTMLResponse("Evidencia no disponible.", 404)
    try:
        archivo = resolver_ruta_controlada(valor, RAIZ, "datos/evidencias", extensiones=EXTENSIONES_IMAGEN)
    except ValueError:
        return HTMLResponse("Esta evidencia ya no está disponible en el servidor.", 404)
    return FileResponse(archivo, headers={"X-Content-Type-Options": "nosniff"})


@app.get("/alertas", response_class=HTMLResponse)
def alertas(request: Request):
    return plantillas.TemplateResponse(request, "alertas.html", {
        "pagina": "alertas",
        "alertas": listar_alertas(),
        "alertas_modelo": listar_alertas_discrepancia_recurrente_ia(),
        "alertas_salidas": listar_alertas_salida_inusual(),
    })


@app.get("/prueba-libre", response_class=HTMLResponse)
def prueba_libre(request: Request):
    return plantillas.TemplateResponse(request, "prueba_libre.html", {"pagina": "verificar"})
