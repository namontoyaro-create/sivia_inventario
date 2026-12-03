"""Carga actividad ficticia únicamente en la base Neon de demostración."""
from __future__ import annotations

import argparse
import json
import os
from urllib.parse import urlsplit
from pathlib import Path

from sivia_inventario.base_datos import conectar
from sivia_inventario.importar_catalogo_demo import validar_destino
from sivia_inventario.migraciones_postgres import VERSION_ACTUAL

ARCHIVO = Path(__file__).resolve().parents[2] / 'datos/demo/actividad_simulada.json'
# Endpoint de la rama del proyecto sivia-demo identificada durante su configuración.
HOST_DEMO = 'ep-calm-mouse-bf6ft2tl-pooler.c-5.us-west-2.aws.neon.tech'
PREFIJO = 'SIM-DEMO-'


def leer_actividad(ruta: Path = ARCHIVO) -> dict:
    datos = json.loads(ruta.read_text(encoding='utf-8'))
    if datos.get('destino_autorizado') != 'sivia-demo' or datos.get('simulado') is not True:
        raise ValueError('El archivo no identifica la actividad de demostración.')
    for m in datos.get('movimientos', []):
        if (m.get('origen') != 'ejemplo_simulado' or m.get('operacion') not in ('entrada', 'salida')
                or type(m.get('cantidad')) is not int or m['cantidad'] <= 0
                or m.get('producto_id') not in {f'P{i:03d}' for i in range(1, 9)}):
            raise ValueError('Movimiento de demostración inválido.')
    for v in datos.get('verificaciones', []):
        if (v.get('procedencia') != 'ejemplo_simulado' or v.get('detector') != 'manual'
                or v.get('alcance_confirmado') is not False or type(v.get('cantidad_confirmada')) is not int
                or v['cantidad_confirmada'] < 0 or v.get('producto_id') not in {f'P{i:03d}' for i in range(1, 9)}):
            raise ValueError('Verificación de demostración inválida.')
    if not datos.get('movimientos') or not datos.get('verificaciones'):
        raise ValueError('La actividad de ejemplo está incompleta.')
    return datos


def _cargar(conexion, datos: dict) -> tuple[int, int]:
    productos = {f['id']: f for f in conexion.execute('SELECT id, stock_registrado, origen_stock FROM productos').fetchall()}
    if set(productos) != {f'P{i:03d}' for i in range(1, 9)} or any(p['origen_stock'] != 'simulado' for p in productos.values()):
        raise ValueError('El destino no contiene exclusivamente el catálogo simulado previsto.')
    nuevos = existentes = 0
    for i, m in enumerate(datos['movimientos'], 1):
        producto = m['producto_id']
        stock = productos[producto]['stock_registrado']
        cantidad = m['cantidad']
        primera = m['operacion']
        intermedio = stock + cantidad if primera == 'entrada' else stock - cantidad
        if intermedio < 0:
            raise ValueError('La salida simulada excede el stock disponible.')
        for fase, operacion, anterior, resultante in (
            (1, primera, stock, intermedio),
            (2, 'salida' if primera == 'entrada' else 'entrada', intermedio, stock),
        ):
            codigo = f'{PREFIJO}MOV-{i:03d}-{fase}'
            token = codigo.lower()
            existente = conexion.execute('SELECT producto_id, operacion, cantidad, stock_anterior, stock_resultante FROM movimientos_inventario WHERE codigo_movimiento=?', (codigo,)).fetchone()
            if existente:
                if tuple(existente[k] for k in ('producto_id','operacion','cantidad')) != (producto, operacion, cantidad):
                    raise ValueError('Existe un ejemplo incompatible; no se aplicaron cambios.')
                existentes += 1
                continue
            texto = 'SIMULADO: ejemplo académico; no representa un movimiento real.'
            conexion.execute('INSERT INTO solicitudes_voz(token,transcripcion,operacion,cantidad,producto_id,estado,confirmada_en) VALUES (?,?,?,?,?, ?,CURRENT_TIMESTAMP)', (token,texto,operacion,cantidad,producto,'confirmada'))
            conexion.execute('INSERT INTO movimientos_inventario(codigo_movimiento,solicitud_token,producto_id,operacion,cantidad,stock_anterior,stock_resultante,transcripcion) VALUES (?,?,?,?,?,?,?,?)', (codigo,token,producto,operacion,cantidad,anterior,resultante,texto))
            nuevos += 1
    for i, v in enumerate(datos['verificaciones'], 1):
        codigo = f'{PREFIJO}VER-{i:03d}'
        fila = conexion.execute('SELECT id, detector, alcance_confirmado FROM sesiones_verificacion WHERE codigo_verificacion=?', (codigo,)).fetchone()
        if fila:
            detalle = conexion.execute('SELECT producto_id,cantidad_detectada,cantidad_yolo FROM verificaciones WHERE sesion_id=?', (fila['id'],)).fetchall()
            if fila['detector'] != 'manual' or fila['alcance_confirmado'] != 0 or len(detalle) != 1 or detalle[0]['producto_id'] != v['producto_id'] or detalle[0]['cantidad_detectada'] != v['cantidad_confirmada'] or detalle[0]['cantidad_yolo'] is not None:
                raise ValueError('Existe una verificaci?n incompatible.')
            existentes += 1
            continue
        resultado = conexion.execute('INSERT INTO sesiones_verificacion(codigo_verificacion,nombre,alcance,estado,detector,alcance_confirmado,finalizada_en) VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)', (codigo,'Simulado: ejemplo académico','Demostración sin evidencia física','finalizada','manual',0))
        sesion = resultado.lastrowid
        conexion.execute('INSERT INTO verificaciones(sesion_id,producto_id,stock_registrado,cantidad_detectada,cantidad_yolo,diferencia,estado) VALUES (?,?,?,?,?,?,?)', (sesion,v['producto_id'],productos[v['producto_id']]['stock_registrado'],v['cantidad_confirmada'],None,0,'no_concluyente'))
        nuevos += 1
    despues = {f['id']: f['stock_registrado'] for f in conexion.execute('SELECT id,stock_registrado FROM productos').fetchall()}
    if despues != {k: v['stock_registrado'] for k, v in productos.items()}:
        raise ValueError('El stock cambió durante la operación; se canceló la transacción.')
    return nuevos, existentes


def importar(url: str) -> tuple[int, int]:
    validar_destino(url, HOST_DEMO)
    if urlsplit(url).path != '/neondb':
        raise ValueError('La base no coincide con la demo autorizada.')
    datos = leer_actividad()
    with conectar(url) as conexion:
        conexion.execute('LOCK TABLE productos, solicitudes_voz, movimientos_inventario, sesiones_verificacion, verificaciones IN SHARE ROW EXCLUSIVE MODE')
        version = conexion.execute('SELECT COALESCE(MAX(version),0) AS version FROM versiones_esquema').fetchone()
        if version['version'] != VERSION_ACTUAL:
            raise ValueError('El esquema de demostraci?n no est? actualizado.')
        return _cargar(conexion, datos)


def main() -> None:
    parser = argparse.ArgumentParser(description='Carga ejemplos simulados únicamente en sivia-demo.')
    parser.add_argument('--confirmar-demo', action='store_true')
    args = parser.parse_args()
    if not args.confirmar_demo:
        parser.exit(1, 'Se requiere --confirmar-demo.\n')
    try:
        nuevos, existentes = importar(os.environ.get('DATABASE_URL', ''))
    except Exception:
        parser.exit(1, 'Carga cancelada. Comprueba destino de demo, esquema, datos y conexión. No se aplicaron cambios.\n')
    print(f'Actividad simulada: {nuevos} registros agregados; {existentes} ya existían. Stock conservado.')


if __name__ == '__main__':
    main()
