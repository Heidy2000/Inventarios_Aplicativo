"""Carga masiva de datos maestros: categorías, ubicaciones, empresas, artículos, partes de proveedor y existencias.

Cómo funciona:
- Cada hoja (o CSV) corresponde a una entidad. Las filas se identifican por una clave natural (ruta de categoría
  o ubicación, nombre de empresa, código del artículo, proveedor + SKU): si la clave existe se ACTUALIZA, si no
  se CREA. Las celdas vacías no modifican el valor existente.
- Se procesan en orden de dependencias (ubicaciones → categorías → empresas → artículos → partes de proveedor →
  existencias), así un libro puede crear una categoría y en la misma carga un artículo que la usa.
- Cada fila se guarda con las MISMAS funciones de servicio que usan las pantallas, así que aplican las mismas
  validaciones. Una fila con error se revierte sola (savepoint) y no detiene las demás.
- La vista previa ejecuta todo dentro de una transacción que se revierte al final: muestra exactamente lo que
  pasaría, sin guardar nada. Al confirmar se ejecuta de nuevo contra el estado actual de la base.
- Las existencias siguen pasando por el libro de movimientos (documento CAR-…), vía `bulk.apply`.
"""

from __future__ import annotations

import io
from datetime import date, datetime
from decimal import Decimal

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Company, Part, PartCategory, StockLocation, SupplierPart, User
from ..status import UNITS
from . import bulk
from . import companies as csvc
from . import costcenters as ccsvc
from . import parts as psvc
from . import stock as stsvc
from .common import PermissionDenied, ValidationError, can, non_negative, positive, require

NEW, UPDATE, SAME, ERROR = bulk.NEW, bulk.UPDATE, bulk.SAME, bulk.ERROR
SEP = "/"


# ---------------------------------------------------------------- utilidades de celdas
def _text(v) -> str:
    return bulk._text(v)


def _bool(v) -> bool | None:
    """sí/si/x/1/true/verdadero → True; no/0/false/falso → False; vacío → None (no cambia)."""
    t = bulk._norm(_text(v))
    if t == "":
        return None
    if t in ("si", "s", "x", "1", "true", "verdadero", "yes", "y"):
        return True
    if t in ("no", "n", "0", "false", "falso"):
        return False
    raise ValidationError(f"Valor no reconocido «{v}»: use sí o no.")


def _dec(v, field: str, allow_none: bool = True) -> Decimal | None:
    try:
        d = bulk._num(v)
    except ValueError:
        raise ValidationError(f"{field}: «{v}» no es un número.") from None
    if d is None and not allow_none:
        raise ValidationError(f"{field} es obligatorio.")
    return d


def _date(v, field: str) -> date | None:
    """dd/mm/aaaa (como exporta el ERP), aaaa-mm-dd o una fecha de Excel; vacío → None (no cambia)."""
    t = _text(v)
    if not t:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    raise ValidationError(f"{field}: «{v}» no es una fecha (use dd/mm/aaaa).")


def _rate(v, field: str) -> Decimal | None:
    """Porcentaje: «19», «19 %» o «19,0» → 19."""
    t = _text(v).replace("%", "").strip()
    return _dec(t, field)


def _path(v) -> list[str]:
    return [p.strip() for p in _text(v).split(SEP) if p.strip()]


def find_by_path(session: Session, model, path: str) -> object | None:
    """Busca una categoría o ubicación por su ruta «A / B / C» (sin distinguir mayúsculas)."""
    node = None
    for name in _path(path):
        # Se compara en Python: lower() de SQLite no convierte tildes ni eñes (OPERACIÓN ≠ operación)
        siblings = session.scalars(select(model).where(
            model.parent_id.is_(None) if node is None else model.parent_id == node.id))
        node = next((n for n in siblings if n.name.casefold() == name.casefold()), None)
        if node is None:
            return None
    return node


def _require_path(session: Session, model, path: str, label: str):
    if not _text(path):
        return None
    node = find_by_path(session, model, path)
    if node is None:
        raise ValidationError(f"{label} «{path}» no existe (créela antes o inclúyala en su hoja).")
    return node


def _apply_changes(obj, wanted: dict) -> dict:
    """Solo los campos indicados (no vacíos) que difieren del valor actual."""
    out = {}
    for k, v in wanted.items():
        if v is None:
            continue
        cur = getattr(obj, k)
        if isinstance(v, Decimal) and cur is not None:
            if Decimal(str(cur)) != v:
                out[k] = v
        elif cur != v:
            out[k] = v
    return out


# ---------------------------------------------------------------- árboles (categorías y ubicaciones)
def _tree_row(session: Session, r: dict, user: User | None, model, create, update, extra: dict) -> tuple[str, str]:
    own, parent_path = _path(r.get("ruta")), _path(r.get("padre"))
    if not own:
        raise ValidationError("La ruta está vacía.")
    # «padre» + «nombre» equivale a la ruta completa; si la ruta ya trae al padre no se repite
    starts = [p.lower() for p in own[: len(parent_path)]] == [p.lower() for p in parent_path]
    path = own if starts and len(own) > len(parent_path) else parent_path + own
    parent, created = None, False
    for i, name in enumerate(path):
        node = find_by_path(session, model, SEP.join(path[: i + 1]))
        if node is None:
            node = create(session, name, parent.id if parent else None, user=user)
            created = True
        parent = node
    changes = _apply_changes(node, extra)
    if changes:
        update(session, node, user=user, **changes)
    return (NEW if created else UPDATE if changes else SAME), " / ".join(path)


def _category_row(session, r, user):
    loc = _require_path(session, StockLocation, r.get("ubicacion_por_defecto"), "La ubicación")
    extra = {"description": _text(r.get("descripcion")) or None, "structural": _bool(r.get("estructural")),
             "default_location_id": loc.id if loc else None}
    return _tree_row(session, r, user, PartCategory,
                     lambda s, n, p, user: psvc.create_category(s, n, p, user=user),
                     psvc.update_category, extra)


def _supplier_by_name(session, name: str) -> Company:
    sup = session.scalars(select(Company).where(func.lower(Company.name) == name.lower())).first()
    if sup is None or not sup.is_supplier:
        raise ValidationError(f"«{name}» no existe como proveedor (inclúyalo en la hoja empresas).")
    return sup


def _location_row(session, r, user):
    extra = {"description": _text(r.get("descripcion")) or None, "structural": _bool(r.get("estructural")),
             "external": _bool(r.get("externa")), "is_warehouse": _bool(r.get("es_bodega"))}
    owner = _text(r.get("consignacion_de"))
    if owner:
        extra["consignment_supplier_id"] = _supplier_by_name(session, owner).id
        extra["is_warehouse"] = True  # solo una bodega puede ser de consignación
    company = _text(r.get("empresa"))
    if company:
        from .own_companies import find

        comp = find(session, company)
        if comp is None:
            raise ValidationError(f"«{company}» no es una empresa propia (créela en Config → Administración → "
                                  "Empresas propias).")
        extra["owner_company_id"] = comp.id
        extra["is_warehouse"] = True  # solo una bodega tiene empresa
    return _tree_row(session, r, user, StockLocation,
                     lambda s, n, p, user: stsvc.create_location(s, n, p, user=user),
                     stsvc.update_location, extra)


# ---------------------------------------------------------------- centros de costo
def _cost_center_row(session, r, user):
    code = _text(r.get("codigo"))
    if not code:
        raise ValidationError("El código está vacío: es la clave del centro de costo o la placa.")
    kind_txt = bulk._norm(_text(r.get("tipo")))
    kinds = {"area": "area", "vehiculo": "vehiculo", "placa": "vehiculo", "otro": "otro"}
    if kind_txt and kind_txt not in kinds:
        raise ValidationError(f"Tipo «{r.get('tipo')}» no reconocido: use área, vehículo u otro.")
    area_id = None
    if _text(r.get("area")):
        area = ccsvc.by_code(session, _text(r.get("area")))
        if area is None:
            raise ValidationError(f"El área «{r.get('area')}» no existe (póngala antes en la hoja, como tipo área).")
        area_id = area.id
    data = {"name": _text(r.get("nombre")) or None, "kind": kinds.get(kind_txt), "area_id": area_id,
            "active": _bool(r.get("activo")), "accounting_code": _text(r.get("centro_contable")).upper() or None}
    cc = ccsvc.by_code(session, code)
    if cc is None:
        if not data["name"]:
            raise ValidationError("El nombre es obligatorio para crear el centro de costo.")
        ccsvc.create_cost_center(session, code, data["name"], data["kind"] or "area", area_id,
                                 data["active"] if data["active"] is not None else True, user=user,
                                 accounting_code=data["accounting_code"] or "")
        return NEW, code.upper()
    changes = _apply_changes(cc, data)
    if changes:
        ccsvc.update_cost_center(session, cc, user=user, **changes)
    return (UPDATE if changes else SAME), cc.code


# ---------------------------------------------------------------- empresas
COMPANY_COLS = {"nit": "tax_id", "descripcion": "description", "telefono": "phone", "email": "email",
                "contacto": "contact", "direccion": "address", "sitio_web": "website", "moneda": "currency"}
COMPANY_FLAGS = {"proveedor": "is_supplier", "activo": "active"}


def _company_row(session, r, user):
    name = _text(r.get("nombre"))
    if not name:
        raise ValidationError("El nombre está vacío.")
    data = {attr: (_text(r.get(col)) or None) for col, attr in COMPANY_COLS.items()}
    data.update({attr: _bool(r.get(col)) for col, attr in COMPANY_FLAGS.items()})
    data["legacy_created"] = _date(r.get("fecha_creacion"), "Fecha de creación")
    comp = session.scalars(select(Company).where(func.lower(Company.name) == name.lower())).first()
    if comp is None:
        clean = {k: v for k, v in data.items() if v is not None}
        clean.setdefault("is_supplier", True)  # sin indicar: proveedor
        csvc.create_company(session, user=user, name=name, **clean)
        return NEW, name
    changes = _apply_changes(comp, data)
    if changes:
        csvc.update_company(session, comp, user=user, **changes)
    return (UPDATE if changes else SAME), name


# ---------------------------------------------------------------- artículos
PART_TEXT = {"nombre": "name", "descripcion": "description", "palabras_clave": "keywords", "revision": "revision",
             "unidad": "units", "enlace": "link", "notas": "notes", "linea": "product_line",
             "ubicacion_fisica": "bin_code", "id_erp": "legacy_id", "consecutivo_clase": "legacy_class_seq"}
PART_FLAGS = {"activo": "active", "comprable": "purchaseable", "rastreable": "trackable",
              "componente": "component", "virtual": "virtual", "exento_iva": "tax_exempt"}


def _part_row(session, r, user):
    code = _text(r.get("codigo"))
    if not code:
        raise ValidationError("El código está vacío: es la clave para crear o actualizar el artículo.")
    data = {attr: (_text(r.get(col)) or None) for col, attr in PART_TEXT.items()}
    if data["units"] and data["units"] not in UNITS:
        raise ValidationError(f"Unidad «{data['units']}» no reconocida. Opciones: {', '.join(UNITS)}")
    data.update({attr: _bool(r.get(col)) for col, attr in PART_FLAGS.items()})
    minimum = _dec(r.get("minimo"), "Mínimo")
    data["minimum_stock"] = non_negative(minimum, "existencia mínima") if minimum is not None else None
    data["tax_rate"] = _rate(r.get("iva"), "IVA %")
    data["legacy_created"] = _date(r.get("fecha_creacion"), "Fecha de creación")
    cat = _require_path(session, PartCategory, r.get("categoria"), "La categoría")
    loc = _require_path(session, StockLocation, r.get("ubicacion_por_defecto"), "La ubicación")
    data["category_id"] = cat.id if cat else None
    data["default_location_id"] = loc.id if loc else None
    part = session.scalars(select(Part).where(func.lower(Part.IPN) == code.lower())).first()
    if part is None:
        if not data["name"]:
            raise ValidationError("El nombre es obligatorio para crear el artículo.")
        psvc.create_part(session, user=user, IPN=code, **{k: v for k, v in data.items() if v is not None})
        return NEW, code
    changes = _apply_changes(part, data)
    if changes:
        psvc.update_part(session, part, user=user, **changes)
    return (UPDATE if changes else SAME), code


# ---------------------------------------------------------------- partes de proveedor
def _supplier_part_row(session, r, user):
    sup_name, sku, code = _text(r.get("proveedor")), _text(r.get("sku")), _text(r.get("codigo"))
    if not (sup_name and sku and code):
        raise ValidationError("Proveedor, SKU y código del artículo son obligatorios.")
    sup = session.scalars(select(Company).where(func.lower(Company.name) == sup_name.lower())).first()
    if sup is None or not sup.is_supplier:
        raise ValidationError(f"«{sup_name}» no existe como proveedor (inclúyalo en la hoja empresas).")
    part = session.scalars(select(Part).where(func.lower(Part.IPN) == code.lower())).first()
    if part is None:
        raise ValidationError(f"El artículo «{code}» no existe (inclúyalo en la hoja articulos).")
    pack = _dec(r.get("unidades_por_empaque"), "Unidades por empaque")
    cost = _dec(r.get("costo_por_empaque"), "Costo por empaque")
    days = _dec(r.get("dias_entrega"), "Días de entrega")
    data = {"description": _text(r.get("descripcion")) or None, "packaging": _text(r.get("empaque")) or None,
            "pack_quantity": positive(pack, "unidades por empaque") if pack is not None else None,
            "base_cost": non_negative(cost, "costo") if cost is not None else None,
            "lead_time_days": int(days) if days is not None else None, "primary": _bool(r.get("principal")),
            "active": _bool(r.get("activo"))}
    sp = session.scalars(select(SupplierPart).where(SupplierPart.supplier_id == sup.id,
                                                    func.lower(SupplierPart.SKU) == sku.lower())).first()
    key = f"{sup.name} · {sku}"
    if sp is None:
        kw = {k: v for k, v in data.items() if v is not None and k != "active"}
        csvc.create_supplier_part(session, part, sup, sku, user=user, **kw)
        return NEW, key
    require(user, "purchase")
    if sp.part_id != part.id:
        raise ValidationError(f"El SKU {sku} de {sup.name} ya está asociado a otro artículo.")
    changes = _apply_changes(sp, data)
    if changes.get("primary"):
        for other in part.supplier_parts:
            other.primary = other.id == sp.id
    for k, v in changes.items():
        setattr(sp, k, v)
    session.flush()
    return (UPDATE if changes else SAME), key


# ---------------------------------------------------------------- definición de entidades (en orden de carga)
ENTITIES = {
    "ubicaciones": dict(
        label="Ubicaciones", handler=_location_row, key="ruta",
        columns={"ruta": "Ruta con « / », p. ej. «Bodega Principal / Estante A». Crea los niveles que falten",
                 "padre": "Opcional: ruta del padre. Con esta columna, «ruta» puede ser solo el nombre",
                 "descripcion": "Texto libre", "estructural": "sí/no: solo agrupa, no guarda existencias",
                 "externa": "sí/no: bodega de un tercero",
                 "es_bodega": "sí/no: unidad de control de existencias (sus estantes le pertenecen)",
                 "consignacion_de": "Nombre del proveedor dueño de la mercancía, solo en bodegas de consignación",
                 "empresa": "Código o nombre de la empresa propia dueña de la bodega (AL, ALSM)"},
        aliases={"ruta": {"ubicacion", "ruta_ubicacion", "bodega", "nombre"},
                 "empresa": {"empresa_propia", "compania", "nombrecompuestolargo"},
                 "padre": {"ubicacion_padre", "parent", "ruta_padre"}},
        example=[{"ruta": "Bodega Principal", "estructural": "sí", "es_bodega": "sí"},
                 {"ruta": "Bodega Principal / Estante A", "descripcion": "Tornillería"},
                 {"ruta": "Consignación Ferretería", "es_bodega": "sí",
                  "consignacion_de": "Ferretería Industrial S.A.S."}]),
    "centros_costo": dict(
        label="Centros de costo y placas", handler=_cost_center_row, key="codigo",
        columns={"codigo": "Código del centro de costo o placa del vehículo (clave)", "nombre": "Obligatorio al crear",
                 "tipo": "área, vehículo u otro (por defecto área)",
                 "area": "Código del área a la que pertenece (para vehículos); debe estar antes en la hoja",
                 "activo": "sí/no",
                 "centro_contable": "Centro de costo contable (DB…); vacío = el de su área"},
        aliases={"codigo": {"centro_costo", "centro_de_costo", "placa", "cc"},
                 "centro_contable": {"cc_contable", "centro_de_costos_contable"},
                 "nombre": {"descripcion", "nombre_centro_costo"}, "area": {"area_codigo", "dependencia"}},
        example=[{"codigo": "DB010600", "nombre": "Staf Mantenimiento", "tipo": "área", "centro_contable": "DB010600"},
                 {"codigo": "FUZ198", "nombre": "Carga lateral FUZ198", "tipo": "vehículo", "area": "DB010600"}]),
    "categorias": dict(
        label="Categorías", handler=_category_row, key="ruta",
        columns={"ruta": "Ruta con « / », p. ej. «Materias primas / Tornillería». Crea los niveles que falten",
                 "padre": "Opcional: ruta del padre. Con esta columna, «ruta» puede ser solo el nombre",
                 "descripcion": "Texto libre", "estructural": "sí/no: solo agrupa, no admite artículos",
                 "ubicacion_por_defecto": "Ruta de la ubicación que heredan sus artículos nuevos"},
        aliases={"ruta": {"categoria", "ruta_categoria", "nombre"},
                 "padre": {"categoria_padre", "parent", "ruta_padre"}},
        example=[{"ruta": "Materias primas", "estructural": "sí"},
                 {"ruta": "Materias primas / Tornillería", "descripcion": "Tornillos y tuercas",
                  "ubicacion_por_defecto": "Bodega Principal / Estante A"}]),
    "empresas": dict(
        label="Empresas (proveedores)", handler=_company_row, key="nombre",
        columns={"nombre": "Razón social (clave)", "nit": "", "proveedor": "sí/no (por defecto sí al crear)",
                 "contacto": "", "telefono": "", "email": "",
                 "direccion": "", "sitio_web": "", "moneda": "Código ISO: COP, USD…", "descripcion": "",
                 "activo": "sí/no", "fecha_creacion": "Fecha de creación en el ERP anterior (dd/mm/aaaa)"},
        aliases={"nombre": {"empresa", "razon_social", "proveedor_nombre"}, "nit": {"nit", "tax_id", "rut"},
                 "email": {"correo", "correo_electronico"}, "fecha_creacion": {"fecha_de_creacion"}},
        example=[{"nombre": "Ferretería Industrial S.A.S.", "nit": "900123456-1", "proveedor": "sí",
                  "contacto": "Marta Díaz", "telefono": "6015551234", "email": "ventas@ferreteria.co",
                  "moneda": "COP"}]),
    "articulos": dict(
        label="Artículos", handler=_part_row, key="codigo",
        columns={"codigo": "Referencia interna (IPN), clave única", "nombre": "Obligatorio al crear",
                 "descripcion": "", "categoria": "Ruta de la categoría (debe existir o venir en su hoja)",
                 "unidad": "und, kg, m, l, caja, par…", "minimo": "Existencia mínima",
                 "ubicacion_por_defecto": "Ruta de ubicación", "comprable": "sí/no",
                 "rastreable": "sí/no (maneja seriales)", "componente": "sí/no",
                 "virtual": "sí/no: servicio (no maneja existencias)", "activo": "sí/no", "palabras_clave": "",
                 "revision": "",
                 "iva": "IVA % habitual (19, 5, 0…): se sugiere al registrar la entrada; manda la factura",
                 "exento_iva": "sí/no", "linea": "Línea o marca (SCANIA, IVECO, MULTIMARCA…)",
                 "ubicacion_fisica": "Estante o posición física (texto, p. ej. G033)",
                 "id_erp": "Id interno en el ERP anterior", "consecutivo_clase": "Consecutivo de clase en el ERP",
                 "fecha_creacion": "Fecha de creación en el ERP anterior (dd/mm/aaaa)"},
        aliases={"codigo": {"code", "ipn", "referencia", "ref", "codigo_articulo", "idtexto"},
                 "virtual": {"servicio"},
                 "nombre": {"articulo", "nombre_articulo"}, "minimo": {"stock_minimo", "existencia_minima"},
                 "exento_iva": {"excentoiva", "excento_iva", "exentoiva"}, "linea": {"marca"},
                 "consecutivo_clase": {"consecutivoclase"}, "fecha_creacion": {"fecha_de_creacion"}},
        example=[{"codigo": "TOR-M8-30", "nombre": "Tornillo hexagonal M8x30", "descripcion": "Acero galvanizado",
                  "categoria": "Materias primas / Tornillería", "unidad": "und", "minimo": 200,
                  "comprable": "sí", "iva": 19, "exento_iva": "no", "linea": "MULTIMARCA",
                  "ubicacion_fisica": "G033"}]),
    "proveedores": dict(
        label="Partes de proveedor (qué vende cada proveedor)", handler=_supplier_part_row, key="proveedor + sku",
        columns={"proveedor": "Nombre de la empresa (debe existir o venir en su hoja)",
                 "sku": "Código del proveedor", "codigo": "Código (IPN) del artículo",
                 "unidades_por_empaque": "Unidades del artículo por empaque (1 si se vende por unidad)",
                 "costo_por_empaque": "Precio por empaque antes de IVA", "empaque": "caja, rollo…",
                 "dias_entrega": "", "principal": "sí/no: proveedor preferido del artículo",
                 "descripcion": "", "activo": "sí/no"},
        aliases={"proveedor": {"empresa"}, "sku": {"sku", "codigo_proveedor"},
                 "codigo": {"ipn", "codigo_articulo", "referencia"},
                 "unidades_por_empaque": {"cantidad_por_empaque", "pack"},
                 "costo_por_empaque": {"costo", "precio"}},
        example=[{"proveedor": "Ferretería Industrial S.A.S.", "sku": "FI-M830", "codigo": "TOR-M8-30",
                  "unidades_por_empaque": 100, "costo_por_empaque": 21000, "empaque": "caja", "principal": "sí"}]),
    "existencias": dict(
        label="Existencias", handler=None, key="codigo + ubicación",
        columns={"codigo": "Código (IPN) del artículo", "cantidad": "Conteo: existencia real. Entrada: lo que ingresa",
                 "ubicacion": "Ruta o nombre único", "costo_unitario": "Antes de IVA", "lote": ""},
        aliases={}, example=[{"codigo": "TOR-M8-30", "cantidad": 500, "ubicacion": "Bodega Principal / Estante A",
                              "costo_unitario": 210}]),
}
# orden de dependencias: las empresas van primero porque una bodega de consignación nombra a su proveedor
ORDER = ["empresas", "ubicaciones", "centros_costo", "categorias", "articulos", "proveedores", "existencias"]
assert set(ORDER) == set(ENTITIES)
REQUIRED = {"centros_costo": {"codigo"},
            "categorias": {"ruta"}, "ubicaciones": {"ruta"}, "empresas": {"nombre"}, "articulos": {"codigo"},
            "proveedores": {"proveedor", "sku", "codigo"}, "existencias": {"codigo", "cantidad"}}


def _normalize(entity: str, df: pd.DataFrame) -> pd.DataFrame:
    spec = ENTITIES[entity]
    if entity == "existencias":
        return df
    rename = {}
    for col in df.columns:
        key = bulk._norm(col)
        canon = key if key in spec["columns"] else next(
            (c for c, names in spec["aliases"].items() if key in names), None)
        if canon:
            if canon in rename.values():
                raise ValidationError(f"Hoja {entity}: hay dos columnas que corresponden a «{canon}».")
            rename[col] = canon
    df = df.rename(columns=rename)
    first = next(iter(spec["columns"]))
    if first not in df.columns:
        raise ValidationError(f"Hoja {entity}: falta la columna obligatoria «{first}». Descargue la plantilla.")
    df = df.dropna(how="all")
    if len(df) > bulk.MAX_ROWS:
        raise ValidationError(f"Hoja {entity}: {len(df)} filas; el máximo es {bulk.MAX_ROWS}.")
    return df


def unknown_columns(sheets: dict[str, pd.DataFrame]) -> dict[str, list[str]]:
    """Columnas que no se reconocen y por tanto se ignorarán (para advertir antes de cargar)."""
    out = {}
    for entity, df in sheets.items():
        spec = ENTITIES[entity]
        if entity == "existencias":
            continue
        known = set(spec["columns"]) | {n for names in spec["aliases"].values() for n in names}
        extra = [str(c) for c in df.columns if bulk._norm(c) not in known]
        if extra:
            out[spec["label"]] = extra
    return out


def read_upload(filename: str, data: bytes, entity: str | None = None) -> dict[str, pd.DataFrame]:
    """Excel con varias hojas (se reconocen por nombre) o un CSV/hoja de la entidad indicada."""
    name = (filename or "").lower()
    if not data:
        raise ValidationError("El archivo está vacío.")
    try:
        if name.endswith((".xlsx", ".xlsm")):
            raw = pd.read_excel(io.BytesIO(data), sheet_name=None, dtype=str, engine="openpyxl")
        elif name.endswith((".csv", ".txt")):
            if not entity:
                raise ValidationError("Para un CSV indique qué contiene (categorías, artículos…).")
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("latin-1")
            raw = {entity: pd.read_csv(io.StringIO(text), dtype=str, sep=None, engine="python")}
        else:
            raise ValidationError("Formato no soportado: use .xlsx o .csv.")
    except ValidationError:
        raise
    except Exception as e:
        raise ValidationError(f"No se pudo leer el archivo: {e}") from None
    sheets = {}
    for sheet, df in raw.items():
        key = bulk._norm(sheet)
        key = {"partes_de_proveedor": "proveedores", "articulo": "articulos", "partes": "articulos",
               "stock": "existencias", "categoria": "categorias", "ubicacion": "ubicaciones",
               "empresa": "empresas"}.get(key, key)
        if entity and len(raw) == 1:
            key = entity
        if key in ENTITIES:
            sheets[key] = df
    if not sheets:
        raise ValidationError("No se encontró ninguna hoja reconocida. Nombres válidos: " + ", ".join(ORDER) + ".")
    if entity:
        sheets = {k: v for k, v in sheets.items() if k == entity}
        if not sheets:
            raise ValidationError(f"El archivo no tiene una hoja «{entity}».")
    return sheets


def entity_perm(entity: str) -> str:
    """Proveedores y sus referencias son de Compras; el resto del catálogo y las existencias, de Almacén."""
    return "purchase" if entity in ("empresas", "proveedores") else "stock"


def run(session: Session, sheets: dict[str, pd.DataFrame], *, commit: bool, stock_mode: str = "conteo",
        default_location_id: int | None = None, user: User | None = None) -> list[dict]:
    """Procesa las hojas en orden. Con commit=False todo se revierte (vista previa)."""
    denied = [ENTITIES[e]["label"] for e in ORDER if e in sheets and not can(user, entity_perm(e))]
    if denied:
        raise PermissionDenied(f"Tu rol no permite cargar: {', '.join(denied)}. Quita esas hojas del archivo o pide la "
                               "carga a quien maneje ese módulo.")
    normalized = {e: _normalize(e, sheets[e]) for e in ORDER if e in sheets}
    results: list[dict] = []
    outer = session.begin_nested()
    try:
        for entity, df in normalized.items():
            label = ENTITIES[entity]["label"]
            if entity == "existencias":
                results.extend(_run_stock(session, df, stock_mode, default_location_id, user, label))
                continue
            for i, r in enumerate(df.to_dict("records")):
                row = {"Hoja": label, "Fila": i + 2, "Clave": "", "Resultado": ERROR, "Detalle": ""}
                sp = session.begin_nested()
                try:
                    row["Resultado"], row["Clave"] = ENTITIES[entity]["handler"](session, r, user)
                    sp.commit()
                except Exception as e:  # la fila se revierte sola; las demás continúan
                    sp.rollback()
                    row["Clave"] = row["Clave"] or _text(next(iter(r.values()), ""))
                    row["Detalle"] = str(e) if isinstance(e, ValidationError) else f"Error inesperado: {e}"
                results.append(row)
        if commit:
            outer.commit()
        else:
            outer.rollback()
    except Exception:
        if outer.is_active:
            outer.rollback()
        raise
    if not commit:
        session.expire_all()
    return results


def _run_stock(session, df, mode, default_location_id, user, label) -> list[dict]:
    try:
        stock_df = bulk.read_file("x.csv", df.to_csv(index=False).encode("utf-8"))
    except ValidationError as e:
        return [{"Hoja": label, "Fila": "", "Clave": "", "Resultado": ERROR, "Detalle": str(e)}]
    sp = session.begin_nested()
    try:
        mv, rows = bulk.apply(session, stock_df, mode, default_location_id, user=user)
        sp.commit()
    except ValidationError as e:
        sp.rollback()
        rows = bulk.analyze(session, stock_df, mode, default_location_id)
        if not any(r["Resultado"] == ERROR for r in rows):
            return [{"Hoja": label, "Fila": "", "Clave": "", "Resultado": SAME, "Detalle": str(e)}]
    return [{"Hoja": label, "Fila": r["Fila"], "Clave": f"{r['Código']} · {r['Ubicación']}".strip(" ·"),
             "Resultado": r["Resultado"], "Detalle": r["Detalle"]} for r in rows]


def summarize(results: list[dict]) -> pd.DataFrame:
    if not results:
        return pd.DataFrame()
    df = pd.DataFrame(results)
    out = df.pivot_table(index="Hoja", columns="Resultado", values="Fila", aggfunc="count", fill_value=0)
    for c in (NEW, UPDATE, SAME, ERROR):
        if c not in out.columns:
            out[c] = 0
    order = [ENTITIES[e]["label"] for e in ORDER]
    out = out[[NEW, UPDATE, SAME, ERROR]].reset_index()
    out["_o"] = out["Hoja"].map(lambda h: order.index(h) if h in order else 99)
    return out.sort_values("_o").drop(columns="_o")


def template_bytes(entities: list[str] | None = None) -> bytes:
    """Plantilla Excel: una hoja por entidad con ejemplos y una hoja de instrucciones."""
    entities = entities or ORDER
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for e in entities:
            spec = ENTITIES[e]
            pd.DataFrame(spec["example"], columns=list(spec["columns"])).to_excel(xw, index=False, sheet_name=e)
        rows = [{"hoja": e, "columna": col, "obligatoria": "sí" if col in REQUIRED[e] else "no", "descripción": desc}
                for e in entities for col, desc in ENTITIES[e]["columns"].items()]
        pd.DataFrame(rows).to_excel(xw, index=False, sheet_name="instrucciones")
    return buf.getvalue()
