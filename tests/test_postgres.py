"""Pruebas de seguridad del modo PostgreSQL; no usan DATABASE_URL de producción."""
import os
from uuid import uuid4

import pytest

from sivia_inventario import base_datos
from sivia_inventario.migraciones_postgres import VERSION_ACTUAL, aplicar_migraciones_postgres
from sivia_inventario.postgres import _eliminar_collate_nocase, _traducir, base_pruebas_postgres_autorizada, es_url_postgres, url_postgres_configurada


def test_database_url_se_toma_solo_del_entorno_y_valida_protocolo(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert url_postgres_configurada() is None
    monkeypatch.setenv("DATABASE_URL", "mysql://no-autorizado")
    with pytest.raises(RuntimeError, match="PostgreSQL"):
        url_postgres_configurada()


def test_sqlite_se_conserva_sin_database_url(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    ruta = tmp_path / "local.db"
    base_datos.inicializar_base_datos(ruta)
    assert ruta.is_file()


def test_url_postgres_explicita_solo_ejecuta_migrador_controlado(monkeypatch):
    llamadas = []
    monkeypatch.setattr(base_datos, "aplicar_migraciones_postgres", lambda url: llamadas.append(url))
    url = "postgresql://usuario:secreto@host-pruebas/base_pruebas?sslmode=require"
    assert base_datos.inicializar_base_datos(url) is None
    assert llamadas == [url]


def test_traduccion_postgres_cubre_parametros_conflictos_y_codigos():
    assert "%s" in _traducir("SELECT * FROM productos WHERE id=?")
    assert "ON CONFLICT DO NOTHING" in _traducir("INSERT OR IGNORE INTO productos(id) VALUES (?)")
    assert "LPAD" in _traducir("SELECT printf('VER-%04d', s.id) FROM sesiones_verificacion s")
    assert es_url_postgres("postgresql://host/base")
    assert not es_url_postgres("sqlite:///local.db")


def test_elimina_collate_nocase_con_las_variantes_aceptadas_sin_regex_ambigua():
    assert _eliminar_collate_nocase("SELECT usuario COLLATE NOCASE FROM usuarios") == "SELECT usuario FROM usuarios"
    assert _eliminar_collate_nocase("SELECT usuario\tCoLlAtE \nNoCaSe FROM usuarios") == "SELECT usuario FROM usuarios"
    assert _eliminar_collate_nocase("SELECT COLLATE_NOCASE") == "SELECT COLLATE_NOCASE"
    assert _eliminar_collate_nocase("SELECT usuario COLLATE") == "SELECT usuario COLLATE"


def test_elimina_collate_nocase_con_entrada_larga_no_exhibe_backtracking():
    sql = "SELECT usuario" + (" " * 20_000) + "COLLATE" + ("\t" * 20_000) + "NOCASE FROM usuarios"

    assert _eliminar_collate_nocase(sql) == "SELECT usuario FROM usuarios"


def test_insercion_postgres_recupera_el_identificador_devuelto():
    """La compatibilidad ``lastrowid`` es necesaria para usuarios y movimientos."""
    class Cursor:
        rowcount = 1

        def execute(self, texto, parametros):
            self.texto, self.parametros = texto, parametros

        def fetchone(self):
            return {"id": 42}

    class Conexion:
        def cursor(self):
            return Cursor()

    from sivia_inventario.postgres import ConexionPostgres

    resultado = ConexionPostgres(Conexion()).execute(
        "INSERT INTO usuarios(usuario,nombre,rol,password_hash,password_salt) VALUES (?,?,?,?,?)",
        ("prueba", "Prueba", "operador", "hash", "sal"),
    )
    assert resultado.lastrowid == 42


def test_valores_de_ejemplo_no_autorizan_pruebas_postgres(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://USUARIO:CLAVE@HOST_DE_SIVIA_PRUEBAS/neondb?sslmode=require")
    monkeypatch.setenv("SIVIA_TEST_NEON_HOST", "host_de_sivia_pruebas")
    assert not base_pruebas_postgres_autorizada()


@pytest.mark.parametrize("url,autorizada", [
    ("postgresql://usuario@127.0.0.1/sivia_pruebas", True),
    ("postgresql://usuario@[::1]/sivia_pruebas", True),
    ("postgresql://usuario@127.0.0.1/sivia_inventario", False),
    ("postgresql://usuario@localhost/sivia_pruebas", False),
    ("postgresql://usuario@127.0.0.1/sivia_pruebas?dbname=sivia_inventario", False),
    ("postgresql://usuario@127.0.0.1/sivia_pruebas?host=otro", False),
])
def test_autorizacion_postgres_local_exige_base_y_host_exactos(monkeypatch, url, autorizada):
    monkeypatch.setenv("TEST_DATABASE_URL", url)
    monkeypatch.delenv("SIVIA_TEST_NEON_HOST", raising=False)
    assert base_pruebas_postgres_autorizada() is autorizada


@pytest.fixture
def url_postgres_pruebas():
    if not base_pruebas_postgres_autorizada():
        pytest.skip("Requiere TEST_DATABASE_URL autorizada para PostgreSQL de pruebas")
    from urllib.parse import urlsplit
    from psycopg import connect

    url = os.environ["TEST_DATABASE_URL"]
    if urlsplit(url).hostname in {"127.0.0.1", "::1"}:
        try:
            with connect(url, connect_timeout=5) as conexion:
                base, direccion = conexion.execute(
                    "SELECT current_database(), inet_server_addr()::text"
                ).fetchone()
        except Exception:
            pytest.fail("No se pudo conectar con PostgreSQL local de pruebas; verifica la configuración.", pytrace=False)
        if base != "sivia_pruebas" or direccion not in {"127.0.0.1/32", "::1/128", "127.0.0.1", "::1"}:
            pytest.fail("La conexión no corresponde a la base local autorizada de pruebas.", pytrace=False)
    return url


def test_migracion_postgres_aislada_no_usa_database_url_de_produccion(url_postgres_pruebas):
    """Solo se activa con TEST_DATABASE_URL, nunca con DATABASE_URL."""
    assert aplicar_migraciones_postgres(url_postgres_pruebas) == VERSION_ACTUAL


def test_migracion_definitiva_logica_en_esquema_temporal_con_rollback(url_postgres_pruebas, tmp_path):
    """Ejercita la copia final solo en un esquema aislado de sivia_pruebas."""
    from contextlib import closing
    from urllib.parse import urlsplit
    from psycopg import connect, sql
    from sivia_inventario.autenticacion import crear_usuario
    from sivia_inventario.migraciones_postgres import ESQUEMA_V1
    from sivia_inventario.migracion_definitiva import _abrir_sqlite, _copiar, comprobar_respaldo_sqlite
    import sqlite3

    url = url_postgres_pruebas
    if urlsplit(url).hostname not in {"127.0.0.1", "::1"}:
        pytest.skip("Requiere exclusivamente sivia_pruebas local")
    origen = tmp_path / "origen.db"
    copia = tmp_path / "copia.db"
    base_datos.inicializar_base_datos(origen)
    crear_usuario("camiromero", "Administradora ficticia", "administrador", "ClaveSegura10", origen)
    with closing(sqlite3.connect(origen)) as fuente, closing(sqlite3.connect(copia)) as respaldo:
        fuente.backup(respaldo)
    esquema = f"ensayo_sivia_{uuid4().hex}"
    with connect(url, autocommit=True) as conexion:
        conexion.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(esquema)))
    try:
        with connect(url) as conexion:
            conexion.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(esquema)))
            for sentencia in ESQUEMA_V1.split(";"):
                if sentencia.strip():
                    conexion.execute(sentencia)
            conexion.execute("INSERT INTO versiones_esquema(version,nombre) VALUES (1,'prueba')")

        class DestinoAislado:
            def __init__(self, conexion):
                self.conexion = conexion

            def execute(self, consulta, parametros=()):
                texto = consulta if isinstance(consulta, str) else consulta.as_string(self.conexion)
                if texto == "SELECT current_database(), inet_server_addr()::text, inet_server_port()":
                    return self.conexion.execute("SELECT 'sivia_inventario', '127.0.0.1/32', 5432")
                texto = texto.replace("public.", f'"{esquema}".').replace("'public'", f"'{esquema}'")
                return self.conexion.execute(texto, parametros)

            def cursor(self):
                return self.conexion.cursor()

        # Inserciones ejecutadas por cursor también deben dirigirse al esquema
        # aislado: search_path no altera tablas calificadas, por lo que se usa
        # un cursor que reescribe únicamente el prefijo de prueba.
        class CursorAislado:
            def __init__(self, cursor):
                self.cursor = cursor

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.cursor.close()

            def executemany(self, consulta, registros):
                texto = consulta.as_string(self.cursor.connection).replace("public.", f'"{esquema}".')
                self.cursor.executemany(texto, registros)

        DestinoAislado.cursor = lambda self: CursorAislado(self.conexion.cursor())
        with closing(_abrir_sqlite(origen, "ro")) as actual, closing(_abrir_sqlite(copia, "ro")) as fuente:
            filas = comprobar_respaldo_sqlite(actual, fuente)
            with pytest.raises(ValueError, match="contraseña del administrador"):
                with connect(url) as conexion:
                    _copiar(DestinoAislado(conexion), fuente, filas, "contraseña incorrecta")
            with connect(url) as conexion:
                assert conexion.execute(sql.SQL("SELECT count(*) FROM {}.productos").format(sql.Identifier(esquema))).fetchone()[0] == 0
                resumen = _copiar(DestinoAislado(conexion), fuente, filas, "ClaveSegura10")
                assert resumen["productos"] == 8
                assert resumen["usuarios"] == 1
    finally:
        with connect(url, autocommit=True) as conexion:
            conexion.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(esquema)))


def test_ensayo_de_copia_verifica_administrador_y_rechaza_clave_incorrecta(url_postgres_pruebas, tmp_path):
    from urllib.parse import urlsplit
    from sivia_inventario.autenticacion import crear_usuario
    from sivia_inventario.ensayar_copia_sqlite import ejecutar_ensayo

    url = url_postgres_pruebas
    if urlsplit(url).hostname not in {"127.0.0.1", "::1"}:
        pytest.skip("El ensayo requiere exclusivamente sivia_pruebas local")
    origen = tmp_path / "datos" / "ficticia.db"
    base_datos.inicializar_base_datos(origen)
    crear_usuario("camiromero", "Administradora de prueba", "administrador", "ClaveSegura10", origen)
    resultado = ejecutar_ensayo(origen, url, "ClaveSegura10")
    assert resultado["usuarios"] == 1
    assert resultado["productos"] == 8
    with pytest.raises(ValueError, match="no coincide con la cuenta de este respaldo"):
        ejecutar_ensayo(origen, url, "clave incorrecta")


def test_ensayo_migracion_preserva_datos_y_rechaza_destino_no_vacio(url_postgres_pruebas, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from urllib.parse import urlsplit
    from psycopg import connect, sql
    from psycopg.rows import dict_row
    from sivia_inventario import autenticacion, repositorio_inventario as repo
    from sivia_inventario.migraciones_postgres import ESQUEMA_V1
    from sivia_inventario.migrar_datos_prueba import ensayar_migracion
    from sivia_inventario.postgres import ConexionPostgres

    url = url_postgres_pruebas
    if urlsplit(url).hostname not in {"127.0.0.1", "::1"}:
        pytest.skip("El ensayo requiere exclusivamente sivia_pruebas local")
    origen = tmp_path / "datos" / "ficticia.db"
    evidencia = tmp_path / "datos" / "evidencias" / "ficticia.jpg"
    evidencia.parent.mkdir(parents=True)
    evidencia.write_bytes(b"evidencia ficticia")
    base_datos.inicializar_base_datos(origen)
    autenticacion.crear_usuario("usuario.prueba", "Usuario prueba", "administrador", "ClaveSegura10", origen)
    solicitud = repo.crear_solicitud_movimiento("entrada de prueba", "entrada", 2, "P003", origen)
    repo.confirmar_movimiento(solicitud["token"], origen)
    codigo = repo.guardar_verificacion(
        "Prueba", "datos/evidencias/ficticia.jpg", {"P003": 2}, ruta=origen,
        conteos_yolo={"P003": 1}, raiz_evidencias=tmp_path,
    )
    stock = repo.obtener_producto("P003", origen).stock_registrado
    esquema = f"ensayo_sivia_{uuid4().hex}"
    with connect(url, autocommit=True) as conexion:
        conexion.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(esquema)))
    try:
        with connect(url) as conexion:
            conexion.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(esquema)))
            for sentencia in ESQUEMA_V1.split(";"):
                if sentencia.strip():
                    conexion.execute(sentencia)
        resultado = ensayar_migracion(origen, url, esquema)
        assert resultado["usuarios"] == 1
        assert resultado["productos"] == 8
        assert resultado["movimientos_inventario"] == 1
        assert resultado["verificaciones"] == 1
        with connect(url) as conexion:
            fila = conexion.execute(sql.SQL(
                "SELECT stock_registrado FROM {}.productos WHERE id=%s"
            ).format(sql.Identifier(esquema)), ("P003",)).fetchone()
            assert fila[0] == stock
            verificacion = conexion.execute(sql.SQL(
                "SELECT cantidad_yolo,cantidad_detectada FROM {}.verificaciones"
            ).format(sql.Identifier(esquema))).fetchone()
            assert verificacion == (1, 2)
            assert codigo.startswith("VER-")

        @contextmanager
        def conectar_esquema(_ruta):
            with connect(url, row_factory=dict_row) as conexion:
                conexion.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(esquema)))
                yield ConexionPostgres(conexion)

        monkeypatch.setattr(autenticacion, "conectar", conectar_esquema)
        assert autenticacion.autenticar("usuario.prueba", "ClaveSegura10", url).rol == "administrador"
        with pytest.raises(ValueError, match="destino no está vacío"):
            ensayar_migracion(origen, url, esquema)
    finally:
        with connect(url, autocommit=True) as conexion:
            conexion.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(esquema)))


def test_postgres_configuracion_inicial_simultanea_solo_crea_un_usuario(url_postgres_pruebas, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Barrier
    from urllib.parse import urlsplit
    from psycopg import connect, sql
    from psycopg.rows import dict_row
    from sivia_inventario import autenticacion
    from sivia_inventario.postgres import ConexionPostgres

    url = url_postgres_pruebas
    if urlsplit(url).hostname not in {"127.0.0.1", "::1"}:
        pytest.skip("Esta prueba requiere exclusivamente sivia_pruebas local")
    esquema = f"prueba_bootstrap_{uuid4().hex}"
    with connect(url, autocommit=True) as conexion:
        conexion.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(esquema)))
    try:
        with connect(url) as conexion:
            conexion.execute(sql.SQL(
                "CREATE TABLE {}.usuarios (id BIGSERIAL PRIMARY KEY, usuario TEXT UNIQUE NOT NULL, "
                "nombre TEXT NOT NULL, rol TEXT NOT NULL, password_hash TEXT NOT NULL, "
                "password_salt TEXT NOT NULL, activo SMALLINT NOT NULL DEFAULT 1)"
            ).format(sql.Identifier(esquema)))

        @contextmanager
        def conectar_esquema(_ruta):
            with connect(url, row_factory=dict_row) as conexion:
                conexion.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(esquema)))
                yield ConexionPostgres(conexion)

        monkeypatch.setattr(autenticacion, "conectar", conectar_esquema)
        barrera = Barrier(2)

        def crear(numero):
            barrera.wait(timeout=10)
            try:
                autenticacion.crear_primer_administrador(f"admin.{numero}", "Administrador prueba", "ClaveSegura10", url)
                return "creado"
            except ValueError:
                return "rechazado"

        with ThreadPoolExecutor(max_workers=2) as ejecutor:
            resultados = list(ejecutor.map(crear, (1, 2)))
        assert sorted(resultados) == ["creado", "rechazado"]
        with connect(url) as conexion:
            cantidad = conexion.execute(sql.SQL("SELECT count(*) FROM {}.usuarios").format(sql.Identifier(esquema))).fetchone()[0]
        assert cantidad == 1
        with pytest.raises(ValueError, match="configuración inicial"):
            autenticacion.crear_primer_administrador("admin.tercero", "Administrador prueba", "ClaveSegura10", url)
    finally:
        with connect(url, autocommit=True) as conexion:
            conexion.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(esquema)))


def test_operaciones_y_autenticacion_postgres_aisladas(url_postgres_pruebas):
    """Prueba real que sólo puede usar TEST_DATABASE_URL, nunca producción."""
    from sivia_inventario.autenticacion import autenticar, crear_usuario
    from sivia_inventario.repositorio_inventario import confirmar_movimiento, crear_producto, crear_solicitud_movimiento

    url = url_postgres_pruebas
    sufijo = uuid4().hex[:10]
    producto, usuario = f"TP{sufijo}", f"prueba.{sufijo}"
    aplicar_migraciones_postgres(url)
    try:
        crear_producto(producto, "Producto PostgreSQL", "Pruebas", "candado", "Unidad", 3, url)
        crear_usuario(usuario, "Usuario PostgreSQL", "operador", "ClaveSegura10", url)
        assert autenticar(usuario, "ClaveSegura10", url)
        solicitud = crear_solicitud_movimiento("Entrada de prueba", "entrada", 2, producto, url)
        assert confirmar_movimiento(solicitud["token"], url)["stock_resultante"] == 5
    finally:
        from sivia_inventario.base_datos import conectar
        with conectar(url) as conexion:
            conexion.execute("DELETE FROM movimientos_inventario WHERE producto_id=?", (producto,))
            conexion.execute("DELETE FROM solicitudes_voz WHERE producto_id=?", (producto,))
            conexion.execute("DELETE FROM productos WHERE id=?", (producto,))
            conexion.execute("DELETE FROM usuarios WHERE usuario=?", (usuario,))


@pytest.fixture
def postgres_local_aislado(url_postgres_pruebas):
    from urllib.parse import urlsplit
    from sivia_inventario.base_datos import conectar
    from sivia_inventario.repositorio_inventario import crear_producto

    url = url_postgres_pruebas
    if urlsplit(url).hostname not in {"127.0.0.1", "::1"}:
        pytest.skip("Estas pruebas requieren exclusivamente sivia_pruebas local")
    codigo = f"TP{uuid4().hex[:10]}"
    crear_producto(codigo, "Producto ficticio", "Pruebas", "candado", "Unidad", 10, url)
    try:
        yield url, codigo
    finally:
        with conectar(url) as conexion:
            sesiones = conexion.execute(
                "SELECT DISTINCT sesion_id FROM verificaciones WHERE producto_id=?", (codigo,)
            ).fetchall()
            for sesion in sesiones:
                conexion.execute("DELETE FROM verificaciones WHERE sesion_id=?", (sesion["sesion_id"],))
                conexion.execute("DELETE FROM capturas_verificacion WHERE sesion_id=?", (sesion["sesion_id"],))
                conexion.execute("DELETE FROM sesiones_verificacion WHERE id=?", (sesion["sesion_id"],))
            conexion.execute("DELETE FROM movimientos_inventario WHERE producto_id=?", (codigo,))
            conexion.execute("DELETE FROM solicitudes_voz WHERE producto_id=?", (codigo,))
            conexion.execute("DELETE FROM productos WHERE id=?", (codigo,))


def test_postgres_movimientos_entrada_salida_y_duplicado(postgres_local_aislado):
    from sivia_inventario.repositorio_inventario import (
        MovimientoNoDisponible, confirmar_movimiento, crear_solicitud_movimiento, obtener_producto,
    )
    url, codigo = postgres_local_aislado
    entrada = crear_solicitud_movimiento("entrada prueba", "entrada", 3, codigo, url)
    assert confirmar_movimiento(entrada["token"], url)["stock_resultante"] == 13
    assert confirmar_movimiento(entrada["token"], url)["duplicado"] is True
    salida = crear_solicitud_movimiento("salida prueba", "salida", 5, codigo, url)
    assert confirmar_movimiento(salida["token"], url)["stock_resultante"] == 8
    with pytest.raises(MovimientoNoDisponible):
        crear_solicitud_movimiento("salida excesiva", "salida", 9, codigo, url)
    assert obtener_producto(codigo, url).stock_registrado == 8


def test_postgres_consultas_generales_voz_usan_catalogo_y_no_modifican_stock(postgres_local_aislado, monkeypatch):
    from fastapi.testclient import TestClient
    from sivia_inventario import repositorio_inventario as repo, web
    from sivia_inventario.base_datos import conectar

    url, codigo = postgres_local_aislado
    with conectar(url) as conexion:
        conexion.execute("UPDATE productos SET stock_registrado=?,stock_minimo=? WHERE id=?", (2, 5, codigo))
    productos = repo.listar_productos(url)
    stock_antes = {p.id: p.stock_registrado for p in productos}
    monkeypatch.setenv("SIVIA_SIN_AUTENTICACION", "1")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(base_datos.sqlite3, "connect", lambda *_args, **_kwargs: pytest.fail("La consulta no debe abrir SQLite"))
    with TestClient(web.app) as cliente:
        cantidad = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuántos productos tenemos registrados?"})
        total = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuántas unidades tenemos en total?"})
        bajos = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Qué productos tienen stock bajo?"})
        especifico = cliente.post("/asistente-voz/interpretar", data={"transcripcion": f"¿Cuántos {codigo} tenemos?"})
    assert cantidad.status_code == total.status_code == bajos.status_code == especifico.status_code == 200
    assert f"Hay {len(productos)} productos activos registrados" in cantidad.text
    assert f"Hay {sum(stock_antes.values())} unidades registradas en total" in total.text
    assert f"código {codigo}, 2 unidades" in bajos.text
    assert "Actualmente tienes 2" in especifico.text
    assert {p.id: p.stock_registrado for p in repo.listar_productos(url)} == stock_antes


def test_postgres_consulta_agotados_voz_usa_base_configurada(postgres_local_aislado, monkeypatch):
    from fastapi.testclient import TestClient
    from sivia_inventario import repositorio_inventario as repo, web
    from sivia_inventario.base_datos import conectar

    url, codigo = postgres_local_aislado
    with conectar(url) as conexion:
        conexion.execute("UPDATE productos SET stock_registrado=0 WHERE id=?", (codigo,))
    monkeypatch.setenv("SIVIA_SIN_AUTENTICACION", "1")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(base_datos.sqlite3, "connect", lambda *_args, **_kwargs: pytest.fail("La consulta no debe abrir SQLite"))
    with TestClient(web.app) as cliente:
        respuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Qué productos están agotados?"})
    assert respuesta.status_code == 200
    assert f"código {codigo}, 0 unidades" in respuesta.text
    assert repo.obtener_producto(codigo, url).stock_registrado == 0


def test_postgres_sinonimos_detalles_movimientos_verificaciones_y_alertas(postgres_local_aislado, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sivia_inventario import repositorio_inventario as repo, web
    from sivia_inventario.base_datos import conectar

    url, codigo = postgres_local_aislado
    evidencia = tmp_path / "datos" / "evidencias" / "ficticia.jpg"
    evidencia.parent.mkdir(parents=True)
    evidencia.write_bytes(b"evidencia de prueba")
    sku = f"SKU-{codigo}"
    with conectar(url) as conexion:
        conexion.execute("UPDATE productos SET sku=?,precio_venta=? WHERE id=?", (sku, 25.5, codigo))
    solicitud = repo.crear_solicitud_movimiento("entrada de prueba", "entrada", 2, codigo, url)
    repo.confirmar_movimiento(solicitud["token"], url)
    verificacion = repo.guardar_verificacion(
        "Prueba", str(evidencia), {codigo: 1}, ruta=url, conteos_yolo={codigo: 1}, raiz_evidencias=tmp_path,
    )
    stock_antes = repo.obtener_producto(codigo, url).stock_registrado
    monkeypatch.setenv("SIVIA_SIN_AUTENTICACION", "1")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(base_datos.sqlite3, "connect", lambda *_args, **_kwargs: pytest.fail("No debe abrir SQLite"))
    with TestClient(web.app) as cliente:
        def consultar(texto):
            respuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": texto})
            assert respuesta.status_code == 200
            return respuesta.text

        assert "productos activos" in consultar("¿Cuáles son los productos agregados en el catálogo?")
        assert "productos activos" in consultar("¿Qué tenemos en la ferretería?")
        assert "productos activos" in consultar("Dime todos los productos del inventario")
        assert "Precio de venta: S/ 25.50" in consultar(f"Precio de {codigo}")
        assert codigo in consultar(f"Buscar SKU {sku}")
        assert "categorías activas" in consultar("¿Qué categorías hay?")
        assert "Producto ficticio" in consultar("Dime los últimos movimientos")
        assert verificacion in consultar("Mostrar verificaciones realizadas")
        assert "diferencias de alcance confirmado" in consultar("¿Cuáles son las alertas?")
        assert "No se identificó" in consultar("¿Qué tiempo hace hoy?")
        assert "ajustes por voz no están disponibles" in consultar("Ajustar inventario de 5 candados")
    assert repo.obtener_producto(codigo, url).stock_registrado == stock_antes


def test_postgres_movimientos_voz_exigen_confirmacion_y_no_se_duplican(postgres_local_aislado, monkeypatch):
    import re
    from fastapi.testclient import TestClient
    from sivia_inventario import repositorio_inventario as repo, web

    url, codigo = postgres_local_aislado
    monkeypatch.setenv("SIVIA_SIN_AUTENTICACION", "1")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(base_datos.sqlite3, "connect", lambda *_args, **_kwargs: pytest.fail("El movimiento no debe abrir SQLite"))
    with TestClient(web.app) as cliente:
        for operacion, cantidad, antes, despues in (("entrada", 2, 10, 12), ("salida", 3, 12, 9)):
            respuesta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": f"Registrar {operacion} de {cantidad} {codigo}"})
            assert respuesta.status_code == 200
            token = re.search(r'name="token" value="([^"]+)"', respuesta.text)
            assert token
            assert repo.obtener_producto(codigo, url).stock_registrado == antes
            confirmacion = cliente.post("/asistente-voz/confirmar", data={"token": token.group(1)})
            assert confirmacion.status_code == 200
            assert repo.obtener_producto(codigo, url).stock_registrado == despues
            repetida = cliente.post("/asistente-voz/confirmar", data={"token": token.group(1)})
            assert repetida.status_code == 200
            assert repo.obtener_producto(codigo, url).stock_registrado == despues
        insuficiente = cliente.post("/asistente-voz/interpretar", data={"transcripcion": f"Registrar salida de 99 {codigo}"})
        assert "No hay suficientes unidades" in insuficiente.text
        assert repo.obtener_producto(codigo, url).stock_registrado == 9


def test_postgres_salidas_concurrentes_no_permiten_stock_negativo(postgres_local_aislado):
    from concurrent.futures import ThreadPoolExecutor
    from sivia_inventario.repositorio_inventario import (
        MovimientoNoDisponible, confirmar_movimiento, crear_solicitud_movimiento, obtener_producto,
    )
    url, codigo = postgres_local_aislado
    solicitudes = [crear_solicitud_movimiento("salida", "salida", 7, codigo, url) for _ in range(2)]

    def confirmar(solicitud):
        try:
            confirmar_movimiento(solicitud["token"], url)
            return "confirmada"
        except MovimientoNoDisponible:
            return "rechazada"

    with ThreadPoolExecutor(max_workers=2) as ejecutor:
        resultados = list(ejecutor.map(confirmar, solicitudes))
    assert sorted(resultados) == ["confirmada", "rechazada"]
    assert obtener_producto(codigo, url).stock_registrado == 3


def test_postgres_captura_verificacion_historial_y_stock(postgres_local_aislado, tmp_path):
    from sivia_inventario.base_datos import conectar
    from sivia_inventario.repositorio_inventario import (
        guardar_verificacion, listar_sesiones_verificacion, obtener_producto, obtener_sesion_verificacion,
    )
    url, codigo = postgres_local_aislado
    evidencia = tmp_path / "datos" / "evidencias" / "evidencia.jpg"
    evidencia.parent.mkdir(parents=True)
    evidencia.write_bytes(b"evidencia ficticia")
    antes = obtener_producto(codigo, url).stock_registrado
    verificacion = guardar_verificacion(
        "Prueba", str(evidencia), {codigo: 2}, ruta=url,
        conteos_yolo={codigo: 1}, detector="prueba", procedencia="prueba_fisica", raiz_evidencias=tmp_path,
    )
    detalle = obtener_sesion_verificacion(verificacion, url)
    assert detalle is not None
    assert detalle["productos"][0]["cantidad_detectada"] == 2
    assert detalle["productos"][0]["cantidad_yolo"] == 1
    assert detalle["procedencia"] == "prueba_fisica"
    with conectar(url) as conexion:
        conexion.execute(
            "INSERT INTO capturas_verificacion(sesion_id,hash_imagen,ruta_evidencia,procedencia) VALUES (?,?,?,?)",
            (detalle["id"], uuid4().hex, "evidencia_ficticia.jpg", "prueba_fisica"),
        )
    filas = [item for item in listar_sesiones_verificacion(url) if item["codigo"] == verificacion]
    assert len(filas) == 1
    assert filas[0]["ruta_evidencia"] == str(evidencia)
    assert filas[0]["objetos_yolo"] == 1
    assert filas[0]["objetos_confirmados"] == 2
    assert obtener_producto(codigo, url).stock_registrado == antes


def test_postgres_restricciones_y_rollback(postgres_local_aislado):
    from psycopg import IntegrityError, connect
    from sivia_inventario.repositorio_inventario import obtener_producto

    url, codigo = postgres_local_aislado
    with pytest.raises(IntegrityError):
        with connect(url) as conexion:
            conexion.execute("UPDATE productos SET stock_registrado=-1 WHERE id=%s", (codigo,))
    assert obtener_producto(codigo, url).stock_registrado == 10
    with connect(url) as conexion:
        restricciones = conexion.execute(
            "SELECT contype FROM pg_constraint WHERE conrelid='verificaciones'::regclass"
        ).fetchall()
        indices = conexion.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename='productos'"
        ).fetchall()
    assert "f" in {fila[0] for fila in restricciones}
    assert {"idx_productos_sku_unico", "idx_productos_barras_unico"} <= {fila[0] for fila in indices}


@pytest.mark.parametrize("rol", ["administrador", "operador", "auditor"])
def test_postgres_registra_y_autentica_los_tres_roles(postgres_local_aislado, rol):
    from sivia_inventario.autenticacion import autenticar, crear_usuario
    from sivia_inventario.base_datos import conectar

    url, _codigo = postgres_local_aislado
    usuario = f"prueba.{uuid4().hex[:10]}"
    try:
        crear_usuario(usuario, "Usuario de prueba", rol, "ClaveSegura10", url)
        assert autenticar(usuario, "ClaveSegura10", url).rol == rol
    finally:
        with conectar(url) as conexion:
            conexion.execute("DELETE FROM usuarios WHERE usuario=?", (usuario,))


def _cliente_autenticado_postgres(cliente, usuario):
    import re

    pagina = cliente.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', pagina.text)
    assert token
    respuesta = cliente.post("/login", data={
        "usuario": usuario, "contrasena": "ClaveSegura10", "csrf_token": token.group(1),
    }, follow_redirects=False)
    assert respuesta.status_code == 303


@pytest.mark.parametrize("rol,tecnico,escritura", [
    ("administrador", 200, 422),
    ("operador", 403, 422),
    ("auditor", 403, 403),
])
def test_postgres_permisos_backend_roles(postgres_local_aislado, monkeypatch, rol, tecnico, escritura):
    from fastapi.testclient import TestClient
    from sivia_inventario import autenticacion, web
    from sivia_inventario.base_datos import conectar

    url, _codigo = postgres_local_aislado
    usuario = f"prueba.{uuid4().hex[:10]}"
    monkeypatch.delenv("SIVIA_SIN_AUTENTICACION", raising=False)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "existen_usuarios", lambda: autenticacion.existen_usuarios(url))
    monkeypatch.setattr(web, "autenticar", lambda nombre, clave: autenticacion.autenticar(nombre, clave, url))
    monkeypatch.setattr(web, "obtener_usuario", lambda nombre: autenticacion.obtener_usuario(nombre, url))
    monkeypatch.setattr(web, "detectores_contexto", lambda: [])
    try:
        autenticacion.crear_usuario(usuario, "Usuario ficticio", rol, "ClaveSegura10", url)
        with TestClient(web.app) as cliente:
            _cliente_autenticado_postgres(cliente, usuario)
            assert cliente.get("/verificar/tecnico").status_code == tecnico
            assert cliente.post("/verificar/guardar", data={}).status_code == escritura
            consulta = cliente.post("/asistente-voz/interpretar", data={"transcripcion": "¿Cuántos productos tenemos registrados?"})
            assert consulta.status_code == (403 if rol == "auditor" else 200)
            confirmar = cliente.post("/asistente-voz/confirmar", data={"token": "inexistente"})
            assert confirmar.status_code == (200 if rol == "administrador" else 403)
    finally:
        with conectar(url) as conexion:
            conexion.execute("DELETE FROM usuarios WHERE usuario=?", (usuario,))


def test_postgres_flujo_web_correccion_y_stock(postgres_local_aislado, tmp_path, monkeypatch):
    """El detector se simula: solo se prueba el flujo web y su persistencia."""
    import json
    import re
    from fastapi.testclient import TestClient
    from sivia_inventario import autenticacion, deteccion, preparacion_v2, repositorio_inventario as repo, web
    from sivia_inventario.base_datos import conectar

    url, codigo = postgres_local_aislado
    usuario = f"prueba.{uuid4().hex[:10]}"
    evidencia = tmp_path / "datos" / "evidencias" / "ficticia.jpg"
    evidencia.parent.mkdir(parents=True)
    evidencia.write_bytes(b"evidencia ficticia de prueba")
    anotaciones = tmp_path / "datos" / "anotaciones"
    anotaciones.mkdir()
    propuestas, registro = anotaciones / "propuestas.json", anotaciones / "registro.json"
    for archivo in (propuestas, registro):
        archivo.write_text(json.dumps({"version": 1, "imagenes": []}), encoding="utf-8")
    monkeypatch.delenv("SIVIA_SIN_AUTENTICACION", raising=False)
    monkeypatch.setattr(web, "inicializar_base_datos", lambda: None)
    monkeypatch.setattr(web, "RAIZ", tmp_path)
    monkeypatch.setattr(web, "CARPETA_EVIDENCIAS", evidencia.parent)
    monkeypatch.setattr(preparacion_v2, "RAIZ", tmp_path)
    monkeypatch.setattr(preparacion_v2, "PROPUESTAS_PENDIENTES", propuestas)
    monkeypatch.setattr(preparacion_v2, "REGISTRO_NUEVAS", registro)
    monkeypatch.setattr(web, "existen_usuarios", lambda: autenticacion.existen_usuarios(url))
    monkeypatch.setattr(web, "autenticar", lambda nombre, clave: autenticacion.autenticar(nombre, clave, url))
    monkeypatch.setattr(web, "obtener_usuario", lambda nombre: autenticacion.obtener_usuario(nombre, url))
    monkeypatch.setattr(web, "listar_productos", lambda: [repo.obtener_producto(codigo, url)])
    monkeypatch.setattr(web, "listar_productos_por_clase", lambda clase: [repo.obtener_producto(codigo, url)] if clase == "candado" else [])
    monkeypatch.setattr(web, "obtener_producto", lambda item: repo.obtener_producto(item, url))
    monkeypatch.setattr(web, "guardar_verificacion", lambda *args, **kw: repo.guardar_verificacion(*args, ruta=url, raiz_evidencias=tmp_path, **kw))
    monkeypatch.setattr(web, "detector_activo_contexto", lambda: {"id": "prueba"})
    monkeypatch.setattr(web, "detectores_contexto", lambda: [{"id": "prueba", "nombre": "Prueba", "disponible": True, "ruta": "ficticio"}])

    async def guardar_evidencia_ficticia(_archivo):
        return "datos/evidencias/ficticia.jpg", "/evidencias/ficticia.jpg"

    monkeypatch.setattr(web, "guardar_evidencia", guardar_evidencia_ficticia)
    monkeypatch.setattr(web, "guardar_resultado_anotado", lambda _ruta: ("datos/evidencias/ficticia.jpg", "/evidencias/ficticia.jpg"))
    monkeypatch.setattr(deteccion, "procesar_imagen", lambda *_args, **_kw: {
        "detecciones": [{"clase": "candado", "confianza": 0.8}],
        "conteos": {"candado": 1}, "total": 1, "imagen_resultado": str(evidencia),
    })
    try:
        autenticacion.crear_usuario(usuario, "Operador ficticio", "operador", "ClaveSegura10", url)
        with TestClient(web.app) as cliente:
            _cliente_autenticado_postgres(cliente, usuario)
            antes = repo.obtener_producto(codigo, url).stock_registrado
            resultado = cliente.post("/verificar/analizar", data={"procedencia": "prueba_fisica"})
            assert resultado.status_code == 200
            assert repo.obtener_producto(codigo, url).stock_registrado == antes
            token = re.search(r'name="revision_token" value="([^"]+)"', resultado.text)
            assert token
            guardado = cliente.post("/verificar/guardar", data={"revision_confirmada": "si",
                "revision_token": token.group(1), "alcance": "prueba parcial", "deteccion_id": "1",
                "clase_1": "candado", "confianza_1": "0.8", "producto_1": codigo,
                "producto_manual": codigo, "cantidad_manual": "1",
            }, follow_redirects=False)
            assert guardado.status_code == 303
        sesiones = repo.listar_sesiones_verificacion(url, producto_id=codigo)
        detalle = repo.obtener_sesion_verificacion(sesiones[0]["codigo"], url)
        assert detalle["productos"][0]["cantidad_yolo"] == 1
        assert detalle["productos"][0]["cantidad_detectada"] == 2
        assert repo.obtener_producto(codigo, url).stock_registrado == antes
        assert json.loads(propuestas.read_text(encoding="utf-8"))["imagenes"][0]["origen"] == "correccion_usuario"
        assert json.loads(registro.read_text(encoding="utf-8"))["imagenes"][0]["origen"] == "correccion_usuario"
    finally:
        with conectar(url) as conexion:
            conexion.execute("DELETE FROM usuarios WHERE usuario=?", (usuario,))

def test_postgres_conteo_voz_idempotente_y_stock_intacto(postgres_local_aislado):
    from concurrent.futures import ThreadPoolExecutor
    from sivia_inventario.repositorio_inventario import guardar_conteo_voz, obtener_producto, obtener_sesion_verificacion
    url, producto = postgres_local_aislado
    inicial = obtener_producto(producto, url).stock_registrado
    identificador = uuid4().hex
    with ThreadPoolExecutor(max_workers=2) as grupo:
        codigos = list(grupo.map(lambda _: guardar_conteo_voz(producto, 3, identificador, url), range(2)))
    assert codigos[0] == codigos[1]
    detalle = obtener_sesion_verificacion(codigos[0], url)
    assert detalle['productos'][0]['cantidad_detectada'] == 3
    assert detalle['productos'][0]['cantidad_yolo'] is None
    assert obtener_producto(producto, url).stock_registrado == inicial
