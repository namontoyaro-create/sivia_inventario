"""Consultas de voz contra una base SQLite ficticia y aislada."""

from fastapi.testclient import TestClient

from sivia_inventario import repositorio_inventario as repo, web
from sivia_inventario.base_datos import conectar, inicializar_base_datos
from sivia_inventario.asistente_voz_logica import interpretar_instruccion


def test_frases_de_preguntas_frecuentes():
    ejemplos = {
        "¿Qué haces?": "ayuda",
        "¿Cuántos productos hay?": "productos",
        "¿Qué hay en el inventario?": "catalogo",
        "¿Cuánto stock tenemos?": "unidades",
        "¿Cuál es el stock total?": "unidades",
        "¿Qué productos tienen stock bajo?": "stock_bajo",
        "¿Qué productos están agotados?": "agotados",
        "¿Cuáles son los movimientos recientes?": "movimientos",
        "¿Cuáles son los productos con mayor movimiento?": "mayor_movimiento",
    }
    for frase, operacion in ejemplos.items():
        resultado = interpretar_instruccion(frase)
        assert (resultado.tipo, resultado.operacion) == ("consulta_general", operacion)
    assert interpretar_instruccion("¿Cuánto queda del P003?").tipo == "consulta"
    assert interpretar_instruccion("Registrar salida de cinco candados").tipo == "movimiento"


def test_variantes_registrado_transcripcion_y_consulta_especifica(tmp_path, monkeypatch):
    import io
    import wave
    base = tmp_path / "inventario.db"
    inicializar_base_datos(base)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "listar_productos", lambda: repo.listar_productos(base))
    monkeypatch.setattr(web, "listar_movimientos", lambda: repo.listar_movimientos(base))
    monkeypatch.setattr(web, "buscar_productos_voz", lambda texto: repo.buscar_productos_voz(texto, base))
    contenido = io.BytesIO()
    with wave.open(contenido, "wb") as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * 16000)
    productos = repo.listar_productos(base)
    with TestClient(web.app) as cliente:
        for frase in ("¿Cuántos productos tenemos registrado?", "¿Cuántos productos tenemos registrados?"):
            escrito = cliente.post("/asistente-voz/interpretar", data={"transcripcion": frase})
            monkeypatch.setattr(web, "transcribir_audio", lambda _ruta, texto=frase: texto)
            transcrito = cliente.post("/asistente-voz/transcribir", files={"audio": ("voz.wav", contenido.getvalue(), "audio/wav")})
            assert transcrito.status_code == 200
            dictado = cliente.post("/asistente-voz/interpretar", data={"transcripcion": transcrito.json()["transcripcion"]})
            esperado = f"Hay {len(productos)} productos activos registrados en el catálogo"
            assert esperado in escrito.text and esperado in dictado.text
            assert 'data-hablar="' in dictado.text and esperado in dictado.text
        respuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuánto stock tiene el candado?"})
        assert "Actualmente tienes" in respuesta.text and "candado" in respuesta.text.lower()


def test_consultas_de_voz_usan_stock_real_y_no_modifican_datos(tmp_path, monkeypatch):
    base = tmp_path / "inventario_prueba.db"
    inicializar_base_datos(base)
    with conectar(base) as conexion:
        conexion.execute("UPDATE productos SET stock_registrado=0 WHERE id=?", ("P001",))
        conexion.execute("UPDATE productos SET stock_registrado=2,stock_minimo=5 WHERE id=?", ("P003",))
    productos = repo.listar_productos(base)
    stock_antes = {p.id: p.stock_registrado for p in productos}
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "listar_productos", lambda: repo.listar_productos(base))
    monkeypatch.setattr(web, "buscar_productos_voz", lambda texto: repo.buscar_productos_voz(texto, base))
    monkeypatch.setattr(web, "listar_movimientos", lambda: repo.listar_movimientos(base))
    monkeypatch.setattr(web, "actividad_dashboard", lambda: repo.actividad_dashboard(base))

    with TestClient(web.app) as cliente:
        total_productos = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuántos productos tenemos registrados?"})
        total_unidades = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuántas unidades tenemos en total?"})
        candados = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuántos candados tenemos?"})
        bajos = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Qué productos tienen stock bajo?"})
        agotados = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Qué productos están agotados?"})
        pregunta_codigo = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuánto queda del P003?"})
        resumen = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Qué hay en el inventario?"})
        mayores = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuáles son los productos con mayor movimiento?"})

    assert all(r.status_code == 200 for r in (total_productos, total_unidades, candados, bajos, agotados))
    assert f"Hay {len(productos)} productos activos registrados" in total_productos.text
    assert f"{sum(stock_antes.values())} unidades de stock en total" in total_productos.text
    assert "Actualmente tienes 2 candados" in pregunta_codigo.text
    assert "P003" in resumen.text
    assert "No hay movimientos confirmados" in mayores.text
    assert f"Hay {sum(stock_antes.values())} unidades registradas en total" in total_unidades.text
    assert "Actualmente tienes 2 candados registrados" in candados.text
    assert "Productos con stock bajo:" in bajos.text and "código P003, 2 unidades" in bajos.text
    assert "Productos agotados:" in agotados.text and "código P001, 0 unidades" in agotados.text
    assert 'id="texto-transcripcion"' in total_productos.text
    assert "data-hablar=" in total_productos.text
    assert {p.id: p.stock_registrado for p in repo.listar_productos(base)} == stock_antes
    assert repo.listar_movimientos(base) == []


def test_consulta_sin_alertas_informa_que_no_hay_productos(tmp_path, monkeypatch):
    base = tmp_path / "inventario_prueba.db"
    inicializar_base_datos(base)
    with conectar(base) as conexion:
        conexion.execute("UPDATE productos SET stock_registrado=10,stock_minimo=1")
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "listar_productos", lambda: repo.listar_productos(base))
    monkeypatch.setattr(web, "listar_movimientos", lambda: [])
    with TestClient(web.app) as cliente:
        respuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Qué productos tienen stock bajo?"})
    assert "No hay productos activos con stock bajo." in respuesta.text


def test_sinonimos_detalles_movimientos_y_verificaciones_con_datos_ficticios(tmp_path, monkeypatch):
    base = tmp_path / "datos" / "prueba.db"
    evidencia = tmp_path / "datos" / "evidencias" / "prueba.jpg"
    evidencia.parent.mkdir(parents=True)
    evidencia.write_bytes(b"evidencia ficticia")
    inicializar_base_datos(base)
    with conectar(base) as conexion:
        conexion.execute(
            "UPDATE productos SET sku=?,marca=?,modelo=?,tamano=?,precio_venta=? WHERE id=?",
            ("SKU-CAND-TEST", "Marca ficticia", "Modelo ficticio", "40 mm", 25.5, "P003"),
        )
    solicitud = repo.crear_solicitud_movimiento("entrada prueba", "entrada", 2, "P003", base)
    repo.confirmar_movimiento(solicitud["token"], base)
    codigo_verificacion = repo.guardar_verificacion(
        "Prueba", "datos/evidencias/prueba.jpg", {"P003": 1}, ruta=base,
        conteos_yolo={"P003": 1}, raiz_evidencias=tmp_path,
    )
    stock_antes = {p.id: p.stock_registrado for p in repo.listar_productos(base)}
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "listar_productos", lambda: repo.listar_productos(base))
    monkeypatch.setattr(web, "buscar_productos_voz", lambda texto: repo.buscar_productos_voz(texto, base))
    monkeypatch.setattr(web, "listar_movimientos", lambda: repo.listar_movimientos(base))
    monkeypatch.setattr(web, "listar_sesiones_verificacion", lambda: repo.listar_sesiones_verificacion(base))
    monkeypatch.setattr(web, "listar_alertas", lambda: repo.listar_alertas(base))

    with TestClient(web.app) as cliente:
        def consultar(texto):
            respuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": texto})
            assert respuesta.status_code == 200
            return respuesta.text

        for pregunta in ("¿Cuáles son los productos agregados en el catálogo?", "¿Qué tenemos en la ferretería?", "Dime todos los productos del inventario"):
            assert "Hay 8 productos activos" in consultar(pregunta)
        detalles = consultar("Dime el precio del candado P003")
        assert "Precio de venta: S/ 25.50" in detalles
        assert "Marca ficticia" in detalles and "40 mm" in detalles
        assert "P003" in consultar("Buscar SKU SKU-CAND-TEST")
        assert "P003" in consultar("Buscar productos de categoría cerrajería")
        assert "Cerrajería" in consultar("¿Qué categorías hay?")
        assert "entrada de 2 de Candado" in consultar("Dime los últimos movimientos")
        assert codigo_verificacion in consultar("Mostrar verificaciones realizadas")
        assert "diferencias de alcance confirmado" in consultar("¿Cuáles son las alertas?")
        assert "No se identificó" in consultar("¿Qué tiempo hace hoy?")
        ajuste = consultar("Ajustar inventario de 5 candados")
        assert "ajustes por voz no están disponibles" in ajuste
        assert "Confirmar operación" not in ajuste
    assert {p.id: p.stock_registrado for p in repo.listar_productos(base)} == stock_antes

def test_voz_cajas_y_bolsas_de_clavos(tmp_path, monkeypatch):
    base = tmp_path / 'voz.db'
    inicializar_base_datos(base)
    monkeypatch.setattr(web, 'inicializar_base_datos', lambda: None)
    monkeypatch.setattr(web, 'listar_movimientos', lambda: [])
    monkeypatch.setattr(web, 'buscar_productos_voz', lambda texto: repo.buscar_productos_voz(texto, base))
    with TestClient(web.app) as cliente:
        for pregunta, cantidad, presentacion in [
            ('¿Cuántos productos de caja de clavos tenemos?', '8', 'Caja'),
            ('¿Cuántos clavos de bolsa tenemos registrados?', '30', 'Bolsa'),
        ]:
            respuesta = cliente.post('/asistente-voz/interpretar', data={'transcripcion': pregunta})
            assert respuesta.status_code == 200
            assert f'Actualmente tienes {cantidad}' in respuesta.text
            assert f'Presentación: {presentacion}' in respuesta.text
