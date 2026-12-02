"""Migración local explícita desde un respaldo SQLite verificado.

No se ejecuta al importar ni durante el arranque web.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from getpass import getpass
import hmac
from pathlib import Path
import re
import sqlite3
import subprocess

from psycopg import connect, sql

from sivia_inventario.autenticacion import _derivar
from sivia_inventario.base_datos import RAIZ
from sivia_inventario.migraciones_postgres import VERSION_ACTUAL
from sivia_inventario.migrar_datos_prueba import ErrorEnsayo, TABLAS, TABLAS_SERIALES


RAIZ_SQLITE = RAIZ / "datos" / "sivia.db"
RESPALDOS = RAIZ / "datos" / "respaldos"
PG_RESTORE = Path("C:/Program Files/PostgreSQL/19/bin/pg_restore.exe")


def _abrir_sqlite(ruta: Path, modo: str) -> sqlite3.Connection:
    return sqlite3.connect(ruta.resolve(strict=True).as_uri() + f"?mode={modo}", uri=True, timeout=3)


def _esquema_y_filas(conexion: sqlite3.Connection) -> tuple[dict, dict]:
    objetos = conexion.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    ).fetchall()
    tablas = {item[1] for item in objetos if item[0] == "table"}
    if tablas != set(TABLAS) | {"versiones_esquema"}:
        raise ErrorEnsayo("La estructura SQLite contiene tablas ausentes o adicionales.")
    if conexion.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ErrorEnsayo("La integridad SQLite no es correcta.")
    if conexion.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ErrorEnsayo("SQLite contiene relaciones inválidas.")
    filas = {}
    for tabla in (*TABLAS, "versiones_esquema"):
        campos = conexion.execute(f'PRAGMA table_info("{tabla}")').fetchall()
        columnas = [item[1] for item in campos]
        claves = [item[1] for item in sorted(campos, key=lambda item: item[5]) if item[5]]
        if not columnas or not claves:
            raise ErrorEnsayo(f"No se pudo verificar la tabla {tabla}.")
        orden = ",".join('"' + clave.replace('"', '""') + '"' for clave in claves)
        filas[tabla] = (tuple(columnas), conexion.execute(f'SELECT * FROM "{tabla}" ORDER BY {orden}').fetchall())
    secuencias = conexion.execute("SELECT name,seq FROM sqlite_sequence ORDER BY name").fetchall()
    return {"objetos": objetos, "secuencias": secuencias}, filas


def comprobar_respaldo_sqlite(actual: sqlite3.Connection, respaldo: sqlite3.Connection) -> dict:
    """Compara todo el contenido sin imprimir filas ni credenciales."""
    esquema_actual, filas_actuales = _esquema_y_filas(actual)
    esquema_copia, filas_copia = _esquema_y_filas(respaldo)
    if esquema_actual != esquema_copia or filas_actuales != filas_copia:
        raise ErrorEnsayo("SQLite cambió desde el respaldo; crea y ensaya un respaldo nuevo.")
    return filas_copia


def _comprobar_respaldo_pg(ruta: Path) -> None:
    archivo = ruta.resolve(strict=True)
    if not archivo.is_relative_to(RESPALDOS.resolve()) or not archivo.is_file() or archivo.suffix.lower() != ".dump":
        raise ErrorEnsayo("El respaldo PostgreSQL debe estar en datos/respaldos y ser un archivo .dump.")
    if not PG_RESTORE.is_file():
        raise ErrorEnsayo("No se encontró pg_restore de PostgreSQL 19.")
    comprobacion = subprocess.run([str(PG_RESTORE), "--list", str(archivo)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if comprobacion.returncode:
        raise ErrorEnsayo("El respaldo PostgreSQL no se pudo leer.")


def _verificar_identidad_pg(destino) -> None:
    base, direccion, puerto = destino.execute(
        "SELECT current_database(), inet_server_addr()::text, inet_server_port()"
    ).fetchone()
    if base != "sivia_inventario" or direccion not in {"127.0.0.1", "127.0.0.1/32"} or puerto != 5432:
        raise ErrorEnsayo("La conexión PostgreSQL no corresponde al destino local autorizado.")


def _copiar(destino, fuente: sqlite3.Connection, filas: dict, contrasena: str) -> dict[str, int]:
    """Opera solo dentro de la transacción del destino ya validado."""
    _verificar_identidad_pg(destino)
    for tabla in (*TABLAS, "versiones_esquema"):
        destino.execute(sql.SQL("LOCK TABLE public.{} IN ACCESS EXCLUSIVE MODE").format(sql.Identifier(tabla)))
    versiones = destino.execute("SELECT version FROM public.versiones_esquema ORDER BY version").fetchall()
    if versiones != [(VERSION_ACTUAL,)]:
        raise ErrorEnsayo("La versión del esquema PostgreSQL no es la esperada.")
    indices = {fila[0] for fila in destino.execute(
        "SELECT i.relname FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid "
        "JOIN pg_namespace n ON n.oid=i.relnamespace "
        "WHERE n.nspname='public' AND x.indisunique AND x.indisvalid"
    ).fetchall()}
    requeridos = {"idx_productos_sku_unico", "idx_productos_barras_unico",
                  "idx_usuarios_casefold", "idx_solicitudes_casefold"}
    if not requeridos <= indices:
        raise ErrorEnsayo("Faltan índices únicos requeridos en PostgreSQL.")
    for tabla in TABLAS:
        if destino.execute(sql.SQL("SELECT 1 FROM public.{} LIMIT 1").format(sql.Identifier(tabla))).fetchone():
            raise ErrorEnsayo(f"PostgreSQL contiene datos en {tabla}; no se realizará la copia.")
    resumen = {}
    for tabla in TABLAS:
        columnas, registros = filas[tabla]
        columnas_pg = [r[0] for r in destino.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",
            (tabla,),
        )]
        if set(columnas) != set(columnas_pg):
            raise ErrorEnsayo(f"Columnas incompatibles en {tabla}.")
        metadatos_sqlite = fuente.execute(f'PRAGMA table_info("{tabla}")').fetchall()
        pk_sqlite = {item[1] for item in metadatos_sqlite if item[5]}
        pk_pg = {f[0] for f in destino.execute(
            "SELECT a.attname FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid "
            "JOIN pg_namespace n ON n.oid=t.relnamespace "
            "JOIN LATERAL unnest(c.conkey) AS k(num) ON true "
            "JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.num "
            "WHERE c.contype='p' AND c.convalidated AND n.nspname='public' AND t.relname=%s",
            (tabla,),
        ).fetchall()}
        if pk_sqlite != pk_pg:
            raise ErrorEnsayo(f"Clave primaria incompatible en {tabla}.")
        definicion = fuente.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tabla,)).fetchone()[0]
        checks_sqlite = len(re.findall(r"\bCHECK\s*\(", definicion, re.IGNORECASE))
        checks_pg = destino.execute(
            "SELECT count(*) FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid "
            "JOIN pg_namespace n ON n.oid=t.relnamespace "
            "WHERE c.contype='c' AND c.convalidated AND n.nspname='public' AND t.relname=%s", (tabla,),
        ).fetchone()[0]
        if checks_pg < checks_sqlite:
            raise ErrorEnsayo(f"Faltan restricciones CHECK en {tabla}.")
        fk_sqlite = {(f[3], f[2], f[4]) for f in fuente.execute(f'PRAGMA foreign_key_list("{tabla}")')}
        fk_pg = set(destino.execute(
            "SELECT a.attname,rt.relname,ra.attname FROM pg_constraint c "
            "JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace "
            "JOIN pg_class rt ON rt.oid=c.confrelid JOIN pg_namespace rn ON rn.oid=rt.relnamespace "
            "JOIN LATERAL unnest(c.conkey,c.confkey) AS k(l,r) ON true "
            "JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.l "
            "JOIN pg_attribute ra ON ra.attrelid=rt.oid AND ra.attnum=k.r "
            "WHERE c.contype='f' AND c.convalidated AND n.nspname='public' AND rn.nspname='public' AND t.relname=%s",
            (tabla,),
        ).fetchall())
        if fk_sqlite != fk_pg:
            raise ErrorEnsayo(f"Relaciones incompatibles en {tabla}.")
        nombres = sql.SQL(", ").join(map(sql.Identifier, columnas))
        insercion = sql.SQL("INSERT INTO public.{} ({}) VALUES ({})").format(
            sql.Identifier(tabla), nombres, sql.SQL(", ").join(sql.Placeholder() for _ in columnas),
        )
        with destino.cursor() as cursor:
            cursor.executemany(insercion, registros)
        copiados = destino.execute(sql.SQL("SELECT {} FROM public.{}").format(nombres, sql.Identifier(tabla))).fetchall()
        clave = columnas.index("token" if tabla == "solicitudes_voz" else "id")
        if {r[clave]: tuple(r) for r in registros} != {r[clave]: tuple(r) for r in copiados}:
            raise ErrorEnsayo(f"La comparación de datos falló en {tabla}.")
        resumen[tabla] = len(registros)
    usuario = destino.execute(
        "SELECT rol,activo,password_hash,password_salt FROM public.usuarios WHERE usuario=%s", ("camiromero",)
    ).fetchone()
    if not usuario or usuario[0] != "administrador" or usuario[1] != 1:
        raise ErrorEnsayo("No se encontró la cuenta administradora activa esperada.")
    if not hmac.compare_digest(usuario[2], _derivar(contrasena, bytes.fromhex(usuario[3]))):
        raise ErrorEnsayo("No se pudo validar la contraseña del administrador en PostgreSQL.")
    secuencias = dict(fuente.execute("SELECT name,seq FROM sqlite_sequence"))
    for tabla in TABLAS_SERIALES:
        maximo = destino.execute(sql.SQL("SELECT COALESCE(MAX(id),0) FROM public.{}").format(sql.Identifier(tabla))).fetchone()[0]
        siguiente = max(maximo, secuencias.get(tabla, 0)) + 1
        destino.execute(sql.SQL("ALTER SEQUENCE public.{} RESTART WITH {}").format(
            sql.Identifier(f"{tabla}_id_seq"), sql.Literal(siguiente)))
    return resumen


def verificar_previo(respaldo: Path, respaldo_pg: Path) -> dict[str, int]:
    """Consulta SQLite y PostgreSQL sin escribir en ninguna base."""
    copia = respaldo.resolve(strict=True)
    if not copia.is_relative_to(RESPALDOS.resolve()) or copia == RAIZ_SQLITE.resolve() or copia.suffix.lower() != ".db":
        raise ErrorEnsayo("El origen debe ser un respaldo SQLite en datos/respaldos.")
    _comprobar_respaldo_pg(respaldo_pg)
    with closing(_abrir_sqlite(RAIZ_SQLITE, "ro")) as actual, closing(_abrir_sqlite(copia, "ro")) as fuente:
        actual.execute("BEGIN")
        fuente.execute("BEGIN")
        comprobar_respaldo_sqlite(actual, fuente)
        with connect(host="127.0.0.1", hostaddr="127.0.0.1", port=5432,
                     dbname="sivia_inventario", connect_timeout=5) as destino:
            destino.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            _verificar_identidad_pg(destino)
            versiones = destino.execute("SELECT version FROM public.versiones_esquema ORDER BY version").fetchall()
            if versiones != [(VERSION_ACTUAL,)]:
                raise ErrorEnsayo("La versión del esquema PostgreSQL no es la esperada.")
            cantidades = {}
            for tabla in TABLAS:
                total = destino.execute(sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(tabla))).fetchone()[0]
                cantidades[tabla] = total
            if any(cantidades.values()):
                raise ErrorEnsayo("PostgreSQL principal contiene datos; no se realizará la copia.")
            return cantidades


def migrar(respaldo: Path, respaldo_pg: Path, contrasena: str) -> dict[str, int]:
    """Mantiene bloqueadas ambas bases hasta validar y confirmar la copia."""
    copia = respaldo.resolve(strict=True)
    if not copia.is_relative_to(RESPALDOS.resolve()) or copia == RAIZ_SQLITE.resolve() or copia.suffix.lower() != ".db":
        raise ErrorEnsayo("El origen debe ser un respaldo SQLite en datos/respaldos.")
    _comprobar_respaldo_pg(respaldo_pg)
    with closing(_abrir_sqlite(RAIZ_SQLITE, "rw")) as actual, closing(_abrir_sqlite(copia, "ro")) as fuente:
        # Reserva SQLite durante toda la copia: impide otras escrituras, sin
        # ejecutar UPDATE ni cambiar datos. Se libera mediante rollback.
        actual.execute("BEGIN IMMEDIATE")
        try:
            fuente.execute("PRAGMA query_only=ON")
            fuente.execute("BEGIN")
            filas = comprobar_respaldo_sqlite(actual, fuente)
            with connect(host="127.0.0.1", hostaddr="127.0.0.1", port=5432,
                         dbname="sivia_inventario", connect_timeout=5) as destino:
                return _copiar(destino, fuente, filas, contrasena)
        finally:
            actual.rollback()


def main() -> None:
    parser = argparse.ArgumentParser(description="Migra SIVIA a PostgreSQL local después de comprobar respaldos.")
    parser.add_argument("--respaldo-sqlite", type=Path, required=True)
    parser.add_argument("--respaldo-postgres", type=Path, required=True)
    parser.add_argument("--solo-verificar", action="store_true", help="Comprueba los destinos sin escribir datos")
    args = parser.parse_args()
    if args.solo_verificar:
        try:
            verificar_previo(args.respaldo_sqlite, args.respaldo_postgres)
        except ErrorEnsayo as error:
            parser.exit(1, f"Verificación detenida: {error}\n")
        except Exception:
            parser.exit(1, "No se pudo verificar la conexión, las bases o los respaldos.\n")
        print("Verificación previa correcta: SQLite coincide y PostgreSQL no contiene datos de negocio.")
        return
    confirmacion = input("Escriba MIGRAR sivia_inventario para confirmar: ")
    if confirmacion != "MIGRAR sivia_inventario":
        parser.exit(1, "Operación cancelada.\n")
    contrasena = getpass("Contraseña de SIVIA de camiromero (no se mostrará): ")
    try:
        resumen = migrar(args.respaldo_sqlite, args.respaldo_postgres, contrasena)
    except ErrorEnsayo as error:
        parser.exit(1, f"Migración detenida: {error}\n")
    except Exception:
        parser.exit(1, "Migración detenida por un error de conexión o validación. Revisa la configuración sin compartir credenciales.\n")
    for tabla, cantidad in resumen.items():
        print(f"{tabla}: {cantidad}")
    print("Migración confirmada. Verifica el inicio de sesión y los datos antes de cambiar la configuración web.")


if __name__ == "__main__":
    main()
