"""Fase 4: aprobación de requisiciones en dos niveles (gerente del área y aprobador general), devolver, anular,
cantidad aprobada y cierre por cobertura. Decisiones A–F confirmadas por Área Limpia el 14-dic-2026."""

from decimal import Decimal

import pytest

from inventree_st.models import Requisition
from inventree_st.services import costcenters as ccsvc
from inventree_st.services import procurement as prc
from inventree_st.services import requisitions as rsvc
from inventree_st.services import users as usvc
from inventree_st.services.common import PermissionDenied, ValidationError
from inventree_st.services.purchasing import PURCHASE_TYPES
from inventree_st.status import RequisitionStatus as R
from inventree_st.status import Role, req_group


def _req(session, base, people, who="requester", qty=10, submit=True, lines=None):
    lines = lines or [dict(part_id=base["screw"].id, quantity=qty)]
    return rsvc.create_requisition_with_lines(session, "", lines, submit=submit, user=people[who],
                                              cost_center_id=base["cc"].id)


def test_area_sale_del_usuario_y_aprobador_del_area(session, base, people):
    req = _req(session, base, people)
    assert req.area_id == people["area"].id and req.department == "Área de pruebas"
    assert req.status == R.SUBMITTED and req_group(req.status) == "En aprobaciones"
    assert rsvc.area_approver(session, req).username == "gerente"
    assert "gerente" in rsvc.pending_with(session, req)
    # la bandeja de cada quien: el gerente la ve; el aprobador general todavía no
    assert rsvc.pending_for_approval(session, people["manager"]) == [req]
    assert rsvc.pending_for_approval(session, people["approver"]) == []
    with pytest.raises(ValidationError, match="la decide gerente"):
        rsvc.approve_requisition(session, req, user=people["approver"])


def test_dos_niveles_en_orden_con_trazabilidad(session, base, people):
    req = _req(session, base, people)
    rsvc.approve_requisition(session, req, "Visto bueno del área", user=people["manager"])
    assert req.status == R.GENERAL and req.area_approved_by == "gerente" and req.area_approved_at
    assert rsvc.pending_for_approval(session, people["approver"]) == [req]
    assert rsvc.pending_for_approval(session, people["manager"]) == []
    rsvc.approve_requisition(session, req, user=people["approver"])
    assert req.status == R.APPROVED and req_group(req.status) == "En compras"
    assert req.general_approved_by == "aprobador" and rsvc.pending_with(session, req) == "Compras"
    assert [e.action for e in req.events] == ["crear", "radicar", "aprobar_area", "aprobar_general"]
    assert rsvc.last_decision(req).action == "aprobar_general"


def test_aprobador_de_area_que_es_el_general_aprueba_una_sola_vez(session, base, people):
    """Pedido de Área Limpia (22-dic): en Financiera la aprobadora del área es también la general, así que aprueba una vez."""
    usvc.set_area_approver(session, people["area"], people["approver"].id)
    req = _req(session, base, people)
    assert req.status == R.SUBMITTED  # el nivel del área no se salta: lo decide ella
    assert not rsvc.can_decide(session, req, people["approver2"])  # otro general no entra antes que el área
    line = req.lines[0]
    rsvc.approve_requisition(session, req, "Con presupuesto", user=people["approver"], quantities={line.id: 4})
    assert req.status == R.APPROVED and line.approved_quantity == 4
    assert req.area_approved_by == req.general_approved_by == "aprobador"
    assert req.area_approved_at and req.general_approved_at and req.decision_notes == "Con presupuesto"
    assert [e.action for e in req.events] == ["crear", "radicar", "cantidad", "aprobar_area", "aprobar_general"]
    assert [e.notes for e in req.events][3] == "Con presupuesto" and "dos niveles" in req.events[-1].notes
    assert [ln.id for ln, _ in prc.purchasable_lines(session)] == [line.id]


def test_en_las_demas_areas_van_los_dos_niveles_en_orden(session, base, people):
    req = _req(session, base, people)
    with pytest.raises(ValidationError, match="en aprobación del área"):  # la general no se adelanta
        rsvc.approve_requisition(session, req, user=people["approver"])
    rsvc.approve_requisition(session, req, user=people["manager"])
    assert req.status == R.GENERAL and req.general_approved_by is None
    with pytest.raises(ValidationError):  # el aprobador de área no decide el nivel general
        rsvc.approve_requisition(session, req, user=people["manager"])
    rsvc.approve_requisition(session, req, user=people["approver"])
    assert req.status == R.APPROVED


def test_pendiente_general_de_un_area_propia_no_queda_atascada(session, base, people):
    """Aprobada por el área con la regla anterior, cuando se exigía otra persona: la general la puede terminar."""
    usvc.set_area_approver(session, people["area"], people["approver"].id)
    req = _req(session, base, people)
    req.status, req.area_approved_by = int(R.GENERAL), "aprobador"
    rsvc.approve_requisition(session, req, user=people["approver"])
    assert req.status == R.APPROVED
    # sin ser el aprobador del área (cambió), quien aprobó ese nivel no aprueba también el general
    other = _req(session, base, people)
    other.status, other.area_approved_by = int(R.GENERAL), "aprobador"
    usvc.set_area_approver(session, people["area"], people["manager"].id)
    with pytest.raises(ValidationError, match="otra persona"):
        rsvc.approve_requisition(session, other, user=people["approver"])


def test_aprobador_asignado_antes_del_rol_sigue_decidiendo(session, base, people):
    people["area"].approver = people["requester"]  # asignación anterior a que existiera el rol
    session.flush()
    assert usvc.approvers_without_role(session) == [people["area"]]
    req = _req(session, base, people, who="manager")
    rsvc.approve_requisition(session, req, user=people["requester"])
    assert req.status == R.GENERAL
    usvc.update_user(session, people["requester"], role="aprobador_area", user=people["admin"])
    assert usvc.approvers_without_role(session) == []
    with pytest.raises(ValidationError, match="asigna otro aprobador"):  # no deja un área sin quien apruebe
        usvc.update_user(session, people["requester"], role="solicitante", user=people["admin"])


def test_gerente_que_solicita_omite_su_nivel(session, base, people):
    """F: si quien solicita es el aprobador de su área, ese nivel queda registrado como omitido."""
    req = _req(session, base, people, who="manager")
    assert req.status == R.GENERAL and req.area_approved_by is None
    assert req.events[-1].action == "omitir_area"
    with pytest.raises(ValidationError, match="propia"):
        rsvc.approve_requisition(session, req, user=people["manager"])
    rsvc.approve_requisition(session, req, user=people["approver"])
    assert req.status == R.APPROVED


def test_aprobador_general_no_crea_requisiciones(session, base, people):
    """Decisión de Área Limpia (22-dic): nadie podría aprobar las suyas, así que ese rol solo consulta y decide."""
    with pytest.raises(PermissionDenied):
        _req(session, base, people, who="approver")
    req = _req(session, base, people)  # una creada por él antes de la regla: sigue sin poder decidirla
    req.requested_by = "aprobador"
    rsvc.approve_requisition(session, req, user=people["manager"])
    with pytest.raises(ValidationError, match="propia"):
        rsvc.approve_requisition(session, req, user=people["approver"])
    assert rsvc.pending_for_approval(session, people["approver"]) == []
    rsvc.approve_requisition(session, req, user=people["approver2"])


def test_devolver_exige_observacion_y_reinicia_en_el_area(session, base, people):
    req = _req(session, base, people)
    rsvc.approve_requisition(session, req, user=people["manager"], quantities={req.lines[0].id: 8})
    with pytest.raises(ValidationError, match="Observación"):
        rsvc.return_requisition(session, req, "  ", user=people["approver"])
    rsvc.return_requisition(session, req, "Falta la cotización", user=people["approver"])
    assert req.status == R.RETURNED and req.decision_notes == "Falta la cotización"
    assert "solicitante" in rsvc.pending_with(session, req)
    # el solicitante ajusta y reenvía: vuelve al gerente y la cantidad aprobada se borra
    rsvc.update_requisition_line(session, req.lines[0], 12, user=people["requester"])
    rsvc.submit_requisition(session, req, user=people["requester"])
    assert req.status == R.SUBMITTED and req.lines[0].approved_quantity is None
    assert req.area_approved_by is None
    assert [e.action for e in req.events] == ["crear", "radicar", "cantidad", "aprobar_area", "devolver", "radicar"]
    # tampoco se edita mientras está en aprobación
    with pytest.raises(ValidationError, match="Creada o Devuelta"):
        rsvc.update_requisition_line(session, req.lines[0], 5, user=people["requester"])


def test_cantidad_aprobada_solo_a_la_baja_y_compras_usa_la_aprobada(session, base, people):
    req = _req(session, base, people, lines=[dict(part_id=base["screw"].id, quantity=10),
                                             dict(part_id=base["motor"].id, quantity=2)])
    screw, motor = req.lines
    with pytest.raises(ValidationError, match="no puede superar la solicitada"):
        rsvc.approve_requisition(session, req, user=people["manager"], quantities={screw.id: 11})
    rsvc.approve_requisition(session, req, user=people["manager"], quantities={screw.id: 6})
    assert screw.approved_quantity == 6 and motor.approved_quantity == 2
    assert req.events[-2].action == "cantidad" and "10 → 6" in req.events[-2].notes
    with pytest.raises(ValidationError, match="no puede superar la ya aprobada"):
        rsvc.approve_requisition(session, req, user=people["approver"], quantities={screw.id: 8})
    with pytest.raises(ValidationError, match="anula"):
        rsvc.approve_requisition(session, req, user=people["approver"], quantities={screw.id: 0, motor.id: 0})
    rsvc.approve_requisition(session, req, user=people["approver"], quantities={motor.id: 0})  # excluye el motor
    cov = prc.coverage(session, [screw.id, motor.id])
    assert cov[screw.id]["por_comprar"] == 6 and cov[motor.id]["por_comprar"] == 0
    assert [ln.id for ln, _ in prc.purchasable_lines(session)] == [screw.id]


def test_cerrada_solo_cuando_todo_lo_aprobado_esta_cubierto(session, base, people):
    """C: una OC por parte de lo aprobado no cierra la requisición; cubrirlo todo sí."""
    req = _req(session, base, people, lines=[dict(part_id=base["screw"].id, quantity=10),
                                             dict(part_id=base["motor"].id, quantity=1)])
    rsvc.approve_requisition(session, req, user=people["manager"])
    rsvc.approve_requisition(session, req, user=people["approver"])
    screw, motor = req.lines
    po1 = rsvc.create_order_from_requisition_lines(
        session, base["sup"].id, [dict(requisition_line_id=screw.id, supplier_part_id=base["sp_unit"].id)],
        user=people["buyer"])
    assert req.status == R.ORDERED and req_group(req.status) == "En compras"
    assert [ln.id for ln, _ in prc.purchasable_lines(session)] == [motor.id]
    po2 = rsvc.create_order_from_requisition_lines(session, base["sup"].id, [dict(requisition_line_id=motor.id)],
                                                   user=people["buyer"])
    assert req.status == R.CLOSED and req_group(req.status) == "Cerrada"
    # una OC con varias requisiciones y una requisición con varias OC
    assert set(rsvc.purchase_orders_of(req)) == {po1, po2}
    from inventree_st.services import purchasing as posvc

    posvc.cancel_order(session, po2, user=people["buyer"])
    assert req.status == R.ORDERED  # vuelve a Compras por lo que quedó sin pedir


def test_anular_con_motivo_y_permisos(session, base, people):
    req = _req(session, base, people)
    with pytest.raises(ValidationError, match="Motivo"):
        rsvc.cancel_requisition(session, req, "", user=people["manager"])
    with pytest.raises(ValidationError, match="No puedes anular"):
        rsvc.cancel_requisition(session, req, "No aplica", user=people["approver"])  # aún no es su nivel
    rsvc.cancel_requisition(session, req, "No hay presupuesto", user=people["manager"])
    assert req.status == R.CANCELLED and req.cancelled_by == "gerente" and req.cancelled_at
    assert req.cancel_reason == "No hay presupuesto" and req.events[-1].action == "anular"
    assert session.get(Requisition, req.id) is not None  # nunca se borra
    # el aprobador general puede anular en su nivel y mientras esté en Compras sin órdenes
    r2 = _req(session, base, people)
    rsvc.approve_requisition(session, r2, user=people["manager"])
    rsvc.approve_requisition(session, r2, user=people["approver"])
    with pytest.raises(ValidationError, match="No puedes anular"):
        rsvc.cancel_requisition(session, r2, "x", user=people["operator"])
    rsvc.cancel_requisition(session, r2, "Se compró por otra vía", user=people["approver2"])


def test_cambiar_el_gerente_mueve_las_pendientes(session, base, people):
    req = _req(session, base, people)
    usvc.set_area_approver(session, people["area"], people["approver"].id, user=people["admin"])
    assert rsvc.pending_for_approval(session, people["manager"]) == []
    assert rsvc.pending_for_approval(session, people["approver"]) == [req]
    for who in ("viewer", "operator", "buyer", "requester", "admin"):  # solo los dos perfiles de aprobador
        with pytest.raises(ValidationError, match="rol Aprobador de área"):
            usvc.set_area_approver(session, people["area"], people[who].id)
    veh = ccsvc.create_cost_center(session, "ABC123", "Volqueta", kind="vehiculo")
    with pytest.raises(ValidationError, match="no es un área"):
        usvc.set_area_approver(session, veh, people["manager"].id)


def test_sin_area_o_sin_aprobador_no_se_radica(session, base, people):
    loner = usvc.create_user(session, "nuevo", "clave-segura", Role.REQUESTER)
    with pytest.raises(ValidationError, match="no tiene área"):
        rsvc.create_requisition(session, "", user=loner, cost_center_id=base["cc"].id)
    other = ccsvc.create_cost_center(session, "OTRA", "Otra área", "area")
    usvc.update_user(session, loner, area_id=other.id)
    assert loner.department == "Otra área"
    req = _req(session, base, {"x": loner}, who="x", submit=False)
    with pytest.raises(ValidationError, match="no tiene aprobador"):
        rsvc.submit_requisition(session, req, user=loner)


def test_tipos_de_compra():
    assert list(PURCHASE_TYPES.values()) == ["Especializada", "Estratégica", "Urgente", "Otros"]


def test_migracion_llena_area_de_usuarios_y_cantidad_aprobada(session):
    """La migración 0003 enlaza el texto de área anterior con el maestro y deja aprobada = solicitada en lo ya
    aprobado con la regla de un solo nivel."""
    from alembic import command
    from sqlalchemy import text

    from inventree_st.db import _alembic_config, init_db

    engine = session.get_bind()
    session.close()
    with engine.begin() as conn:
        command.downgrade(_alembic_config(conn), "0002")
        conn.execute(text("INSERT INTO cost_center (code, name, kind, active, accounting_code) "
                          "VALUES ('MANT', 'Mantenimiento', 'area', TRUE, '')"))
        conn.execute(text("INSERT INTO users (username, full_name, department, role, password_hash, active) VALUES "
                          "('ana', '', ' mantenimiento ', 'solicitante', 'x', TRUE), "
                          "('beto', '', 'Sin igual', 'solicitante', 'x', TRUE)"))
        conn.execute(text("INSERT INTO part (name, revision, description, keywords, units, minimum_stock, link, notes,"
                          " active, assembly, component, trackable, purchaseable, salable, virtual) VALUES "
                          "('P', '', '', '', 'und', 0, '', '', TRUE, FALSE, TRUE, FALSE, TRUE, FALSE, FALSE)"))
        for ref, status in (("REQ-0001", 30), ("REQ-0002", 20)):
            conn.execute(text("INSERT INTO requisition (reference, department, requested_by, justification, status, "
                              "decision_notes, work_order, kind, agency, purchase_type, budgeted) VALUES "
                              f"('{ref}', 'Mantenimiento', 'ana', '', {status}, '', '', 'elementos', '', "
                              "'estrategica', FALSE)"))
            conn.execute(text("INSERT INTO requisition_line (requisition_id, part_id, quantity, notes) SELECT id, "
                              f"(SELECT id FROM part), 7, '' FROM requisition WHERE reference = '{ref}'"))
    init_db(engine)
    with engine.begin() as conn:
        users = dict(conn.execute(text("SELECT username, area_id FROM users")).all())
        assert users["ana"] is not None and users["beto"] is None
        approved = dict(conn.execute(text(
            "SELECT r.reference, l.approved_quantity FROM requisition_line l JOIN requisition r "
            "ON r.id = l.requisition_id")).all())
        assert Decimal(str(approved["REQ-0001"])) == 7 and approved["REQ-0002"] is None
        for t in ("requisition_line", "requisition", "part", "users", "cost_center"):
            conn.execute(text(f"DELETE FROM {t}"))
