"""Carga explícita y transaccional del catálogo ficticio en Neon de demostración."""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from psycopg import connect
from psycopg.rows import dict_row

from sivia_inventario.categorias import CATALOGO
from sivia_inventario.migraciones_postgres import VERSION_ACTUAL

CATALOGO_DEMO = Path(__file__).resolve().parents[2] / "datos/demo/catalogo_demo.json"


def validar_destino(url: str, host_esperado: str) -> None:
    """Exige el host Neon confirmado; no admite opciones libpq que redirijan."""
    try:
        partes = urlsplit(url)
        host = (partes.hostname or "").lower()
        opciones = parse_qsl(partes.query, keep_blank_values=True, strict_parsing=True)
        puerto = partes.port
    except (ValueError, TypeError) as error:
        raise ValueError("Configuración de conexión de demostración inválida.") from error
    permitido = {"sslmode", "channel_binding"}
    if (partes.scheme not in {"postgres", "postgresql"} or not host_esperado
            or host != host_esperado.lower().strip() or not host.endswith(".neon.tech")
            or not partes.path.strip("/") or partes.fragment or puerto not in (None, 5432)
            or any(k not in permitido for k, _ in opciones)
            or len({k for k, _ in opciones}) != len(opciones)
            or dict(opciones).get("sslmode") not in {"require", "verify-ca", "verify-full"}
            or unquote(partes.path).count("/") != 1):
        raise ValueError("Destino no autorizado: revisa el host Neon y SSL de la demo.")


def leer_catalogo(ruta: Path = CATALOGO_DEMO) -> list[dict]:
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    productos = datos.get("productos", [])
    oficiales = {p.id: p for p in CATALOGO}
    if datos.get("origen_stock") != "simulado" or len(productos) != 8:
        raise ValueError("El catálogo de demostración debe contener ocho productos simulados.")
    if {p.get("codigo") for p in productos} != set(oficiales):
        raise ValueError("Los códigos del catálogo de demostración no coinciden con SIVIA.")
    for p in productos:
        oficial = oficiales[p["codigo"]]
        if (p.get("nombre"), p.get("categoria"), p.get("presentacion"), p.get("unidad_conteo"), p.get("clase_ia")) != (
            oficial.producto, oficial.familia, oficial.presentacion, oficial.unidad_conteo, oficial.clase_ia
        ) or type(p.get("stock_ficticio")) is not int or p["stock_ficticio"] < 0:
            raise ValueError("El catálogo de demostración contiene datos inválidos.")
    if sum(p["stock_ficticio"] for p in productos) != 156:
        raise ValueError("El stock ficticio inicial debe sumar 156 unidades.")
    return productos


def importar_catalogo(url: str, host: str, *, confirmar: bool = False) -> tuple[int, int]:
    if not confirmar:
        raise ValueError("Confirma explícitamente que el destino es sivia-demo.")
    validar_destino(url, host)
    productos = leer_catalogo()
    with connect(url, row_factory=dict_row) as conexion:
        with conexion.cursor() as cursor:
            cursor.execute("SELECT COALESCE(MAX(version), 0) AS version FROM versiones_esquema")
            if cursor.fetchone()["version"] != VERSION_ACTUAL:
                raise ValueError("Primero aplica las migraciones PostgreSQL de SIVIA.")
            cursor.execute("LOCK TABLE productos IN SHARE ROW EXCLUSIVE MODE")
            cursor.execute("SELECT id, producto, familia, presentacion, unidad_conteo, clase_ia, origen_stock FROM productos")
            existentes = {fila["id"]: fila for fila in cursor.fetchall()}
            oficiales = {p["codigo"]: p for p in productos}
            if set(existentes) - set(oficiales):
                raise ValueError("La base contiene otros productos; no se aplicaron cambios.")
            for codigo, fila in existentes.items():
                p = oficiales[codigo]
                if (fila["producto"], fila["familia"], fila["presentacion"], fila["unidad_conteo"], fila["clase_ia"], fila["origen_stock"]) != (
                    p["nombre"], p["categoria"], p["presentacion"], p["unidad_conteo"], p["clase_ia"], "simulado"
                ):
                    raise ValueError("La base contiene productos incompatibles; no se aplicaron cambios.")
            nuevos = [p for p in productos if p["codigo"] not in existentes]
            for p in nuevos:
                cursor.execute(
                    "INSERT INTO productos (id,producto,familia,presentacion,unidad_conteo,clase_ia,stock_registrado,origen_stock) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (p["codigo"], p["nombre"], p["categoria"], p["presentacion"], p["unidad_conteo"], p["clase_ia"], p["stock_ficticio"], "simulado"),
                )
    return len(nuevos), len(existentes)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Importa productos ficticios en Neon sivia-demo.")
    parser.add_argument("--confirmar-demo", action="store_true", help="Confirma que verificaste el proyecto y host de Neon de demostración.")
    args = parser.parse_args()
    try:
        nuevos, existentes = importar_catalogo(os.getenv("DATABASE_URL", ""), os.getenv("SIVIA_DEMO_NEON_HOST", ""), confirmar=args.confirmar_demo)
    except Exception:
        parser.exit(1, "Importación detenida. Verifica la conexión, el host de demo, el esquema y que no existan productos incompatibles. No se aplicaron cambios.\n")
    print(f"Demo: {nuevos} productos insertados, {existentes} ya existentes. Los existentes no se modificaron.")


if __name__ == "__main__":
    main()
