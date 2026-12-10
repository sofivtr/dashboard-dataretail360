import json
import os
import sqlite3
import time
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
from google import genai
from google.genai import types

from diseno import (
    ALERTA,
    DORADO_TXT,
    GRIS,
    NAVY,
    TEAL_GRAF,
    TEAL_TXT,
    aplicar_estilos,
    banner_filtro_cruzado,
    caja_hallazgo,
    formato_grafico,
    tarjeta_kpi,
)
from metricas import (
    calcular_desglose_canal,
    calcular_desglose_geografia,
    calcular_evolucion_ventas,
    calcular_ficha_producto,
    calcular_matriz_devoluciones,
    calcular_resumen_kpis,
    calcular_tabla_sku,
    cargar_capa_semantica,
    consultar_por_capa_semantica,
    fmt_clp,
    fmt_entero,
    fmt_mm,
    fmt_pct,
    leer_capa_semantica_texto,
    resumir_rechazos_etl,
    resumir_scd_clientes,
    resumir_scd_productos,
)

# ==============================================================================
# 1. CONFIGURACIÓN, CAPA SEMÁNTICA Y CARGA DE DATOS DESDE DWH SQLITE
# ==============================================================================
st.set_page_config(
    page_title="DataRetail 360 | Dashboard Analítico Q1 2025",
    layout="wide",
)
aplicar_estilos()

capa = cargar_capa_semantica()
yaml_texto = leer_capa_semantica_texto()
DB_PATH = Path(__file__).resolve().parent / capa["modelo"]["base_datos"]
VISTA_DWH = capa["modelo"]["fuente_principal"]


@st.cache_data(ttl=300)
def cargar_datos_dwh(db_path: str, vista: str) -> dict[str, pd.DataFrame]:
    """Carga la vista principal y las tablas de auditoría/SCD desde SQLite."""
    with sqlite3.connect(db_path) as con:
        df_ventas = pd.read_sql_query(f"SELECT * FROM {vista}", con)
        df_dim_producto = pd.read_sql_query("SELECT * FROM dim_producto", con)
        df_dim_cliente = pd.read_sql_query("SELECT * FROM dim_cliente", con)
        df_rechazos = pd.read_sql_query("SELECT * FROM tbl_rechazos_auditoria", con)

    df_ventas["fecha_dt"] = pd.to_datetime(df_ventas["fecha"])
    return {
        "ventas": df_ventas,
        "dim_producto": df_dim_producto,
        "dim_cliente": df_dim_cliente,
        "rechazos": df_rechazos,
    }


def obtener_api_key() -> str:
    try:
        clave = st.secrets.get("GEMINI_API_KEY", "")
        if clave:
            return str(clave).strip()
    except Exception:
        pass
    return os.getenv("GEMINI_API_KEY", "").strip()


def traducir_pregunta_ia(pregunta: str, contexto_yaml: str, api_key: str) -> dict:
    """
    Envía SOLO la capa semántica y la pregunta a Gemini.
    Reintenta ante saturación (503) y usa un modelo de respaldo si es necesario.
    """
    prompt = f"""Eres un asistente que traduce preguntas de negocio a consultas estructuradas.
Usa SOLO las métricas, dimensiones, sinónimos y valores válidos definidos en esta capa semántica:

{contexto_yaml}

Reglas estrictas:
1. Responde ÚNICAMENTE en JSON válido con exactamente los campos:
   - "metrica": clave exacta de una métrica del bloque metricas.
   - "dimension": clave exacta de una dimensión del bloque dimensiones para agrupar, o null si la pregunta pide un único valor total.
   - "filtro": objeto JSON con pares clave_dimension: valor_valido (o {{}} si no hay filtros).
2. Desambiguación estricta entre dinero y cantidad:
   - Si la pregunta pide "cuántos / cuántas / cantidad / unidades / cuántos productos se vendieron", usa SIEMPRE "metrica": "unidades_vendidas".
   - Si la pregunta pide "ventas / ingresos / monto / facturación / plata" (sin pedir cantidad ni unidades), usa "metrica": "ventas_netas".
3. Tolerancia a errores leves de escritura en valores de dimensiones:
   - Si el usuario escribe con faltas de ortografía o abreviaturas un valor válido del YAML (ej. "nootebook" o "nooteboks" -> "Notebook 14", "audifonos" -> "Audífonos Bluetooth", "rm" -> "Metropolitana"), normalízalo al valor exacto de valores_validos.
4. Si la pregunta pide una métrica o concepto que NO existe en la capa semántica (ej. margen, costo, utilidad, stock, RUT o nombre de cliente), responde únicamente:
   {{"error": "no disponible"}}
5. Nunca calcules ni inventes números.

Pregunta del usuario: {pregunta}
"""
    client = genai.Client(api_key=api_key)
    modelos = ["gemini-3.8-flash", "gemini-4-hydrogen"]
    ultimo_error = None

    for modelo in modelos:
        for _ in range(2):
            try:
                resp = client.models.generate_content(
                    model=modelo,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.0,
                        response_mime_type="application/json",
                    ),
                )
                return json.loads(resp.text.strip())
            except Exception as e:
                ultimo_error = e
                if "503" in str(e) or "UNAVAILABLE" in str(e):
                    time.sleep(2)
                    continue
                break

    raise ultimo_error


datos = cargar_datos_dwh(str(DB_PATH), VISTA_DWH)
df_total = datos["ventas"]
df_dim_producto = datos["dim_producto"]
df_dim_cliente = datos["dim_cliente"]
df_rechazos = datos["rechazos"]

# Estado inicial para filtros, filtro cruzado persistente y ficha de producto
st.session_state.setdefault("chart_ver", 0)
st.session_state.setdefault("tbl_ver", 0)
st.session_state.setdefault("f_mes", [])
st.session_state.setdefault("f_region", [])
st.session_state.setdefault("f_canal", [])
st.session_state.setdefault("f_categoria", [])
st.session_state.setdefault("sku_manual", "Ninguno")
st.session_state.setdefault("cruzado", None)
st.session_state.setdefault("ultimo_clic_graf", None)


def limpiar_todos_los_filtros():
    """Restablece segmentadores, filtro cruzado y ficha seleccionada."""
    st.session_state["f_mes"] = []
    st.session_state["f_region"] = []
    st.session_state["f_canal"] = []
    st.session_state["f_categoria"] = []
    st.session_state["sku_manual"] = "Ninguno"
    st.session_state["cruzado"] = None
    st.session_state["ultimo_clic_graf"] = None
    st.session_state["chart_ver"] += 1
    st.session_state["tbl_ver"] += 1


def quitar_filtro_cruzado():
    """Limpia únicamente la selección hecha al hacer clic en una barra."""
    st.session_state["cruzado"] = None
    st.session_state["ultimo_clic_graf"] = None
    st.session_state["chart_ver"] += 1


def al_cambiar_segmentador():
    """Si cambian los filtros superiores, evita que quede un filtro cruzado contradictorio."""
    cruzado = st.session_state.get("cruzado")
    if not cruzado:
        return
    if cruzado["col"] == "canal" and st.session_state.get("f_canal"):
        quitar_filtro_cruzado()
    elif cruzado["col"] in ("region", "sucursal") and st.session_state.get("f_region"):
        quitar_filtro_cruzado()


def cerrar_ficha_producto():
    """Cierra la ficha de detalle de producto (Drill-through)."""
    st.session_state["sku_manual"] = "Ninguno"
    st.session_state["tbl_ver"] += 1


def _extraer_y_seleccionado(clave_grafico: str) -> str | None:
    """Lee el valor del eje Y seleccionado en un gráfico Plotly con on_select."""
    estado = st.session_state.get(clave_grafico)
    if not estado or not isinstance(estado, dict):
        return None
    puntos = estado.get("selection", {}).get("points", [])
    if not puntos:
        return None
    val = puntos[0].get("y")
    return str(val) if val is not None else None


# Encabezado general
st.markdown(
    f"<div style='color:{NAVY}; font-size:1.7rem; font-weight:700; line-height:1.2; margin-top:4px;'>DataRetail 360 · Desempeño comercial</div>",
    unsafe_allow_html=True,
)
st.caption(
    "Ene–Mar 2025 · Fuente: DWH Capa Oro (dataretail360_dwh.db · vw_ventas_dashboard) · "
    "Capa semántica YAML · Interactividad completa (PPT 3.3.1)"
)

tab_comercial, tab_ia, tab_auditoria = st.tabs([
    "Desempeño comercial",
    "Asistente IA · Capa semántica",
    "Auditoría ETL y SCD Tipo 2",
])


# ==============================================================================
# PESTAÑA 1: DASHBOARD COMERCIAL INTERACTIVO (6 CATEGORÍAS PPT 3.3.1)
# ==============================================================================
with tab_comercial:
    meses_disp = capa["dimensiones"]["mes"]["valores_validos"]
    regiones_disp = capa["dimensiones"]["region"]["valores_validos"]
    canales_disp = capa["dimensiones"]["canal"]["valores_validos"]
    categorias_disp = capa["dimensiones"]["categoria"]["valores_validos"]

    # Lectura persistente del Filtro Cruzado ANTES de dibujar los segmentadores
    modo_der_actual = st.session_state.get("modo_der", "Canal de venta")
    nivel_geo_actual = st.session_state.get("nivel_geo", "Región")
    clave_graf_cruzado = f"graf_cruzado_{modo_der_actual}_{nivel_geo_actual}_{st.session_state['chart_ver']}"
    clic_raw = _extraer_y_seleccionado(clave_graf_cruzado)

    if clic_raw and clic_raw != st.session_state.get("ultimo_clic_graf"):
        st.session_state["ultimo_clic_graf"] = clic_raw
        if modo_der_actual == "Canal de venta":
            col_c, etq_c = "canal", "Canal"
        elif nivel_geo_actual == "Región":
            col_c, etq_c = "region", "Región"
        else:
            col_c, etq_c = "sucursal", "Comuna / Sucursal"

        cruz_prev = st.session_state.get("cruzado")
        if cruz_prev and cruz_prev["col"] == col_c and cruz_prev["valor"] == clic_raw:
            st.session_state["cruzado"] = None
        else:
            st.session_state["cruzado"] = {"col": col_c, "etiqueta": etq_c, "valor": clic_raw}
            # Limpia el segmentador superior de la misma dimensión para evitar contradicción visual
            if col_c == "canal":
                st.session_state["f_canal"] = []
            elif col_c in ("region", "sucursal"):
                st.session_state["f_region"] = []
    elif not clic_raw:
        st.session_state["ultimo_clic_graf"] = None

    # 1. Barra de 4 Segmentadores (Slicers) + Limpiar filtros
    col_f1, col_f2, col_f3, col_f4, col_btn = st.columns([1.15, 1.25, 1.25, 1.25, 0.9])
    with col_f1:
        sel_mes = st.multiselect("Mes", meses_disp, key="f_mes", placeholder="Todos")
    with col_f2:
        sel_region = st.multiselect(
            "Región", regiones_disp, key="f_region", placeholder="Todas", on_change=al_cambiar_segmentador
        )
    with col_f3:
        sel_canal = st.multiselect(
            "Canal", canales_disp, key="f_canal", placeholder="Todos", on_change=al_cambiar_segmentador
        )
    with col_f4:
        sel_categoria = st.multiselect("Categoría (SCD2)", categorias_disp, key="f_categoria", placeholder="Todas")
    with col_btn:
        st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
        st.button("Limpiar filtros", on_click=limpiar_todos_los_filtros, width="stretch")

    cruzado = st.session_state.get("cruzado")
    cruzado_col = cruzado["col"] if cruzado else None
    cruzado_etiqueta = cruzado["etiqueta"] if cruzado else None
    cruzado_valor = cruzado["valor"] if cruzado else None

    meses_activos = sel_mes if sel_mes else meses_disp
    categorias_activas = sel_categoria if sel_categoria else categorias_disp

    # Si hay filtro cruzado en una dimensión, enfoca esa barra sin chocar con un filtro superior previo
    regiones_activas = [cruzado_valor] if cruzado_col == "region" else (sel_region if sel_region else regiones_disp)
    canales_activos = [cruzado_valor] if cruzado_col == "canal" else (sel_canal if sel_canal else canales_disp)
    sucursal_cruzada = cruzado_valor if cruzado_col == "sucursal" else None

    # Base de periodo + geografía (referencia de participación cuando hay filtro de canal o categoría)
    df_base_pg = df_total[
        df_total["nombre_mes"].isin(meses_activos)
        & df_total["region"].isin(regiones_activas)
    ]
    if sucursal_cruzada:
        df_base_pg = df_base_pg[df_base_pg["sucursal"] == sucursal_cruzada]

    # DataFrame final que alimenta KPIs, Evolución temporal, Mapa de calor, Tabla SKU y Ficha
    df = df_base_pg[
        df_base_pg["canal"].isin(canales_activos)
        & df_base_pg["categoria_historica"].isin(categorias_activas)
    ].copy()

    # DataFrames de contexto para Cross-Highlighting en el gráfico derecho (evitan bloques solitarios de 100%)
    df_ctx_canal = df_total[
        df_total["nombre_mes"].isin(meses_activos)
        & df_total["region"].isin(regiones_activas)
        & df_total["categoria_historica"].isin(categorias_activas)
    ]
    if sucursal_cruzada:
        df_ctx_canal = df_ctx_canal[df_ctx_canal["sucursal"] == sucursal_cruzada]

    df_ctx_geo = df_total[
        df_total["nombre_mes"].isin(meses_activos)
        & df_total["canal"].isin(canales_activos)
        & df_total["categoria_historica"].isin(categorias_activas)
    ]

    if cruzado_valor:
        col_ban, col_q = st.columns([4.6, 1.2])
        with col_ban:
            banner_filtro_cruzado(
                f"<strong>Filtro cruzado activo:</strong> {cruzado_etiqueta} = <strong>{cruzado_valor}</strong> "
                "· Tarjetas KPI, evolución temporal, mapa de calor y tabla SKU están filtrados a esta selección."
            )
        with col_q:
            st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
            st.button("Quitar selección", on_click=quitar_filtro_cruzado, width="stretch")

    # Blindaje total ante combinaciones sin registros (p. ej. Categoría = Novedades + Mes = Marzo)
    if df.empty:
        st.info(
            "No existen transacciones para la combinación de filtros seleccionada. "
            "Por ejemplo, la categoría histórica 'Novedades' solo registró ventas entre el 01-ene y el 14-feb-2025 "
            "(antes del cambio SCD Tipo 2 de Audífonos Bluetooth a 'Accesorios'). "
            "Usa el botón 'Limpiar filtros' para volver a la vista completa."
        )
    else:
        filtro_canal_activo = (len(canales_activos) < len(canales_disp))
        filtro_categoria_activo = (len(categorias_activas) < len(categorias_disp))

        # 2. Fila superior: 4 Tarjetas KPI (Una sola verdad desde metricas.py)
        kpis = calcular_resumen_kpis(
            df=df,
            df_total=df_total,
            capa=capa,
            df_base_periodo_geo=df_base_pg,
            filtro_canal_activo=filtro_canal_activo,
            filtro_categoria_activo=filtro_categoria_activo,
        )
        k_venta = kpis["ventas_netas"]
        k_dig = kpis["participacion_digital"]
        k_tick = kpis["ticket_promedio_neto"]
        k_dev = kpis["tasa_devolucion"]

        c1, c2, c3, c4 = st.columns(4)
        with c1:
            dec_v = 1 if k_venta["valor"] < 100 else 0
            if k_venta["aplica_meta"]:
                simb = "▲" if k_venta["tipo"] == "meta" else ("•" if k_venta["tipo"] == "vigilar" else "▼")
                pref = "Vigilar · " if k_venta["tipo"] == "vigilar" else ""
                txt_venta = f"{simb} {pref}{k_venta['variacion']:+.1f}% vs meta".replace(".", ",")
            else:
                txt_venta = f"• {fmt_pct(k_venta['participacion_periodo'], 1)} del total del período"
            tarjeta_kpi("Ventas netas", fmt_mm(k_venta["valor"], dec=dec_v), txt_venta, k_venta["tipo"])

        with c2:
            if k_dig["aplica_meta"]:
                diff_dig = k_dig["diferencia_pp"]
                simb = "▲" if k_dig["tipo"] == "meta" else ("•" if k_dig["tipo"] == "vigilar" else "▼")
                txt_dig = (
                    f"▲ En meta ({k_dig['meta']:.0f}%)"
                    if diff_dig == 0
                    else f"{simb} {diff_dig:+.1f} pp vs meta {k_dig['meta']:.0f}%".replace(".", ",")
                )
            else:
                txt_dig = "• Filtro de canal activo"
            tarjeta_kpi("Participación digital", fmt_pct(k_dig["valor"], 1), txt_dig, k_dig["tipo"])

        with c3:
            if k_tick["aplica_meta"]:
                simb = "▲" if k_tick["tipo"] == "meta" else ("•" if k_tick["tipo"] == "vigilar" else "▼")
                txt_tick = f"{simb} {k_tick['variacion']:+.1f}% vs meta $500k".replace(".", ",")
            else:
                txt_tick = "• Filtro de categoría activo"
            tarjeta_kpi("Ticket promedio neto", fmt_clp(k_tick["valor"]), txt_tick, k_tick["tipo"])

        with c4:
            txt_dev = (
                f"▲ Meta ≤ {k_dev['meta_max']:.0f}%"
                if k_dev["tipo"] == "meta"
                else (
                    f"• Vigilar · Meta ≤ {k_dev['meta_max']:.0f}%"
                    if k_dev["tipo"] == "vigilar"
                    else f"▼ Alerta · > {k_dev['umbral_alerta']:.0f}%"
                )
            )
            tarjeta_kpi("Tasa de devolución", fmt_pct(k_dev["valor"], 2), txt_dev, k_dev["tipo"])

        st.write("")

        # 3. Fila central: Evolución con Drill-down temporal + Desglose con Filtro cruzado y Drill-down geográfico
        col_izq, col_der = st.columns([1.15, 1.0])
        meta_diaria = kpis["meta_diaria_base_mm"] * kpis["prop_sucursales"]

        with col_izq:
            nivel_tiempo = st.radio(
                "Drill-down temporal",
                ["Mes", "Semana", "Día"],
                horizontal=True,
                key="nivel_tiempo",
                label_visibility="collapsed",
            )
            evol, meta_ev = calcular_evolucion_ventas(
                df=df,
                nivel=nivel_tiempo,
                meta_diaria_mm=meta_diaria,
                aplica_meta=kpis["aplica_meta_venta"],
            )

            # En nivel Día usamos la columna datetime real (fecha_dt) para evitar que Plotly confunda dd-mm con años
            col_x = "fecha_dt" if (nivel_tiempo == "Día" and "fecha_dt" in evol.columns) else "periodo"

            if meta_ev["es_barra"]:
                fig_linea = px.bar(
                    evol,
                    x=col_x,
                    y="valor_mm",
                    text="etiqueta",
                    color_discrete_sequence=[NAVY],
                    labels={col_x: "", "valor_mm": meta_ev["y_label"]},
                    custom_data=["tx", "dias"],
                )
                fig_linea.update_traces(
                    width=0.35,
                    textposition="outside",
                    cliponaxis=False,
                    hovertemplate=(
                        "<b>%{x}</b><br>Venta neta: %{text}<br>"
                        "Transacciones: %{customdata[0]:,}<br>Días activos: %{customdata[1]}<extra></extra>"
                    ),
                )
                y_max_ref = float(evol["valor_mm"].max())
                if meta_ev["aplica_meta"] and evol["meta_mm"].notna().all():
                    meta_val = float(evol["meta_mm"].iloc[0])
                    y_max_ref = max(y_max_ref, meta_val)
                    fig_linea.add_hline(
                        y=meta_val,
                        line_dash="dash",
                        line_width=2,
                        line_color=TEAL_GRAF,
                        annotation_text=f"Meta {fmt_mm(meta_val)}",
                        annotation_font_color=TEAL_TXT,
                        annotation_position="top right",
                    )
                fig_linea.update_yaxes(range=[0, max(y_max_ref * 1.22, 1.0)])
            else:
                mostrar_texto = (nivel_tiempo == "Mes") or (nivel_tiempo == "Semana" and len(evol) <= 6)
                fig_linea = px.line(
                    evol,
                    x=col_x,
                    y="valor_mm",
                    text="etiqueta" if mostrar_texto else None,
                    markers=True,
                    color_discrete_sequence=[NAVY],
                    labels={col_x: "", "valor_mm": meta_ev["y_label"]},
                    custom_data=["etiqueta", "tx", "dias"],
                )
                if nivel_tiempo == "Mes" and meta_ev["aplica_meta"] and evol["meta_mm"].notna().all():
                    pos_real = [
                        "top center" if r >= m else "bottom center"
                        for r, m in zip(evol["valor_mm"], evol["meta_mm"])
                    ]
                    pos_meta = [
                        "bottom center" if r >= m else "top center"
                        for r, m in zip(evol["valor_mm"], evol["meta_mm"])
                    ]
                else:
                    pos_real = "top center"
                    pos_meta = "bottom center"

                hover_x = "%{x|%d-%m-%Y}" if col_x == "fecha_dt" else "%{x}"
                sufijo_dias = "" if nivel_tiempo == "Día" else "<br>Días: %{customdata[2]}"
                fig_linea.update_traces(
                    name="Venta neta",
                    showlegend=meta_ev["aplica_meta"],
                    textposition=pos_real if mostrar_texto else None,
                    cliponaxis=False,
                    line=dict(width=3 if len(evol) <= 16 else 2),
                    marker=dict(size=8 if len(evol) <= 16 else 4),
                    hovertemplate=(
                        f"<b>{hover_x}</b><br>Valor: %{{customdata[0]}}<br>"
                        f"Transacciones: %{{customdata[1]:,}}{sufijo_dias}<extra></extra>"
                    ),
                )

                y_min_ref = float(evol["valor_mm"].min())
                y_max_ref = float(evol["valor_mm"].max())

                if meta_ev["aplica_meta"]:
                    if not meta_ev["meta_constante"] and evol["meta_mm"].notna().all():
                        fig_linea.add_scatter(
                            x=evol[col_x],
                            y=evol["meta_mm"],
                            mode="lines+markers+text",
                            name="Meta proporcional",
                            line=dict(color=TEAL_GRAF, width=2, dash="dash"),
                            marker=dict(size=6, color=TEAL_GRAF),
                            text=evol["meta_mm"].apply(lambda v: f"Meta {fmt_mm(v)}"),
                            textposition=pos_meta,
                            textfont=dict(color=TEAL_TXT, size=10),
                            cliponaxis=False,
                            hovertemplate="<b>%{x}</b><br>Meta proporcional: %{text}<extra></extra>",
                        )
                        y_min_ref = min(y_min_ref, float(evol["meta_mm"].min()))
                        y_max_ref = max(y_max_ref, float(evol["meta_mm"].max()))
                    elif meta_ev["meta_constante"]:
                        m_val = float(meta_ev["meta_valor"])
                        y_min_ref = min(y_min_ref, m_val)
                        y_max_ref = max(y_max_ref, m_val)
                        pos_anot = "bottom left" if float(evol["valor_mm"].iloc[0]) >= m_val else "top left"
                        fig_linea.add_hline(
                            y=m_val,
                            line_dash="dash",
                            line_width=1.8,
                            line_color=TEAL_GRAF,
                            annotation_text=f"Meta diaria {fmt_mm(m_val, dec=1)}",
                            annotation_font_color=TEAL_TXT,
                            annotation_position=pos_anot,
                        )

                fig_linea.update_yaxes(range=[max(0.0, y_min_ref * 0.82), max(y_max_ref * 1.18, 1.0)])

            fig_linea = formato_grafico(fig_linea, meta_ev["titulo"], alto=340)
            if col_x == "fecha_dt":
                fig_linea.update_xaxes(type="date", tickformat="%d/%m")
            elif nivel_tiempo in ("Mes", "Semana"):
                fig_linea.update_xaxes(type="category")
            fig_linea.update_layout(
                margin=dict(l=14, r=40, t=58, b=14),
                legend=dict(orientation="h", yanchor="bottom", y=1.01, xanchor="right", x=1, title=None),
            )
            st.plotly_chart(fig_linea, width="stretch")

            if meta_ev["es_barra"]:
                st.caption("Tip: cambia el nivel superior a Semana o Día para explorar la tendencia interna de este período.")
            elif not meta_ev["aplica_meta"]:
                st.caption("La línea de meta global se oculta al filtrar por canal o categoría para mantener una escala fiel.")

        with col_der:
            c_m1, c_m2 = st.columns([1.3, 1.1])
            with c_m1:
                modo_der = st.radio(
                    "Vista de desglose",
                    ["Canal de venta", "Geografía"],
                    horizontal=True,
                    key="modo_der",
                    label_visibility="collapsed",
                )
            with c_m2:
                if modo_der == "Geografía":
                    nivel_geo = st.radio(
                        "Nivel geográfico",
                        ["Región", "Comuna / Sucursal"],
                        horizontal=True,
                        key="nivel_geo",
                        label_visibility="collapsed",
                    )
                else:
                    nivel_geo = st.session_state.get("nivel_geo", "Región")

            # Cross-Highlighting: siempre muestra el contexto completo y destaca la selección en color
            if modo_der == "Canal de venta":
                can = calcular_desglose_canal(df_ctx_canal, capa)
                destacados_can = set(canales_activos)
                colores_bar = [
                    (TEAL_GRAF if g == "Digital" else NAVY) if c in destacados_can else GRIS
                    for c, g in zip(can["canal"], can["grupo"])
                ]
                fig_barras = px.bar(
                    can,
                    x="venta_mm",
                    y="canal",
                    orientation="h",
                    text="etiqueta",
                    labels={"venta_mm": "", "canal": ""},
                    custom_data=["pct", "tx", "tasa_dev"],
                )
                fig_barras.update_traces(
                    marker_color=colores_bar,
                    textposition="outside",
                    cliponaxis=False,
                    width=0.52,
                    hovertemplate=(
                        "<b>%{y}</b><br>Venta neta: %{text}<br>"
                        "Transacciones: %{customdata[1]:,}<br>"
                        "Tasa de devolución: %{customdata[2]:.2f}%<extra></extra>"
                    ),
                )
                if len(destacados_can) == 1:
                    unico = next(iter(destacados_can))
                    pct_u = float(can.loc[can["canal"] == unico, "pct"].sum())
                    titulo_der = f"{unico} concentra el {fmt_pct(pct_u, 1)} de la venta neta"
                elif len(destacados_can) < len(canales_disp):
                    pct_sel = float(can.loc[can["canal"].isin(destacados_can), "pct"].sum())
                    titulo_der = f"Canales seleccionados aportan el {fmt_pct(pct_sel, 1)} de la venta"
                else:
                    share_base = round(float(can.loc[can["grupo"] == "Digital", "pct"].sum()), 1)
                    titulo_der = f"Canales digitales aportan el {fmt_pct(share_base, 1)} de la venta"
                x_max_der = float(can["venta_mm"].max()) if not can.empty else 1.0
            else:
                geo = calcular_desglose_geografia(df_ctx_geo, nivel=nivel_geo)
                if nivel_geo == "Región":
                    destacados_geo = set(regiones_activas)
                    colores_bar = [
                        NAVY if e in destacados_geo else GRIS
                        for e in geo["entidad"]
                    ]
                else:
                    if sucursal_cruzada:
                        destacados_geo = {sucursal_cruzada}
                    else:
                        destacados_geo = set(geo.loc[geo["region_ref"].isin(regiones_activas), "entidad"])
                    colores_bar = [
                        NAVY if e in destacados_geo else GRIS
                        for e in geo["entidad"]
                    ]

                fig_barras = px.bar(
                    geo,
                    x="venta_mm",
                    y="entidad",
                    orientation="h",
                    text="etiqueta",
                    labels={"venta_mm": "", "entidad": ""},
                    custom_data=["region_ref", "tx", "tasa_dev"],
                )
                fig_barras.update_traces(
                    marker_color=colores_bar,
                    textposition="outside",
                    cliponaxis=False,
                    width=0.56,
                    hovertemplate=(
                        "<b>%{y}</b> (Región %{customdata[0]})<br>Venta neta: %{text}<br>"
                        "Transacciones: %{customdata[1]:,}<br>"
                        "Tasa de devolución: %{customdata[2]:.2f}%<extra></extra>"
                    ),
                )
                if len(destacados_geo) == 1:
                    unico = next(iter(destacados_geo))
                    pct_u = float(geo.loc[geo["entidad"] == unico, "pct"].sum())
                    titulo_der = f"{unico} aporta el {fmt_pct(pct_u, 1)} del segmento filtrado"
                else:
                    sub_geo = geo[geo["entidad"].isin(destacados_geo)]
                    lider = sub_geo.iloc[-1] if not sub_geo.empty else (geo.iloc[-1] if not geo.empty else None)
                    titulo_der = (
                        f"{nivel_geo}: lidera {lider['entidad']} con {fmt_pct(lider['pct'], 1)}"
                        if lider is not None
                        else f"Ventas por {nivel_geo}"
                    )
                x_max_der = float(geo["venta_mm"].max()) if not geo.empty else 1.0

            fig_barras = formato_grafico(fig_barras, titulo_der, alto=340)
            fig_barras.update_layout(showlegend=False, margin=dict(l=14, r=125, t=50, b=14))
            fig_barras.update_xaxes(visible=False, range=[0, max(x_max_der * 1.52, 1.0)])
            fig_barras.update_yaxes(linecolor="rgba(0,0,0,0)")

            st.plotly_chart(
                fig_barras,
                width="stretch",
                key=clave_graf_cruzado,
                on_select="rerun",
                selection_mode="points",
            )
            st.caption("Filtro cruzado: haz clic en cualquier barra para enfocar todo el tablero (cambia a Geografía para ver regiones/sucursales).")

        st.write("")

        # 4. Fila inferior: Mapa de calor (Calidad) + Tabla de productos SKU (con Drill-through)
        col_hm, col_tbl = st.columns([1.05, 1.15])

        with col_hm:
            matriz, info_hm = calcular_matriz_devoluciones(df, capa)
            dias_cortos = {
                "Lunes": "Lun",
                "Martes": "Mar",
                "Miércoles": "Mié",
                "Jueves": "Jue",
                "Viernes": "Vie",
                "Sábado": "Sáb",
                "Domingo": "Dom",
            }
            matriz_vis = matriz.rename(columns=dias_cortos)

            titulo_hm = (
                f"Devoluciones por canal y día: mayor tasa en {info_hm['max_canal']} "
                f"({info_hm['max_dia']}, {fmt_pct(info_hm['max_val'], 2)})"
                if info_hm["max_canal"]
                else "Devoluciones por canal y día"
            )

            alto_hm = 215 if len(matriz_vis) == 1 else (270 if len(matriz_vis) == 2 else 325)
            fig_hm = px.imshow(
                matriz_vis,
                text_auto=False,
                aspect="auto",
                zmin=3.5,
                zmax=6.5,
                color_continuous_scale=["#F8FAFC", "#F3D299", ALERTA],
                labels=dict(x="", y="", color="Devolución %"),
            )
            fig_hm.update_traces(
                texttemplate="%{z:.2f}%",
                hovertemplate="<b>%{y} · %{x}</b><br>Tasa de devolución: %{z:.2f}%<extra></extra>",
            )
            fig_hm = formato_grafico(fig_hm, titulo_hm, alto=alto_hm)
            fig_hm.update_layout(
                separators=",.",
                coloraxis_showscale=False,
                margin=dict(l=14, r=14, t=50, b=14),
            )
            fig_hm.update_xaxes(side="bottom", linecolor="rgba(0,0,0,0)")
            fig_hm.update_yaxes(linecolor="rgba(0,0,0,0)")
            st.plotly_chart(fig_hm, width="stretch")
            st.caption(
                f"{info_hm['n_alertas']} de {info_hm['total_celdas']} cruces superan el umbral de alerta "
                f"(> {k_dev['umbral_alerta']:.0f}%) · Meta: ≤ {k_dev['meta_max']:.0f}%"
            )

        sku_activo = None
        with col_tbl:
            st.markdown(
                f"<strong style='color:{NAVY};'>Detalle comercial por producto (SKU) · clic en una fila para ver Ficha</strong>",
                unsafe_allow_html=True,
            )
            prod = calcular_tabla_sku(df)
            tabla_estilizada = prod.style.format({
                "Unidades": lambda v: fmt_entero(v),
                "Venta neta (MM)": lambda v: fmt_mm(v, dec=1),
                "% venta": lambda v: fmt_pct(v, dec=1),
                "Tasa dev. (%)": lambda v: fmt_pct(v, dec=2),
            })

            clave_tbl = f"tbl_sku_{st.session_state['tbl_ver']}"
            evt_tbl = st.dataframe(
                tabla_estilizada,
                width="stretch",
                hide_index=True,
                height=265,
                key=clave_tbl,
                on_select="rerun",
                selection_mode="single-row",
            )

            filas_sel = evt_tbl.get("selection", {}).get("rows", []) if isinstance(evt_tbl, dict) else []
            if filas_sel and filas_sel[0] < len(prod):
                sku_activo = str(prod.iloc[filas_sel[0]]["SKU"])
                st.caption(f"Ficha abierta desde la tabla: {sku_activo} (desmarca la fila para usar el selector).")
            else:
                opciones_sku = ["Ninguno"] + [f"{r['SKU']} · {r['Producto']}" for _, r in prod.iterrows()]
                if st.session_state.get("sku_manual") not in opciones_sku:
                    st.session_state["sku_manual"] = "Ninguno"
                sel_sku_manual = st.selectbox(
                    "O selecciona un producto para abrir su ficha detallada:",
                    opciones_sku,
                    key="sku_manual",
                    label_visibility="collapsed",
                )
                sku_activo = sel_sku_manual.split(" · ")[0].strip() if sel_sku_manual != "Ninguno" else None

        # 5. DRILL-THROUGH: Ficha de detalle de producto (SKU)
        if sku_activo:
            ficha = calcular_ficha_producto(df, df_total, df_dim_producto, sku_activo, capa)
            if not ficha["vacio"]:
                st.markdown("---")
                col_fh, col_fc = st.columns([4.8, 1.0])
                with col_fh:
                    st.markdown(
                        f"<div style='color:{NAVY}; font-size:1.3rem; font-weight:700;'>"
                        f"Ficha de producto (Drill-through) · {ficha['sku']} — {ficha['producto']}</div>",
                        unsafe_allow_html=True,
                    )
                    partes_filtro = []
                    if sel_mes:
                        partes_filtro.append(f"Mes: {', '.join(sel_mes)}")
                    if sel_region and cruzado_col != "region":
                        partes_filtro.append(f"Región: {', '.join(sel_region)}")
                    if sel_canal and cruzado_col != "canal":
                        partes_filtro.append(f"Canal: {', '.join(sel_canal)}")
                    if sel_categoria:
                        partes_filtro.append(f"Categoría: {', '.join(sel_categoria)}")
                    if cruzado_valor:
                        partes_filtro.append(f"{cruzado_etiqueta} (gráfico): {cruzado_valor}")
                    ctx_ficha = " · ".join(partes_filtro) if partes_filtro else "Q1 completo (sin filtros)"

                    st.caption(
                        f"Precio unitario: {fmt_clp(ficha['precio_unitario'])} · "
                        f"Transacciones: {fmt_entero(ficha['tx_totales'])} · "
                        f"Filtros aplicados: {ctx_ficha}"
                    )
                with col_fc:
                    st.button("Cerrar ficha", on_click=cerrar_ficha_producto, width="stretch")

                # 4 KPIs propios del producto
                fc1, fc2, fc3, fc4 = st.columns(4)
                with fc1:
                    tarjeta_kpi(
                        "Venta neta del SKU",
                        fmt_mm(ficha["venta_mm"], dec=1),
                        f"• {fmt_pct(ficha['participacion_pct'], 1)} del segmento filtrado",
                        "neutro",
                    )
                with fc2:
                    tarjeta_kpi(
                        "Unidades vendidas (OK)",
                        fmt_entero(ficha["unidades_ok"]),
                        f"• Precio lista {fmt_clp(ficha['precio_unitario'])}",
                        "neutro",
                    )
                with fc3:
                    tarjeta_kpi(
                        "Ticket promedio neto",
                        fmt_clp(ficha["ticket_promedio"]),
                        f"• Share digital: {fmt_pct(ficha['participacion_digital'], 1)}",
                        "neutro",
                    )
                with fc4:
                    meta_dev_sku = capa["metricas"]["tasa_devolucion"]["meta_max_pct"]
                    alerta_dev_sku = capa["metricas"]["tasa_devolucion"]["umbral_alerta_pct"]
                    t_dev_sku = ficha["tasa_devolucion"]
                    tipo_ds = "meta" if t_dev_sku <= meta_dev_sku else ("vigilar" if t_dev_sku <= alerta_dev_sku else "alerta")
                    txt_ds = (
                        f"▲ Meta ≤ {meta_dev_sku:.0f}%"
                        if tipo_ds == "meta"
                        else (f"• Vigilar · Meta ≤ {meta_dev_sku:.0f}%" if tipo_ds == "vigilar" else f"▼ Alerta · > {alerta_dev_sku:.0f}%")
                    )
                    tarjeta_kpi("Tasa de devolución SKU", fmt_pct(t_dev_sku, 2), txt_ds, tipo_ds)

                st.write("")
                fg1, fg2, fg3 = st.columns(3)

                with fg1:
                    df_fc = ficha["por_canal"]
                    fig_fc = px.bar(
                        df_fc,
                        x="venta_mm",
                        y="canal",
                        orientation="h",
                        text="etiqueta",
                        color="grupo",
                        color_discrete_map={"Digital": TEAL_GRAF, "Físico": NAVY},
                        labels={"venta_mm": "", "canal": ""},
                    )
                    fig_fc.update_traces(
                        textposition="outside",
                        cliponaxis=False,
                        width=0.3 if len(df_fc) == 1 else 0.5,
                    )
                    fig_fc = formato_grafico(fig_fc, "Ventas por canal", alto=260)
                    fig_fc.update_layout(showlegend=False, margin=dict(l=10, r=105, t=44, b=10))
                    fig_fc.update_xaxes(visible=False, range=[0, max(float(df_fc["venta_mm"].max()) * 1.55, 1.0)])
                    fig_fc.update_yaxes(linecolor="rgba(0,0,0,0)")
                    st.plotly_chart(fig_fc, width="stretch")

                with fg2:
                    df_fs = ficha["por_sucursal"]
                    fig_fs = px.bar(
                        df_fs,
                        x="venta_mm",
                        y="entidad",
                        orientation="h",
                        text="etiqueta",
                        color_discrete_sequence=[NAVY],
                        labels={"venta_mm": "", "entidad": ""},
                    )
                    fig_fs.update_traces(
                        textposition="outside",
                        cliponaxis=False,
                        width=0.3 if len(df_fs) == 1 else 0.55,
                    )
                    fig_fs = formato_grafico(fig_fs, "Ventas por sucursal", alto=260)
                    fig_fs.update_layout(showlegend=False, margin=dict(l=10, r=105, t=44, b=10))
                    fig_fs.update_xaxes(visible=False, range=[0, max(float(df_fs["venta_mm"].max()) * 1.55, 1.0)])
                    fig_fs.update_yaxes(linecolor="rgba(0,0,0,0)")
                    st.plotly_chart(fig_fs, width="stretch")

                with fg3:
                    df_fd = ficha["por_dia"].copy()
                    df_fd["dia_corto"] = df_fd["dia_semana"].map(dias_cortos).fillna(df_fd["dia_semana"])
                    colores_d = [
                        ALERTA if v > alerta_dev_sku else (DORADO_TXT if v > meta_dev_sku else TEAL_GRAF)
                        for v in df_fd["tasa_dev"]
                    ]
                    fig_fd = px.bar(
                        df_fd,
                        x="dia_corto",
                        y="tasa_dev",
                        text=df_fd["tasa_dev"].apply(lambda v: fmt_pct(v, 1)),
                        labels={"dia_corto": "", "tasa_dev": "Devolución %"},
                    )
                    fig_fd.update_traces(marker_color=colores_d, textposition="outside", cliponaxis=False)
                    fig_fd.add_hline(y=alerta_dev_sku, line_dash="dash", line_color=ALERTA, line_width=1.4)
                    fig_fd = formato_grafico(fig_fd, "Devolución por día (umbral 5%)", alto=260)
                    fig_fd.update_layout(margin=dict(l=10, r=14, t=44, b=10))
                    fig_fd.update_yaxes(range=[0, max(float(df_fd["tasa_dev"].max()) * 1.28, 6.0)])
                    st.plotly_chart(fig_fd, width="stretch")

                # Historial SCD Tipo 2 del SKU
                if ficha["tiene_cambio_scd"]:
                    caja_hallazgo(
                        f"<strong>Trazabilidad SCD Tipo 2 detectada en {ficha['sku']}:</strong> "
                        "este producto cambió de categoría histórica durante el trimestre, conservando "
                        "su clasificación original en las ventas previas al 15-02-2025."
                    )
                st.markdown(f"<strong style='color:{NAVY};'>Historial en dim_producto (SCD Tipo 2)</strong>", unsafe_allow_html=True)
                st.dataframe(
                    ficha["historial_scd"].style.format({
                        "Transacciones (Q1)": lambda v: fmt_entero(v) if pd.notna(v) else "0",
                        "Venta neta Q1 (MM)": lambda v: fmt_mm(v, dec=1) if pd.notna(v) else "$0,0 MM",
                    }),
                    width="stretch",
                    hide_index=True,
                )


# ==============================================================================
# PESTAÑA 2: ASISTENTE IA CONECTADO A capa_semantica.yaml
# ==============================================================================
with tab_ia:
    st.markdown(
        f"<strong style='color:{NAVY}; font-size:1.15rem;'>Consultas en lenguaje natural sobre la capa semántica</strong>",
        unsafe_allow_html=True,
    )
    st.caption(
        "Gemini interpreta la pregunta usando solo capa_semantica.yaml y devuelve un JSON (temperatura 0). "
        "Nunca accede a la base de datos ni realiza cálculos: el resultado oficial lo ejecuta Python en metricas.py."
    )

    api_key = obtener_api_key()
    if not api_key:
        api_key = st.text_input(
            "Clave API de Gemini (opcional si no configuraste .streamlit/secrets.toml)",
            type="password",
            placeholder="Pega aquí tu GEMINI_API_KEY",
        )

    ejemplos = [
        "¿Qué región tuvo la mayor tasa de devolución en marzo?",
        "Ventas netas por sucursal en febrero para el canal App",
        "¿Cuál es el ticket promedio neto por canal de venta?",
        "¿Cuál fue el margen de utilidad por categoría?",
    ]
    st.write("Ejemplos rápidos (incluye filtro combinado y control fuera de alcance):")
    cols_ej = st.columns(len(ejemplos))
    for i, ej in enumerate(ejemplos):
        if cols_ej[i].button(ej, width="stretch", key=f"ej_ia_{i}"):
            st.session_state["pregunta_ia"] = ej

    pregunta = st.text_input(
        "Escribe tu pregunta de negocio",
        key="pregunta_ia",
        placeholder="Ej: ¿Qué región tuvo la mayor tasa de devolución en marzo?",
    )

    col_btn_ia, _ = st.columns([1.2, 4])
    consultar = col_btn_ia.button("Consultar con IA", type="primary", width="stretch")

    if consultar:
        if not api_key:
            st.warning("Ingresa tu GEMINI_API_KEY arriba o guárdala en .streamlit/secrets.toml.")
        elif not pregunta.strip():
            st.warning("Escribe una pregunta de negocio antes de consultar.")
        else:
            with st.spinner("Interpretando pregunta con la capa semántica..."):
                try:
                    interpretacion = traducir_pregunta_ia(pregunta, yaml_texto, api_key)
                except Exception as e:
                    st.error(f"Error al consultar Gemini: {e}")
                    interpretacion = None

            if interpretacion:
                col_json, col_res = st.columns([1, 2])

                with col_json:
                    st.markdown(f"<strong style='color:{NAVY};'>1. Traducción de la IA (JSON)</strong>", unsafe_allow_html=True)
                    st.json(interpretacion)

                with col_res:
                    st.markdown(f"<strong style='color:{NAVY};'>2. Resultado calculado por Python</strong>", unsafe_allow_html=True)

                    if "error" in interpretacion:
                        st.warning(
                            "Consulta fuera de alcance: el concepto solicitado no está definido en capa_semantica.yaml "
                            "(por ejemplo, el DWH no contiene tabla de costos ni margen). "
                            "El sistema bloquea la respuesta para evitar alucinaciones."
                        )
                    else:
                        try:
                            res_df, info = consultar_por_capa_semantica(
                                df_total,
                                capa,
                                metrica_id=interpretacion.get("metrica"),
                                dimension_id=interpretacion.get("dimension"),
                                filtros=interpretacion.get("filtro"),
                            )

                            if res_df.empty:
                                st.info("No se encontraron registros para los filtros interpretados.")
                            else:
                                filtros_txt = (
                                    " · ".join(f"{k}: {v}" for k, v in info["filtros_aplicados"].items())
                                    if info["filtros_aplicados"]
                                    else "Sin filtros (Q1 completo)"
                                )
                                st.caption(
                                    f"Métrica: {info['nombre_metrica']} ({info['interpretacion']}) · "
                                    f"{filtros_txt} · {fmt_entero(info['registros'])} registros"
                                )
                                if info.get("hallazgo"):
                                    caja_hallazgo(info["hallazgo"])

                                if not info["dimension_id"]:
                                    tarjeta_kpi(
                                        info["nombre_metrica"],
                                        res_df.iloc[0]["Formato"],
                                        filtros_txt,
                                        "meta",
                                    )
                                else:
                                    col_dim = info["nombre_dimension"]
                                    titulo_ia = f"{info['nombre_metrica']} por {col_dim.lower()}"
                                    if info["dimension_id"] == "mes" and len(res_df) > 1:
                                        fig_ia = px.line(
                                            res_df,
                                            x=col_dim,
                                            y="Valor",
                                            text="Formato",
                                            markers=True,
                                            color_discrete_sequence=[NAVY],
                                            labels={col_dim: "", "Valor": info["unidad"]},
                                        )
                                        fig_ia.update_traces(textposition="top center", cliponaxis=False, line=dict(width=3))
                                    else:
                                        fig_ia = px.bar(
                                            res_df,
                                            x=col_dim,
                                            y="Valor",
                                            text="Formato",
                                            color_discrete_sequence=[TEAL_GRAF],
                                            labels={col_dim: "", "Valor": info["unidad"]},
                                        )
                                        fig_ia.update_traces(textposition="outside", cliponaxis=False)

                                    fig_ia = formato_grafico(fig_ia, titulo_ia, alto=310)
                                    st.plotly_chart(fig_ia, width="stretch")
                                    st.dataframe(
                                        res_df[[col_dim, "Formato"]].rename(columns={"Formato": info["nombre_metrica"]}),
                                        width="stretch",
                                        hide_index=True,
                                    )
                        except Exception as e:
                            st.error(f"Error al calcular con metricas.py: {e}")

    with st.expander("Ver capa_semantica.yaml enviada como contexto a la IA"):
        st.code(yaml_texto, language="yaml")


# ==============================================================================
# PESTAÑA 3: AUDITORÍA ETL (RECHAZOS SILVER) Y TRAZABILIDAD SCD TIPO 2
# ==============================================================================
with tab_auditoria:
    st.markdown(
        f"<strong style='color:{NAVY}; font-size:1.15rem;'>Gobernanza, calidad de datos ETL y dimensiones SCD Tipo 2</strong>",
        unsafe_allow_html=True,
    )
    st.caption(
        "Evidencia en vivo conectada directamente a las tablas tbl_rechazos_auditoria, dim_producto y dim_cliente "
        "del Data Warehouse SQLite (Arquitectura Medallion: Bronze → Silver → Gold)."
    )

    df_res_rech = resumir_rechazos_etl(df_rechazos)
    df_scd_prod = resumir_scd_productos(df_dim_producto, df_total)
    df_scd_cli, info_cli = resumir_scd_clientes(df_dim_cliente, df_total)

    total_ingesta = len(df_total) + len(df_rechazos)
    pct_rech = (len(df_rechazos) / total_ingesta * 100) if total_ingesta > 0 else 0.0
    n_prod_cambio = int((df_dim_producto.groupby("sku").size() > 1).sum())

    a1, a2, a3, a4 = st.columns(4)
    with a1:
        tarjeta_kpi("Registros en Capa Oro", fmt_entero(len(df_total)), "▲ 0 nulos · Integridad 100%", "meta")
    with a2:
        tarjeta_kpi(
            "Rechazos en limpieza Silver",
            fmt_entero(len(df_rechazos)),
            f"• {fmt_pct(pct_rech, 2)} de {fmt_entero(total_ingesta)} filas Bronze",
            "vigilar",
        )
    with a3:
        tarjeta_kpi(
            "Cambios SCD Tipo 2",
            fmt_entero(n_prod_cambio + info_cli["clientes_con_cambio_scd2"]),
            f"• {n_prod_cambio} producto + {info_cli['clientes_con_cambio_scd2']} cliente",
            "neutro",
        )
    with a4:
        tarjeta_kpi(
            "Clientes seudonimizados",
            fmt_entero(info_cli["clientes_unicos"]),
            "▲ Hash SHA-256 · Ley 21.719",
            "meta",
        )

    st.write("")
    col_r1, col_r2 = st.columns([1.15, 1.0])
    with col_r1:
        df_r_ord = df_res_rech.sort_values("Registros", ascending=True)
        df_r_ord["etiqueta"] = df_r_ord.apply(
            lambda r: f"{fmt_entero(r['Registros'])} ({fmt_pct(r['% del total'], 1)})", axis=1
        )
        fig_rech = px.bar(
            df_r_ord,
            x="Registros",
            y="Motivo de rechazo",
            orientation="h",
            text="etiqueta",
            color_discrete_sequence=[ALERTA],
            labels={"Registros": "", "Motivo de rechazo": ""},
        )
        fig_rech.update_traces(textposition="outside", cliponaxis=False, width=0.55)
        fig_rech = formato_grafico(fig_rech, "Distribución de registros rechazados en capa Silver", alto=320)
        fig_rech.update_layout(margin=dict(l=14, r=110, t=50, b=14))
        fig_rech.update_xaxes(visible=False, range=[0, max(float(df_r_ord["Registros"].max()) * 1.48, 1.0)])
        fig_rech.update_yaxes(linecolor="rgba(0,0,0,0)")
        st.plotly_chart(fig_rech, width="stretch")

    with col_r2:
        st.markdown(f"<strong style='color:{NAVY};'>Detalle de auditoría (tbl_rechazos_auditoria)</strong>", unsafe_allow_html=True)
        st.dataframe(
            df_res_rech.style.format({
                "Registros": lambda v: fmt_entero(v),
                "% del total": lambda v: fmt_pct(v, dec=1),
            }),
            width="stretch",
            hide_index=True,
            height=280,
        )

    st.markdown("---")
    st.markdown(f"<strong style='color:{NAVY};'>Trazabilidad SCD Tipo 2 en dim_producto</strong>", unsafe_allow_html=True)
    caja_hallazgo(
        "<strong>Caso verificado en dim_producto:</strong> el SKU <strong>AU-002 (Audífonos Bluetooth)</strong> "
        "operó en categoría <strong>Novedades</strong> hasta el 14-02-2025 (7.064 tx · $398,7 MM) y pasó a "
        "<strong>Accesorios</strong> desde el 15-02-2025 (7.061 tx · $397,9 MM), preservando ambos períodos sin sobrescribir la historia."
    )
    st.dataframe(
        df_scd_prod.style.format({
            "Transacciones": lambda v: fmt_entero(v) if pd.notna(v) else "0",
            "Venta neta (MM)": lambda v: fmt_mm(v, dec=1) if pd.notna(v) else "$0,0 MM",
        }),
        width="stretch",
        hide_index=True,
    )

    st.write("")
    st.markdown(f"<strong style='color:{NAVY};'>Trazabilidad SCD Tipo 2 y privacidad en dim_cliente</strong>", unsafe_allow_html=True)
    st.dataframe(
        df_scd_cli.style.format({
            "Transacciones": lambda v: fmt_entero(v) if pd.notna(v) else "0",
            "Venta neta (MM)": lambda v: fmt_mm(v, dec=2) if pd.notna(v) else "$0,00 MM",
        }),
        width="stretch",
        hide_index=True,
    )