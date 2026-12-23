"""Requisiciones de compra con aprobación en dos niveles. Funcionalidad PROPIA: InvenTree no la tiene.

Flujo (fase 4, confirmado por Área Limpia el 14-dic-2026):
Creada → En aprobación del área → En aprobación general → Aprobada (en compras) → … → Cerrada / Atendida.
- El área de la requisición es la del usuario que la crea (no se elige). El aprobador del primer nivel es el que
  tenga asignado esa área en el maestro (se guarda en el área: si cambia el gerente, las pendientes pasan al nuevo).
- El segundo nivel lo decide SOLO un usuario con rol Aprobador general (permiso «approve»; el administrador no,
  16-dic-2026). Toda requisición pasa por él, aunque se omita el nivel del área.
- Cada nivel puede aprobar (y bajar la cantidad aprobada, nunca subirla), devolver al solicitante (observación
  obligatoria; al reenviarla vuelve a empezar en el área) o anular (motivo obligatorio).
- Si el aprobador del área es también Aprobador general (caso de Financiera), su aprobación vale por los dos niveles y
  la requisición pasa directo a Compras (22-dic-2026). Quedan registrados los dos niveles a su nombre.
- Segregación: nadie decide su propia requisición. Fuera del caso anterior, quien aprobó el nivel del área no aprueba el
  general. Si el solicitante es el aprobador de su área, ese nivel queda registrado como omitido y decide el
  aprobador general.
- «Cerrada» cuando todo lo aprobado quedó en órdenes o entregado desde bodega (no por aprobarla ni por tener una
  sola línea en una OC). Bodega puede seguir entregando lo que llegue por esas órdenes; al entregarlo todo queda
  «Atendida».
- Nada se borra: cada acción queda en `requisition_event` (quién, cuándo, acción, estado y observación).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from ..models import (
    Part, PurchaseOrder, Requisition, RequisitionAttachment, RequisitionEvent, RequisitionLine, StockMovementLine,
    SupplierPart, User,
)
from ..models import CostCenter
from ..status import EDITABLE_REQ_CODES, PENDING_APPROVAL_CODES
from ..status import RequisitionStatus as R
from ..status import Role
from .common import ValidationError, actor_name, can, next_reference, non_negative, positive, require, require_text
from .costcenters import check_active
from .locks import lock
from .parts import stock_totals
from .purchasing import PURCHASE_TYPES, add_line, create_purchase_order

# Nombres de las acciones de la bitácora, para mostrarlas
ACTIONS = {"crear": "Creó", "radicar": "Envió a aprobación", "aprobar_area": "Aprobó (área)",
           "omitir_area": "Nivel del área omitido", "aprobar_general": "Aprobó (general)", "devolver": "Devolvió",
           "anular": "Anuló", "cantidad": "Ajustó cantidad aprobada", "orden": "Orden de compra",
           "entrega": "Entrega desde bodega", "estado": "Cambio de estado"}
DECISIONS = ("aprobar_area", "omitir_area", "aprobar_general", "devolver", "anular")


def log_event(session: Session, req: Requisition, user: User | None, notes: str = "",
              action: str = "") -> RequisitionEvent:
    ev = RequisitionEvent(requisition_id=req.id, status=int(req.status), at=datetime.now(), user=actor_name(user),
                          notes=notes or "", action=action[:20])
    req.events.append(ev)  # la cascada la agrega a la sesión (add + append duplicaría la lista en memoria)
    return ev


# Elementos (materiales, repuestos: pasan por almacén) y servicios (no mueven inventario; terminan en una orden de
# servicio y un recibido a satisfacción). Separadas como en el ERP actual de Área Limpia.
KINDS = {"elementos": "Elementos", "servicios": "Servicios"}


def check_kind(req: Requisition, part: Part) -> None:
    """Una requisición de servicios solo lleva servicios (artículos «servicio») y una de elementos solo elementos."""
    if (req.kind == "servicios") != bool(part.virtual):
        raise ValidationError(f"«{part.name}» es {'un servicio' if part.virtual else 'un elemento'}: va en una "
                              f"requisición de {'servicios' if part.virtual else 'elementos'}.")


def user_area(session: Session, user: User | None, area_id: int | None = None) -> CostCenter | None:
    """Área de quien crea la requisición: la de su usuario. Solo el contexto de sistema (user=None: datos de
    ejemplo, pruebas, cargas) puede indicarla."""
    if user is not None:
        if user.area_id is None:
            raise ValidationError("Tu usuario no tiene área asignada: pide al administrador que la asigne en "
                                  "Configuración → Administración → Usuarios.")
        area = session.get(CostCenter, user.area_id)
    else:
        if not area_id:
            return None
        area = session.get(CostCenter, area_id)
    if area is None or not area.active or area.kind != "area":
        raise ValidationError("El área del usuario no existe, está inactiva o no es un área del maestro.")
    return area


def create_requisition(session: Session, department: str = "", *, cost_center_id: int | None = None,
                       work_order: str = "", justification: str = "", needed_by: date | None = None,
                       kind: str = "elementos", area_id: int | None = None, user: User | None = None) -> Requisition:
    """Crea la requisición en estado Creada. El área es la del usuario (ver `user_area`)."""
    require(user, "request")
    if kind not in KINDS:
        raise ValidationError("Tipo de requisición inválido: elementos o servicios.")
    area = user_area(session, user, area_id)
    cc = check_active(session, cost_center_id)
    req = Requisition(reference=next_reference(session, Requisition, "REQ"),
                      department=area.name if area is not None else require_text(department, "Área solicitante"),
                      area_id=area.id if area is not None else None, justification=justification,
                      needed_by=needed_by, requested_by=actor_name(user), status=int(R.DRAFT),
                      cost_center_id=cc.id, work_order=(work_order or "").strip()[:64], kind=kind)
    session.add(req)
    session.flush()
    log_event(session, req, user, "Creada", "crear")
    session.flush()
    return req


def create_requisition_with_lines(session: Session, department: str, lines: list[dict], *,
                                  cost_center_id: int | None = None, work_order: str = "", justification: str = "",
                                  needed_by: date | None = None, submit: bool = False, kind: str = "elementos",
                                  area_id: int | None = None, user: User | None = None) -> Requisition:
    """Crea la requisición con todas sus líneas en una sola transacción.

    `lines` = [{part_id, quantity, notes}]. Si una línea no es válida no se crea nada. Con `submit=True` queda
    enviada a aprobación de inmediato.
    """
    if not lines:
        raise ValidationError("Agregue al menos un artículo a la requisición.")
    seen = set()
    for ln in lines:
        if ln.get("part_id") in seen:
            part = session.get(Part, ln["part_id"])
            raise ValidationError(f"«{part.name if part else ln['part_id']}» está repetido: sume las cantidades en "
                                  "una sola línea.")
        seen.add(ln.get("part_id"))
    req = create_requisition(session, department, cost_center_id=cost_center_id, work_order=work_order,
                             justification=justification, needed_by=needed_by, kind=kind, area_id=area_id, user=user)
    for ln in lines:
        part = session.get(Part, ln.get("part_id") or 0)
        if part is None:
            raise ValidationError("Una línea no tiene un artículo válido.")
        add_requisition_line(session, req, part, ln.get("quantity"), notes=ln.get("notes") or "", user=user)
    if submit:
        submit_requisition(session, req, user=user)
    return req


def _check_editable(req: Requisition) -> None:
    if req.status not in EDITABLE_REQ_CODES:
        raise ValidationError(f"{req.reference} está «{R.label_of(req.status)}»: solo se modifica en estado Creada "
                              "o Devuelta.")


def _owner_or_admin(req: Requisition, user: User | None) -> None:
    if user is None or user.role == Role.ADMIN:
        return
    if req.requested_by != user.username:
        raise ValidationError("Solo quien creó la requisición puede modificarla.")


def add_requisition_line(session: Session, req: Requisition, part: Part, quantity, *,
                         supplier_part: SupplierPart | None = None, notes: str = "",
                         user: User | None = None) -> RequisitionLine:
    require(user, "request")
    _owner_or_admin(req, user)
    _check_editable(req)
    if not part.purchaseable or not part.active:
        raise ValidationError(f"«{part.name}» no es una parte comprable activa.")
    if supplier_part is not None and supplier_part.part_id != part.id:
        raise ValidationError("La parte de proveedor no corresponde a la parte.")
    check_kind(req, part)
    if any(ln.part_id == part.id for ln in req.lines):
        raise ValidationError(f"«{part.name}» ya está en la requisición: modifique la cantidad de esa línea.")
    line = RequisitionLine(requisition_id=req.id, part_id=part.id, quantity=positive(quantity),
                           supplier_part_id=supplier_part.id if supplier_part else None, notes=notes,
                           stock_at_request=0 if part.virtual else stock_totals(session, req.company_id).get(part.id, 0))
    req.lines.append(line)  # la cascada lo agrega (session.add antes del append lo duplicaba en memoria)
    session.flush()
    return line


def update_requisition_line(session: Session, line: RequisitionLine, quantity, notes: str | None = None,
                            user: User | None = None) -> RequisitionLine:
    require(user, "request")
    req = line.requisition
    _owner_or_admin(req, user)
    _check_editable(req)
    line.quantity = positive(quantity)
    if notes is not None:
        line.notes = notes
    session.flush()
    return line


def remove_requisition_line(session: Session, line: RequisitionLine, user: User | None = None) -> None:
    require(user, "request")
    req = line.requisition
    _owner_or_admin(req, user)
    _check_editable(req)
    req.lines.remove(line)
    session.delete(line)
    session.flush()


def set_requisition_header(session: Session, req: Requisition, *, cost_center_id: int | None,
                           work_order: str = "", user: User | None = None) -> Requisition:
    """Cambia centro de costo y OT de un borrador (p. ej. borradores creados antes de que fueran obligatorios)."""
    require(user, "request")
    _owner_or_admin(req, user)
    _check_editable(req)
    req.cost_center_id = check_active(session, cost_center_id).id
    req.work_order = (work_order or "").strip()[:64]
    session.flush()
    return req


def area_approver(session: Session, req: Requisition) -> User | None:
    """Aprobador del primer nivel: el asignado HOY al área de la requisición (activo)."""
    area = session.get(CostCenter, req.area_id) if req.area_id else None
    approver = session.get(User, area.approver_id) if area is not None and area.approver_id else None
    return approver if approver is not None and approver.active else None


def submit_requisition(session: Session, req: Requisition, user: User | None = None) -> Requisition:
    """Envía a aprobación (desde Creada o Devuelta). Siempre empieza en el nivel del área."""
    require(user, "request")
    lock(session, rows=[req])
    _owner_or_admin(req, user)
    if req.status not in EDITABLE_REQ_CODES:
        raise ValidationError("Solo se envían requisiciones en estado Creada o Devuelta.")
    if not req.lines:
        raise ValidationError("La requisición no tiene líneas.")
    check_active(session, req.cost_center_id)  # borradores anteriores a la regla no tienen centro de costo
    if req.area_id is None:  # creadas antes de la fase 4: toman el área de quien la envía
        area = user_area(session, user) if user is not None else None
        if area is None:
            raise ValidationError(f"{req.reference} no tiene área: no se sabe quién debe aprobarla.")
        req.area_id, req.department = area.id, area.name
    approver = area_approver(session, req)
    if approver is None:
        raise ValidationError(f"El área «{req.department}» no tiene aprobador asignado (o está inactivo). Pide al "
                              "administrador que lo asigne en Configuración → Administración → Áreas y aprobadores.")
    returned = req.status == R.RETURNED
    for ln in req.lines:  # una devuelta se vuelve a aprobar completa
        ln.approved_quantity = None
    req.area_approved_by = req.area_approved_at = req.general_approved_by = req.general_approved_at = None
    req.submitted_at = datetime.now()
    if approver.username == req.requested_by:
        req.status = int(R.GENERAL)
        log_event(session, req, user, f"Nivel del área omitido: quien solicita ({req.requested_by}) es el aprobador "
                                      f"de «{req.department}». Pasa a aprobación general.", "omitir_area")
    else:
        req.status = int(R.SUBMITTED)
        log_event(session, req, user, ("Reenviada" if returned else "Enviada") + f" a aprobación de "
                                      f"{approver.display}", "radicar")
    session.flush()
    return req


def covers_both_levels(session: Session, req: Requisition, user: User | None) -> bool:
    """¿Es este usuario el aprobador del área de la requisición y, a la vez, Aprobador general?"""
    if user is None or not can(user, "approve"):
        return False
    approver = area_approver(session, req)
    return approver is not None and approver.id == user.id


def can_decide(session: Session, req: Requisition, user: User | None) -> bool:
    """¿Puede este usuario aprobar o devolver la requisición en su etapa actual?"""
    if user is None or not user.active or req.requested_by == user.username:
        return False
    if req.status == R.SUBMITTED:
        approver = area_approver(session, req)
        return approver is not None and approver.id == user.id
    if req.status == R.GENERAL:
        return can(user, "approve") and (req.area_approved_by != user.username
                                         or covers_both_levels(session, req, user))
    return False


def _check_decider(session: Session, req: Requisition, user: User | None) -> None:
    if user is None:
        raise ValidationError("La aprobación requiere un usuario identificado.")
    if req.status not in PENDING_APPROVAL_CODES:
        raise ValidationError(f"{req.reference} está «{R.label_of(req.status)}»: no tiene aprobación pendiente.")
    if req.requested_by == user.username:
        raise ValidationError("No puedes decidir tu propia requisición.")
    if can_decide(session, req, user):
        return
    if req.status == R.SUBMITTED:
        approver = area_approver(session, req)
        raise ValidationError(f"{req.reference} está en aprobación del área «{req.department}»: la decide "
                              f"{approver.display if approver else 'el aprobador del área (sin asignar)'}.")
    if req.area_approved_by == user.username:
        raise ValidationError("Aprobaste esta requisición en el nivel del área: la aprobación general la decide "
                              "otra persona.")
    raise ValidationError("La aprobación general la decide un usuario con rol Aprobador general.")


def _apply_quantities(session: Session, req: Requisition, quantities: dict[int, object] | None,
                      user: User | None) -> None:
    """Fija la cantidad aprobada de cada línea: solo a la baja respecto a lo vigente (0 excluye la línea)."""
    quantities = quantities or {}
    ids = {ln.id for ln in req.lines}
    if set(quantities) - ids:
        raise ValidationError("Una de las cantidades no corresponde a una línea de la requisición.")
    changes, plan = [], []
    for ln in req.lines:  # primero se valida todo; luego se asigna
        current = ln.effective_quantity
        new = current if quantities.get(ln.id) in (None, "") else non_negative(quantities[ln.id], "cantidad aprobada")
        if new > current:
            raise ValidationError(f"«{ln.part.name}»: la cantidad aprobada ({new}) no puede superar "
                                  f"{'la solicitada' if ln.approved_quantity is None else 'la ya aprobada'} "
                                  f"({current}).")
        if new != current:
            changes.append(f"{ln.part.IPN or ln.part.name}: {current.normalize():f} → {new.normalize():f}")
        plan.append((ln, new))
    if all(new <= 0 for _, new in plan):
        raise ValidationError("Todas las cantidades aprobadas quedarían en cero: para no aprobar nada, anula la "
                              "requisición.")
    for ln, new in plan:
        ln.approved_quantity = new
    if changes:
        log_event(session, req, user, "; ".join(changes), "cantidad")


def approve_requisition(session: Session, req: Requisition, notes: str = "", user: User | None = None, *,
                        quantities: dict[int, object] | None = None) -> Requisition:
    """Aprueba la etapa actual; las dos de una vez si quien aprueba el área es también Aprobador general.
    `quantities` = {id_línea: cantidad aprobada} (opcional, solo a la baja)."""
    lock(session, rows=[req])  # dos aprobadores a la vez: el segundo ve la requisición ya decidida
    _check_decider(session, req, user)
    now = datetime.now()
    _apply_quantities(session, req, quantities, user)
    area_level = req.status == R.SUBMITTED
    both = area_level and covers_both_levels(session, req, user)
    text = notes
    if area_level:
        req.area_approved_by, req.area_approved_at = user.username, now
        req.status = int(R.GENERAL)
        action, default = "aprobar_area", "Aprobada por el área; pasa a aprobación general"
        if both:  # queda un evento por nivel: la observación va en el primero
            log_event(session, req, user, notes or "Aprobada por el área", action)
            text = "Quien aprueba el área es también Aprobador general: su aprobación cubre los dos niveles"
    if both or not area_level:
        req.general_approved_by, req.general_approved_at = user.username, now
        req.status = int(R.APPROVED)
        action, default = "aprobar_general", "Aprobación general: queda en Compras"
    req.decided_by, req.decided_at, req.decision_notes = user.username, now, notes or ""
    log_event(session, req, user, text or default, action)
    session.flush()
    return req


def return_requisition(session: Session, req: Requisition, notes: str, user: User | None = None) -> Requisition:
    """Devuelve al solicitante para ajustes (desde cualquiera de los dos niveles). Observación obligatoria."""
    lock(session, rows=[req])
    notes = require_text(notes, "Observación de la devolución")
    if not (user is not None and user.role == Role.ADMIN and req.status in PENDING_APPROVAL_CODES
            and req.requested_by != user.username):
        _check_decider(session, req, user)  # el administrador puede devolver una atascada (p. ej. área sin aprobador)
    stage = "del área" if req.status == R.SUBMITTED else "general"
    req.status = int(R.RETURNED)
    req.decided_by, req.decided_at, req.decision_notes = user.username, datetime.now(), notes
    log_event(session, req, user, f"Devuelta en aprobación {stage}: {notes}", "devolver")
    session.flush()
    return req


CANCELLABLE_REQ_CODES = [R.DRAFT, R.RETURNED, R.SUBMITTED, R.GENERAL, R.APPROVED]


def can_cancel(session: Session, req: Requisition, user: User | None) -> bool:
    if req.status not in CANCELLABLE_REQ_CODES:
        return False
    if user is None or user.role == Role.ADMIN or req.requested_by == user.username:
        return True
    if req.status in PENDING_APPROVAL_CODES:
        return can_decide(session, req, user)
    return req.status == R.APPROVED and can(user, "approve")


def cancel_requisition(session: Session, req: Requisition, reason: str = "", user: User | None = None) -> Requisition:
    """Anula (no borra): queda quién, cuándo y por qué. La pueden anular quien la creó, el aprobador de la etapa
    pendiente, un aprobador general mientras está en Compras sin órdenes, o un administrador."""
    lock(session, rows=[req])
    reason = require_text(reason, "Motivo de la anulación")
    if req.status not in CANCELLABLE_REQ_CODES:
        raise ValidationError(f"{req.reference} está «{R.label_of(req.status)}»: ya no se puede anular.")
    if not can_cancel(session, req, user):
        raise ValidationError("No puedes anular esta requisición en su etapa actual.")
    from .procurement import open_orders_of

    pos = open_orders_of(session, req)
    if pos:
        raise ValidationError(f"{req.reference} tiene órdenes abiertas ({', '.join(p.reference for p in pos)}). "
                              "Cancélalas en Compras antes de anular la requisición.")
    now = datetime.now()
    req.status = int(R.CANCELLED)
    req.cancelled_by, req.cancelled_at, req.cancel_reason = actor_name(user), now, reason
    req.decided_by, req.decided_at, req.decision_notes = actor_name(user), now, reason
    log_event(session, req, user, reason, "anular")
    session.flush()
    return req


def packs_needed(quantity: Decimal, pack_quantity: Decimal) -> Decimal:
    """Empaques necesarios para cubrir la cantidad pedida (se redondea hacia arriba)."""
    return (Decimal(quantity) / Decimal(pack_quantity)).to_integral_value(rounding=ROUND_CEILING)


def create_order_from_requisition_lines(session: Session, supplier_id: int, items: list[dict], *,
                                        destination_id: int | None = None, purchase_type: str | None = None,
                                        description: str = "", supplier_reference: str = "",
                                        target_date: date | None = None, user: User | None = None) -> PurchaseOrder:
    """Bandeja de Compras: una orden para un proveedor con líneas de una o varias requisiciones aprobadas.

    `items` = [{requisition_line_id, quantity (empaques; vacío = lo pendiente redondeado al empaque),
    supplier_part_id (opcional; si no, la referencia del proveedor para ese artículo, que se crea si falta),
    purchase_price (opcional)}]. Todas las líneas deben ser del mismo tipo (elementos u servicios).
    """
    require(user, "purchase")
    from ..models import Company
    from .procurement import PURCHASABLE_REQ_CODES, coverage
    from .purchasing import supplier_part_for

    if not items:
        raise ValidationError("Elige al menos una línea de requisición.")
    supplier = session.get(Company, supplier_id or 0)
    if supplier is None:
        raise ValidationError("Elige el proveedor.")
    rls = []
    for it in items:
        rl = session.get(RequisitionLine, it.get("requisition_line_id") or 0)
        if rl is None:
            raise ValidationError("Una de las líneas de requisición no existe.")
        if rl.requisition.status not in PURCHASABLE_REQ_CODES:
            raise ValidationError(f"{rl.requisition.reference} está «{R.label_of(rl.requisition.status)}»: solo se "
                                  "compra lo de requisiciones aprobadas con cantidades pendientes.")
        rls.append(rl)
    kinds = {rl.requisition.kind for rl in rls}
    if len(kinds) > 1:
        raise ValidationError("Una orden no mezcla elementos y servicios: crea una orden para cada tipo.")
    reqs = list({rl.requisition_id: rl.requisition for rl in rls}.values())
    companies = {r.company_id for r in reqs}
    if len(companies) > 1:
        raise ValidationError("Las requisiciones son de empresas distintas (AL / ALSM): crea una orden para cada "
                              "empresa.")
    if purchase_type is None:  # el de las requisiciones si coinciden; si no, hay que elegirlo
        types = {r.purchase_type or "estrategica" for r in reqs}
        if len(types) > 1:
            raise ValidationError("Las requisiciones tienen distinto tipo de compra: elige el de la orden.")
        purchase_type = types.pop()
    po = create_purchase_order(session, supplier, user=user, destination_id=destination_id,
                               purchase_type=purchase_type, supplier_reference=supplier_reference,
                               target_date=target_date,
                               description=description or "Desde " + ", ".join(r.reference for r in reqs),
                               order_type="servicio" if kinds == {"servicios"} else "compra",
                               company_id=companies.pop())
    for it, rl in zip(items, rls):
        sp = session.get(SupplierPart, it["supplier_part_id"]) if it.get("supplier_part_id") else \
            supplier_part_for(session, supplier, rl.part, user=user)
        qty = it.get("quantity")
        if qty in (None, "", 0):
            need = coverage(session, [rl.id])[rl.id]["por_comprar"]
            if need <= 0:
                raise ValidationError(f"«{rl.part.name}» ({rl.requisition.reference}) ya no tiene cantidades "
                                      "pendientes por comprar.")
            qty = packs_needed(need, sp.pack_quantity)
        add_line(session, po, sp, qty, purchase_price=it.get("purchase_price"), requisition_line_id=rl.id,
                 notes=f"{rl.requisition.reference}: {rl.notes}".strip(": "), user=user, _skip_perm=True)
    for req in reqs:
        refresh_status(session, req, user, f"Orden {po.reference}", "orden", always_log=True)
    session.flush()
    return po


# ---------------------------------------------------------------- atención desde bodega (libro de movimientos)
def delivered_by_line(session: Session, req: Requisition) -> dict[int, Decimal]:
    """Cantidad entregada por línea, calculada desde el libro (salidas enlazadas a la línea)."""
    ids = [ln.id for ln in req.lines]
    if not ids:
        return {}
    rows = session.execute(select(StockMovementLine.requisition_line_id, func.sum(StockMovementLine.quantity))
                           .where(StockMovementLine.requisition_line_id.in_(ids))
                           .group_by(StockMovementLine.requisition_line_id)).all()
    return {rid: -Decimal(str(qv)) for rid, qv in rows}


def pending_by_line(session: Session, req: Requisition) -> dict[int, Decimal]:
    done = delivered_by_line(session, req)
    return {ln.id: max(ln.effective_quantity - done.get(ln.id, Decimal(0)), Decimal(0)) for ln in req.lines}


POST_APPROVAL_CODES = [R.APPROVED, R.ORDERED, R.PARTIAL, R.CLOSED, R.FULFILLED]


def refresh_status(session: Session, req: Requisition, user: User | None = None, note: str = "",
                   action: str = "estado", always_log: bool = False) -> None:
    """Recalcula el estado de una requisición aprobada según lo que cubre cada línea (cantidad aprobada):

    - Atendida: todo entregado desde bodega (servicios: todo recibido a satisfacción).
    - Cerrada (en OC): nada pendiente por comprar (lo que falta está pedido en órdenes o ya se entregó).
    - En compras con OC parcial / Atendida parcialmente / Aprobada: aún queda algo por comprar.
    Se llama tras cada entrega, orden creada, línea quitada u orden cancelada (vuelve a abrir si hace falta).
    """
    if req.status not in POST_APPROVAL_CODES:
        return
    from .procurement import coverage

    session.flush()
    cov = coverage(session, [ln.id for ln in req.lines])
    services = req.kind == "servicios"
    done = {ln.id: cov[ln.id]["recibido" if services else "entregado"] for ln in req.lines}
    if all(done[ln.id] >= ln.effective_quantity for ln in req.lines):
        new = R.FULFILLED
    elif all(cov[ln.id]["por_comprar"] <= 0 for ln in req.lines):
        new = R.CLOSED
    elif any(c["pedido"] > 0 for c in cov.values()):
        new = R.ORDERED
    elif any(v > 0 for v in done.values()):
        new = R.PARTIAL
    else:
        new = R.APPROVED
    changed = req.status != new
    req.status = int(new)
    if changed or always_log:
        log_event(session, req, user, note or f"Pasa a «{R.label_of(new)}»", action)
    session.flush()


def refresh_fulfillment(session: Session, req: Requisition, user: User | None = None, reference: str = "") -> None:
    """Tras una salida de bodega enlazada a la requisición."""
    refresh_status(session, req, user, f"Entrega {reference}".strip(), "entrega", always_log=True)


def refresh_service_requisition(session: Session, req: Requisition, user: User | None = None) -> None:
    """Requisición de servicios: Atendida cuando todas sus líneas quedan recibidas a satisfacción."""
    lock(session, rows=[req])
    refresh_status(session, req, user, "Servicio recibido a satisfacción" if req.kind == "servicios" else "")


def pending_for_approval(session: Session, user: User | None = None, *,
                         visible_to: User | None = None) -> list[Requisition]:
    """Bandeja de aprobación. Sin usuario: todas las pendientes. Con usuario: solo las que él puede decidir.
    `visible_to`: todas las pendientes que ese usuario puede ver (resumen de Inicio)."""
    q = (select(Requisition).where(Requisition.status.in_([int(c) for c in PENDING_APPROVAL_CODES]))
         .order_by(Requisition.submitted_at, Requisition.id))
    reqs = list(session.scalars(visible(session, q, visible_to)))
    return reqs if user is None else [r for r in reqs if can_decide(session, r, user)]


def general_approvers(session: Session) -> list[User]:
    """Usuarios activos que pueden decidir la aprobación general."""
    return list(session.scalars(select(User).where(User.role == Role.APPROVER, User.active).order_by(User.username)))


def is_area_approver(session: Session, user: User | None) -> bool:
    return user is not None and session.scalar(
        select(func.count(CostCenter.id)).where(CostCenter.approver_id == user.id, CostCenter.active)) > 0


def pending_with(session: Session, req: Requisition) -> str:
    """Quién tiene pendiente la siguiente acción."""
    if req.status in EDITABLE_REQ_CODES:
        return f"{req.requested_by} (solicitante)"
    if req.status == R.SUBMITTED:
        approver = area_approver(session, req)
        return f"{approver.display} (aprobador del área)" if approver else "Área sin aprobador asignado"
    if req.status == R.GENERAL:
        return "Aprobación general (rol Aprobador general)"
    if req.status in (R.APPROVED, R.ORDERED, R.PARTIAL):
        return "Compras"
    if req.status == R.CLOSED:
        return "Bodega (entregar lo que llegue)" if req.kind == "elementos" else "Recibido a satisfacción"
    return "—"


def last_decision(req: Requisition) -> RequisitionEvent | None:
    return next((e for e in reversed(req.events) if e.action in DECISIONS), None)


# Estados que Compras y Bodega atienden: aprobadas por los dos niveles, en adelante.
IN_PROCUREMENT_CODES = (R.APPROVED, R.ORDERED, R.PARTIAL, R.CLOSED, R.FULFILLED)


def visible_requisitions_filter(session: Session, user: User | None):
    """Condición SQL de las requisiciones que puede ver un usuario; None = todas. Única regla de visibilidad
    (pedida por Área Limpia el 15-dic-2026): toda pantalla, reporte o exportación que liste requisiciones la aplica.

    - Administrador y Solo lectura (auditoría): todas. Sin usuario (sistema, pruebas): todas.
    - Cualquiera: las que él creó y aquellas en las que tomó una decisión (aprobar, devolver, anular), aunque ya no
      sea el aprobador de esa área.
    - Aprobador de un área (de cualquier rol): las de su área ya enviadas (no los borradores sin enviar).
    - Rol Aprobador general: además, las que esperan la aprobación general.
    - Compras y Operador de inventario: además, las aprobadas en adelante y las anuladas después de aprobarse.
    El Solicitante sin área a cargo solo ve las suyas.
    """
    if user is None or user.role in (Role.ADMIN, Role.VIEWER):
        return None
    ev = aliased(RequisitionEvent)  # alias: la consulta externa puede ser sobre requisition_event (historial)
    decided = (select(ev.id).where(ev.requisition_id == Requisition.id, ev.user == user.username,
                                   ev.action.in_(DECISIONS)).correlate(Requisition).exists())
    cond = (Requisition.requested_by == user.username) | decided
    areas = list(session.scalars(select(CostCenter.id).where(CostCenter.approver_id == user.id)))
    if areas:
        cond = cond | (Requisition.area_id.in_(areas) & (Requisition.status != int(R.DRAFT)))
    if user.role == Role.APPROVER:
        cond = cond | (Requisition.status == int(R.GENERAL))
    if user.role in (Role.BUYER, Role.OPERATOR):
        cond = cond | Requisition.status.in_([int(c) for c in IN_PROCUREMENT_CODES]) | (
            (Requisition.status == int(R.CANCELLED)) & Requisition.general_approved_at.is_not(None))
    return cond


def visible(session: Session, query, user: User | None):
    """Aplica la regla de visibilidad a una consulta que ya incluye la tabla requisition."""
    cond = visible_requisitions_filter(session, user)
    return query if cond is None else query.where(cond)


def can_view(session: Session, req: Requisition | None, user: User | None) -> bool:
    """¿Puede este usuario abrir la requisición? (enlaces y selecciones guardadas no saltan el filtro)."""
    if req is None:
        return False
    return session.scalar(visible(session, select(Requisition.id).where(Requisition.id == req.id), user)) is not None


def purchase_orders_of(req: Requisition) -> list[PurchaseOrder]:
    seen, out = set(), []
    for line in req.lines:
        for pol in line.po_lines:
            if pol.order_id not in seen:
                seen.add(pol.order_id)
                out.append(pol.order)
    return out




# ---------------------------------------------------------------- encabezado tipo ERP (pestaña «Información general»)
DEFAULT_AGENCY = "Área Limpia D.C. S.A.S. E.S.P. - Bogotá D.C."
# Agencias fijas, en orden. «Área Limpia Servicios Medioambientales» agregada a pedido de Área Limpia (16-dic-2026).
AGENCIES = [DEFAULT_AGENCY, "Área Limpia Servicios Medioambientales"]


def agencies(session: Session | None = None) -> list[str]:
    """Agencias (sedes) que pueden radicar documentos. Con empresas propias registradas (21-dic-2026), son sus
    nombres. Si no hay: las fijas (AGENCIES) y, después, las que se declaren con ``[empresa] agencias = ["…", "…"]``
    en secrets (sin repetir). En traslados y devoluciones el dato solo se registra, no cambia el flujo."""
    if session is not None:
        from .own_companies import list_companies

        names = [c.name for c in list_companies(session, active_only=True)]
        if names:
            return names
    try:
        import streamlit as st

        configured = list(st.secrets.get("empresa", {}).get("agencias", []))
    except Exception:
        configured = []
    out = list(AGENCIES)
    for a in (str(x).strip() for x in configured):
        if a and a not in out:
            out.append(a)
    return out


def save_requisition_header(session: Session, req: Requisition | None = None, *, kind: str = "elementos",
                            agency: str = "", purchase_type: str = "", area_id: int | None = None,
                            cost_center_id: int | None = None, budgeted: bool = False,
                            needed_by: date | None = None, delivery_deadline: date | None = None,
                            justification: str = "", work_order: str = "", company_id: int | None = None,
                            user: User | None = None) -> Requisition:
    """«Grabar» de la pestaña «Información general»: crea la requisición (sin líneas, estado Creada) o actualiza su encabezado.

    Obligatorios, como en el ERP actual: agencia, tipo de compra, área que requiere (área del maestro de centros de
    costo), centro de costo, fecha requerida, plazo de entrega límite y especificaciones u observaciones.
    SUPUESTO: ninguna de las dos fechas puede ser anterior a la fecha de la requisición; entre ellas no se exige orden.
    Con empresas propias registradas (21-dic-2026) la agencia es la empresa que requiere (`company_id`, obligatoria):
    se atiende desde bodegas de esa empresa y se compra en órdenes de esa empresa. `agency` guarda su nombre.
    """
    from .own_companies import check_company, has_companies

    company = None
    if has_companies(session):
        company = check_company(session, company_id, "la empresa que requiere")
        agency = company.name
    agency = require_text(agency, "Agencia")
    if not purchase_type:
        raise ValidationError("Elige el tipo de compra.")
    if purchase_type not in PURCHASE_TYPES:
        raise ValidationError(f"Tipo de compra inválido. Opciones: {', '.join(PURCHASE_TYPES.values())}.")
    # el área es la del usuario que crea (decisión B); al editar se conserva la de la requisición
    if req is not None and req.area_id:
        area = session.get(CostCenter, req.area_id)
    else:
        area = user_area(session, user, area_id)
        if area is None:
            raise ValidationError("Indica el área que requiere.")
    if needed_by is None:
        raise ValidationError("La fecha requerida es obligatoria.")
    if delivery_deadline is None:
        raise ValidationError("El plazo de entrega límite es obligatorio.")
    start = req.created_at.date() if req is not None and req.created_at else date.today()
    if needed_by < start or delivery_deadline < start:
        raise ValidationError("La fecha requerida y el plazo de entrega no pueden ser anteriores a la fecha de la "
                              "requisición.")
    justification = require_text(justification, "Especificaciones u observaciones")
    if req is None:
        req = create_requisition(session, area.name, cost_center_id=cost_center_id, work_order=work_order,
                                 justification=justification, needed_by=needed_by, kind=kind, area_id=area.id,
                                 user=user)
    else:
        require(user, "request")
        _owner_or_admin(req, user)
        _check_editable(req)
        req.cost_center_id = check_active(session, cost_center_id).id
        req.department = area.name
        req.justification = justification
        req.needed_by = needed_by
        req.work_order = (work_order or "").strip()[:64]
    req.agency = agency[:128]
    req.company_id = company.id if company is not None else None
    req.purchase_type = purchase_type
    req.area_id = area.id
    req.budgeted = bool(budgeted)
    req.delivery_deadline = delivery_deadline
    session.flush()
    return req


def set_recommended_supplier(session: Session, line: RequisitionLine, supplier_part_id: int | None,
                             user: User | None = None) -> RequisitionLine:
    """Proveedor recomendado por quien solicita. Solo es sugerencia: quien convierte en OC puede elegir otro."""
    require(user, "request")
    req = line.requisition
    _owner_or_admin(req, user)
    _check_editable(req)
    if supplier_part_id:
        sp = session.get(SupplierPart, supplier_part_id)
        if sp is None or sp.part_id != line.part_id:
            raise ValidationError("La referencia del proveedor no corresponde al artículo.")
        line.supplier_part_id = sp.id
    else:
        line.supplier_part_id = None
    session.flush()
    return line


def add_requisition_attachment(session: Session, req: Requisition, filename: str, data: bytes,
                               content_type: str = "", description: str = "",
                               user: User | None = None) -> RequisitionAttachment:
    """Adjunta un soporte. Lo puede hacer quien solicitó (o un administrador) mientras la requisición siga viva."""
    from .ledger import ATTACHMENT_TYPES, MAX_ATTACHMENT_BYTES

    require(user, "request")
    _owner_or_admin(req, user)
    if req.status in (R.CANCELLED, R.REJECTED, R.FULFILLED, R.CLOSED):
        raise ValidationError("La requisición está cerrada o anulada: no admite archivos nuevos.")
    name = (filename or "").strip()
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ATTACHMENT_TYPES:
        raise ValidationError(f"Formato no permitido: «{name}». Use: {', '.join(sorted(ATTACHMENT_TYPES))}.")
    if not data:
        raise ValidationError(f"El archivo «{name}» está vacío.")
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise ValidationError(f"«{name}» supera el máximo de {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
    att = RequisitionAttachment(requisition_id=req.id, filename=name[:255], data=data, size=len(data),
                                content_type=content_type or "application/octet-stream",
                                description=(description or "").strip()[:250], uploaded_by=actor_name(user))
    req.attachments.append(att)
    session.flush()
    return att


def remove_requisition_attachment(session: Session, att: RequisitionAttachment, user: User | None = None) -> None:
    """Solo en estado Creada: después de radicada, el soporte hace parte de lo que se aprobó."""
    require(user, "request")
    req = att.requisition
    _owner_or_admin(req, user)
    _check_editable(req)
    req.attachments.remove(att)
    session.flush()
