from sivia_inventario.deteccion import (
    filtrar_detecciones,
    requiere_reanalisis_caja_clavos,
)


def test_marca_recuadro_que_cubre_casi_toda_la_imagen_sin_descartarlo():
    detecciones = filtrar_detecciones(
        [{"clase": "caja_clavos", "confianza": 0.68, "xyxy": [0, 10, 100, 100]}],
        (100, 100),
    )

    assert len(detecciones) == 1
    assert detecciones[0]["recuadro_anormal"] is True
    assert detecciones[0]["dudosa"] is True
    assert detecciones[0]["cobertura_imagen"] == 0.9


def test_elimina_solo_duplicados_de_la_misma_clase():
    detecciones = filtrar_detecciones([
        {"clase": "candado", "confianza": 0.80, "xyxy": [10, 10, 90, 90]},
        {"clase": "candado", "confianza": 0.60, "xyxy": [11, 11, 89, 89]},
        {"clase": "caja_clavos", "confianza": 0.70, "xyxy": [10, 10, 90, 90]},
    ])

    assert [item["clase"] for item in detecciones] == ["candado", "caja_clavos"]
    assert detecciones[0]["conflicto"] is True
    assert detecciones[1]["conflicto"] is True


def test_dos_candados_separados_no_se_eliminan_por_filtro():
    detecciones = filtrar_detecciones([
        {"clase": "candado", "confianza": 0.90, "xyxy": [10, 10, 60, 90]},
        {"clase": "candado", "confianza": 0.80, "xyxy": [50, 10, 100, 90]},
    ])
    assert len(detecciones) == 2
    assert all(item["clase"] == "candado" for item in detecciones)


def test_discos_superpuestos_se_conservan_y_exigen_revision():
    detecciones = filtrar_detecciones([
        {"clase": "disco_corte", "confianza": 0.9, "xyxy": [0, 0, 100, 100]},
        {"clase": "disco_corte", "confianza": 0.8, "xyxy": [35, 0, 135, 100]},
    ])
    assert len(detecciones) == 2
    assert all(d["solapamiento_revision"] and d["dudosa"] for d in detecciones)


def test_discos_separados_no_se_marcan_como_superpuestos():
    detecciones = filtrar_detecciones([
        {"clase": "disco_corte", "confianza": 0.9, "xyxy": [0, 0, 50, 50]},
        {"clase": "disco_corte", "confianza": 0.8, "xyxy": [55, 0, 105, 50]},
    ])
    assert len(detecciones) == 2
    assert not any(d["solapamiento_revision"] for d in detecciones)


def test_reanaliza_una_unica_caja_clavos_grande_sin_afectar_otras_clases():
    assert requiere_reanalisis_caja_clavos(
        [{"clase": "caja_clavos", "confianza": 0.9, "xyxy": [0, 0, 80, 80]}],
        100,
        100,
    ) is True
    assert requiere_reanalisis_caja_clavos(
        [{"clase": "candado", "confianza": 0.9, "xyxy": [0, 0, 90, 90]}],
        100,
        100,
    ) is False
    assert requiere_reanalisis_caja_clavos(
        [
            {"clase": "caja_clavos", "confianza": 0.9, "xyxy": [0, 0, 30, 30]},
            {"clase": "caja_clavos", "confianza": 0.8, "xyxy": [50, 50, 80, 80]},
        ],
        100,
        100,
    ) is False


def test_reanalisis_descarta_fragmentos_cortados_en_bordes_internos(monkeypatch):
    import numpy as np
    import sivia_inventario.deteccion as deteccion

    class Modelo:
        def predict(self, **kwargs):
            return [[{"clase": "caja_clavos", "confianza": 0.9, "xyxy": [0, 0, 50, 50]}]]

    monkeypatch.setattr(deteccion, "_detecciones_desde_resultado", lambda resultado: resultado)
    assert deteccion.reanalizar_caja_clavos_en_cuadricula(Modelo(), np.zeros((100, 100, 3)), 0.4, 320) == []


def test_reanalisis_conserva_dos_cajas_separadas_en_zonas_distintas(monkeypatch):
    import numpy as np
    import sivia_inventario.deteccion as deteccion

    class Modelo:
        def __init__(self):
            self.respuestas = iter([
                [{"clase": "caja_clavos", "confianza": 0.9, "xyxy": [20, 5, 46, 45]}],
                [{"clase": "caja_clavos", "confianza": 0.8, "xyxy": [4, 5, 30, 45]}],
                [], [],
            ])

        def predict(self, **kwargs):
            return [next(self.respuestas)]

    monkeypatch.setattr(deteccion, "_detecciones_desde_resultado", lambda resultado: resultado)
    cajas = deteccion.reanalizar_caja_clavos_en_cuadricula(Modelo(), np.zeros((100, 100, 3)), 0.4, 320)
    assert len(cajas) == 2
    assert [caja["xyxy"] for caja in cajas] == [[20, 5, 46, 45], [54, 5, 80, 45]]
