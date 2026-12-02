from pathlib import Path

import pytest

from sivia_inventario.migrar_datos_prueba import _validar_destino, ensayar_migracion


@pytest.mark.parametrize("url,esquema", [
    ("postgresql://usuario@127.0.0.1/sivia_inventario", "ensayo_sivia_" + "a" * 32),
    ("postgresql://usuario@127.0.0.1/sivia_pruebas?dbname=sivia_inventario", "ensayo_sivia_" + "a" * 32),
    ("postgresql://usuario@servidor/sivia_pruebas", "ensayo_sivia_" + "a" * 32),
    ("postgresql://usuario@127.0.0.1/sivia_pruebas", "public"),
])
def test_rechaza_destinos_no_autorizados_antes_de_abrir_origen(url, esquema):
    with pytest.raises(ValueError, match="no autorizado"):
        ensayar_migracion(Path("origen-no-existente.db"), url, esquema)


def test_admite_solo_esquema_temporal_de_prueba():
    _validar_destino("postgresql://usuario@127.0.0.1/sivia_pruebas", "ensayo_sivia_" + "a" * 32)


def test_ensayo_completo_rechaza_base_principal_antes_de_conectar(monkeypatch):
    import sivia_inventario.ensayar_copia_sqlite as ensayo

    monkeypatch.setattr(ensayo, "connect", lambda *_args, **_kwargs: pytest.fail("No debe conectar"))
    with pytest.raises(ValueError, match="no autorizado"):
        ensayo.ejecutar_ensayo(Path("copia.db"), "postgresql://usuario@127.0.0.1/sivia_inventario", "prueba")


def test_rechaza_base_sqlite_incompleta_sin_conectar_postgres(tmp_path, monkeypatch):
    import sqlite3
    import sivia_inventario.migrar_datos_prueba as migrador

    origen = tmp_path / "ficticia.db"
    with sqlite3.connect(origen) as conexion:
        conexion.execute("CREATE TABLE ejemplo(id INTEGER PRIMARY KEY)")
    monkeypatch.setattr(migrador, "connect", lambda *_args, **_kwargs: pytest.fail("No debe abrir PostgreSQL"))
    with pytest.raises(ValueError, match="tablas ausentes o inesperadas"):
        ensayar_migracion(origen, "postgresql://usuario@127.0.0.1/sivia_pruebas", "ensayo_sivia_" + "a" * 32)


def test_validacion_del_respaldo_distingue_contrasena_incorrecta(tmp_path, capsys):
    from sivia_inventario.autenticacion import crear_usuario
    from sivia_inventario.base_datos import inicializar_base_datos
    from sivia_inventario.ensayar_copia_sqlite import validar_administrador_respaldo

    origen = tmp_path / "ficticia.db"
    inicializar_base_datos(origen)
    crear_usuario("camiromero", "Administradora ficticia", "administrador", "ClaveSegura10", origen)
    validar_administrador_respaldo(origen, "ClaveSegura10")
    with pytest.raises(ValueError, match="no coincide con la cuenta de este respaldo") as error:
        validar_administrador_respaldo(origen, "clave incorrecta ficticia")
    assert "clave incorrecta ficticia" not in str(error.value)
    consola = capsys.readouterr()
    assert "ClaveSegura10" not in consola.out + consola.err


def test_validacion_respaldo_distingue_error_de_calculo(tmp_path, monkeypatch):
    from sivia_inventario.autenticacion import crear_usuario
    from sivia_inventario.base_datos import inicializar_base_datos
    import sivia_inventario.ensayar_copia_sqlite as ensayo

    origen = tmp_path / "ficticia.db"
    inicializar_base_datos(origen)
    crear_usuario("camiromero", "Administradora ficticia", "administrador", "ClaveSegura10", origen)
    monkeypatch.setattr(ensayo, "_derivar", lambda *_args: (_ for _ in ()).throw(ValueError("detalle privado")))
    with pytest.raises(ValueError, match="No se pudo calcular") as error:
        ensayo.validar_administrador_respaldo(origen, "clave ficticia")
    assert "detalle privado" not in str(error.value)


def test_validacion_respaldo_rechaza_credenciales_con_formato_invalido(tmp_path):
    import sqlite3
    from sivia_inventario.ensayar_copia_sqlite import validar_administrador_respaldo

    origen = tmp_path / "ficticia.db"
    with sqlite3.connect(origen) as conexion:
        conexion.execute("CREATE TABLE usuarios(usuario TEXT, rol TEXT, activo INTEGER, password_hash TEXT, password_salt TEXT)")
        conexion.execute("INSERT INTO usuarios VALUES (?,?,?,?,?)", ("camiromero", "administrador", 1, "ficticio", "no hexadecimal"))
    with pytest.raises(ValueError, match="formato inválido"):
        validar_administrador_respaldo(origen, "clave ficticia")


def test_validacion_respaldo_rechaza_administrador_inactivo(tmp_path):
    import sqlite3
    from sivia_inventario.ensayar_copia_sqlite import validar_administrador_respaldo

    origen = tmp_path / "ficticia.db"
    with sqlite3.connect(origen) as conexion:
        conexion.execute("CREATE TABLE usuarios(usuario TEXT, rol TEXT, activo INTEGER, password_hash TEXT, password_salt TEXT)")
        conexion.execute("INSERT INTO usuarios VALUES (?,?,?,?,?)", ("camiromero", "administrador", 0, "ficticio", "ficticio"))
    with pytest.raises(ValueError, match="no está activa"):
        validar_administrador_respaldo(origen, "clave ficticia")


def test_diagnostico_informa_el_paso_sin_exponer_datos(monkeypatch, capsys):
    import sys
    import sivia_inventario.ensayar_copia_sqlite as ensayo
    from sivia_inventario.migrar_datos_prueba import ErrorEnsayo

    monkeypatch.setattr(sys, "argv", ["ensayo", "--origen", "copia.db"])
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://usuario@127.0.0.1/sivia_pruebas")
    monkeypatch.setattr(ensayo, "getpass", lambda _mensaje: "dato-privado-de-prueba")

    def fallar(_origen, _url, _clave, *, progreso):
        progreso("Copia y comprobación de tabla productos")
        raise ErrorEnsayo("Esquema incompatible en productos.")

    monkeypatch.setattr(ensayo, "ejecutar_ensayo", fallar)
    with pytest.raises(SystemExit) as salida:
        ensayo.main()
    assert salida.value.code == 1
    salida_consola = capsys.readouterr()
    assert "FALLO EN: Copia y comprobación de tabla productos" in salida_consola.err
    assert "Esquema incompatible en productos" in salida_consola.err
    assert "dato-privado-de-prueba" not in salida_consola.out + salida_consola.err


def test_diagnostico_no_publica_detalles_internos_de_errores(monkeypatch, capsys):
    import sys
    import sivia_inventario.ensayar_copia_sqlite as ensayo

    monkeypatch.setattr(sys, "argv", ["ensayo", "--origen", "copia.db"])
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://usuario@127.0.0.1/sivia_pruebas")
    monkeypatch.setattr(ensayo, "getpass", lambda _mensaje: "dato-privado-de-prueba")

    def fallar(_origen, _url, _clave, *, progreso):
        progreso("Validación del administrador de la copia")
        raise RuntimeError("dato-privado-de-prueba")

    monkeypatch.setattr(ensayo, "ejecutar_ensayo", fallar)
    with pytest.raises(SystemExit):
        ensayo.main()
    consola = capsys.readouterr()
    assert "FALLO EN: Validación del administrador de la copia" in consola.err
    assert "dato-privado-de-prueba" not in consola.out + consola.err
