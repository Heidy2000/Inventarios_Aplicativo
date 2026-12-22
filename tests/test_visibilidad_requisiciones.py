"""Visibilidad de requisiciones por rol y participación (pedido de Área Limpia, 15-dic-2026): cada usuario ve solo
las requisiciones que creó, las que decidió y las que le corresponden por su responsabilidad. La regla vive en
services/requisitions.visible_requisitions_filter y la aplican listas, Inicio, Aprobaciones y Reportes."""

from sqlalchemy import select

from inventree_st.models import Requisition
from inventree_st.services import costcenters as ccsvc
from inventree_st.services import reports as rep
from inventree_st.services import requisitions as rsvc
from inventree_st.services import users as usvc
from inventree_st.status import RequisitionStatus as R
from inventree_st.status import Role


def _req(session, base, user, submit=True):
    return rsvc.create_requisition_with_lines(session, "", [dict(part_id=base["screw"].id, quantity=5)],
                                              submit=submit, user=user, cost_center_id=base["cc"].id)


def _visible(session, user):
    return set(session.scalars(rsvc.visible(session, select(Requisition), user)))


def _scenario(session, base, people):
    other = ccsvc.create_cost_center(session, "OTRA", "Otra área", "area")
    boss2 = usvc.create_user(session, "gerente2", "clave-segura", Role.REQUESTER, area_id=other.id)
    usvc.set_area_approver(session, other, boss2.id)
    stranger = usvc.create_user(session, "otro", "clave-segura", Role.REQUESTER, area_id=other.id)
    return dict(
        mine=_req(session, base, people["requester"]),  # área de pruebas, en aprobación del área
        draft=_req(session, base, people["requester"], submit=False),  # borrador sin enviar
        theirs=_req(session, base, stranger),  # otra área
        boss2=boss2, stranger=stranger, other=other,
    )


def test_solicitante_solo_ve_las_suyas(session, base, people):
    sc = _scenario(session, base, people)
    assert _visible(session, people["requester"]) == {sc["mine"], sc["draft"]}
    assert _visible(session, sc["stranger"]) == {sc["theirs"]}
    # otro solicitante de la MISMA área tampoco ve las del compañero
    colleague = usvc.create_user(session, "colega", "clave-segura", Role.REQUESTER, area_id=people["area"].id)
    assert _visible(session, colleague) == set()
    assert not rsvc.can_view(session, sc["mine"], colleague)


def test_gerente_ve_las_enviadas_de_su_area_no_borradores_ni_otras_areas(session, base, people):
    sc = _scenario(session, base, people)
    assert _visible(session, people["manager"]) == {sc["mine"]}
    assert _visible(session, sc["boss2"]) == {sc["theirs"]}
    # una devuelta sigue siendo de su responsabilidad
    rsvc.return_requisition(session, sc["mine"], "Falta justificación", user=people["manager"])
    assert sc["mine"].status == R.RETURNED and sc["mine"] in _visible(session, people["manager"])


def test_aprobador_general_ve_su_nivel_y_lo_que_decidio(session, base, people):
    sc = _scenario(session, base, people)
    approver = people["approver"]
    assert _visible(session, approver) == set()  # todo está aún en el nivel del área
    rsvc.approve_requisition(session, sc["mine"], user=people["manager"])
    assert sc["mine"].status == R.GENERAL
    assert _visible(session, approver) == {sc["mine"]}
    assert _visible(session, people["approver2"]) == {sc["mine"]}
    rsvc.approve_requisition(session, sc["mine"], user=approver)
    assert sc["mine"].status == R.APPROVED
    assert _visible(session, approver) == {sc["mine"]}  # la decidió: la sigue viendo
    assert _visible(session, people["approver2"]) == set()  # ya salió de su nivel y no la decidió


def test_quien_decidio_la_sigue_viendo_si_cambia_el_gerente(session, base, people):
    sc = _scenario(session, base, people)
    rsvc.approve_requisition(session, sc["mine"], user=people["manager"])
    new_boss = usvc.create_user(session, "gerente_nuevo", "clave-segura", Role.REQUESTER, area_id=people["area"].id)
    usvc.set_area_approver(session, people["area"], new_boss.id, user=people["admin"])
    assert sc["mine"] in _visible(session, people["manager"])  # participó
    assert _visible(session, new_boss) == {sc["mine"]}  # hereda el histórico enviado del área


def test_operador_ve_solo_lo_aprobado_para_atenderlo(session, base, people):
    sc = _scenario(session, base, people)
    op = people["operator"]
    assert _visible(session, op) == set()
    rsvc.approve_requisition(session, sc["mine"], user=people["manager"])
    assert _visible(session, op) == set()  # todavía en aprobación general
    rsvc.approve_requisition(session, sc["mine"], user=people["approver"])
    assert _visible(session, op) == {sc["mine"]}
    rsvc.cancel_requisition(session, sc["mine"], "Se compró por otra vía", user=people["approver"])
    assert _visible(session, op) == {sc["mine"]}  # anulada después de aprobada: Compras la conoce
    rsvc.cancel_requisition(session, sc["theirs"], "No aplica", user=sc["boss2"])
    assert sc["theirs"] not in _visible(session, op)  # anulada antes de aprobarse
    own = _req(session, base, op, submit=False)
    assert own in _visible(session, op)  # las propias siempre


def test_admin_y_lector_ven_todas(session, base, people):
    sc = _scenario(session, base, people)
    everything = {sc["mine"], sc["draft"], sc["theirs"]}
    assert _visible(session, people["admin"]) == everything
    assert _visible(session, people["viewer"]) == everything
    assert _visible(session, None) == everything  # contexto de sistema


def test_inicio_y_reportes_aplican_la_misma_regla(session, base, people):
    sc = _scenario(session, base, people)
    req_user = people["requester"]
    assert rsvc.pending_for_approval(session, visible_to=req_user) == [sc["mine"]]
    assert rsvc.pending_for_approval(session, visible_to=sc["boss2"]) == [sc["theirs"]]
    assert set(rsvc.pending_for_approval(session, visible_to=people["admin"])) == {sc["mine"], sc["theirs"]}

    df = rep.requisitions_report(session, user=req_user)
    assert set(df["Referencia"]) == {sc["mine"].reference, sc["draft"].reference}
    assert set(rep.pending_approvals(session, user=sc["boss2"])["Referencia"]) == {sc["theirs"].reference}
    assert set(rep.approval_times(session, user=people["manager"])["Referencia"]) == {sc["mine"].reference}
    assert rep.requesters(session, req_user) == ["solicitante"]
    assert rep.departments(session, sc["boss2"]) == ["Otra área"]
    assert rep.pending_approvals(session, user=people["operator"]).empty
    # sin usuario (sistema) el reporte sigue completo
    assert len(rep.requisitions_report(session)) == 3


def test_historial_de_decisiones_filtrado(session, base, people):
    """La pantalla Aprobaciones consulta requisition_event unida a requisition: la regla debe funcionar ahí también."""
    from inventree_st.models import RequisitionEvent

    sc = _scenario(session, base, people)
    rsvc.approve_requisition(session, sc["mine"], user=people["manager"])
    rsvc.return_requisition(session, sc["theirs"], "Falta soporte", user=sc["boss2"])
    q = (select(RequisitionEvent).join(Requisition, RequisitionEvent.requisition_id == Requisition.id)
         .where(RequisitionEvent.action.in_(rsvc.DECISIONS)))
    for user, expected in ((people["manager"], {sc["mine"]}), (sc["boss2"], {sc["theirs"]}),
                           (people["approver"], {sc["mine"]}), (people["admin"], {sc["mine"], sc["theirs"]})):
        events = session.scalars(rsvc.visible(session, q, user)).all()
        assert {e.requisition for e in events} == expected, user.username
