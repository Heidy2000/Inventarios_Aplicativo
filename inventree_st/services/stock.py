"""Ubicaciones, existencias, movimientos y trazabilidad.

Replica la semántica de los métodos de InvenTree ``StockItem.add_stock``, ``take_stock``,
``stocktake``, ``move``, ``splitStock`` y ``serializeStock``: toda operación deja un registro
en ``StockItemTracking``. Los ítems que llegan a cantidad cero se conservan (no se borran) para
no perder la trazabilidad.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import Company, Part, StockItem, StockItemTracking, StockLocation, StockMovement, User
from ..status import AVAILABLE_STOCK_CODES, MovementType, StockHistoryCode, StockStatus
from . import ledger
from .common import ValidationError, actor_name, non_negative, parse_serials, positive, require, require_text
from .locks import lock

# Tipo de documento del libro según el código de historial con que se crea la existencia
_CREATE_MOVEMENT_TYPE = {StockHistoryCode.RECEIVED_AGAINST_PURCHASE_ORDER: MovementType.PO_RECEIPT,
                         StockHistoryCode.BUILD_OUTPUT_COMPLETED: MovementType.BUILD}
from .parts import check_tree_parent, check_unique_sibling, descendant_ids
from .warehouses import company_id_of, is_consignment
from .own_companies import check_company


# ---------------------------------------------------------------- ubicaciones
def _check_warehouse_fields(session: Session, loc: StockLocation, is_warehouse: bool,
                            consignment_supplier_id: int | None, owner_company_id: int | None = None) -> None:
    """Reglas de bodega, consignación y empresa propia (se validan antes de guardar)."""
    if consignment_supplier_id:
        if not is_warehouse:
            raise ValidationError("Solo una bodega puede ser de consignación: márquela como bodega.")
        sup = session.get(Company, consignment_supplier_id)
        if sup is None or not sup.is_supplier:
            raise ValidationError("El dueño de la consignación debe ser un proveedor registrado.")
    if is_warehouse:
        # con empresas propias registradas, toda bodega es de una (21-dic-2026)
        check_company(session, owner_company_id, "la empresa dueña de la bodega")
    elif owner_company_id:
        raise ValidationError("Solo una bodega tiene empresa: sus estantes y zonas la heredan. Márquela como bodega.")
    if loc.id is None:
        return
    if bool(consignment_supplier_id) != bool(loc.consignment_supplier_id) or (
            is_warehouse != bool(loc.is_warehouse)) or (owner_company_id or None) != loc.owner_company_id:
        # cambiar quién es dueño de la mercancía con existencias adentro alteraría la valoración ya registrada
        ids = descendant_ids(session, StockLocation, loc.id)
        if session.scalar(select(func.count(StockItem.id)).where(StockItem.location_id.in_(ids),
                                                                  StockItem.quantity > 0)):
            raise ValidationError("La ubicación tiene existencias: no se puede cambiar si es bodega, si es de "
                                  "consignación ni su empresa. Traslade o retire primero las existencias.")


def create_location(session: Session, name: str, parent_id: int | None = None, description: str = "",
                    structural: bool = False, external: bool = False, user: User | None = None, *,
                    is_warehouse: bool = False, consignment_supplier_id: int | None = None,
                    owner_company_id: int | None = None) -> StockLocation:
    require(user, "stock")
    name = require_text(name, "Nombre")
    check_tree_parent(session, StockLocation, None, parent_id, "La ubicación")
    check_unique_sibling(session, StockLocation, name, parent_id, None, "una ubicación")
    loc = StockLocation(name=name, parent_id=parent_id, description=description or "", structural=structural,
                        external=external)
    _check_warehouse_fields(session, loc, bool(is_warehouse), consignment_supplier_id, owner_company_id or None)
    loc.is_warehouse, loc.consignment_supplier_id = bool(is_warehouse), consignment_supplier_id or None
    loc.owner_company_id = owner_company_id or None
    session.add(loc)
    session.flush()
    return loc


def update_location(session: Session, loc: StockLocation, user: User | None = None, **fields) -> StockLocation:
    require(user, "stock")
    name = require_text(fields.get("name", loc.name), "Nombre")
    parent_id = fields.get("parent_id", loc.parent_id)
    check_tree_parent(session, StockLocation, loc.id, parent_id, "La ubicación")
    check_unique_sibling(session, StockLocation, name, parent_id, loc.id, "una ubicación")
    structural = fields.get("structural", loc.structural)
    if structural and not loc.structural and session.scalar(
            select(func.count(StockItem.id)).where(StockItem.location_id == loc.id, StockItem.quantity > 0)):
        raise ValidationError("No se puede marcar como estructural: la ubicación tiene existencias.")
    is_wh = bool(fields.get("is_warehouse", loc.is_warehouse))
    consig = fields.get("consignment_supplier_id", loc.consignment_supplier_id) or None
    owner = fields.get("owner_company_id", loc.owner_company_id) or None
    _check_warehouse_fields(session, loc, is_wh, consig, owner)
    if parent_id != loc.parent_id and (is_consignment(session, parent_id) != is_consignment(session, loc.parent_id)):
        ids = descendant_ids(session, StockLocation, loc.id)
        if session.scalar(select(func.count(StockItem.id)).where(StockItem.location_id.in_(ids),
                                                                  StockItem.quantity > 0)):
            raise ValidationError("No se puede mover la ubicación entre una bodega propia y una de consignación "
                                  "mientras tenga existencias.")
    loc.name, loc.parent_id, loc.structural = name, parent_id, structural
    loc.is_warehouse, loc.consignment_supplier_id, loc.owner_company_id = is_wh, consig, owner
    for k in ("description", "external"):
        if k in fields:
            setattr(loc, k, fields[k])
    session.flush()
    return loc


def _check_location(session: Session, location_id: int | None) -> StockLocation:
    if not location_id:
        raise ValidationError("Debe indicar una ubicación.")
    loc = session.get(StockLocation, location_id)
    if loc is None:
        raise ValidationError("La ubicación no existe.")
    if loc.structural:
        raise ValidationError(f"«{loc.pathstring}» es estructural: no puede almacenar existencias directamente.")
    return loc


# ---------------------------------------------------------------- trazabilidad
def _plain(d: Decimal) -> str:
    """Cantidad como texto sin ceros sobrantes (70.00000 → «70»), igual venga de la base o de un cálculo."""
    txt = format(d, "f")
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


def add_tracking(session: Session, item: StockItem, code: StockHistoryCode, user: User | None, notes: str = "",
                 **deltas) -> StockItemTracking:
    clean = {k: (_plain(v) if isinstance(v, Decimal) else v) for k, v in deltas.items() if v is not None}
    entry = StockItemTracking(item=item, part_id=item.part_id, code=int(code), user=actor_name(user),
                              notes=notes or "", deltas=clean)
    session.add(entry)
    return entry


# ---------------------------------------------------------------- creación
def _check_serials_free(session: Session, part: Part, serials: list[str]) -> None:
    if not serials:
        return
    taken = session.scalars(select(StockItem.serial).where(StockItem.part_id == part.id,
                                                           StockItem.serial.in_(serials))).all()
    if taken:
        raise ValidationError(f"Seriales ya existentes para «{part.name}»: {', '.join(sorted(taken))}")


def create_stock(session: Session, part: Part, quantity, location_id: int | None, *, batch: str = "",
                 serials: list[str] | str | None = None, status: int = StockStatus.OK,
                 expiry_date: date | None = None, purchase_price=None, notes: str = "",
                 supplier_part_id: int | None = None, purchase_order_id: int | None = None,
                 tracking_code: StockHistoryCode = StockHistoryCode.CREATED,
                 tracking_notes: str = "", user: User | None = None, _skip_perm: bool = False,
                 movement: StockMovement | None = None, unit_cost=None, tax_rate=0,
                 po_line_id: int | None = None, list_price=None, discount_pct=0, value=None) -> list[StockItem]:
    """Crea existencias y su renglón de entrada en el libro. Con seriales crea un ítem por serial (cantidad 1).

    `unit_cost` es el costo antes de IVA para el libro (por defecto, `purchase_price`). `value` fija el valor exacto
    del renglón (devoluciones: lo que vuelve vale lo que salió); solo sin seriales.
    """
    if not _skip_perm:
        require(user, "stock")
    if part.virtual:
        raise ValidationError("Las partes virtuales no manejan existencias.")
    if not part.active:
        raise ValidationError("La parte está inactiva.")
    qty = positive(quantity)
    _check_location(session, location_id)
    lock(session, parts=[part.id])  # protege el costo promedio frente a otras operaciones del artículo
    if isinstance(serials, str):
        serials = parse_serials(serials) if serials.strip() else []
    serials = serials or []
    if serials:
        if not part.trackable:
            raise ValidationError("Solo las partes rastreables pueden tener números de serie.")
        if qty != int(qty) or len(serials) != int(qty):
            raise ValidationError(f"La cantidad ({qty}) debe coincidir con el número de seriales ({len(serials)}).")
        _check_serials_free(session, part, serials)
    _check_status(status)
    price = non_negative(purchase_price, "precio") if purchase_price not in (None, "") else None
    common = dict(part_id=part.id, location_id=location_id, batch=(batch or "").strip(), status=int(status),
                  expiry_date=expiry_date, purchase_price=price, notes=notes or "", supplier_part_id=supplier_part_id,
                  purchase_order_id=purchase_order_id)
    items = [StockItem(quantity=Decimal(1), serial=s, **common) for s in serials] if serials else \
        [StockItem(quantity=qty, serial=None, **common)]
    for it in items:
        session.add(it)
        it.part = part
    session.flush()
    mv = ledger.ensure_movement(session, movement, _CREATE_MOVEMENT_TYPE.get(tracking_code, MovementType.ENTRY),
                                user, notes=tracking_notes, purchase_order_id=purchase_order_id)
    cost = unit_cost if unit_cost not in (None, "") else price
    for it in items:
        add_tracking(session, it, tracking_code, user, tracking_notes, quantity=it.quantity,
                     location=it.location_id, batch=it.batch or None, serial=it.serial,
                     purchaseorder=purchase_order_id, movement=mv.reference)
        ledger.record(session, mv, part.id, it.quantity, location_id=it.location_id, stock_item=it, unit_cost=cost,
                      tax_rate=tax_rate, po_line_id=po_line_id, list_price=list_price, discount_pct=discount_pct,
                      value=value if not serials else None)
    session.flush()
    return items


# ---------------------------------------------------------------- operaciones
def _check_status(status) -> None:
    try:
        StockStatus(int(status))
    except (ValueError, TypeError):
        raise ValidationError("Estado de existencia inválido.") from None


def _require_located(item: StockItem) -> None:
    if item.location_id is None:
        raise ValidationError("El ítem no está en una ubicación de bodega.")


def add_stock(session: Session, item: StockItem, quantity, notes: str = "", user: User | None = None,
              movement: StockMovement | None = None, unit_cost=None) -> StockItem:
    require(user, "stock")
    lock(session, parts=[item.part_id])  # saldo actualizado y sin cambios simultáneos
    _require_located(item)
    qty = positive(quantity)
    if item.serial:
        raise ValidationError("No se puede sumar cantidad a un ítem serializado.")
    mv = ledger.ensure_movement(session, movement, MovementType.ADJUSTMENT, user, notes=notes)
    item.quantity = Decimal(item.quantity) + qty
    add_tracking(session, item, StockHistoryCode.STOCK_ADD, user, notes, added=qty, quantity=item.quantity,
                 movement=mv.reference)
    cost = unit_cost if unit_cost not in (None, "") else item.purchase_price
    ledger.record(session, mv, item.part_id, qty, location_id=item.location_id, stock_item=item, unit_cost=cost,
                  notes=notes)
    session.flush()
    return item


def remove_stock(session: Session, item: StockItem, quantity, notes: str = "", user: User | None = None,
                 code: StockHistoryCode = StockHistoryCode.STOCK_REMOVE, _skip_perm: bool = False,
                 movement: StockMovement | None = None, requisition_line_id: int | None = None) -> StockItem:
    if not _skip_perm:
        require(user, "stock")
    lock(session, parts=[item.part_id])  # saldo actualizado y sin cambios simultáneos
    _require_located(item)
    qty = positive(quantity)
    if qty > Decimal(item.quantity):
        raise ValidationError(f"No hay suficiente cantidad: disponible {item.quantity}, solicitado {qty}.")
    if item.serial and qty != Decimal(item.quantity):
        raise ValidationError("Un ítem serializado solo puede retirarse completo.")
    mv = ledger.ensure_movement(session, movement, MovementType.ADJUSTMENT, user, notes=notes)
    item.quantity = Decimal(item.quantity) - qty
    add_tracking(session, item, code, user, notes, removed=qty, quantity=item.quantity, movement=mv.reference)
    ledger.record(session, mv, item.part_id, -qty, location_id=item.location_id, stock_item=item,
                  requisition_line_id=requisition_line_id, notes=notes)
    session.flush()
    return item


def count_stock(session: Session, item: StockItem, count, notes: str = "", user: User | None = None,
                movement: StockMovement | None = None) -> StockItem:
    """Conteo físico (stocktake): fija la cantidad al valor contado y registra la diferencia como ajuste."""
    require(user, "stock")
    lock(session, parts=[item.part_id])  # saldo actualizado y sin cambios simultáneos
    _require_located(item)
    qty = non_negative(count, "cantidad contada")
    if item.serial and qty not in (0, 1):
        raise ValidationError("Un ítem serializado solo puede contarse como 0 o 1.")
    before = Decimal(item.quantity)
    diff = qty - before
    mv = ledger.ensure_movement(session, movement, MovementType.ADJUSTMENT, user, notes=notes) if diff else movement
    item.quantity = qty
    add_tracking(session, item, StockHistoryCode.STOCK_COUNT, user, notes, quantity=qty, previous=before,
                 movement=mv.reference if mv else None)
    if diff:
        ledger.record(session, mv, item.part_id, diff, location_id=item.location_id, stock_item=item,
                      unit_cost=item.purchase_price if diff > 0 else None, notes=notes)
    session.flush()
    return item


def split_stock(session: Session, item: StockItem, quantity, notes: str = "", user: User | None = None,
                _skip_perm: bool = False) -> StockItem:
    """Separa una cantidad en un ítem nuevo (hijo) que conserva parte, lote, origen y precio."""
    if not _skip_perm:
        require(user, "stock")
    lock(session, parts=[item.part_id])  # saldo actualizado y sin cambios simultáneos
    qty = positive(quantity)
    if item.serial:
        raise ValidationError("Un ítem serializado no se puede dividir.")
    if qty >= Decimal(item.quantity):
        raise ValidationError("La cantidad a separar debe ser menor que la cantidad del ítem.")
    child = StockItem(part_id=item.part_id, location_id=item.location_id, quantity=qty, batch=item.batch,
                      status=item.status, expiry_date=item.expiry_date, purchase_price=item.purchase_price,
                      packaging=item.packaging, supplier_part_id=item.supplier_part_id,
                      purchase_order_id=item.purchase_order_id, parent_id=item.id)
    session.add(child)
    item.quantity = Decimal(item.quantity) - qty
    session.flush()
    # el hijo hereda el historial del padre, como en InvenTree (copy_history_from)
    for t in list(item.tracking):
        session.add(StockItemTracking(item=child, part_id=t.part_id, code=t.code, date=t.date, user=t.user,
                                      notes=t.notes, deltas=dict(t.deltas or {})))
    add_tracking(session, child, StockHistoryCode.SPLIT_FROM_PARENT, user, notes, stockitem=item.id, quantity=qty)
    add_tracking(session, item, StockHistoryCode.SPLIT_CHILD_ITEM, user, notes, stockitem=child.id,
                 removed=qty, quantity=item.quantity)
    session.flush()
    return child


def move_stock(session: Session, item: StockItem, location_id: int, quantity=None, notes: str = "",
               user: User | None = None, *, movement: StockMovement | None = None) -> StockItem:
    """Mueve el ítem completo o, si se indica una cantidad menor, separa y mueve esa parte.

    Con `movement` el renglón se agrega a ese documento TRA-… (un traslado entre bodegas con varios artículos).
    """
    require(user, "stock")
    lock(session, parts=[item.part_id])  # saldo actualizado y sin cambios simultáneos
    loc = _check_location(session, location_id)
    if location_id == item.location_id:
        raise ValidationError("El ítem ya está en esa ubicación.")
    if is_consignment(session, item.location_id) != is_consignment(session, loc.id):
        # pasar mercancía entre propia y consignación cambia su dueño y su valor: no es un traslado
        raise ValidationError("No se puede trasladar entre una bodega propia y una de consignación.")
    if company_id_of(session, item.location_id) != company_id_of(session, loc.id):
        # cada empresa propia lleva su inventario y su costo (21-dic-2026): pasar entre ellas sería una venta
        raise ValidationError("No se puede trasladar entre bodegas de empresas distintas (AL / ALSM).")
    if Decimal(item.quantity) <= 0:
        raise ValidationError("El ítem no tiene cantidad para mover.")
    target = item
    if quantity not in (None, "") and positive(quantity) < Decimal(item.quantity):
        target = split_stock(session, item, quantity, notes, user)
    elif quantity not in (None, "") and positive(quantity) > Decimal(item.quantity):
        raise ValidationError("La cantidad a mover supera la disponible.")
    origin = target.location_id
    mv = ledger.ensure_movement(session, movement, MovementType.TRANSFER, user, notes=notes)
    out = ledger.record(session, mv, target.part_id, -Decimal(target.quantity), location_id=origin, stock_item=target,
                        notes=notes)
    target.location_id = loc.id
    ledger.record(session, mv, target.part_id, Decimal(target.quantity), location_id=loc.id, stock_item=target,
                  value=-out.value, notes=notes)
    add_tracking(session, target, StockHistoryCode.STOCK_MOVE, user, notes, location=loc.id, origin=origin,
                 quantity=target.quantity, movement=mv.reference)
    session.flush()
    return target


def change_status(session: Session, item: StockItem, status: int, notes: str = "", user: User | None = None):
    require(user, "stock")
    lock(session, parts=[item.part_id])  # saldo actualizado y sin cambios simultáneos
    _check_status(status)
    if int(status) == item.status:
        raise ValidationError("El ítem ya tiene ese estado.")
    previous = item.status
    item.status = int(status)
    add_tracking(session, item, StockHistoryCode.STOCK_UPDATE, user, notes, status=int(status), previous=previous)
    session.flush()
    return item


def serialize_stock(session: Session, item: StockItem, serials: list[str] | str, notes: str = "",
                    user: User | None = None) -> list[StockItem]:
    """Convierte N unidades de un ítem no serializado en N ítems con serial (serializeStock)."""
    require(user, "stock")
    lock(session, parts=[item.part_id])  # saldo actualizado y sin cambios simultáneos
    part = item.part
    if not part.trackable:
        raise ValidationError("La parte no es rastreable.")
    if item.serial:
        raise ValidationError("El ítem ya está serializado.")
    if isinstance(serials, str):
        serials = parse_serials(serials)
    n = len(serials)
    if n == 0:
        raise ValidationError("Indique al menos un serial.")
    if Decimal(n) > Decimal(item.quantity):
        raise ValidationError(f"Hay {item.quantity} unidades; no se pueden crear {n} seriales.")
    _check_serials_free(session, part, serials)
    created = []
    for s in serials:
        new = StockItem(part_id=item.part_id, location_id=item.location_id, quantity=Decimal(1), serial=s,
                        batch=item.batch, status=item.status, expiry_date=item.expiry_date,
                        purchase_price=item.purchase_price, supplier_part_id=item.supplier_part_id,
                        purchase_order_id=item.purchase_order_id, parent_id=item.id)
        session.add(new)
        created.append(new)
    item.quantity = Decimal(item.quantity) - n
    session.flush()
    for new in created:
        add_tracking(session, new, StockHistoryCode.ASSIGNED_SERIAL, user, notes, serial=new.serial,
                     stockitem=item.id)
    add_tracking(session, item, StockHistoryCode.STOCK_SERIALIZED, user, notes, removed=Decimal(n),
                 quantity=item.quantity)
    session.flush()
    return created


def next_serial(session: Session, part: Part) -> int:
    """Siguiente serial numérico libre para la parte."""
    serials = session.scalars(select(StockItem.serial).where(StockItem.part_id == part.id,
                                                             StockItem.serial.is_not(None))).all()
    nums = [int(s) for s in serials if s and s.isdigit()]
    return (max(nums) + 1) if nums else 1


# ---------------------------------------------------------------- consultas
def query_stock(session: Session, *, part_id: int | None = None, location_id: int | None = None,
                include_sublocations: bool = True, text: str = "", in_stock_only: bool = True,
                available_only: bool = False) -> list[StockItem]:
    q = select(StockItem).join(StockItem.part)
    if part_id:
        q = q.where(StockItem.part_id == part_id)
    if location_id:
        ids = descendant_ids(session, StockLocation, location_id) if include_sublocations else [location_id]
        q = q.where(StockItem.location_id.in_(ids))
    if text:
        like = f"%{text.strip()}%"
        q = q.where(or_(Part.name.ilike(like), Part.IPN.ilike(like), StockItem.batch.ilike(like),
                        StockItem.serial.ilike(like)))
    if in_stock_only:
        q = q.where(StockItem.quantity > 0)
    if available_only:
        q = q.where(StockItem.status.in_([int(c) for c in AVAILABLE_STOCK_CODES]), StockItem.location_id.is_not(None))
    return list(session.scalars(q.order_by(Part.name, StockItem.id)))


def available_items_fifo(session: Session, part_id: int, location_id: int | None = None) -> list[StockItem]:
    """Ítems disponibles de una parte, primero los que vencen antes y luego los más antiguos."""
    items = query_stock(session, part_id=part_id, location_id=location_id, available_only=True)
    return sorted(items, key=lambda i: (i.expiry_date or date.max, i.id))


def trace(session: Session, text: str) -> list[StockItem]:
    """Busca ítems por serial o lote exactos (incluye los ya despachados o consumidos)."""
    t = (text or "").strip()
    if not t:
        return []
    return list(session.scalars(select(StockItem).where(or_(StockItem.serial == t, StockItem.batch == t))
                                .order_by(StockItem.id)))


def lineage(item: StockItem) -> tuple[list[StockItem], list[StockItem]]:
    """(ancestros, descendientes) de un ítem."""
    ancestors, node, seen = [], item.parent, set()
    while node is not None and node.id not in seen:
        seen.add(node.id)
        ancestors.append(node)
        node = node.parent
    desc, stack = [], list(item.children)
    while stack:
        n = stack.pop()
        desc.append(n)
        stack.extend(n.children)
    return ancestors, desc


def recent_tracking(session: Session, limit: int = 50, part_id: int | None = None) -> list[StockItemTracking]:
    q = select(StockItemTracking).order_by(StockItemTracking.id.desc()).limit(limit)
    if part_id:
        q = q.where(StockItemTracking.part_id == part_id)
    return list(session.scalars(q))
