"""Interpretación determinista de instrucciones de voz de SIVIA.

No ejecuta operaciones ni usa un modelo generativo. Sólo prepara una solicitud
para que la persona revise y confirme el movimiento.
"""

from dataclasses import dataclass
import re
import unicodedata


NUMEROS = {
    "cero": 0, "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3,
    "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8,
    "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13,
    "catorce": 14, "quince": 15, "dieciseis": 16, "diecisiete": 17,
    "dieciocho": 18, "diecinueve": 19, "veinte": 20,
}
MARCAS_ENTRADA = ("entrada", "ingresar", "ingreso", "agregar", "anadir", "añadir")
MARCAS_SALIDA = ("salida", "retirar", "retiro", "descontar", "sacar")
MARCAS_CONSULTA = ("cuanto", "cuanta", "cuantos", "cuantas", "consultar", "consulta", "buscar", "busca", "existencia", "existencias", "stock", "tenemos", "queda", "precio", "precios", "categoria", "caracteristicas", "detalle", "detalles")


def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFD", texto.lower())
    texto = "".join(caracter for caracter in texto if unicodedata.category(caracter) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", texto)).strip()


@dataclass(frozen=True)
class InterpretacionVoz:
    tipo: str  # consulta, movimiento o aclaracion
    operacion: str | None = None
    cantidad: int | None = None
    termino_producto: str | None = None
    mensaje: str = ""


def extraer_cantidad(texto: str) -> tuple[int | None, str | None]:
    encontrados: list[int] = []
    texto = re.sub(r"\b(?:un|una)\s+(?=entrada|salida|ingreso|retiro|conteo|verificacion\b)", "", normalizar(texto))
    for token in texto.split():
        if token.isdigit():
            encontrados.append(int(token))
        elif token in NUMEROS:
            encontrados.append(NUMEROS[token])
    if not encontrados:
        return None, "Indica una cantidad positiva para continuar."
    if len(set(encontrados)) != 1 or len(encontrados) > 1:
        return None, "La cantidad es ambigua. Indica un único número positivo."
    if encontrados[0] <= 0:
        return None, "La cantidad debe ser mayor que cero."
    return encontrados[0], None


def interpretar_instruccion(texto: str) -> InterpretacionVoz:
    limpio = normalizar(texto)
    if not limpio:
        return InterpretacionVoz("aclaracion", mensaje="Escribe o dicta una instrucción para continuar.")
    palabras = set(limpio.split())
    if limpio in {"que haces", "que puedes hacer", "cuales son tus funciones"}:
        return InterpretacionVoz("consulta_general", operacion="ayuda")
    if palabras & {"entradas", "salidas"} and palabras & {"cuantas", "cuantos", "cuales", "que", "dime", "ultimas", "ultimos", "recientes", "mostrar", "muestra"}:
        return InterpretacionVoz("consulta_general", operacion="entradas" if "entradas" in palabras else "salidas")
    if palabras & {"movimiento", "movimientos"} and palabras & {"mayor", "mas"}:
        return InterpretacionVoz("consulta_general", operacion="mayor_movimiento")
    if ("stock" in palabras and ("total" in palabras or limpio in {"cuanto stock tenemos", "cuanto stock hay"})
            and not palabras & {"producto", "productos"}):
        return InterpretacionVoz("consulta_general", operacion="unidades")
    if "inventario" in palabras and "que" in palabras and palabras & {"hay", "tenemos"} and "productos" not in palabras:
        return InterpretacionVoz("consulta_general", operacion="catalogo")
    if palabras & {"ajuste", "ajustar", "ajustes"}:
        return InterpretacionVoz("aclaracion", mensaje="Los ajustes por voz no están disponibles. Indica una entrada o salida para revisarla.")
    if palabras & {"movimientos", "movimiento"} and palabras & {"ultimos", "ultimo", "recientes", "reciente", "historial", "mostrar", "muestra", "ver", "dime"}:
        if re.search(r"\bmovimientos?\s+(?:de|del)\s+(?!(?:inventario|stock)\b)", limpio):
            return InterpretacionVoz("aclaracion", mensaje="Solo puedo mostrar movimientos generales. Consulta el historial para filtrar por producto.")
        return InterpretacionVoz("consulta_general", operacion="movimientos")
    if palabras & {"registrar", "registra", "registrame", "registreme"}:
        cantidad, error = extraer_cantidad(limpio)
        if error:
            return InterpretacionVoz("aclaracion", mensaje=error)
        entrada = bool(palabras & {"entrada", "ingreso"})
        salida = bool(palabras & {"salida", "retiro"})
        conteo = bool(palabras & {"conteo", "verificacion"})
        if sum((entrada, salida, conteo)) > 1:
            return InterpretacionVoz("aclaracion", mensaje="Indica un solo tipo de registro.")
        if conteo:
            return InterpretacionVoz("registro", "conteo", cantidad, limpio)
        if not entrada and not salida:
            return InterpretacionVoz("registro_ambiguo", cantidad=cantidad, termino_producto=limpio)
    if palabras & {"verificacion", "verificaciones"}:
        if re.search(r"\bverificaciones?\s+(?:de|del)\s+(?!(?:inventario|stock)\b)", limpio):
            return InterpretacionVoz("aclaracion", mensaje="Solo puedo resumir verificaciones generales. Usa el historial para filtrar por producto.")
        return InterpretacionVoz("consulta_general", operacion="verificaciones")
    if palabras & {"alerta", "alertas"}:
        if re.search(r"\balertas?\s+(?:de|del)\s+(?!(?:inventario|stock)\b)", limpio):
            return InterpretacionVoz("aclaracion", mensaje="Solo puedo resumir alertas generales. Consulta Alertas para revisar cada producto.")
        return InterpretacionVoz("consulta_general", operacion="alertas")
    if "categorias" in palabras and palabras & {"cuales", "que", "lista", "listar", "dime", "muestra", "mostrar", "existen", "hay"}:
        return InterpretacionVoz("consulta_general", operacion="categorias")
    entrada = any(marca in palabras for marca in MARCAS_ENTRADA)
    salida = any(marca in palabras for marca in MARCAS_SALIDA)
    if entrada and salida:
        return InterpretacionVoz("aclaracion", mensaje="La instrucción contiene entrada y salida. Indica sólo una operación.")
    if entrada or salida:
        cantidad, error = extraer_cantidad(limpio)
        if error:
            return InterpretacionVoz("aclaracion", mensaje=error)
        return InterpretacionVoz("movimiento", "entrada" if entrada else "salida", cantidad, limpio)
    if "productos" in palabras and palabras & {"agotados", "agotadas", "bajo", "baja", "bajos", "bajas"} and (
            "categoria" in palabras or re.search(r"\bproductos\s+(?:de|del)\s+(?!(?:inventario|catalogo|ferreteria)\b)", limpio)):
        return InterpretacionVoz("aclaracion", mensaje="Solo puedo listar alertas generales de stock. Consulta Inventario para filtrar por categoría o producto.")
    if "productos" in palabras and "categoria" in palabras:
        return InterpretacionVoz("consulta", termino_producto=limpio)
    if "productos" in palabras:
        if palabras & {"agotado", "agotados", "agotada", "agotadas"} or {"sin", "existencias"} <= palabras or {"sin", "stock"} <= palabras:
            return InterpretacionVoz("consulta_general", operacion="agotados")
        if "stock" in palabras and palabras & {"bajo", "bajos", "baja", "bajas", "minimo", "minimos"}:
            return InterpretacionVoz("consulta_general", operacion="stock_bajo")
        if palabras & {"cuantos", "cuantas", "cantidad", "total"}:
            terminos_generales = {"cuantos", "cuantas", "cantidad", "total", "productos", "producto", "tenemos", "tengo", "hay", "registrado", "registrada", "registrados", "registradas", "agregados", "activos", "diferentes", "distintos", "existentes", "catalogados", "en", "el", "la", "los", "las", "de", "del", "un", "una", "inventario", "catalogo", "ferreteria", "actualmente"}
            if palabras - terminos_generales:
                return InterpretacionVoz("consulta", termino_producto=limpio)
            return InterpretacionVoz("consulta_general", operacion="productos")
    if palabras & {"unidades", "unidad"} and palabras & {"cuantas", "cuantos", "cantidad", "total"} and palabras & {"total", "inventario"}:
        generales = {"unidad", "unidades", "cuantas", "cuantos", "cantidad", "total", "inventario", "en", "el", "de", "del", "la", "las", "tenemos", "tengo", "hay", "registradas", "registrados", "actualmente"}
        return InterpretacionVoz("consulta" if palabras - generales else "consulta_general", operacion=None if palabras - generales else "unidades", termino_producto=limpio if palabras - generales else None)
    if ("productos" in palabras and palabras & {"cuales", "que", "dime", "lista", "listar", "mostrar", "muestra", "ver"}
            and palabras & {"catalogo", "inventario", "registrados", "agregados", "todos", "existentes"}):
        return InterpretacionVoz("consulta_general", operacion="catalogo")
    if "ferreteria" in palabras and palabras & {"que", "tenemos", "hay"}:
        return InterpretacionVoz("consulta_general", operacion="catalogo")
    if any(marca in palabras for marca in MARCAS_CONSULTA):
        if palabras & {"precio", "precios", "categoria", "caracteristicas", "detalle", "detalles"}:
            return InterpretacionVoz("consulta_detalle", termino_producto=limpio)
        return InterpretacionVoz("consulta", termino_producto=limpio)
    return InterpretacionVoz("aclaracion", mensaje="No se identificó una consulta, entrada o salida. Indica claramente la operación.")


def coincide_producto(termino: str, producto) -> bool:
    """Relaciona texto con productos registrados sin asumir un producto exacto."""
    texto = normalizar(termino)
    candidatos = {normalizar(producto.producto), normalizar(producto.clase_ia.replace("_", " "))}
    if producto.codigo_producto:
        candidatos.add(normalizar(producto.codigo_producto))
    candidatos.add(normalizar(producto.id))
    for valor in (producto.familia, producto.sku, producto.codigo_barras, producto.marca, producto.modelo, producto.tamano):
        if valor:
            candidatos.add(normalizar(valor))
    palabras_texto = {palabra.rstrip("s") for palabra in texto.split() if len(palabra) > 3}
    for candidato in candidatos:
        if candidato and (f" {candidato} " in f" {texto} " or texto == candidato):
            return True
        palabras = [palabra.rstrip("s") for palabra in candidato.split() if len(palabra) > 3]
        if palabras and all(palabra in palabras_texto for palabra in palabras):
            return True
        if len(palabras) == 1 and palabras[0] in palabras_texto:
            return True
    return False
