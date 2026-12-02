"""Ensayo local de migración a un esquema temporal de sivia_pruebas."""
from __future__ import annotations

import argparse
from contextlib import closing
from getpass import getpass
import hmac
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from psycopg import Error as ErrorPostgres, OperationalError, connect, sql

from sivia_inventario.autenticacion import _derivar
from sivia_inventario.base_datos import RAIZ
from sivia_inventario.migraciones_postgres import ESQUEMA_V1
from sivia_inventario.migrar_datos_prueba import ErrorEnsayo, _validar_destino, ensayar_migracion


def validar_administrador_respaldo(origen: Path, contrasena: str) -> None:
    """Comprueba la clave en la copia, sin imprimir ni modificar credenciales."""
    ruta = Path(origen).resolve(strict=True)
    if ruta == (RAIZ / "datos" / "sivia.db").resolve():
        raise ErrorEnsayo("Utiliza un respaldo, no la base SQLite original.")
    with closing(sqlite3.connect(ruta.as_uri() + "?mode=ro", uri=True)) as conexion:
        conexion.execute("PRAGMA query_only=ON")
        usuario = conexion.execute(
            "SELECT rol, activo, password_hash, password_salt FROM usuarios WHERE usuario=?",
            ("camiromero",),
        ).fetchone()
    if not usuario or usuario[0] != "administrador" or usuario[1] != 1:
        raise ErrorEnsayo("La cuenta administradora no está activa en este respaldo.")
    try:
        sal = bytes.fromhex(str(usuario[3]))
    except (TypeError, ValueError):
        raise ErrorEnsayo("Las credenciales de la cuenta en el respaldo tienen un formato inválido.") from None
    try:
        coincide = hmac.compare_digest(str(usuario[2]), _derivar(contrasena, sal))
    except (TypeError, ValueError):
        raise ErrorEnsayo("No se pudo calcular la verificación de contraseña en este entorno.") from None
    if not coincide:
        raise ErrorEnsayo("La contraseña introducida no coincide con la cuenta de este respaldo SQLite.")


def ejecutar_ensayo(origen: Path, url: str, contrasena: str, *, progreso=None) -> dict[str, int]:
    """Ejecuta el ensayo y retira únicamente el esquema creado por esta llamada."""
    esquema = f"ensayo_sivia_{uuid4().hex}"
    informar = progreso if progreso is not None else lambda _paso: None
    informar("Validación del destino de prueba")
    _validar_destino(url, esquema)
    informar("Validación del administrador en el respaldo SQLite")
    validar_administrador_respaldo(origen, contrasena)
    informar("Conexión inicial con PostgreSQL de prueba")
    with connect(url, autocommit=True) as conexion:
        base, direccion = conexion.execute("SELECT current_database(), inet_server_addr()::text").fetchone()
        if base != "sivia_pruebas" or direccion not in {"127.0.0.1", "127.0.0.1/32", "::1", "::1/128"}:
            raise ErrorEnsayo("Destino de prueba no autorizado.")
        informar("Creación del esquema temporal")
        conexion.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(esquema)))
    try:
        informar("Preparación de tablas temporales")
        with connect(url) as conexion:
            conexion.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(esquema)))
            for sentencia in ESQUEMA_V1.split(";"):
                if sentencia.strip():
                    conexion.execute(sentencia)
        resumen = ensayar_migracion(origen, url, esquema, progreso=informar)
        informar("Validación del administrador copiado en PostgreSQL")
        with connect(url) as conexion:
            usuario = conexion.execute(sql.SQL(
                "SELECT rol, activo, password_hash, password_salt FROM {}.usuarios WHERE usuario=%s"
            ).format(sql.Identifier(esquema)), ("camiromero",)).fetchone()
            if not usuario or usuario[0] != "administrador" or usuario[1] != 1:
                raise ErrorEnsayo("No se encontró la cuenta administradora activa esperada.")
            try:
                sal = bytes.fromhex(usuario[3])
            except (TypeError, ValueError):
                raise ErrorEnsayo("Las credenciales copiadas a PostgreSQL tienen un formato inválido.") from None
            try:
                coincide = hmac.compare_digest(usuario[2], _derivar(contrasena, sal))
            except (TypeError, ValueError):
                raise ErrorEnsayo("No se pudo calcular la verificación de contraseña en este entorno.") from None
            if not coincide:
                raise ErrorEnsayo("La contraseña validada en SQLite no coincide en PostgreSQL.")
        return resumen
    finally:
        try:
            with connect(url, autocommit=True) as conexion:
                conexion.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(esquema)))
        except Exception:
            informar("Limpieza del esquema temporal; puede requerir revisión")
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Ensaya la migración únicamente en sivia_pruebas.")
    parser.add_argument("--origen", type=Path, required=True, help="Copia respaldada de SQLite")
    args = parser.parse_args()
    url = os.getenv("TEST_DATABASE_URL", "")
    paso_actual = "Validación del destino de prueba"

    def informar(paso: str) -> None:
        nonlocal paso_actual
        paso_actual = paso
        print(f"PASO: {paso}", flush=True)

    try:
        _validar_destino(url, "ensayo_sivia_" + "0" * 32)
        contrasena = getpass("Contraseña actual de camiromero (no se mostrará): ")
        resumen = ejecutar_ensayo(args.origen, url, contrasena, progreso=informar)
    except ErrorEnsayo as error:
        parser.exit(1, f"FALLO EN: {paso_actual}\nMOTIVO: {error}\nNo se migró la base principal.\n")
    except FileNotFoundError:
        parser.exit(1, f"FALLO EN: {paso_actual}\nMOTIVO: No se encontró la copia SQLite.\nNo se migró la base principal.\n")
    except OperationalError:
        parser.exit(1, f"FALLO EN: {paso_actual}\nMOTIVO: No se pudo conectar a PostgreSQL de prueba.\nNo se migró la base principal.\n")
    except ErrorPostgres as error:
        estado = error.sqlstate if error.sqlstate and len(error.sqlstate) == 5 and error.sqlstate.isalnum() else "no disponible"
        parser.exit(1, f"FALLO EN: {paso_actual}\nMOTIVO: PostgreSQL rechazó la operación (código SQLSTATE {estado}).\nNo se migró la base principal.\n")
    except sqlite3.Error:
        parser.exit(1, f"FALLO EN: {paso_actual}\nMOTIVO: No se pudo leer o validar la copia SQLite.\nNo se migró la base principal.\n")
    except Exception:
        parser.exit(1, f"FALLO EN: {paso_actual}\nMOTIVO: Error inesperado; revisa este paso sin compartir credenciales.\nNo se migró la base principal.\n")
    for tabla, cantidad in resumen.items():
        print(f"{tabla}: {cantidad}")
    print("ENSAYO CORRECTO: relaciones y existencias comprobadas; acceso de camiromero validado.")


if __name__ == "__main__":
    main()
