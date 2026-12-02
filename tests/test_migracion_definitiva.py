from contextlib import closing
import sqlite3

import pytest

from sivia_inventario.base_datos import inicializar_base_datos
from sivia_inventario.migracion_definitiva import _abrir_sqlite, _copiar, comprobar_respaldo_sqlite


def _crear_copia(origen, copia):
    with closing(sqlite3.connect(origen)) as fuente, closing(sqlite3.connect(copia)) as destino:
        fuente.backup(destino)


def test_comparacion_acepta_respaldo_identico_y_detecta_stock_distinto(tmp_path):
    origen, copia = tmp_path / "origen.db", tmp_path / "copia.db"
    inicializar_base_datos(origen)
    _crear_copia(origen, copia)
    with closing(_abrir_sqlite(origen, "ro")) as actual, closing(_abrir_sqlite(copia, "ro")) as respaldo:
        assert len(comprobar_respaldo_sqlite(actual, respaldo)["productos"][1]) == 8
    with sqlite3.connect(origen) as conexion:
        conexion.execute("UPDATE productos SET stock_registrado=stock_registrado+1 WHERE id='P003'")
    with closing(_abrir_sqlite(origen, "ro")) as actual, closing(_abrir_sqlite(copia, "ro")) as respaldo:
        with pytest.raises(ValueError, match="cambió desde el respaldo"):
            comprobar_respaldo_sqlite(actual, respaldo)


def test_comparacion_detecta_secuencia_distinta_aunque_las_filas_coincidan(tmp_path):
    origen, copia = tmp_path / "origen.db", tmp_path / "copia.db"
    inicializar_base_datos(origen)
    _crear_copia(origen, copia)
    with sqlite3.connect(origen) as conexion:
        conexion.execute("INSERT INTO sesiones_verificacion(nombre,alcance) VALUES ('temporal','prueba')")
        conexion.execute("DELETE FROM sesiones_verificacion WHERE nombre='temporal'")
    with closing(_abrir_sqlite(origen, "ro")) as actual, closing(_abrir_sqlite(copia, "ro")) as respaldo:
        with pytest.raises(ValueError, match="cambió desde el respaldo"):
            comprobar_respaldo_sqlite(actual, respaldo)


@pytest.mark.parametrize("identidad", [
    ("sivia_pruebas", "127.0.0.1/32", 5432),
    ("sivia_inventario", "192.0.2.1/32", 5432),
    ("sivia_inventario", "127.0.0.1/32", 5433),
])
def test_destino_incorrecto_se_rechaza_antes_de_bloquear_o_escribir(identidad):
    class Resultado:
        def fetchone(self):
            return identidad

    class Conexion:
        llamadas = 0

        def execute(self, _consulta, *_argumentos):
            self.llamadas += 1
            assert self.llamadas == 1
            return Resultado()

    destino = Conexion()
    with pytest.raises(ValueError, match="destino local autorizado"):
        _copiar(destino, None, {}, "contraseña ficticia")
    assert destino.llamadas == 1


def test_migracion_bloquea_escrituras_sqlite_durante_la_copia(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import sivia_inventario.migracion_definitiva as migracion

    origen = tmp_path / "datos" / "sivia.db"
    respaldos = tmp_path / "respaldos"
    respaldos.mkdir()
    copia = respaldos / "copia.db"
    inicializar_base_datos(origen)
    _crear_copia(origen, copia)
    monkeypatch.setattr(migracion, "RAIZ_SQLITE", origen)
    monkeypatch.setattr(migracion, "RESPALDOS", respaldos)
    monkeypatch.setattr(migracion, "_comprobar_respaldo_pg", lambda _ruta: None)

    @contextmanager
    def destino_ficticio(**_kwargs):
        yield object()

    def copiar(_destino, _fuente, _filas, _clave):
        with closing(sqlite3.connect(origen, timeout=0.1)) as otra:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                otra.execute("UPDATE productos SET stock_registrado=0 WHERE id='P003'")
        return {"productos": 8}

    monkeypatch.setattr(migracion, "connect", destino_ficticio)
    monkeypatch.setattr(migracion, "_copiar", copiar)
    assert migracion.migrar(copia, respaldos / "ficticio.dump", "clave ficticia") == {"productos": 8}
    with closing(sqlite3.connect(origen)) as conexion:
        assert conexion.execute("SELECT stock_registrado FROM productos WHERE id='P003'").fetchone()[0] == 20


def test_migracion_no_conecta_postgres_si_cambio_sqlite(tmp_path, monkeypatch):
    import sivia_inventario.migracion_definitiva as migracion

    origen = tmp_path / "datos" / "sivia.db"
    respaldos = tmp_path / "respaldos"
    respaldos.mkdir()
    copia = respaldos / "copia.db"
    inicializar_base_datos(origen)
    _crear_copia(origen, copia)
    with sqlite3.connect(origen) as conexion:
        conexion.execute("UPDATE productos SET stock_registrado=1 WHERE id='P003'")
    monkeypatch.setattr(migracion, "RAIZ_SQLITE", origen)
    monkeypatch.setattr(migracion, "RESPALDOS", respaldos)
    monkeypatch.setattr(migracion, "_comprobar_respaldo_pg", lambda _ruta: None)
    monkeypatch.setattr(migracion, "connect", lambda **_kwargs: pytest.fail("No debe conectar PostgreSQL"))
    with pytest.raises(ValueError, match="cambió desde el respaldo"):
        migracion.migrar(copia, respaldos / "ficticio.dump", "clave ficticia")
