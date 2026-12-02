from sivia_inventario.asistente_voz_logica import interpretar_instruccion
import pytest


def test_interpreta_consulta_entrada_y_salida():
    assert interpretar_instruccion("Cuántos candados tenemos en inventario").tipo == "consulta"
    entrada = interpretar_instruccion("Registrar entrada de cinco candados")
    assert (entrada.tipo, entrada.operacion, entrada.cantidad) == ("movimiento", "entrada", 5)
    salida = interpretar_instruccion("Registrar salida de 2 cerraduras")
    assert (salida.operacion, salida.cantidad) == ("salida", 2)


def test_rechaza_cantidad_cero_y_operacion_ambigua():
    assert interpretar_instruccion("Registrar entrada de cero candados").tipo == "aclaracion"
    assert interpretar_instruccion("Registrar entrada y salida de dos candados").tipo == "aclaracion"


@pytest.mark.parametrize("texto,operacion", [
    ("¿Cuántos productos tenemos registrados?", "productos"),
    ("¿Cuántos productos tenemos registrados en el inventario?", "productos"),
    ("¿Cuántas unidades tenemos en total?", "unidades"),
    ("¿Qué productos tienen stock bajo?", "stock_bajo"),
    ("¿Qué productos están agotados?", "agotados"),
])
def test_interpreta_consultas_generales(texto, operacion):
    resultado = interpretar_instruccion(texto)
    assert (resultado.tipo, resultado.operacion) == ("consulta_general", operacion)


def test_consulta_especifica_y_movimiento_no_se_confunden_con_consulta_general():
    assert interpretar_instruccion("¿Cuántos candados tenemos?").tipo == "consulta"
    resultado = interpretar_instruccion("Registrar salida de dos productos")
    assert (resultado.tipo, resultado.operacion, resultado.cantidad) == ("movimiento", "salida", 2)


@pytest.mark.parametrize("texto,operacion", [
    ("¿Cuáles son los productos agregados en el catálogo?", "catalogo"),
    ("¿Qué tenemos en la ferretería?", "catalogo"),
    ("Dime todos los productos del inventario", "catalogo"),
    ("Muestra los productos registrados", "catalogo"),
    ("Dime los últimos movimientos", "movimientos"),
    ("Mostrar verificaciones realizadas", "verificaciones"),
    ("¿Cuáles son las alertas?", "alertas"),
    ("¿Qué categorías hay?", "categorias"),
])
def test_interpreta_sinonimos_de_consultas(texto, operacion):
    resultado = interpretar_instruccion(texto)
    assert (resultado.tipo, resultado.operacion) == ("consulta_general", operacion)


def test_ajuste_exige_aclaracion_y_categoria_no_es_total_general():
    assert interpretar_instruccion("Ajustar inventario de 5 candados").tipo == "aclaracion"
    assert interpretar_instruccion("¿Cuántos productos de categoría cerrajería tenemos?").tipo == "consulta"
    assert interpretar_instruccion("¿Qué tiempo hace hoy?").tipo == "aclaracion"
    assert interpretar_instruccion("¿Cuántos productos de candado tenemos?").tipo == "aclaracion"
    assert interpretar_instruccion("Mostrar últimos movimientos de candados").tipo == "aclaracion"
    assert interpretar_instruccion("¿Qué productos de categoría cerrajería tienen stock bajo?").tipo == "aclaracion"
