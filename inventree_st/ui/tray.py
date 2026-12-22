"""Bandeja por estado: opciones tipo pestaña con el número de documentos de cada estado.

Reemplaza el filtro de estados de varias opciones (multiselect) por la bandeja del ERP que usa hoy la empresa:
«Abiertas 5 · Creada 2 · Anulada 68 …». Solo aparecen los estados que tienen documentos.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import streamlit as st

OPEN, ALL = "abiertas", "todas"


def status_tray(statuses: Mapping[int, str], counts: Mapping[int, int], open_codes: Iterable[int],
                key: str) -> set[int]:
    """Pinta la bandeja y devuelve los códigos de estado elegidos.

    `open_codes` son los estados abiertos: la primera opción («Abiertas») los agrupa y es la que viene
    marcada. Si se desmarca la opción elegida, vuelve a «Abiertas» en lugar de mostrar una lista vacía.
    """
    open_ = [int(c) for c in open_codes]
    options = [OPEN] + [c for c in statuses if counts.get(c)] + [ALL]
    labels = {OPEN: f"Abiertas · {sum(counts.get(c, 0) for c in open_)}",
              ALL: f"Todas · {sum(counts.values())}",
              **{c: f"{statuses[c]} · {counts[c]}" for c in statuses if counts.get(c)}}
    # un estado que se quedó sin documentos (p. ej. tras aprobar el último) deja de ser opción
    if st.session_state.get(key) not in (None, *options):
        st.session_state.pop(key)
    choice = st.segmented_control("Bandeja", options, format_func=labels.get, default=OPEN, key=key,
                                  label_visibility="collapsed")
    if choice in (None, OPEN):
        return set(open_)
    if choice == ALL:
        return set(statuses)
    return {int(choice)}
