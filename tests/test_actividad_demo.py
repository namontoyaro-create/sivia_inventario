import pytest
from sivia_inventario.base_datos import conectar, inicializar_base_datos
from sivia_inventario.importar_actividad_demo import _cargar, importar, leer_actividad
from sivia_inventario.repositorio_inventario import actividad_dashboard, listar_movimientos, listar_sesiones_verificacion


def test_actividad_dos_cargas_conservan_stock_y_etiquetas(tmp_path, monkeypatch):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    ruta = tmp_path / 'demo.db'
    inicializar_base_datos(ruta)
    with conectar(ruta) as con:
        antes = [tuple(f) for f in con.execute('SELECT id, stock_registrado FROM productos ORDER BY id').fetchall()]
        assert _cargar(con, leer_actividad()) == (5, 0)
    with conectar(ruta) as con:
        assert _cargar(con, leer_actividad()) == (0, 5)
        despues = [tuple(f) for f in con.execute('SELECT id, stock_registrado FROM productos ORDER BY id').fetchall()]
    assert antes == despues
    movimientos = listar_movimientos(ruta)
    assert len(movimientos) == 4 and all(m['simulado'] for m in movimientos)
    sesiones = listar_sesiones_verificacion(ruta)
    assert len(sesiones) == 1 and sesiones[0]['codigo'].startswith('SIM-DEMO-')
    resumen = actividad_dashboard(ruta)
    assert all(m['simulado'] for m in resumen['recientes'])
    assert any(d['simulado'] for d in resumen['por_fecha'])


def test_importador_rechaza_otro_destino():
    with pytest.raises(ValueError):
        importar('postgresql://user:pass@otro.neon.tech/neondb?sslmode=require')

def test_postgres_actividad_demo_dos_cargas_en_esquema_aislado(monkeypatch):
    import os
    from uuid import uuid4
    from urllib.parse import urlsplit
    from psycopg import connect, sql
    from psycopg.rows import dict_row
    from sivia_inventario.postgres import base_pruebas_postgres_autorizada, ConexionPostgres
    from sivia_inventario.migraciones_postgres import ESQUEMA_V1
    from sivia_inventario.importar_actividad_demo import _cargar, leer_actividad
    from sivia_inventario.importar_catalogo_demo import leer_catalogo

    if not base_pruebas_postgres_autorizada():
        pytest.skip('Requiere TEST_DATABASE_URL autorizada para sivia_pruebas')
    url = os.environ['TEST_DATABASE_URL']
    if urlsplit(url).hostname not in {'127.0.0.1', '::1'} or urlsplit(url).path != '/sivia_pruebas':
        pytest.skip('Requiere la base local sivia_pruebas')
    nombre = 'test_demo_' + uuid4().hex
    with connect(url, row_factory=dict_row) as db:
        with db.cursor() as cursor:
            cursor.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(nombre)))
            cursor.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(nombre)))
            cursor.execute(ESQUEMA_V1)
            for p in leer_catalogo():
                cursor.execute('INSERT INTO productos(id,producto,familia,presentacion,unidad_conteo,clase_ia,stock_registrado,origen_stock) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)', (p['codigo'],p['nombre'],p['categoria'],p['presentacion'],p['unidad_conteo'],p['clase_ia'],p['stock_ficticio'],'simulado'))
            antes = cursor.execute('SELECT sum(stock_registrado) AS total FROM productos').fetchone()['total']
            adaptador = ConexionPostgres(db)
            assert _cargar(adaptador, leer_actividad()) == (5, 0)
            assert _cargar(adaptador, leer_actividad()) == (0, 5)
            assert cursor.execute('SELECT sum(stock_registrado) AS total FROM productos').fetchone()['total'] == antes
            assert cursor.execute('SELECT count(*) AS n FROM movimientos_inventario').fetchone()['n'] == 4
            assert cursor.execute('SELECT count(*) AS n FROM sesiones_verificacion').fetchone()['n'] == 1
        db.rollback()

@pytest.mark.parametrize('pregunta', ['movimientos recientes', 'productos con mayor movimiento', 'verificaciones realizadas'])
def test_voz_identifica_actividad_simulada(tmp_path, monkeypatch, pregunta):
    from sivia_inventario import web
    from sivia_inventario.repositorio_inventario import actividad_dashboard, listar_movimientos, listar_sesiones_verificacion
    monkeypatch.delenv('DATABASE_URL', raising=False)
    ruta = tmp_path / 'demo.db'
    inicializar_base_datos(ruta)
    with conectar(ruta) as con:
        _cargar(con, leer_actividad())
    monkeypatch.setattr(web, 'listar_movimientos', lambda: listar_movimientos(ruta))
    monkeypatch.setattr(web, 'listar_sesiones_verificacion', lambda: listar_sesiones_verificacion(ruta))
    monkeypatch.setattr(web, 'actividad_dashboard', lambda: actividad_dashboard(ruta))
    monkeypatch.setattr(web, 'contexto_voz', lambda request, **contexto: contexto)
    resultado = web.interpretar_voz(None, transcripcion=pregunta)
    assert 'simulad' in resultado['respuesta'].lower()

def test_conflicto_revierte_toda_la_carga(tmp_path, monkeypatch):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    ruta = tmp_path / 'demo.db'
    inicializar_base_datos(ruta)
    with conectar(ruta) as con:
        con.execute("INSERT INTO sesiones_verificacion(codigo_verificacion,nombre,alcance,estado,detector) VALUES (?,?,?,?,?)", ('SIM-DEMO-VER-001','otra','otra','finalizada','yolo'))
    with pytest.raises(ValueError):
        with conectar(ruta) as con:
            _cargar(con, leer_actividad())
    assert listar_movimientos(ruta) == []


def test_destino_neon_solo_acepta_base_demo_autorizada():
    from sivia_inventario.importar_actividad_demo import HOST_DEMO
    with pytest.raises(ValueError):
        importar(f'postgresql://usuario@{HOST_DEMO}/otra_base?sslmode=require')
