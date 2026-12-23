"""Partes (artículos) y categorías."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import Part, PartCategory, PurchaseOrder, PurchaseOrderLine, StockItem, SupplierPart, User
from ..status import AVAILABLE_STOCK_CODES, OPEN_PO_CODES, UNITS
from .common import ValidationError, non_negative, require, require_text


# ---------------------------------------------------------------- árboles genéricos
def descendant_ids(session: Session, model, root_id: int) -> list[int]:
    """IDs del nodo y todos sus descendientes (equivale a get_descendants(include_self=True) de MPTT)."""
    rows = session.execute(select(model.id, model.parent_id)).all()
    children: dict[int | None, list[int]] = {}
    for i, p in rows:
        children.setdefault(p, []).append(i)
    out, stack = [], [root_id]
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(children.get(n, []))
    return out


def check_tree_parent(session: Session, model, node_id: int | None, parent_id: int | None, label: str) -> None:
    if parent_id is None:
        return
    if session.get(model, parent_id) is None:
        raise ValidationError(f"{label} padre no existe.")
    if node_id is not None and parent_id in descendant_ids(session, model, node_id):
        raise ValidationError(f"{label}: no se puede asignar como padre a sí misma o a una descendiente.")


def check_unique_sibling(session: Session, model, name: str, parent_id: int | None, node_id: int | None, label: str):
    q = select(model).where(func.lower(model.name) == name.lower(), model.parent_id.is_(parent_id) if parent_id is None
                            else model.parent_id == parent_id)
    other = session.scalars(q).first()
    if other is not None and other.id != node_id:
        raise ValidationError(f"Ya existe {label} «{name}» en ese nivel.")


# ---------------------------------------------------------------- categorías
def create_category(session: Session, name: str, parent_id: int | None = None, description: str = "",
                    structural: bool = False, default_location_id: int | None = None,
                    user: User | None = None) -> PartCategory:
    require(user, "stock")
    name = require_text(name, "Nombre")
    check_tree_parent(session, PartCategory, None, parent_id, "La categoría")
    check_unique_sibling(session, PartCategory, name, parent_id, None, "una categoría")
    cat = PartCategory(name=name, parent_id=parent_id, description=description or "", structural=structural,
                       default_location_id=default_location_id)
    session.add(cat)
    session.flush()
    return cat


def update_category(session: Session, cat: PartCategory, user: User | None = None, **fields) -> PartCategory:
    require(user, "stock")
    name = require_text(fields.get("name", cat.name), "Nombre")
    parent_id = fields.get("parent_id", cat.parent_id)
    check_tree_parent(session, PartCategory, cat.id, parent_id, "La categoría")
    check_unique_sibling(session, PartCategory, name, parent_id, cat.id, "una categoría")
    structural = fields.get("structural", cat.structural)
    if structural and not cat.structural and session.scalar(
            select(func.count(Part.id)).where(Part.category_id == cat.id)):
        raise ValidationError("No se puede marcar como estructural: la categoría tiene partes asignadas.")
    for k in ("description", "default_location_id"):
        if k in fields:
            setattr(cat, k, fields[k])
    cat.name, cat.parent_id, cat.structural = name, parent_id, structural
    session.flush()
    return cat


def delete_category(session: Session, cat: PartCategory, user: User | None = None) -> None:
    """Como en InvenTree, las partes y subcategorías pasan a la categoría padre."""
    require(user, "stock")
    for p in session.scalars(select(Part).where(Part.category_id == cat.id)):
        p.category_id = cat.parent_id
    for c in session.scalars(select(PartCategory).where(PartCategory.parent_id == cat.id)):
        c.parent_id = cat.parent_id
    session.flush()
    session.delete(cat)
    session.flush()


# ---------------------------------------------------------------- partes
PART_FIELDS = ("name", "IPN", "revision", "description", "keywords", "category_id", "units", "minimum_stock",
               "default_location_id", "link", "notes", "active", "assembly", "component", "trackable",
               "purchaseable", "salable", "virtual", "tax_rate", "tax_exempt", "product_line", "bin_code",
               "legacy_id", "legacy_class_seq", "legacy_created")


def _validate_part(session: Session, data: dict, part_id: int | None) -> dict:
    data["name"] = require_text(data.get("name"), "Nombre")
    ipn = (data.get("IPN") or "").strip() or None
    data["IPN"] = ipn
    data["revision"] = (data.get("revision") or "").strip()
    if ipn:
        other = session.scalars(select(Part).where(func.lower(Part.IPN) == ipn.lower())).first()
        if other is not None and other.id != part_id:
            raise ValidationError(f"La referencia interna (IPN) «{ipn}» ya está en uso por «{other.name}».")
    if not ipn:
        # Como en InvenTree (nombre + IPN + revisión únicos): con código, el código ya la distingue y se admiten
        # nombres repetidos (el maestro del ERP los trae); sin código, el nombre y la revisión deben ser únicos.
        other = session.scalars(select(Part).where(func.lower(Part.name) == data["name"].lower(),
                                                   Part.revision == data["revision"], Part.IPN.is_(None))).first()
        if other is not None and other.id != part_id:
            raise ValidationError("Ya existe una parte sin código con ese nombre y revisión: asígnele un código.")
    if len(data["name"]) > 200:
        raise ValidationError("El nombre admite hasta 200 caracteres (use la descripción para el detalle).")
    if data.get("tax_rate") is not None:
        rate = non_negative(data["tax_rate"], "tasa de IVA")
        if rate > 100:
            raise ValidationError("El IVA % debe estar entre 0 y 100.")
        data["tax_rate"] = rate
    for k in ("product_line", "bin_code", "legacy_id", "legacy_class_seq"):
        if k in data:
            data[k] = (data[k] or "").strip()
    if data.get("category_id"):
        cat = session.get(PartCategory, data["category_id"])
        if cat is None:
            raise ValidationError("La categoría no existe.")
        if cat.structural:
            raise ValidationError("No se pueden asignar partes a una categoría estructural.")
    units = (data.get("units") or "und").strip()
    if units not in UNITS:
        raise ValidationError(f"Unidad no reconocida: {units}. Opciones: {', '.join(UNITS)}")
    data["units"] = units
    data["minimum_stock"] = non_negative(data.get("minimum_stock") or 0, "existencia mínima")
    return data


def create_part(session: Session, user: User | None = None, **data) -> Part:
    require(user, "stock")
    data = {k: v for k, v in data.items() if k in PART_FIELDS}
    data = _validate_part(session, data, None)
    if not data.get("default_location_id") and data.get("category_id"):
        data["default_location_id"] = session.get(PartCategory, data["category_id"]).default_location_id
    part = Part(**data)
    session.add(part)
    session.flush()
    return part


def update_part(session: Session, part: Part, user: User | None = None, **changes) -> Part:
    require(user, "stock")
    data = {k: getattr(part, k) for k in PART_FIELDS}
    data.update({k: v for k, v in changes.items() if k in PART_FIELDS})
    data = _validate_part(session, data, part.id)
    if part.trackable and not data["trackable"] and session.scalar(
            select(func.count(StockItem.id)).where(StockItem.part_id == part.id, StockItem.serial.is_not(None))):
        raise ValidationError("La parte tiene existencias serializadas; no puede dejar de ser rastreable.")
    for k, v in data.items():
        setattr(part, k, v)
    session.flush()
    return part


DEFAULT_TAX_RATE = Decimal(19)


def suggested_tax_rate(part: Part) -> Decimal:
    """IVA % que se propone al registrar una entrada: 0 si es exento, el del artículo o el general (19 %)."""
    if part.tax_exempt:
        return Decimal(0)
    return Decimal(str(part.tax_rate)) if part.tax_rate is not None else DEFAULT_TAX_RATE


def tax_options(base: list[float], rates) -> list[float]:
    """Opciones de IVA de una tabla: las de siempre más las tasas propias de los artículos mostrados."""
    return sorted(set(base) | {float(r) for r in rates}, reverse=True)


def search_parts(session: Session, text: str = "", category_id: int | None = None, include_subcategories=True,
                 active_only: bool = False) -> list[Part]:
    q = select(Part)
    if text:
        like = f"%{text.strip()}%"
        q = q.where(or_(Part.name.ilike(like), Part.IPN.ilike(like), Part.description.ilike(like),
                        Part.keywords.ilike(like), Part.product_line.ilike(like), Part.bin_code.ilike(like)))
    if category_id:
        ids = descendant_ids(session, PartCategory, category_id) if include_subcategories else [category_id]
        q = q.where(Part.category_id.in_(ids))
    if active_only:
        q = q.where(Part.active.is_(True))
    return list(session.scalars(q.order_by(Part.name)))


def stock_totals(session: Session, company_id: int | None = None) -> dict[int, Decimal]:
    """Existencia disponible por parte (estados disponibles, en bodega). Con `company_id`, solo en las bodegas
    (propias y de consignación) de esa empresa propia: lo que puede atender una requisición de esa empresa."""
    q = (select(StockItem.part_id, func.coalesce(func.sum(StockItem.quantity), 0))
         .where(StockItem.status.in_([int(c) for c in AVAILABLE_STOCK_CODES]), StockItem.location_id.is_not(None)))
    if company_id:
        from .warehouses import company_location_ids

        q = q.where(StockItem.location_id.in_(company_location_ids(session, company_id) or {0}))
    rows = session.execute(q.group_by(StockItem.part_id)).all()
    return {pid: Decimal(str(q)) for pid, q in rows}


def on_order_totals(session: Session) -> dict[int, Decimal]:
    """Cantidad pendiente por recibir en OC abiertas, convertida a unidades base."""
    rows = session.execute(
        select(SupplierPart.part_id, PurchaseOrderLine.quantity, PurchaseOrderLine.received,
               SupplierPart.pack_quantity)
        .join(PurchaseOrderLine.supplier_part).join(PurchaseOrderLine.order)
        .where(PurchaseOrder.status.in_([int(c) for c in OPEN_PO_CODES]))).all()
    out: dict[int, Decimal] = {}
    for pid, qty, rec, pack in rows:
        pend = max(Decimal(str(qty)) - Decimal(str(rec or 0)), Decimal(0)) * Decimal(str(pack or 1))
        out[pid] = out.get(pid, Decimal(0)) + pend
    return out


def low_stock_parts(session: Session) -> list[tuple[Part, Decimal, Decimal]]:
    totals, on_order = stock_totals(session), on_order_totals(session)
    out = []
    for p in session.scalars(select(Part).where(Part.active.is_(True), Part.minimum_stock > 0)):
        have = totals.get(p.id, Decimal(0))
        if have < Decimal(str(p.minimum_stock)):
            out.append((p, have, on_order.get(p.id, Decimal(0))))
    return out

