"""Datos del maestro de artículos y proveedores del ERP anterior (dic-2026): IVA, exento, línea, ubicación física,
Id, consecutivo y fecha de creación; nombres repetidos con códigos distintos y unidades nuevas."""

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import select

from inventree_st.models import Company, Part, PartCategory
from inventree_st.services import masterdata as md
from inventree_st.services import parts as psvc
from inventree_st.services.common import ValidationError


def _book(**sheets):
    return {k: pd.DataFrame(v, dtype=str) for k, v in sheets.items()}


def _run(session, people, **sheets):
    return md.run(session, _book(**sheets), commit=True, user=people["operator"])


def test_articulo_guarda_los_datos_del_erp(session, people):
    res = _run(session, people,
               categorias=[{"ruta": "REPUESTOS", "estructural": "sí"},
                           {"ruta": "REPUESTOS / INSUMOS OPERACIÓN", "estructural": "sí"},
                           {"ruta": "REPUESTOS / INSUMOS OPERACIÓN / REPUESTO"}],
               empresas=[{"nombre": "Proveedor ERP", "nit": "900-1", "fecha_creacion": "24/11/2022"}],
               articulos=[{"codigo": "1061010318", "nombre": "Manguera", "unidad": "kit",
                           "categoria": "REPUESTOS / INSUMOS OPERACIÓN / REPUESTO", "iva": "19 %",
                           "exento_iva": "no", "linea": "SCANIA", "ubicacion_fisica": "G033", "id_erp": "11359",
                           "consecutivo_clase": "0318", "fecha_creacion": "08/09/2020"}])
    assert [r["Resultado"] for r in res] == [md.NEW] * 5, res
    p = session.scalars(select(Part).where(Part.IPN == "1061010318")).one()
    assert (p.tax_rate, p.tax_exempt, p.product_line, p.bin_code) == (Decimal(19), False, "SCANIA", "G033")
    assert (p.legacy_id, p.legacy_class_seq, p.legacy_created) == ("11359", "0318", date(2020, 9, 8))
    assert p.units == "kit" and p.category.name == "REPUESTO"
    assert session.scalars(select(Company)).one().legacy_created == date(2022, 11, 24)
    # recargar lo mismo no cambia nada (la ruta con tilde se encuentra también en SQLite)
    again = _run(session, people, articulos=[{"codigo": "1061010318", "nombre": "Manguera", "iva": "19",
                                              "categoria": "repuestos / insumos operación / repuesto"}])
    assert again[0]["Resultado"] == md.SAME, again


def test_ruta_con_tilde_y_mayusculas_se_encuentra(session, people):
    _run(session, people, categorias=[{"ruta": "INSUMOS / INSUMOS OPERACIÓN / BOLSAS"}])
    assert md.find_by_path(session, PartCategory, "insumos / insumos operación / bolsas") is not None


def test_nombres_repetidos_se_admiten_con_codigos_distintos(session, people):
    res = _run(session, people, articulos=[{"codigo": "A-1", "nombre": "ABRAZADERA 3/4"},
                                           {"codigo": "A-2", "nombre": "ABRAZADERA 3/4"}])
    assert [r["Resultado"] for r in res] == [md.NEW, md.NEW], res
    psvc.create_part(session, user=people["operator"], name="Sin código")
    with pytest.raises(ValidationError, match="sin código"):
        psvc.create_part(session, user=people["operator"], name="sin código")


def test_nombre_largo_hasta_200(session, people):
    psvc.create_part(session, user=people["operator"], name="x" * 200, IPN="L-1")
    with pytest.raises(ValidationError, match="200"):
        psvc.create_part(session, user=people["operator"], name="y" * 201, IPN="L-2")


def test_iva_invalido_y_fecha_invalida_se_reportan(session, people):
    res = _run(session, people, articulos=[{"codigo": "B-1", "nombre": "Uno", "iva": "120"},
                                           {"codigo": "B-2", "nombre": "Dos", "fecha_creacion": "31/02/2020"}])
    assert [r["Resultado"] for r in res] == [md.ERROR, md.ERROR]
    assert "IVA" in res[0]["Detalle"] and "fecha" in res[1]["Detalle"]


def test_iva_sugerido_en_entradas(session, people):
    u = people["operator"]
    general = psvc.create_part(session, user=u, name="General", IPN="G-1")
    reducido = psvc.create_part(session, user=u, name="Reducido", IPN="G-2", tax_rate=Decimal(5))
    exento = psvc.create_part(session, user=u, name="Exento", IPN="G-3", tax_rate=Decimal(19), tax_exempt=True)
    assert [psvc.suggested_tax_rate(p) for p in (general, reducido, exento)] == [19, 5, 0]
    assert psvc.tax_options([19.0, 5.0, 0.0], [16.0, 19.0]) == [19.0, 16.0, 5.0, 0.0]
