"""Ensayo aislado de copia SQLite → PostgreSQL; no admite la base principal."""
from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from psycopg import connect, sql
from sivia_inventario.base_datos import RAIZ


TABLAS = (
    "productos", "usuarios", "sesiones_verificacion", "capturas_verificacion",
    "verificaciones", "solicitudes_voz", "movimientos_inventario",
    "recuperaciones_contrasena", "solicitudes_cuenta",
)
TABLAS_SERIALES = (
    "usuarios", "sesiones_verificacion", "capturas_verificacion", "verificaciones",
    "movimientos_inventario", "recuperaciones_contrasena", "solicitudes_cuenta",
)


class ErrorEnsayo(ValueError):
    """Error de validación con mensaje fijo, seguro para mostrar en consola."""


def _validar_destino(url: str, esquema: str) -> None:
    """Solo ensayos locales en un esquema aislado expresamente identificado."""
    partes = urlsplit(url)
    if (partes.scheme not in {"postgres", "postgresql"}
            or partes.hostname not in {"127.0.0.1", "::1"}
            or partes.path != "/sivia_pruebas" or partes.query or partes.fragment
            or not re.fullmatch(r"ensayo_sivia_[a-f0-9]{32}", esquema)):
        raise ErrorEnsayo("Destino de ensayo no autorizado.")


def ensayar_migracion(origen: Path, url: str, esquema: str, *, progreso=None) -> dict[str, int]:
    """Copia datos a un esquema de prueba vacío, en una transacción PostgreSQL.

    No copia versiones_esquema: las versiones de SQLite y PostgreSQL son
    independientes. La herramienta no crea ni modifica el esquema destino.
    """
    informar = progreso if progreso is not None else lambda _paso: None
    informar("Validación de la copia SQLite")
    _validar_destino(url, esquema)
    ruta = Path(origen).resolve(strict=True)
    if ruta == (RAIZ / "datos" / "sivia.db").resolve():
        raise ErrorEnsayo("El ensayo requiere una copia, no la base original.")
    uri = ruta.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as fuente:
        fuente.execute("PRAGMA query_only=ON")
        fuente.execute("BEGIN")
        if fuente.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ErrorEnsayo("Falló la integridad de la base de origen.")
        if fuente.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ErrorEnsayo("La base de origen contiene relaciones inválidas.")
        tablas_origen = {fila[0] for fila in fuente.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        if tablas_origen != set(TABLAS) | {"versiones_esquema"}:
            raise ErrorEnsayo("La base de origen contiene tablas ausentes o inesperadas.")
        informar("Conexión y verificación del destino PostgreSQL")
        with connect(url) as destino:
            base, direccion = destino.execute("SELECT current_database(), inet_server_addr()::text").fetchone()
            if base != "sivia_pruebas" or direccion not in {"127.0.0.1", "127.0.0.1/32", "::1", "::1/128"}:
                raise ErrorEnsayo("Destino de ensayo no autorizado.")
            # Evita una comprobación vacía seguida por inserciones concurrentes.
            for tabla in TABLAS:
                destino.execute(sql.SQL("LOCK TABLE {}.{} IN ACCESS EXCLUSIVE MODE").format(
                    sql.Identifier(esquema), sql.Identifier(tabla)))
            resumen: dict[str, int] = {}
            for tabla in TABLAS:
                informar(f"Copia y comprobación de tabla {tabla}")
                columnas = [fila[1] for fila in fuente.execute(f'PRAGMA table_info("{tabla}")')]
                columnas_destino = [fila[0] for fila in destino.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                    (esquema, tabla),
                )]
                if not columnas or set(columnas) != set(columnas_destino):
                    raise ErrorEnsayo(f"Esquema incompatible en {tabla}.")
                claves_origen = {(fila[3], fila[2], fila[4]) for fila in fuente.execute(
                    f'PRAGMA foreign_key_list("{tabla}")'
                )}
                claves_destino = set(destino.execute(
                    "SELECT a.attname, rt.relname, ra.attname "
                    "FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid "
                    "JOIN pg_namespace n ON n.oid=t.relnamespace "
                    "JOIN pg_class rt ON rt.oid=c.confrelid "
                    "JOIN pg_namespace rn ON rn.oid=rt.relnamespace "
                    "JOIN LATERAL unnest(c.conkey,c.confkey) AS k(local_id,remote_id) ON true "
                    "JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.local_id "
                    "JOIN pg_attribute ra ON ra.attrelid=rt.oid AND ra.attnum=k.remote_id "
                    "WHERE c.contype='f' AND n.nspname=%s AND rn.nspname=%s AND t.relname=%s",
                    (esquema, esquema, tabla),
                ).fetchall())
                if claves_origen != claves_destino:
                    raise ErrorEnsayo(f"Relaciones incompatibles en {tabla}.")
                if destino.execute(sql.SQL("SELECT 1 FROM {}.{} LIMIT 1").format(
                    sql.Identifier(esquema), sql.Identifier(tabla))).fetchone():
                    raise ErrorEnsayo(f"El destino no está vacío: {tabla}.")
                seleccion = sql.SQL(", ").join(map(sql.Identifier, columnas)).as_string(destino)
                filas = fuente.execute(f'SELECT {seleccion} FROM "{tabla}"')
                insercion = sql.SQL("INSERT INTO {}.{} ({}) VALUES ({})").format(
                    sql.Identifier(esquema), sql.Identifier(tabla),
                    sql.SQL(", ").join(map(sql.Identifier, columnas)),
                    sql.SQL(", ").join(sql.Placeholder() for _ in columnas),
                )
                contador = 0
                with destino.cursor() as cursor:
                    while lote := filas.fetchmany(500):
                        cursor.executemany(insercion, lote)
                        contador += len(lote)
                total = destino.execute(sql.SQL("SELECT count(*) FROM {}.{}").format(
                    sql.Identifier(esquema), sql.Identifier(tabla))).fetchone()[0]
                if total != contador:
                    raise ErrorEnsayo(f"El conteo no coincide en {tabla}.")
                filas_origen = fuente.execute(f'SELECT {seleccion} FROM "{tabla}"').fetchall()
                filas_destino = destino.execute(sql.SQL("SELECT {} FROM {}.{}").format(
                    sql.SQL(", ").join(map(sql.Identifier, columnas)),
                    sql.Identifier(esquema), sql.Identifier(tabla),
                )).fetchall()
                # La comparación permanece en memoria y nunca imprime filas,
                # particularmente las credenciales derivadas de los usuarios.
                clave = columnas.index("token" if tabla == "solicitudes_voz" else "id")
                if {fila[clave]: tuple(fila) for fila in filas_origen} != {
                    fila[clave]: tuple(fila) for fila in filas_destino
                }:
                    raise ErrorEnsayo(f"Los datos no coinciden en {tabla}.")
                resumen[tabla] = contador
            informar("Comprobación de existencias")
            stock_origen = fuente.execute("SELECT COALESCE(SUM(stock_registrado),0) FROM productos").fetchone()[0]
            stock_destino = destino.execute(sql.SQL("SELECT COALESCE(SUM(stock_registrado),0) FROM {}.productos").format(
                sql.Identifier(esquema))).fetchone()[0]
            if stock_origen != stock_destino:
                raise ErrorEnsayo("El stock total no coincide.")
            existencias_origen = dict(fuente.execute("SELECT id, stock_registrado FROM productos"))
            existencias_destino = dict(destino.execute(sql.SQL("SELECT id, stock_registrado FROM {}.productos").format(
                sql.Identifier(esquema))).fetchall())
            if existencias_origen != existencias_destino:
                raise ErrorEnsayo("Las existencias por producto no coinciden.")
            informar("Ajuste de secuencias de prueba")
            for tabla in TABLAS_SERIALES:
                siguiente = destino.execute(sql.SQL("SELECT COALESCE(MAX(id),0)+1 FROM {}.{}").format(
                    sql.Identifier(esquema), sql.Identifier(tabla))).fetchone()[0]
                destino.execute(sql.SQL("ALTER SEQUENCE {}.{} RESTART WITH {}").format(
                    sql.Identifier(esquema), sql.Identifier(f"{tabla}_id_seq"), sql.Literal(siguiente)))
            return resumen


def main() -> None:
    import os

    parser = argparse.ArgumentParser(description="Ensayo aislado; nunca escribe en la base principal.")
    parser.add_argument("--origen", required=True, type=Path, help="Copia SQLite ficticia de prueba")
    parser.add_argument("--esquema", required=True, help="Esquema aislado de ensayo ya preparado")
    args = parser.parse_args()
    try:
        resultado = ensayar_migracion(args.origen, os.getenv("TEST_DATABASE_URL", ""), args.esquema)
    except Exception:
        parser.exit(1, "No se pudo completar el ensayo. Revisa la integridad y configuración del destino de prueba.\n")
    for tabla, cantidad in resultado.items():
        print(f"{tabla}: {cantidad} registros")


if __name__ == "__main__":
    main()
