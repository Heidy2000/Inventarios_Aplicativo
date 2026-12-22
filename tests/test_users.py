import pytest

from inventree_st.services import users as usvc
from inventree_st.services.common import PermissionDenied, ValidationError
from inventree_st.status import Role


def test_password_hash_roundtrip():
    h = usvc.hash_password("secreto-123")
    assert h.startswith("pbkdf2_sha256$") and "secreto-123" not in h
    assert usvc.verify_password("secreto-123", h) and not usvc.verify_password("otra", h)


def test_authenticate_and_inactive(session, people):
    assert usvc.authenticate(session, "ADMIN", "clave-segura").username == "admin"
    assert usvc.authenticate(session, "admin", "mala") is None
    usvc.update_user(session, people["viewer"], active=False, user=people["admin"])
    assert usvc.authenticate(session, "lector", "clave-segura") is None


def test_only_admin_manages_users(session, people):
    with pytest.raises(PermissionDenied):
        usvc.create_user(session, "nuevo", "clave-segura", user=people["approver"])
    with pytest.raises(ValidationError):
        usvc.create_user(session, "corto", "123", user=people["admin"])


def test_last_admin_protected(session, people):
    with pytest.raises(ValidationError):
        usvc.update_user(session, people["admin"], role=Role.VIEWER, user=people["admin"])


def test_area_obligatoria_al_crear_y_editar(session, people):
    admin, area = people["admin"], people["area"]
    with pytest.raises(ValidationError, match="área es obligatoria"):
        usvc.create_user(session, "sinarea", "clave-segura", Role.REQUESTER, user=admin)
    u = usvc.create_user(session, "conarea", "clave-segura", Role.REQUESTER, user=admin, area_id=area.id,
                         job_title="  Auxiliar de almacén ")
    assert u.area_id == area.id and u.job_title == "Auxiliar de almacén"
    with pytest.raises(ValidationError, match="área es obligatoria"):
        usvc.update_user(session, u, area_id=None, user=admin)
    # un usuario viejo sin área: no se le guarda ningún cambio hasta asignarla, pero sí se puede desactivar
    old = usvc.create_user(session, "viejo", "clave-segura", Role.REQUESTER)  # sistema/migración: sin área
    with pytest.raises(ValidationError, match="área es obligatoria"):
        usvc.update_user(session, old, job_title="Conductor", user=admin)
    usvc.update_user(session, old, active=False, user=admin)
    assert not old.active
    usvc.update_user(session, old, active=True, area_id=area.id, job_title="Conductor", user=admin)
    assert old.active and old.area_id == area.id and old.job_title == "Conductor"


def test_cargo_largo_rechazado(session, people):
    with pytest.raises(ValidationError, match="100 caracteres"):
        usvc.update_user(session, people["admin"], job_title="x" * 101, user=people["admin"])


def test_crear_varias_areas_con_aprobador(session, people):
    from inventree_st.services import costcenters as ccsvc

    admin = people["admin"]
    for code, name in [("AR-1", "Operaciones"), ("AR-2", "Talento humano"), ("AR-3", "Sistemas")]:
        area = ccsvc.create_cost_center(session, code, name, kind="area", user=admin)
        usvc.set_area_approver(session, area, people["manager"].id, user=admin)
        assert area.kind == "area" and area.approver_id == people["manager"].id
