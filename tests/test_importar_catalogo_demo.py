import pytest

from sivia_inventario import importar_catalogo_demo as demo


def test_catalogo_tiene_ocho_productos_y_156_unidades_ficticias():
    productos = demo.leer_catalogo()
    assert len(productos) == 8
    assert sum(p['stock_ficticio'] for p in productos) == 156


@pytest.mark.parametrize('url,host', [
    ('postgresql://u@otro.neon.tech/demo?sslmode=require', 'proyecto.neon.tech'),
    ('postgresql://u@proyecto.neon.tech/demo?sslmode=disable', 'proyecto.neon.tech'),
    ('postgresql://u@proyecto.neon.tech/demo?sslmode=require&host=otro', 'proyecto.neon.tech'),
    ('postgresql://u@127.0.0.1/sivia_inventario?sslmode=require', '127.0.0.1'),
])
def test_rechaza_destinos_no_autorizados(url, host):
    with pytest.raises(ValueError):
        demo.validar_destino(url, host)


def test_requiere_confirmacion_antes_de_conectar(monkeypatch):
    monkeypatch.setattr(demo, 'connect', lambda *args, **kwargs: pytest.fail('No debe conectar'))
    with pytest.raises(ValueError):
        demo.importar_catalogo('postgresql://u@demo.neon.tech/db?sslmode=require', 'demo.neon.tech')


def test_importacion_repetida_no_duplica_ni_restablece_stock(monkeypatch):
    filas = {}

    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, sql, args=None):
            self.sql = sql
            if sql.startswith('INSERT INTO'):
                codigo, nombre, familia, presentacion, unidad, clase, stock, origen = args
                filas[codigo] = dict(id=codigo, producto=nombre, familia=familia, presentacion=presentacion,
                                     unidad_conteo=unidad, clase_ia=clase, stock=stock, origen_stock=origen)
        def fetchone(self): return {'version': demo.VERSION_ACTUAL}
        def fetchall(self): return list(filas.values())

    class Conexion:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def cursor(self): return Cursor()

    monkeypatch.setattr(demo, 'connect', lambda *args, **kwargs: Conexion())
    args = ('postgresql://u@demo.neon.tech/db?sslmode=require', 'demo.neon.tech')
    assert demo.importar_catalogo(*args, confirmar=True) == (8, 0)
    assert sum(p['stock'] for p in filas.values()) == 156
    filas['P001']['stock'] = 4
    assert demo.importar_catalogo(*args, confirmar=True) == (0, 8)
    assert filas['P001']['stock'] == 4


def test_producto_real_preexistente_bloquea_carga(monkeypatch):
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, sql, args=None):
            if sql.startswith('INSERT'): pytest.fail('No debe insertar')
        def fetchone(self): return {'version': demo.VERSION_ACTUAL}
        def fetchall(self): return [{'id': 'P001', 'producto': 'Clavos', 'familia': 'Fijaciones',
                                     'presentacion': 'Bolsa', 'unidad_conteo': 'Cada bolsa visible',
                                     'clase_ia': 'bolsa_clavos', 'origen_stock': 'real'}]
    class Conexion:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def cursor(self): return Cursor()
    monkeypatch.setattr(demo, 'connect', lambda *args, **kwargs: Conexion())
    with pytest.raises(ValueError):
        demo.importar_catalogo('postgresql://u@demo.neon.tech/db?sslmode=require', 'demo.neon.tech', confirmar=True)
