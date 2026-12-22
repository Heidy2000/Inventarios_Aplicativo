"""Paso único (21-dic-2026): empresas propias AL y ALSM, sus 41 bodegas y, opcionalmente, las existencias iniciales.

    python scripts/empresas_bodegas.py                                   # simulación: no guarda nada
    python scripts/empresas_bodegas.py --existencias ARCHIVO.xlsx        # simulación con existencias
    python scripts/empresas_bodegas.py [...] --ejecutar NOMBRE_BD        # guarda de verdad

Opciones de existencias:
    --solo-consignacion   carga solo las filas de bodegas en consignación (costo 0); lo propio espera su costo.
    --omitir-sin-costo    carga lo que tiene costo y omite (y cuenta) las filas propias sin costo o con costo 0.
    --fecha AAAA-MM-DD    fecha del saldo inicial (por defecto, hoy).

Usa la misma conexión que la app (``[database] url`` de .streamlit/secrets.toml, luego DATABASE_URL, luego SQLite
local). ``NOMBRE_BD`` debe ser el nombre de la base a la que apunta esa conexión: así no se toca otra por error.

Qué hace, en UNA transacción (si algo falla no queda nada a medias):
1. Crea (o reutiliza por código) las empresas propias AL y ALSM.
2. Borra las bodegas y ubicaciones que no están en la lista (las de prueba) y el proveedor de prueba «Pruebass»,
   SOLO si nada las referencia (existencias, movimientos, documentos, artículos…). Si algo las usa, no borra nada y
   lo dice.
3. Crea las 41 bodegas de la lista con su empresa. CONSIGNACION SCANIA / INNOVALUX quedan en consignación del
   proveedor (buscado por NIT); SCANIA / INNOVALUX RESERVADA quedan como bodegas propias de AL.
4. Con ``--existencias``: lee el listado del ERP y registra UN documento de saldo inicial (INI-…) por empresa.
   Formatos: (a) listado de existencias (NombreCompuestoLargo, Bodega, Articulo «[código] - nombre», Stock y, si
   las trae, costo unitario o valor total); (b) saldo por lote del ERP (EmpresaAgencia, Bodega «[n] - NOMBRE»,
   Codigo Articulo, Cod Entrada, Stock, Costo x Unidad Con Iva): un ítem por lote, con el lote = Cod Entrada y el
   costo con IVA (así contabiliza hoy Área Limpia). Consignación a costo 0. Lo propio exige costo: una fila propia sin costo es
   un error (nunca se inventa un costo), salvo con ``--solo-consignacion``, que la omite. Un artículo inactivo con
   existencia se reactiva (y se avisa).
5. Verifica que no haya errores y que el kardex cuadre; si no, deshace todo.

Antes de ejecutarlo saca un respaldo de la base (pg_dump): el borrado no tiene deshacer.
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from inventree_st.db import init_db, make_engine, make_session_factory, resolve_database_url  # noqa: E402
from inventree_st.models import Base, Company, OwnCompany, Part, StockLocation, StockMovementLine, User  # noqa: E402
from inventree_st.services import ledger  # noqa: E402
from inventree_st.services import own_companies as ocsvc  # noqa: E402
from inventree_st.services import stock as stsvc  # noqa: E402
from inventree_st.services.common import ValidationError  # noqa: E402
from inventree_st.status import MovementType, Role  # noqa: E402

AL_NAME = "AREA LIMPIA D.C S.A.S. E.S.P - AL-BOGOTÁ D.C"
ALSM_NAME = "A.L. SERVICIOS MEDIOAMBIENTALES S.A.S E.S.P - ALSM-BOGOTÁ D.C"
COMPANIES = [("AL", AL_NAME, ""), ("ALSM", ALSM_NAME, "901226533-3")]

AL_WAREHOUSES = [
    "REPUESTOS", "LUBRICANTES", "COMBUSTIBLES", "DOTACIONES", "INSUMOS DE MANTENIMIENTO", "ACTIVOS FIJOS",
    "HERRAMIENTAS", "LLANTAS", "IMPORTACIONES", "ASEO CAFETERIA PAPELERIA", "PINTURAS E INSUMOS DE PINTURAS",
    "INSUMOS OPERATIVOS", "INSUMOS REP. CONTENEDORES", "INSUMOS REP LOCATIVAS", "INSUMOS RRHH Y SST",
    "INSUMOS TECNOLOGIA", "CONSIGNACION SCANIA", "CONSIGNACION INNOVALUX", "SCANIA RESERVADA", "INNOVALUX RESERVADA",
    "OBSOLETOS", "GESTIÓN DE CALIDAD",
]
ALSM_WAREHOUSES = [
    "REPUESTOS - ALSM", "LUBRICANTES - ALSM", "COMBUSTIBLES - ALSM", "DOTACIONES - ALSM",
    "INSUMOS DE MANTENIMIENTO - ALSM", "ACTIVOS FIJOS - ALSM", "HERRAMIENTAS - ALSM", "LLANTAS - ALSM",
    "IMPORTACIONES - ALSM", "ASEO CAFETERIA PAPELERIA - ALSM", "PINTURAS E INSUMOS DE PINTURAS - ALSM",
    "INSUMOS OPERATIVOS - ALSM", "INSUMOS REP. CONTENEDORES - ALSM", "INSUMOS RRHH Y SST - ALSM",
    "INSUMOS TECNOLOGIA - ALSM", "INSUMOS OPERATIVOS - MONTENEGRO", "DOTACIONES - MONTENEGRO",
    "REPUESTOS - ALSM MONTENEGRO", "LLANTAS - ALSM MONTENEGRO",
]
# bodegas en consignación: NIT base del proveedor dueño (decisión de Área Limpia: solo Scania e Innovalux)
CONSIGNMENT = {"CONSIGNACION SCANIA": "900353873", "CONSIGNACION INNOVALUX": "900437538"}
RESERVED_NOTE = "Propia. En el ERP recibe lo legalizado de consignación con factura y costo."
TEST_SUPPLIERS = ["Pruebass"]


def _nit(v: str | None) -> str:
    return re.sub(r"[^0-9A-Za-z-]", "", v or "").split("-")[0].upper()


def _references(s, table: str, ids: set[int], skip: set[tuple[str, str]] = frozenset()) -> list[str]:
    """Filas de otras tablas que apuntan a esos ids (cualquier llave foránea hacia `table`)."""
    out = []
    if not ids:
        return out
    for t in Base.metadata.sorted_tables:
        for col in t.columns:
            for fk in col.foreign_keys:
                if fk.column.table.name == table and (t.name, col.name) not in skip:
                    n = s.scalar(select(func.count()).select_from(t).where(col.in_(ids)))
                    if n:
                        out.append(f"{t.name}.{col.name}: {n}")
    return out


def _companies(s) -> dict[str, OwnCompany]:
    out = {}
    for code, name, nit in COMPANIES:
        comp = ocsvc.find(s, code) or ocsvc.find(s, name)
        if comp is None:
            comp = ocsvc.create_company(s, code, name, nit)
            print(f"  Empresa creada: {code} · {name}")
        else:
            print(f"  Empresa existente: {comp.code} · {comp.name}")
        out[code] = comp
    return out


def _cleanup(s) -> int:
    """Borra ubicaciones fuera de la lista y proveedores de prueba, si nada los usa. Devuelve errores."""
    keep = set(AL_WAREHOUSES) | set(ALSM_WAREHOUSES)
    locs = list(s.scalars(select(StockLocation)))
    old = {loc.id: loc for loc in locs if _root(loc).name not in keep}
    refs = _references(s, "stock_location", set(old), skip={("stock_location", "parent_id")})
    errors = 0
    if refs:
        errors += 1
        print("  ERROR: las ubicaciones de prueba se usan en:", "; ".join(refs), "→ no se borran.")
    else:
        for loc in sorted(old.values(), key=lambda x: -x.pathstring.count(" / ")):  # hijos primero
            print(f"  Bodega/ubicación borrada: {loc.pathstring}")
            s.delete(loc)
            s.flush()
    for name in TEST_SUPPLIERS:
        comp = s.scalars(select(Company).where(func.lower(Company.name) == name.lower())).first()
        if comp is None:
            continue
        refs = _references(s, "company", {comp.id})
        if refs:
            print(f"  Aviso: el proveedor de prueba «{comp.name}» se usa en: {'; '.join(refs)} → se conserva.")
        else:
            s.delete(comp)
            s.flush()
            print(f"  Proveedor de prueba borrado: {comp.name}")
    return errors


def _root(loc: StockLocation) -> StockLocation:
    while loc.parent is not None:
        loc = loc.parent
    return loc


def _warehouses(s, comps: dict[str, OwnCompany]) -> tuple[dict[tuple[str, str], StockLocation], int]:
    by_nit = {}
    for c in s.scalars(select(Company).where(Company.is_supplier.is_(True))):
        by_nit.setdefault(_nit(c.tax_id), c)
    out, errors = {}, 0
    for code, names in (("AL", AL_WAREHOUSES), ("ALSM", ALSM_WAREHOUSES)):
        for name in names:
            consig = None
            if name in CONSIGNMENT:
                consig = by_nit.get(CONSIGNMENT[name])
                if consig is None:
                    errors += 1
                    print(f"  ERROR {name}: no hay proveedor con NIT {CONSIGNMENT[name]}")
                    continue
            loc = s.scalars(select(StockLocation).where(StockLocation.parent_id.is_(None),
                                                        StockLocation.name == name)).first()
            fields = dict(is_warehouse=True, owner_company_id=comps[code].id,
                          consignment_supplier_id=consig.id if consig else None,
                          description=RESERVED_NOTE if "RESERVADA" in name else (
                              f"Consignación de {consig.name}" if consig else ""))
            try:
                if loc is None:
                    loc = stsvc.create_location(s, name, None, fields.pop("description"), **fields)
                    print(f"  Bodega creada: {code} · {name}" + (f" (consignación {consig.name})" if consig else ""))
                else:
                    stsvc.update_location(s, loc, **fields)
                    print(f"  Bodega existente actualizada: {code} · {name}")
            except ValidationError as e:
                errors += 1
                print(f"  ERROR {name}: {e}")
                continue
            out[(code, name)] = loc
    return out, errors


# ---------------------------------------------------------------- existencias
def _dec(v) -> Decimal | None:
    """Número de Excel o texto del ERP: «1.234,50», «$ 89.250,00», «-$ 5,00» o «12.000» (punto decimal)."""
    if v is None or str(v).strip() == "":
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    t = str(v).replace("$", "").replace(" ", "").strip()
    if "," in t:  # formato colombiano: punto de miles, coma decimal
        t = t.replace(".", "").replace(",", ".")
    try:
        return Decimal(t)
    except InvalidOperation:
        raise ValidationError(f"Número inválido: {v!r}") from None


def _norm(h) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


def _stock(s, path: Path, whs, comps, only_consig: bool, when: datetime, skip_no_cost: bool = False) -> int:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb.worksheets[0].iter_rows(values_only=True))
    head = [_norm(h) for h in rows[0]]

    def col(*names):
        for n in names:
            if n in head:
                return head.index(n)
        return None

    i_emp, i_bod, i_qty = col("nombrecompuestolargo", "empresaagencia"), col("bodega"), col("stock")
    i_code, i_art, i_lot = col("codigoarticulo"), col("articulo"), col("codentrada")
    i_cost = col("costoxunidadconiva", "costounitario", "costo", "costopromedio", "valorunitario")
    i_val = col("costototalconiva", "valor", "valortotal", "costototal", "saldovalorizado")
    if None in (i_emp, i_bod, i_qty) or (i_code is None and i_art is None):
        print("  ERROR: faltan columnas de empresa, bodega, artículo o stock")
        return 1
    company_by_name = {c.name.upper(): code for code, c in comps.items()}
    parts = {p.IPN: p for p in s.scalars(select(Part)) if p.IPN}
    errors, loaded, skipped = 0, defaultdict(int), 0

    # 1) leer y validar cada fila
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for n, r in enumerate(rows[1:], 2):
        try:
            qty = _dec(r[i_qty]) or Decimal(0)
            if qty == 0:
                continue
            code = company_by_name.get(str(r[i_emp] or "").strip().upper())
            loc = whs.get((code, re.sub(r"^\[\d+\]\s*-\s*", "", str(r[i_bod] or "")).strip()))
            if loc is None:
                raise ValidationError(f"bodega «{r[i_bod]}» de «{r[i_emp]}» no está en la lista")
            if i_code is not None:
                part = parts.get(str(r[i_code] or "").strip())
            else:
                m = re.match(r"\s*\[(.+?)\]", str(r[i_art] or ""))
                part = parts.get(m.group(1).strip()) if m else None
            if part is None:
                raise ValidationError(f"artículo «{r[i_code] if i_code is not None else r[i_art]}» no está en el "
                                      "maestro")
            unit = _dec(r[i_cost]) if i_cost is not None else None
            total = _dec(r[i_val]) if i_val is not None else None
            if unit is None and total is not None:
                unit = total / qty
            if total is None and unit is not None:
                total = unit * qty
            groups[(code, loc.id, part.id)].append(dict(n=n, qty=qty, unit=unit, total=total, loc=loc, part=part,
                                                        lot=str(r[i_lot] or "").strip() if i_lot is not None else ""))
        except ValidationError as e:
            errors += 1
            if errors <= 30:
                print(f"  ERROR fila {n}: {e}")

    # 2) un lote negativo (inconsistencia del ERP) se compensa: el artículo en esa bodega entra como un solo saldo
    #    neto (cantidad y valor totales del ERP)
    records = []
    for (code, _loc, _pid), recs in groups.items():
        if all(rc["qty"] > 0 for rc in recs):
            records += [(code, rc) for rc in recs]
            continue
        qty = sum(rc["qty"] for rc in recs)
        known = all(rc["total"] is not None for rc in recs)
        total = sum(rc["total"] for rc in recs) if known else None
        first = recs[0]
        print(f"  Aviso fila {first['n']}: «{first['part'].IPN}» en {first['loc'].name} tiene lotes negativos; "
              f"se carga el neto {qty}.")
        if qty < 0:
            errors += 1
            print(f"  ERROR fila {first['n']}: el neto es negativo")
            continue
        if qty == 0:
            continue
        records.append((code, dict(first, qty=qty, total=total, unit=(total / qty if total is not None else None),
                                   lot="neto")))

    # 3) registrar
    movements = {}
    for code, rc in records:
        part, loc, qty = rc["part"], rc["loc"], rc["qty"]
        consig = bool(loc.consignment_supplier_id)
        cost = None
        if not consig:
            cost = rc["unit"]
            if cost is None or (cost == 0 and skip_no_cost):
                if only_consig or skip_no_cost:
                    skipped += 1
                    continue
                errors += 1
                print(f"  ERROR fila {rc['n']}: bodega propia sin costo (nunca se inventa un costo)")
                continue
            if cost < 0:
                errors += 1
                print(f"  ERROR fila {rc['n']}: costo negativo")
                continue
        if not part.active:
            # el ERP tiene existencia de un artículo inactivo: se reactiva para no perder la existencia
            part.active = True
            print(f"  Aviso fila {rc['n']}: «{part.IPN}» estaba inactivo y tiene existencia → se reactiva.")
        mv = movements.get(code)
        if mv is None:
            mv = movements[code] = ledger.start_movement(
                s, MovementType.OPENING, None, date=when,
                notes=f"Saldo inicial {code} desde el ERP anterior ({path.name})")
        exact = None if consig or rc["total"] is None else ledger._money(rc["total"])
        stsvc.create_stock(s, part, qty, loc.id, unit_cost=cost or 0, tracking_notes=mv.reference, movement=mv,
                           _skip_perm=True, batch=f"ERP {rc['lot']}" if rc["lot"] else "", value=exact)
        loaded[(code, consig)] += 1
    for (code, consig), k in sorted(loaded.items()):
        print(f"  {code} {'consignación' if consig else 'propia'}: {k} filas cargadas")
    if skipped:
        print(f"  Omitidas por no tener costo: {skipped} filas propias")
    for code, mv in movements.items():
        val = sum((Decimal(ln.value) for ln in mv.lines), Decimal(0))
        print(f"  {mv.reference} ({code}): {len(mv.lines)} renglones, valor {val:,.2f}")
    return errors


def main() -> None:
    argv = sys.argv[1:]

    def opt(name):
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None

    url, origen = resolve_database_url()
    db_name = make_url(url).database or ""
    ejecutar = "--ejecutar" in argv
    if ejecutar and opt("--ejecutar") != db_name:
        sys.exit(f"Para ejecutar escribe el nombre de la base después de --ejecutar: {db_name!r}")
    stock_file = Path(opt("--existencias")) if opt("--existencias") else None
    if stock_file is not None and not stock_file.exists():
        sys.exit(f"No existe {stock_file}")
    when = datetime.fromisoformat(opt("--fecha")) if opt("--fecha") else datetime.now()
    print(f"Base: {make_url(url).host or 'archivo local'} / {db_name} (origen: {origen})")
    print("Modo:", "EJECUCIÓN (guarda)" if ejecutar else "simulación (no guarda nada)")

    engine = make_engine(url)
    init_db(engine)  # aplica migraciones pendientes (0007 incluida)
    s = make_session_factory(engine)()
    try:
        if s.scalars(select(User).where(User.role == Role.ADMIN, User.active.is_(True))).first() is None:
            sys.exit("No hay un administrador activo.")
        print("1. Empresas propias")
        comps = _companies(s)
        print("2. Limpieza de bodegas y proveedor de prueba")
        errors = _cleanup(s)
        print("3. Bodegas")
        whs, e = _warehouses(s, comps)
        errors += e
        if stock_file is not None:
            print(f"4. Existencias iniciales desde {stock_file.name} (fecha {when:%Y-%m-%d})")
            if s.scalar(select(func.count(StockMovementLine.id))):
                errors += 1
                print("  ERROR: el kardex ya tiene movimientos; el saldo inicial solo se carga sobre un kardex vacío.")
            else:
                errors += _stock(s, stock_file, whs, comps, "--solo-consignacion" in argv, when,
                                 "--omitir-sin-costo" in argv)
        diffs = ledger.reconcile(s)
        if diffs:
            errors += 1
            print("ERROR: el kardex no cuadra con las existencias:", diffs[:5])
        if errors:
            s.rollback()
            sys.exit(f"\n{errors} errores: no se guardó NADA.")
        if ejecutar:
            s.commit()
            print("\nListo: GUARDADO.")
        else:
            s.rollback()
            print("\nSimulación correcta: no se guardó nada. Corre de nuevo con --ejecutar NOMBRE_BD para guardar.")
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


if __name__ == "__main__":
    main()
