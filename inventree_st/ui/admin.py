"""Inicio de sesión, cuenta propia y administración."""

import streamlit as st
from sqlalchemy import select

from ..models import CostCenter, User
from ..seed import DEMO_PASSWORD, DEMO_USERS, has_data, load_demo_data
from ..services import costcenters as ccsvc
from ..services import initial_load
from ..services import users as usvc
from ..services.access import role_matrix
from ..services.common import PERMISSIONS, ValidationError
from ..status import Role
from .common import PAGES, act, current_user, db, role_label, table
from .theme import page_header


def _secret_admin() -> tuple[str, str] | None:
    try:
        auth = st.secrets.get("auth")
        if auth and auth.get("admin_username") and auth.get("admin_password"):
            return str(auth["admin_username"]), str(auth["admin_password"])
    except Exception:
        return None
    return None


def bootstrap_admin() -> bool:
    """Si no hay usuarios y hay credenciales en st.secrets, crea el administrador. Devuelve True si hay usuarios."""
    s = db()
    if usvc.user_count(s):
        return True
    creds = _secret_admin()
    if creds:
        usvc.create_user(s, creds[0], creds[1], Role.ADMIN, "Administrador")
        s.commit()
        return True
    return False


def render_setup():
    st.title("Configuración inicial")
    st.warning("No hay usuarios. Crea el primer administrador. Si la aplicación es pública, es preferible definir "
               "`[auth] admin_username` y `admin_password` en los *secrets* para que nadie más lo cree antes.")
    with st.form("setup"):
        username = st.text_input("Usuario administrador")
        full = st.text_input("Nombre")
        pw = st.text_input("Contraseña (mínimo 8 caracteres)", type="password")
        pw2 = st.text_input("Repite la contraseña", type="password")
        if st.form_submit_button("Crear administrador", type="primary"):
            if pw != pw2:
                st.error("Las contraseñas no coinciden.")
            else:
                s = db()
                try:
                    if usvc.user_count(s):
                        raise ValidationError("Ya existe un usuario; recarga la página.")
                    u = usvc.create_user(s, username, pw, Role.ADMIN, full)
                    s.commit()
                    st.session_state["user_id"] = u.id
                    st.rerun()
                except ValidationError as e:
                    s.rollback()
                    st.error(str(e))


def render_login():
    st.title("Sistema de Inventarios ALDC")
    st.caption("Inicia sesión para continuar.")
    with st.form("login"):
        username = st.text_input("Usuario")
        pw = st.text_input("Contraseña", type="password")
        if st.form_submit_button("Ingresar", type="primary"):
            u = usvc.authenticate(db(), username, pw)
            if u is None:
                st.error("Usuario o contraseña incorrectos, o usuario inactivo.")
            else:
                st.session_state["user_id"] = u.id
                st.rerun()


def render_account():
    me = current_user()
    page_header("Mi cuenta", "Datos y contraseña")
    area = me.area
    approver = area.approver if area is not None else None
    st.markdown(f"**{me.display}** · usuario `{me.username}` · rol {role_label(me.role)} · "
                + (f"cargo {me.job_title} · " if me.job_title else "") +
                f"área {area.name if area else '— (sin asignar: no puedes crear requisiciones)'}"
                + (f" · aprueba tus requisiciones: **{approver.display}**" if approver else ""))
    with st.form("pw_change", clear_on_submit=True):
        cur = st.text_input("Contraseña actual", type="password")
        new = st.text_input("Nueva contraseña", type="password")
        if st.form_submit_button("Cambiar contraseña"):
            act(lambda s, u: usvc.change_own_password(s, u, cur, new), "Contraseña actualizada.")
    if st.button("Cerrar sesión", icon=":material/logout:"):
        logout()


def logout():
    """Cierra la sesión y vuelve a la pantalla de ingreso.

    Borra todo lo que el usuario dejó en la sesión (no solo su id): en un equipo compartido, quien ingrese
    después no debe ver filtros, borradores ni selecciones del anterior. Se vuelve a la página por defecto
    porque la pantalla de ingreso solo existe en la raíz; quedarse en /cuenta mostraría «Page not found».
    """
    for key in list(st.session_state):
        if key != "_db":  # la sesión de BD de esta ejecución la cierra app.py
            del st.session_state[key]
    home = next((p for p in PAGES.values() if p.url_path == ""), None)  # Streamlit deja vacía la ruta por defecto
    if home is not None:
        st.switch_page(home)
    st.rerun()


def _area_options(s) -> dict[int, str]:
    rows = s.scalars(select(CostCenter).where(CostCenter.kind == "area", CostCenter.active)
                     .order_by(CostCenter.code)).all()
    return {a.id: a.label for a in rows}


def _approver_of(s, area_id: int | None) -> str:
    area = s.get(CostCenter, area_id) if area_id else None
    if area is None:
        return "—"
    return area.approver.display if area.approver else "Sin aprobador asignado"


def render_admin():
    s = db()
    page_header("Administración", "Usuarios, áreas y datos")
    tabs = st.tabs(["Usuarios", "Áreas y aprobadores", "Empresas propias", "Datos"])
    areas = _area_options(s)
    with tabs[0]:
        users = s.scalars(select(User).order_by(User.username)).all()
        missing = [u for u in users if u.area_id is None and u.active]
        if missing:
            st.warning(f"{len(missing)} usuario(s) activo(s) sin área: "
                       f"{', '.join(u.username for u in missing)}. Todo usuario debe tener área; mientras no la "
                       "tenga no puede crear requisiciones y no se puede guardar ningún cambio suyo sin asignarla.")
        if not areas:
            st.info("Todavía no hay áreas: créalas en la pestaña «Áreas y aprobadores» antes de crear usuarios.")
        uid = table([{"id": u.id, "Usuario": u.username, "Nombre": u.full_name, "Cargo": u.job_title,
                      "Área": u.area.label if u.area else (f"⚠ sin asignar ({u.department})" if u.department
                                                           else "⚠ sin asignar"),
                      "Aprobador del área": _approver_of(s, u.area_id),
                      "Rol": role_label(u.role), "Activo": "Sí" if u.active else "No"} for u in users], key="users_table")
        if missing:
            st.caption("El texto entre paréntesis en «Área» es el que el usuario tenía escrito antes y que no coincide "
                       "con ninguna área del maestro.")
        st.caption("El aprobador se define por área (pestaña «Áreas y aprobadores»): si cambia el gerente se actualiza "
                   "en un solo lugar y las requisiciones pendientes pasan al nuevo aprobador.")
        roles = {r: role_label(r) for r in Role.ALL}
        aids = list(areas)
        if uid:
            target = s.get(User, uid)
            with st.form(f"user_edit_{uid}"):
                st.markdown(f"**Editar `{target.username}`**")
                c1, c2, c3 = st.columns(3)
                full = c1.text_input("Nombre", target.full_name)
                title = c2.text_input("Cargo", target.job_title, max_chars=100)
                area_id = c3.selectbox("Área *", aids, format_func=areas.get,
                                       index=aids.index(target.area_id) if target.area_id in aids else None,
                                       placeholder="Elige el área",
                                       help="Obligatoria. Sus requisiciones las aprueba primero el aprobador de "
                                            "esta área.")
                st.caption(f"Aprobador del área actual: **{_approver_of(s, target.area_id)}**")
                c1, c2, c3 = st.columns(3)
                role = c1.selectbox("Rol", list(roles), format_func=roles.get, index=Role.ALL.index(target.role))
                active = c2.checkbox("Activo", target.active)
                pw = c3.text_input("Nueva contraseña (opcional)", type="password")
                if st.form_submit_button("Guardar", type="primary"):
                    act(lambda s, u: usvc.update_user(s, s.get(User, uid), role=role, active=active, full_name=full,
                                                      area_id=area_id or None, password=pw or None, user=u,
                                                      job_title=title),
                        "Usuario actualizado.")
        with st.expander("➕ Nuevo usuario"):
            with st.form("user_new", clear_on_submit=True):
                c1, c2, c3 = st.columns(3)
                username = c1.text_input("Usuario *")
                full = c2.text_input("Nombre")
                title = c3.text_input("Cargo", max_chars=100)
                c1, c2, c3 = st.columns(3)
                area_id = c1.selectbox("Área *", aids, format_func=areas.get, index=None, placeholder="Elige el área")
                role = c2.selectbox("Rol", list(roles), format_func=roles.get, index=Role.ALL.index(Role.REQUESTER))
                pw = c3.text_input("Contraseña *", type="password")
                if st.form_submit_button("Crear", type="primary"):
                    act(lambda s, u: usvc.create_user(s, username, pw, role, full, user=u, area_id=area_id or None,
                                                      job_title=title), "Usuario creado.")
        st.markdown("**Permisos por rol**")
        matrix = role_matrix()
        st.table({k: [row[k] for row in matrix] for k in matrix[0]})
        st.caption("Una casilla vacía significa que el rol no ve ese módulo. El Aprobador de área solo decide las áreas que "
                   "se le asignen en «Áreas y aprobadores». Si el aprobador de un área es también Aprobador general, su "
                   "aprobación cubre los dos niveles.")

    with tabs[1]:
        _areas_tab(s)

    with tabs[2]:
        _own_companies_tab(s)

    with tabs[3]:
        url = st.session_state.get("_db_url_safe", "")
        source = st.session_state.get("_db_source", "")
        st.markdown(f"**Base de datos:** {source} · `{url}`")
        if source.startswith("SQLite"):
            st.warning("Se está usando SQLite local. En Streamlit Community Cloud el disco es efímero: los datos se "
                       "pierden al reiniciar o redesplegar la app. Configura `[database] url` en los secrets "
                       "con una base Postgres (Neon o Supabase) para conservarlos.")
        if initial_load.is_available(s):
            with st.container(border=True):
                st.markdown("**Datos iniciales de Área Limpia**")
                st.caption("Artículos, categorías, proveedores, empresas propias, bodegas, centros de costo y "
                           "existencias de AL al 30-nov-2026. Se carga una sola vez, con el kardex vacío. Lo que ya "
                           "exista se conserva y los usuarios no cambian. Tarda cerca de un minuto: no cierres la "
                           "página.")
                sqlite = source.startswith("SQLite")
                sure = not sqlite or st.checkbox("Entiendo que con SQLite estos datos se pueden perder")
                if st.button("Cargar datos iniciales", type="primary", disabled=not sure):
                    with st.spinner("Cargando los datos iniciales…"):
                        act(lambda s, u: initial_load.load_package(s, initial_load.PACKAGE.read_bytes(), user=u),
                            lambda r: f"Datos iniciales cargados: {r['part'][0]} artículos nuevos y "
                                      f"{r['stock_item'][0]} existencias.")
        if has_data(s):
            st.info("La base ya tiene datos; los datos de ejemplo solo se cargan en una base vacía.")
        else:
            demo_users = st.checkbox(f"Crear también usuarios de demostración ({', '.join(u[0] for u in DEMO_USERS)}) "
                                     f"con contraseña «{DEMO_PASSWORD}»",
                                     help="No lo actives en una instalación real.")
            if st.button("Cargar datos de ejemplo", type="primary"):
                act(lambda s, u: load_demo_data(s, with_demo_users=demo_users), "Datos de ejemplo cargados.")

        st.divider()
        st.markdown("**Integridad del libro de movimientos**")
        st.caption("Compara las existencias de cada artículo y ubicación con la suma de su kardex. Deben coincidir "
                   "siempre; una diferencia indica un cambio hecho por fuera de la aplicación.")
        if st.button("Verificar ahora", key="adm_reconcile"):
            from ..models import Part, StockLocation
            from ..services.ledger import reconcile

            diffs = reconcile(s)
            if not diffs:
                st.success("El libro cuadra con las existencias en todos los artículos y ubicaciones.")
            else:
                st.error(f"{len(diffs)} diferencias encontradas.")
                table([{"id": i, "Artículo": s.get(Part, d["part_id"]).full_name,
                        "Ubicación": (s.get(StockLocation, d["location_id"]).pathstring if d["location_id"] else ""),
                        "Según kardex": str(d["libro"]), "Según existencias": str(d["items"]),
                        "Diferencia": str(d["diferencia"])} for i, d in enumerate(diffs)], key="adm_diffs",
                      select=False)


def _own_companies_tab(s):
    """Empresas propias (AL, ALSM): dueñas de las bodegas. No son proveedores (eso es Compras → Empresas)."""
    from ..models import OwnCompany
    from ..services import own_companies as ocsvc

    st.caption("Personas jurídicas dueñas de las bodegas. Cada bodega es de una empresa: el costo promedio se lleva "
               "por artículo y empresa, no hay traslados entre empresas, y cada requisición y orden de compra es de "
               "una sola empresa. Usuarios, áreas, artículos y proveedores son comunes.")
    comps = ocsvc.list_companies(s)
    cid = table([{"id": c.id, "Código": c.code, "Nombre": c.name, "NIT": c.tax_id,
                  "Bodegas": ocsvc.usage(s, c)["bodegas"], "Activa": "Sí" if c.active else "No"} for c in comps],
                key="own_comp_table") if comps else None
    if cid:
        comp = s.get(OwnCompany, cid)
        with st.form(f"own_comp_edit_{cid}"):
            c1, c2, c3 = st.columns([1, 3, 1])
            code = c1.text_input("Código *", comp.code)
            name = c2.text_input("Nombre *", comp.name)
            nit = c3.text_input("NIT", comp.tax_id)
            active = st.checkbox("Activa", comp.active, help="Inactiva: no se ofrece en requisiciones ni bodegas "
                                                             "nuevas; lo registrado se conserva.")
            if st.form_submit_button("Guardar", type="primary"):
                act(lambda s, u: ocsvc.update_company(s, s.get(OwnCompany, cid), user=u, code=code, name=name,
                                                      tax_id=nit, active=active), "Empresa actualizada.")
    with st.expander("➕ Nueva empresa propia", expanded=not comps):
        with st.form("own_comp_new", clear_on_submit=True):
            c1, c2, c3 = st.columns([1, 3, 1])
            code = c1.text_input("Código *", placeholder="AL")
            name = c2.text_input("Nombre *", placeholder="Nombre completo, como en el ERP")
            nit = c3.text_input("NIT")
            if st.form_submit_button("Crear", type="primary"):
                act(lambda s, u: ocsvc.create_company(s, code, name, nit, user=u),
                    lambda c: f"Empresa {c.code} creada. Asígnala a sus bodegas en Almacén → Bodegas.")


def _areas_tab(s):
    """Aprobador del primer nivel de cada área (centros de costo de tipo «área»)."""
    rows = s.scalars(select(CostCenter).where(CostCenter.kind == "area").order_by(CostCenter.code)).all()
    _new_area_form(s)
    if not rows:
        st.info("Todavía no hay áreas: crea la primera con «Nueva área».")
        return
    members = {}
    for u in s.scalars(select(User).where(User.area_id.is_not(None), User.active)):
        members[u.area_id] = members.get(u.area_id, 0) + 1
    aid = table([{"id": a.id, "Código": a.code, "Área": a.name,
                  "Aprobador del área": a.approver.display if a.approver else "⚠ sin asignar",
                  "Usuarios": members.get(a.id, 0), "Activa": "Sí" if a.active else "No"} for a in rows],
                key="areas_table")
    old = usvc.approvers_without_role(s)
    if old:
        st.warning("Estos aprobadores conservan un rol anterior: "
                   + "; ".join(f"{a.approver.display} ({role_label(a.approver.role)}), {a.name}" for a in old)
                   + ". Siguen aprobando, pero cámbiales el rol a Aprobador de área en la pestaña «Usuarios».")
    st.caption("Elige un área para asignar o cambiar su aprobador. Las requisiciones de un área sin aprobador no "
               "se pueden enviar a aprobación.")
    if not aid:
        return
    area = s.get(CostCenter, aid)
    opts = _approver_candidates(s)
    if area.approver_id and area.approver_id not in opts:  # no perderlo al guardar: su rol o estado ya no corresponde
        opts[area.approver_id] = f"{area.approver.display} (revisar rol o estado)"
    ids = list(opts)
    with st.form(f"area_approver_{aid}"):
        st.markdown(f"**{area.label}**")
        pick = st.selectbox("Aprobador del área", ids, format_func=opts.get,
                            index=ids.index(area.approver_id) if area.approver_id in ids else 0)
        if st.form_submit_button("Guardar", type="primary"):
            act(lambda s, u: usvc.set_area_approver(s, s.get(CostCenter, aid), pick or None, user=u),
                "Aprobador del área actualizado.")


def _approver_candidates(s) -> dict[int, str]:
    rows = s.scalars(select(User).where(User.active, User.role.in_(PERMISSIONS["approve_area"]))
                     .order_by(User.username)).all()
    return {0: "— Sin aprobador —", **{u.id: f"{u.display} ({u.username} · {role_label(u.role)})" for u in rows}}


def _new_area_form(s):
    """Crear un área desde aquí (es un centro de costo de tipo «área», el mismo maestro de Almacén → Centros de
    costo), con su aprobador si ya se conoce."""
    opts = _approver_candidates(s)
    with st.expander("➕ Nueva área"):
        with st.form("area_new", clear_on_submit=True):
            c1, c2, c3 = st.columns([1, 2, 2])
            code = c1.text_input("Código *", help="El del maestro de centros de costo, p. ej. el código contable.")
            name = c2.text_input("Nombre *")
            pick = c3.selectbox("Aprobador del área", list(opts), format_func=opts.get,
                                help="Opcional ahora, pero sin aprobador las requisiciones del área no se pueden "
                                     "enviar a aprobación.")
            if st.form_submit_button("Crear área", type="primary"):
                def create(s, u):
                    area = ccsvc.create_cost_center(s, code, name, kind="area", user=u)
                    if pick:
                        usvc.set_area_approver(s, area, pick, user=u)
                    return area
                act(create, lambda a: f"Área «{a.label}» creada.")
