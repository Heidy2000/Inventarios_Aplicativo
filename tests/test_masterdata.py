"""Carga masiva de datos maestros (categorías, ubicaciones, empresas, artículos, partes de proveedor, existencias)."""

import io

import pandas as pd
import pytest
from sqlalchemy import func, select

from inventree_st.models import Company, Part, PartCategory, StockLocation, StockMovement, SupplierPart
from inventree_st.services import ledger
from inventree_st.services import masterdata as md
from inventree_st.services import parts as psvc
from inventree_st.services.common import PermissionDenied, ValidationError

NEW, UPDATE, SAME, ERROR = md.NEW, md.UPDATE, md.SAME, md.ERROR


def _book(**sheets) -> dict[str, pd.DataFrame]:
    return {k: pd.DataFrame(v, dtype=str) for k, v in sheets.items()}


def _count(session, model):
    return session.scalar(select(func.count(model.id)))


FULL = dict(
    categorias=[{"ruta": "Insumos", "estructural": "sí"}, {"ruta": "Insumos / Aseo", "descripcion": "Limpieza"},
                {"ruta": "Insumos / Aseo / Químicos"}],
    ubicaciones=[{"ruta": "Bodega Norte / Estante 1"}, {"ruta": "Bodega Norte", "estructural": "sí"}],
    empresas=[{"nombre": "Químicos SAS", "nit": "900-1", "moneda": "cop"}],
    articulos=[{"codigo": "JAB-1", "nombre": "Jabón líquido", "categoria": "Insumos / Aseo", "unidad": "l",
                "minimo": "10", "ubicacion_por_defecto": "Bodega Norte / Estante 1"},
               {"codigo": "CLO-1", "nombre": "Cloro", "categoria": "Insumos / Aseo / Químicos", "unidad": "l"},
               {"codigo": "X-1", "nombre": "Malo", "categoria": "No existe"},
               {"codigo": "X-2", "nombre": "Unidad mala", "unidad": "barriles"},
               {"codigo": "", "nombre": "Sin código"},
               {"codigo": "X-3", "nombre": "Estructural", "categoria": "Insumos"}],
    proveedores=[{"proveedor": "Químicos SAS", "sku": "Q-JAB", "codigo": "JAB-1", "unidades_por_empaque": "4",
                  "costo_por_empaque": "40000", "principal": "sí"},
                 {"proveedor": "Nadie", "sku": "Z", "codigo": "JAB-1"},
                 {"proveedor": "Químicos SAS", "sku": "Q-0", "codigo": "JAB-1", "unidades_por_empaque": "0"}],
    existencias=[{"codigo": "JAB-1", "cantidad": "24", "costo_unitario": "10000"},
                 {"codigo": "CLO-1", "cantidad": "5", "ubicacion": "Bodega Norte / Estante 1"},
                 {"codigo": "X-1", "cantidad": "1", "ubicacion": "Estante 1"}],
)


def test_full_workbook_respects_dependencies_and_validations(session, base, people):
    book = _book(**FULL)
    res = {(r["Hoja"], r["Clave"]): r for r in md.run(session, book, commit=True, user=people["operator"])}
    cat = md.find_by_path(session, PartCategory, "insumos / aseo / químicos")
    assert cat is not None and cat.parent.description == "Limpieza" and cat.parent.parent.structural
    assert md.find_by_path(session, StockLocation, "Bodega Norte").structural  # se actualizó después de crearse
    assert session.scalars(select(Company).where(Company.name == "Químicos SAS")).one().currency == "COP"
    jab = session.scalars(select(Part).where(Part.IPN == "JAB-1")).one()
    assert jab.units == "l" and jab.minimum_stock == 10 and jab.default_location.name == "Estante 1"
    sp = session.scalars(select(SupplierPart).where(SupplierPart.SKU == "Q-JAB")).one()
    assert sp.pack_quantity == 4 and sp.base_cost == 40000 and sp.primary
    # existencias: pasan por el libro, en la ubicación por defecto del artículo
    assert psvc.stock_totals(session)[jab.id] == 24
    assert session.scalars(select(StockMovement).where(StockMovement.reference.like("CAR-%"))).first() is not None
    assert ledger.average_cost(session, jab.id) == 10000
    errors = {k: r["Detalle"] for k, r in res.items() if r["Resultado"] == ERROR}
    detail = " | ".join(errors.values())
    for expected in ("no existe", "Unidad «barriles»", "código está vacío", "estructural", "«Nadie» no existe",
                     "mayor que cero", "Código no existe"):
        assert expected in detail, expected
    assert len(errors) == 7
    assert _count(session, Part) == 4  # 2 del escenario base + JAB-1 + CLO-1: los errores no dejaron rastro


def test_preview_does_not_persist(session, base, people):
    before = (_count(session, Part), _count(session, PartCategory), _count(session, StockMovement))
    res = md.run(session, _book(**FULL), commit=False, user=people["operator"])
    assert any(r["Resultado"] == NEW for r in res)
    assert (_count(session, Part), _count(session, PartCategory), _count(session, StockMovement)) == before
    assert md.find_by_path(session, PartCategory, "Insumos") is None


def test_updates_only_filled_cells_and_reports_unchanged(session, base, people):
    md.run(session, _book(articulos=[{"codigo": "t-1", "descripcion": "Nueva descripción", "minimo": "25"}]),
           commit=True, user=people["operator"])
    screw = base["screw"]
    assert screw.description == "Nueva descripción" and screw.minimum_stock == 25 and screw.name == "Tornillo"
    res = md.run(session, _book(articulos=[{"codigo": "T-1", "minimo": "25,0"}]), commit=True,
                 user=people["operator"])
    assert res[0]["Resultado"] == SAME
    res = md.run(session, _book(empresas=[{"nombre": "proveedor 1", "telefono": "123"}]), commit=True,
                 user=people["operator"])
    assert res[0]["Resultado"] == UPDATE and base["sup"].phone == "123"


def test_supplier_sku_cannot_switch_part(session, base, people):
    res = md.run(session, _book(proveedores=[{"proveedor": "Proveedor 1", "sku": "SKU-T", "codigo": "M-1"}]),
                 commit=True, user=people["operator"])
    assert res[0]["Resultado"] == ERROR and "otro artículo" in res[0]["Detalle"]


def test_bad_bool_and_permissions(session, base, people):
    res = md.run(session, _book(articulos=[{"codigo": "T-1", "comprable": "quizás"}]), commit=True,
                 user=people["operator"])
    assert res[0]["Resultado"] == ERROR and "sí o no" in res[0]["Detalle"]
    with pytest.raises(PermissionDenied):
        md.run(session, _book(articulos=[{"codigo": "T-9", "nombre": "x"}]), commit=True, user=people["requester"])


def test_read_upload_and_template_roundtrip(session, base, people):
    tpl = md.template_bytes()
    sheets = md.read_upload("plantilla.xlsx", tpl)
    assert set(sheets) == set(md.ORDER)  # la hoja de instrucciones se ignora
    # la plantilla de ejemplo se puede cargar tal cual sobre una base con el escenario mínimo
    res = md.run(session, sheets, commit=True, user=people["operator"])
    assert [r for r in res if r["Resultado"] == ERROR] == []
    csv = "Código;Nombre;Categoría\nN-1;Nuevo;Tornillería\n".encode("utf-8")
    one = md.read_upload("art.csv", csv, entity="articulos")
    assert list(one) == ["articulos"]
    md.run(session, one, commit=True, user=people["operator"])
    assert session.scalars(select(Part).where(Part.IPN == "N-1")).one().category.name == "Tornillería"
    with pytest.raises(ValidationError, match="hoja reconocida"):
        buf = io.BytesIO()
        pd.DataFrame({"a": [1]}).to_excel(buf, index=False, sheet_name="otra")
        md.read_upload("x.xlsx", buf.getvalue())
    with pytest.raises(ValidationError, match="falta la columna"):
        md.run(session, _book(articulos=[{"nombre": "sin código"}]), commit=False, user=people["operator"])


def test_categories_with_parent_column(session, people):
    """Formato «nombre + padre»: antes la columna padre se ignoraba y todo quedaba en la raíz."""
    csv = ("nombre;padre;descripcion\nRepuestos;;\nEléctricos;Repuestos;cables\n"
           "Repuestos / Mecánicos;Repuestos;\nBombas;Repuestos / Mecánicos;\n").encode("utf-8")
    sheets = md.read_upload("cats.csv", csv, "categorias")
    assert md.unknown_columns(sheets) == {}
    res = md.run(session, sheets, commit=True, user=people["admin"])
    assert [r["Resultado"] for r in res] == [NEW, NEW, NEW, NEW]
    paths = sorted(c.pathstring for c in session.scalars(select(PartCategory)))
    assert {"Repuestos", "Repuestos/Eléctricos", "Repuestos/Mecánicos",
            "Repuestos/Mecánicos/Bombas"} <= {p.replace(" / ", "/") for p in paths}
    again = md.run(session, sheets, commit=False, user=people["admin"])
    assert all(r["Resultado"] == SAME for r in again[:1])


def test_unknown_columns_are_reported(session, people):
    sheets = md.read_upload("c.csv", b"ruta,color,descripcion\nA,rojo,x\n", "categorias")
    assert md.unknown_columns(sheets) == {"Categorías": ["color"]}


def test_pasted_list_creates_many_categories(session, people):
    from inventree_st.ui.movements import _paste_frame
    df = _paste_frame("Oficina\n\nOficina / Papelería; hojas y sobres\nOficina / Cafetería\n")
    assert list(df["ruta"]) == ["Oficina", "Oficina / Papelería", "Oficina / Cafetería"]
    res = md.run(session, {"categorias": df}, commit=True, user=people["admin"])
    assert [r["Resultado"] for r in res] == [NEW, NEW, NEW]
    pap = md.find_by_path(session, PartCategory, "Oficina / Papelería")
    assert pap is not None and pap.description == "hojas y sobres"


def test_cost_centers_and_consignment_warehouses(session, base, people):
    from inventree_st.services import costcenters as ccsvc
    from inventree_st.services import warehouses as whsvc

    book = _book(
        empresas=[{"nombre": "Scania Demo", "proveedor": "sí"}],
        ubicaciones=[{"ruta": "Repuestos", "es_bodega": "sí"},
                     {"ruta": "Consignación Scania", "consignacion_de": "Scania Demo"}],
        centros_costo=[{"codigo": "DB010600", "nombre": "Staf Mantenimiento", "tipo": "área"},
                       {"codigo": "FUZ198", "nombre": "Carga lateral", "tipo": "vehículo", "area": "DB010600"},
                       {"codigo": "X9", "nombre": "Malo", "tipo": "camión"}])
    res = md.run(session, book, commit=True, user=people["operator"])
    errors = [r for r in res if r["Resultado"] == ERROR]
    assert [r["Clave"] for r in errors] == ["X9"]
    consig = md.find_by_path(session, StockLocation, "Consignación Scania")
    assert consig.is_warehouse and whsvc.is_consignment(session, consig.id)
    assert ccsvc.by_code(session, "fuz198").area.code == "DB010600"
