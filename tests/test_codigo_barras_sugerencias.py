import json
from types import SimpleNamespace

from sivia_inventario import web


def test_busqueda_codigo_coincidencia_exacta(monkeypatch):
    producto = SimpleNamespace(id="P003", producto="Candado", familia="Cerrajería", presentacion="Unidad", proveedor="Proveedor", precio_compra=5, precio_venta=8, codigo_barras="12345678")
    monkeypatch.setattr(web, "listar_productos", lambda: [producto])
    datos = json.loads(web.buscar_codigo_barras("12345678").body)
    assert datos["encontrado"] and datos["producto"]["id"] == "P003"
    assert datos["producto"]["precio_venta"] == 8
    assert not json.loads(web.buscar_codigo_barras("12345679").body)["encontrado"]


def test_codigo_barras_invalido_no_consulta_catalogo(monkeypatch):
    def fallo():
        raise AssertionError("No debe consultar el catálogo")
    monkeypatch.setattr(web, "listar_productos", fallo)
    assert web.buscar_codigo_barras("../12345678").status_code == 400
