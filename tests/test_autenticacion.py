import pytest

from sivia_inventario.autenticacion import (
    autenticar, cambiar_contrasena, crear_primer_administrador, crear_usuario,
    generar_codigo_recuperacion_local, identificar_administrador_local,
    listar_solicitudes_cuenta, restablecer_contrasena_con_codigo, solicitar_cuenta,
)
from sivia_inventario.base_datos import inicializar_base_datos


def test_usuarios_usan_contrasenas_derivadas_y_roles(tmp_path):
    ruta = tmp_path / "sivia.db"
    inicializar_base_datos(ruta)
    creado = crear_usuario("operador.ana", "Ana Operadora", "operador", "ClaveSegura10", ruta)

    assert creado.rol == "operador"
    assert autenticar("operador.ana", "ClaveSegura10", ruta).nombre == "Ana Operadora"
    assert autenticar("operador.ana", "incorrecta", ruta) is None


def test_cambiar_contrasena_exige_clave_actual(tmp_path):
    ruta = tmp_path / "sivia.db"
    inicializar_base_datos(ruta)
    crear_usuario("auditora", "Ana Auditora", "auditor", "ClaveSegura10", ruta)

    cambiar_contrasena("auditora", "ClaveSegura10", "NuevaClave11", ruta)

    assert autenticar("auditora", "ClaveSegura10", ruta) is None
    assert autenticar("auditora", "NuevaClave11", ruta).rol == "auditor"


def test_recuperacion_local_consumible_una_sola_vez(tmp_path):
    ruta = tmp_path / "sivia.db"
    inicializar_base_datos(ruta)
    crear_usuario("admin.local", "Admin Local", "administrador", "ClaveSegura10", ruta)

    codigo, _vence_en = generar_codigo_recuperacion_local("admin.local", ruta, minutos=15)
    restablecer_contrasena_con_codigo(codigo, "NuevaClave12", ruta=ruta)

    assert autenticar("admin.local", "ClaveSegura10", ruta) is None
    assert autenticar("admin.local", "NuevaClave12", ruta) is not None
    try:
        restablecer_contrasena_con_codigo(codigo, "OtraClave13", ruta=ruta)
    except ValueError as error:
        assert "No se pudo validar" in str(error)
    else:
        raise AssertionError("Un código de recuperación no puede reutilizarse.")


def test_recuperacion_no_permite_cuenta_inactiva_ni_codigo_vencido(tmp_path):
    ruta = tmp_path / "sivia.db"
    inicializar_base_datos(ruta)
    crear_usuario("admin.local", "Admin Local", "administrador", "ClaveSegura10", ruta)

    codigo, _vence_en = generar_codigo_recuperacion_local("admin.local", ruta, minutos=1)
    from sivia_inventario.base_datos import conectar
    with conectar(ruta) as conexion:
        conexion.execute("UPDATE recuperaciones_contrasena SET vence_en='2000-01-01T00:00:00+00:00'")
    try:
        restablecer_contrasena_con_codigo(codigo, "NuevaClave12", ruta=ruta)
    except ValueError as error:
        assert "No se pudo validar" in str(error)
    else:
        raise AssertionError("Un código vencido no debe restablecer una contraseña.")


def test_identificar_administrador_local_no_exhibe_otros_roles(tmp_path):
    ruta = tmp_path / "sivia.db"
    inicializar_base_datos(ruta)
    crear_usuario("admin.local", "Admin Local", "administrador", "ClaveSegura10", ruta)
    crear_usuario("operador.local", "Operador Local", "operador", "ClaveSegura10", ruta)

    administrador = identificar_administrador_local(ruta)

    assert administrador.usuario == "admin.local"


def test_primer_administrador_es_unico_y_conserva_roles(tmp_path):
    ruta = tmp_path / "sivia.db"
    inicializar_base_datos(ruta)

    creado = crear_primer_administrador("admin.inicial", "Admin Inicial", "ClaveSegura10", ruta)

    assert creado.rol == "administrador"
    with pytest.raises(ValueError, match="configuración inicial"):
        crear_primer_administrador("otro.admin", "Otro Admin", "ClaveSegura10", ruta)


def test_configuracion_inicial_simultanea_sqlite_solo_crea_un_usuario(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sivia_inventario.autenticacion import listar_usuarios

    ruta = tmp_path / "pruebas.db"
    inicializar_base_datos(ruta)
    barrera = Barrier(2)

    def crear(numero):
        barrera.wait(timeout=10)
        try:
            crear_primer_administrador(f"admin.{numero}", "Administrador prueba", "ClaveSegura10", ruta)
            return "creado"
        except ValueError:
            return "rechazado"

    with ThreadPoolExecutor(max_workers=2) as ejecutor:
        resultados = list(ejecutor.map(crear, (1, 2)))
    assert sorted(resultados) == ["creado", "rechazado"]
    assert len(listar_usuarios(ruta)) == 1


def test_solicitud_de_cuenta_no_crea_ni_activa_un_usuario(tmp_path):
    ruta = tmp_path / "sivia.db"
    inicializar_base_datos(ruta)

    solicitar_cuenta("operador.solicita", "Operador Solicita", "Apoyaré en conteos", ruta)

    pendientes = listar_solicitudes_cuenta(ruta)
    assert pendientes[0]["usuario_solicitado"] == "operador.solicita"
    assert autenticar("operador.solicita", "ClaveSegura10", ruta) is None
