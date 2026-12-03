import io
import re
import wave

import pytest
from fastapi.testclient import TestClient

from sivia_inventario import web
from sivia_inventario import repositorio_inventario as repo
from sivia_inventario.base_datos import conectar, inicializar_base_datos


@pytest.fixture
def cliente_voz(tmp_path, monkeypatch):
    base = tmp_path / "voz.db"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SIVIA_SIN_AUTENTICACION", "1")
    inicializar_base_datos(base)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "listar_productos", lambda: repo.listar_productos(base))
    monkeypatch.setattr(web, "listar_movimientos", lambda: repo.listar_movimientos(base))
    monkeypatch.setattr(web, "buscar_productos_voz", lambda texto: repo.buscar_productos_voz(texto, base))
    monkeypatch.setattr(web, "crear_solicitud_movimiento", lambda *args: repo.crear_solicitud_movimiento(*args, ruta=base))
    monkeypatch.setattr(web, "confirmar_movimiento", lambda token: repo.confirmar_movimiento(token, base))
    monkeypatch.setattr(web, "cancelar_solicitud_movimiento", lambda token: repo.cancelar_solicitud_movimiento(token, base))
    monkeypatch.setattr(web, "guardar_conteo_voz", lambda producto, cantidad, identificador: repo.guardar_conteo_voz(producto, cantidad, identificador, base))
    with TestClient(web.app) as cliente:
        yield cliente, base


def token_de(respuesta):
    return re.search(r'name="token" value="([^"]+)"', respuesta.text).group(1)


def test_consulta_bolsas_desconocido_agotado_y_transcripcion(cliente_voz, monkeypatch):
    cliente, base = cliente_voz
    consulta = "¿Cuántas bolsas de cemento tenemos?"
    respuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": consulta})
    assert "15 bolsas de cemento" in respuesta.text
    assert "No encontré mandarina en el catálogo" in cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuántas mandarinas tenemos?"}).text
    with conectar(base) as conexion:
        conexion.execute("UPDATE productos SET stock_registrado=0 WHERE id=?", ("P006",))
    assert "0 unidades en stock" in cliente.post("/asistente-voz/interpretar", data={"transcripcion": consulta}).text
    archivo = io.BytesIO()
    with wave.open(archivo, "wb") as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(16000); audio.writeframes(b"\0\0" * 16000)
    monkeypatch.setattr(web, "transcribir_audio", lambda _: consulta)
    transcrito = cliente.post("/asistente-voz/transcribir", files={"audio": ("voz.wav", archivo.getvalue(), "audio/wav")})
    assert transcrito.json()["es_consulta"] is True
    assert transcrito.json()["transcripcion"] == consulta


def test_tipo_ambiguo_conteo_confirmacion_y_doble_envio(cliente_voz):
    cliente, base = cliente_voz
    frase = "Registra tres bolsas de cemento"
    ambiguo = cliente.post("/asistente-voz/interpretar", data={"transcripcion": frase})
    assert "Elige el tipo de registro" in ambiguo.text
    propuesta = cliente.post("/asistente-voz/tipo", data={"transcripcion": frase, "tipo": "conteo"})
    assert "Conteo de verificación" in propuesta.text and "Bolsa" in propuesta.text
    token = token_de(propuesta)
    for _ in range(2):
        assert "Conteo manual registrado" in cliente.post("/asistente-voz/confirmar-conteo", data={"token": token}).text
    assert repo.obtener_producto("P006", base).stock_registrado == 15
    sesiones = repo.listar_sesiones_verificacion(base)
    assert len(sesiones) == 1
    detalle = repo.obtener_sesion_verificacion(sesiones[0]["codigo"], base)
    assert detalle["productos"][0]["cantidad_detectada"] == 3
    assert detalle["productos"][0]["cantidad_yolo"] is None


def test_entrada_explicita_y_cancelacion(cliente_voz):
    cliente, base = cliente_voz
    propuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "Registra una entrada de tres bolsas de cemento"})
    assert "Entrada" in propuesta.text and "Bolsa" in propuesta.text
    token = token_de(propuesta)
    assert repo.obtener_producto("P006", base).stock_registrado == 15
    assert "cancelado" in cliente.post("/asistente-voz/cancelar-movimiento", data={"token": token}).text
    cliente.post("/asistente-voz/confirmar", data={"token": token})
    assert repo.obtener_producto("P006", base).stock_registrado == 15
    assert not repo.listar_movimientos(base)


def test_entrada_confirmada_una_sola_vez_y_resumen_filtrado(cliente_voz):
    cliente, base = cliente_voz
    propuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "Registra una entrada de tres bolsas de cemento"})
    token = token_de(propuesta)
    for _ in range(2):
        cliente.post("/asistente-voz/confirmar", data={"token": token})
    assert repo.obtener_producto("P006", base).stock_registrado == 18
    assert len(repo.listar_movimientos(base)) == 1
    entrada = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuáles son las últimas entradas?"})
    salida = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuáles son las últimas salidas?"})
    assert "entrada de 3" in entrada.text
    assert "No hay movimientos registrados" in salida.text


def test_cancelar_conteo_impide_confirmarlo(cliente_voz):
    cliente, base = cliente_voz
    frase = "Registra tres bolsas de cemento"
    propuesta = cliente.post("/asistente-voz/tipo", data={"transcripcion": frase, "tipo": "conteo"})
    token = token_de(propuesta)
    assert "Conteo cancelado" in cliente.post("/asistente-voz/cancelar-conteo", data={"token": token}).text
    assert "No se pudo confirmar" in cliente.post("/asistente-voz/confirmar-conteo", data={"token": token}).text
    assert not repo.listar_sesiones_verificacion(base)
    assert repo.obtener_producto("P006", base).stock_registrado == 15


def test_preguntas_por_producto_con_variantes_reales(cliente_voz):
    cliente, base = cliente_voz
    for frase, esperado in [
        ("¿Cuántos productos hay registrados?", "productos activos"),
        ("¿Cuántas cajas de clavos tenemos?", "8 cajas de clavos"),
        ("¿Cuánto stock tiene el candado?", "20 candados"),
        ("¿Qué productos tienen stock bajo?", "stock bajo"),
    ]:
        assert esperado in cliente.post("/asistente-voz/interpretar", data={"transcripcion": frase}).text
    assert sum(p.stock_registrado for p in repo.listar_productos(base)) == 156


def test_conteo_concurrente_no_duplica(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.delenv("DATABASE_URL", raising=False)
    base = tmp_path / "concurrencia.db"
    inicializar_base_datos(base)
    with ThreadPoolExecutor(max_workers=2) as grupo:
        codigos = list(grupo.map(lambda _: repo.guardar_conteo_voz("P006", 3, "a" * 32, base), range(2)))
    assert codigos[0] == codigos[1]
    assert len(repo.listar_sesiones_verificacion(base)) == 1
    assert repo.obtener_producto("P006", base).stock_registrado == 15


def test_auditor_no_puede_confirmar_conteo(tmp_path, monkeypatch):
    from sivia_inventario.autenticacion import Usuario
    base = tmp_path / "permisos.db"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SIVIA_SIN_AUTENTICACION", raising=False)
    inicializar_base_datos(base)
    cuenta = Usuario(7, "auditor.prueba", "Auditor", "auditor", True)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "existen_usuarios", lambda: True)
    monkeypatch.setattr(web, "autenticar", lambda *_: cuenta)
    monkeypatch.setattr(web, "obtener_usuario", lambda *_: cuenta)
    with TestClient(web.app) as cliente:
        login = cliente.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', login.text).group(1)
        cliente.post("/login", data={"usuario": cuenta.usuario, "contrasena": "clave", "csrf_token": csrf})
        respuesta = cliente.post("/asistente-voz/confirmar-conteo", data={"token": "invalido"})
    assert respuesta.status_code == 403
    assert not repo.listar_sesiones_verificacion(base)
