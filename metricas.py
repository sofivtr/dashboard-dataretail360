import unicodedata
from pathlib import Path

import pandas as pd
import yaml

BASE_DIR = Path(__file__).resolve().parent
YAML_PATH = BASE_DIR / "capa_semantica.yaml"


def _normalizar_texto(texto: str) -> str:
    """Quita tildes y pasa a minúsculas para comparar filtros sin errores de escritura."""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", str(texto))
        if unicodedata.category(c) != "Mn"
    )
    return sin_tildes.strip().lower()


def cargar_capa_semantica(ruta: Path = YAML_PATH) -> dict:
    """Carga capa_semantica.yaml como diccionario de Python."""
    with open(ruta, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def leer_capa_semantica_texto(ruta: Path = YAML_PATH) -> str:
    """Devuelve el contenido textual del YAML para entregarlo como contexto a la IA."""
    return Path(ruta).read_text(encoding="utf-8")


# ==============================================================================
# FORMATEO EN ESTÁNDAR CHILENO
# ==============================================================================
def fmt_mm(valor: float, dec: int = 0) -> str:
    s = f"{valor:,.{dec}f}"
    return "$" + s.replace(",", "X").replace(".", ",").replace("X", ".") + " MM"


def fmt_pct(valor: float, dec: int = 1) -> str:
    return f"{valor:.{dec}f}%".replace(".", ",")


def fmt_clp(valor: float) -> str:
    return f"${valor:,.0f}".replace(",", ".")


def fmt_entero(valor: float) -> str:
    return f"{valor:,.0f}".replace(",", ".")


def formatear_valor_metrica(valor: float, metrica_id: str, capa: dict) -> str:
    """Formatea un valor según la unidad definida en la capa semántica."""
    unidad = capa["metricas"][metrica_id]["unidad"]
    if unidad == "MM CLP":
        return fmt_mm(valor, dec=1)
    if unidad == "CLP":
        return fmt_clp(valor)
    if unidad == "Unidades":
        return f"{fmt_entero(valor)} u."
    if metrica_id == "tasa_devolucion":
        return fmt_pct(valor, dec=2)
    return fmt_pct(valor, dec=1)


# ==============================================================================
# MOTOR DE FÓRMULAS CERTIFICADAS (UNA SOLA VERDAD)
# ==============================================================================
def calcular_metrica_valor(df: pd.DataFrame, metrica_id: str, capa: dict) -> float:
    """Calcula el valor numérico de una métrica leyendo sus reglas desde el YAML."""
    if df.empty:
        return 0.0

    cfg = capa["metricas"][metrica_id]

    if metrica_id == "ventas_netas":
        return float(df["monto_neto"].sum() / 1e6)

    if metrica_id == "participacion_digital":
        total = df["monto_neto"].sum()
        if total == 0:
            return 0.0
        canales_dig = cfg["canales_digitales"]
        digital = df.loc[df["canal"].isin(canales_dig), "monto_neto"].sum()
        return float((digital / total) * 100)

    if metrica_id == "ticket_promedio_neto":
        tx_ok = (df["estado"] == "OK").sum()
        return float(df["monto_neto"].sum() / tx_ok) if tx_ok > 0 else 0.0

    if metrica_id == "tasa_devolucion":
        return float((df["estado"] == "DEVUELTA").mean() * 100)

    if metrica_id == "unidades_vendidas":
        return float(df.loc[df["estado"] == "OK", "cantidad"].sum())

    raise ValueError(f"Métrica no definida en capa_semantica.yaml: {metrica_id}")


def calcular_resumen_kpis(
    df: pd.DataFrame,
    df_total: pd.DataFrame,
    capa: dict,
    df_base_periodo_geo: pd.DataFrame | None = None,
    filtro_canal_activo: bool = False,
    filtro_categoria_activo: bool = False,
) -> dict:
    """
    Calcula los 4 KPIs, sus metas proporcionales y su estado visual desde el YAML.
    Blinda el sentido de negocio cuando hay filtros parciales de canal o categoría.
    """
    m = capa["metricas"]
    meta_base_mm = float(m["ventas_netas"]["meta_trimestral_mm"])
    dias_base = float(m["ventas_netas"]["dias_trimestre_base"])
    umbral_vig_venta = float(m["ventas_netas"].get("umbral_vigilancia_pct", -5.0))
    meta_dig = float(m["participacion_digital"]["meta_pct"])
    alerta_dig = float(m["participacion_digital"].get("umbral_alerta_pct", 45.0))
    meta_ticket = float(m["ticket_promedio_neto"]["meta_clp"])
    alerta_ticket = float(m["ticket_promedio_neto"].get("umbral_alerta_clp", 450000.0))
    meta_dev = float(m["tasa_devolucion"]["meta_max_pct"])
    alerta_dev = float(m["tasa_devolucion"]["umbral_alerta_pct"])

    total_suc = df_total["sucursal"].nunique()
    prop_sucursales = (df["sucursal"].nunique() / total_suc) if (not df.empty and total_suc) else 0.0
    prop_tiempo = (df["fecha"].nunique() / dias_base) if (not df.empty and dias_base) else 0.0

    # 1. Ventas netas (con banda de vigilancia y blindaje por filtro de canal/categoría)
    venta_neta_mm = calcular_metrica_valor(df, "ventas_netas", capa)
    aplica_meta_venta = not (filtro_canal_activo or filtro_categoria_activo)
    meta_venta_mm = meta_base_mm * prop_tiempo * prop_sucursales
    var_venta = round(((venta_neta_mm / meta_venta_mm) - 1) * 100, 1) if (aplica_meta_venta and meta_venta_mm > 0) else 0.0

    ref_df = df_base_periodo_geo if (df_base_periodo_geo is not None and not df_base_periodo_geo.empty) else df_total
    venta_ref_mm = calcular_metrica_valor(ref_df, "ventas_netas", capa)
    participacion_periodo = round((venta_neta_mm / venta_ref_mm) * 100, 1) if venta_ref_mm > 0 else 0.0

    if df.empty or not aplica_meta_venta:
        tipo_venta = "neutro"
    elif var_venta >= 0:
        tipo_venta = "meta"
    elif var_venta >= umbral_vig_venta:
        tipo_venta = "vigilar"
    else:
        tipo_venta = "alerta"

    # 2. Participación digital (blindada si se filtró por canal específico)
    share_digital = round(calcular_metrica_valor(df, "participacion_digital", capa), 1)
    diff_dig = round(share_digital - meta_dig, 1)
    if diff_dig == 0:
        diff_dig = 0.0
    aplica_meta_dig = not filtro_canal_activo

    if df.empty or not aplica_meta_dig:
        tipo_dig = "neutro"
    elif share_digital >= meta_dig:
        tipo_dig = "meta"
    elif share_digital >= alerta_dig:
        tipo_dig = "vigilar"
    else:
        tipo_dig = "alerta"

    # 3. Ticket promedio neto (blindado si se filtró por categoría puntual como Accesorios)
    ticket_prom = calcular_metrica_valor(df, "ticket_promedio_neto", capa)
    var_ticket = round(((ticket_prom / meta_ticket) - 1) * 100, 1) if meta_ticket > 0 else 0.0
    aplica_meta_ticket = not filtro_categoria_activo

    if df.empty or not aplica_meta_ticket:
        tipo_ticket = "neutro"
    elif ticket_prom >= meta_ticket:
        tipo_ticket = "meta"
    elif ticket_prom >= alerta_ticket:
        tipo_ticket = "vigilar"
    else:
        tipo_ticket = "alerta"

    # 4. Tasa de devolución (calidad operativa: siempre aplica semáforo de 3 niveles)
    tasa_dev = round(calcular_metrica_valor(df, "tasa_devolucion", capa), 2)
    if df.empty:
        tipo_dev = "neutro"
    elif tasa_dev <= meta_dev:
        tipo_dev = "meta"
    elif tasa_dev <= alerta_dev:
        tipo_dev = "vigilar"
    else:
        tipo_dev = "alerta"

    return {
        "prop_sucursales": prop_sucursales,
        "meta_diaria_base_mm": meta_base_mm / dias_base if dias_base else 0.0,
        "aplica_meta_venta": aplica_meta_venta,
        "ventas_netas": {
            "valor": venta_neta_mm,
            "meta": meta_venta_mm,
            "variacion": var_venta,
            "umbral_vigilancia": umbral_vig_venta,
            "aplica_meta": aplica_meta_venta,
            "participacion_periodo": participacion_periodo,
            "tipo": tipo_venta,
        },
        "participacion_digital": {
            "valor": share_digital,
            "meta": meta_dig,
            "diferencia_pp": diff_dig,
            "aplica_meta": aplica_meta_dig,
            "tipo": tipo_dig,
        },
        "ticket_promedio_neto": {
            "valor": ticket_prom,
            "meta": meta_ticket,
            "variacion": var_ticket,
            "aplica_meta": aplica_meta_ticket,
            "tipo": tipo_ticket,
        },
        "tasa_devolucion": {
            "valor": tasa_dev,
            "meta_max": meta_dev,
            "umbral_alerta": alerta_dev,
            "tipo": tipo_dev,
        },
    }


# ==============================================================================
# FUNCIONES DE VISUALIZACIÓN (DRILL-DOWN, FILTRO CRUZADO, MAPA DE CALOR, SKU)
# ==============================================================================
def calcular_evolucion_ventas(
    df: pd.DataFrame,
    nivel: str,
    meta_diaria_mm: float,
    aplica_meta: bool = True,
) -> tuple[pd.DataFrame, dict]:
    """
    Calcula la serie temporal para el Drill-down (Mes -> Semana -> Día).
    En Semana y Día trabaja en venta diaria promedio para comparar de forma justa
    incluso si una semana tiene menos de 7 días (p. ej. cambio SCD2 el 15-feb).
    """
    if df.empty:
        return pd.DataFrame(), {"es_barra": False, "y_label": "Venta neta (MM CLP)", "titulo": "Sin datos"}

    tmp = df.copy()
    if "fecha_dt" not in tmp.columns:
        tmp["fecha_dt"] = pd.to_datetime(tmp["fecha"])

    if nivel == "Mes":
        evol = (
            tmp.groupby(["mes", "nombre_mes"], as_index=False)
            .agg(
                valor_mm=("monto_neto", lambda s: s.sum() / 1e6),
                dias=("fecha", "nunique"),
                tx=("id_venta", "count"),
            )
            .sort_values("mes")
            .reset_index(drop=True)
        )
        evol["periodo"] = evol["nombre_mes"]
        evol["meta_mm"] = (meta_diaria_mm * evol["dias"]) if aplica_meta else None
        evol["etiqueta"] = evol["valor_mm"].apply(lambda v: fmt_mm(v, dec=1 if v < 100 else 0))

        mejor = evol.loc[evol["valor_mm"].idxmax()]
        dec_t = 1 if mejor["valor_mm"] < 100 else 0
        titulo = (
            f"Ventas netas en {mejor['periodo'].lower()}: {fmt_mm(mejor['valor_mm'], dec=dec_t)}"
            if len(evol) == 1
            else f"Ventas netas lideradas por {mejor['periodo'].lower()} ({fmt_mm(mejor['valor_mm'], dec=dec_t)})"
        )
        return evol, {
            "es_barra": len(evol) == 1,
            "y_label": "Venta neta (MM CLP)",
            "titulo": titulo,
            "aplica_meta": aplica_meta,
            "meta_constante": False,
        }

    if nivel == "Semana":
        tmp["inicio_sem"] = tmp["fecha_dt"] - pd.to_timedelta(tmp["fecha_dt"].dt.weekday, unit="D")
        evol = (
            tmp.groupby("inicio_sem", as_index=False)
            .agg(
                f_min=("fecha_dt", "min"),
                venta_total_mm=("monto_neto", lambda s: s.sum() / 1e6),
                dias=("fecha", "nunique"),
                tx=("id_venta", "count"),
            )
            .sort_values("inicio_sem")
            .reset_index(drop=True)
        )
        evol["valor_mm"] = evol["venta_total_mm"] / evol["dias"].clip(lower=1)
        meses_cortos = {1: "Ene", 2: "Feb", 3: "Mar"}
        evol["periodo"] = evol["f_min"].apply(
            lambda d: f"{d.day:02d} {meses_cortos.get(d.month, str(d.month))}"
        )
        evol["meta_mm"] = meta_diaria_mm if aplica_meta else None
        evol["etiqueta"] = evol["valor_mm"].apply(lambda v: fmt_mm(v, dec=1))

        mejor = evol.loc[evol["valor_mm"].idxmax()]
        return evol, {
            "es_barra": len(evol) == 1,
            "y_label": "Venta diaria prom. (MM CLP)",
            "titulo": f"Venta diaria promedio por semana · máximo sem. {mejor['periodo']} ({fmt_mm(mejor['valor_mm'], dec=1)}/día)",
            "aplica_meta": aplica_meta,
            "meta_constante": True,
            "meta_valor": meta_diaria_mm,
        }

    # Nivel == "Día"
    evol = (
        tmp.groupby("fecha_dt", as_index=False)
        .agg(
            valor_mm=("monto_neto", lambda s: s.sum() / 1e6),
            tx=("id_venta", "count"),
        )
        .sort_values("fecha_dt")
        .reset_index(drop=True)
    )
    evol["dias"] = 1
    evol["periodo"] = evol["fecha_dt"].dt.strftime("%d-%m")
    evol["meta_mm"] = meta_diaria_mm if aplica_meta else None
    evol["etiqueta"] = evol["valor_mm"].apply(lambda v: fmt_mm(v, dec=1))

    mejor = evol.loc[evol["valor_mm"].idxmax()]
    return evol, {
        "es_barra": len(evol) == 1,
        "y_label": "Venta diaria (MM CLP)",
        "titulo": f"Venta neta diaria · máximo el {mejor['periodo']} ({fmt_mm(mejor['valor_mm'], dec=1)})",
        "aplica_meta": aplica_meta,
        "meta_constante": True,
        "meta_valor": meta_diaria_mm,
    }


def calcular_desglose_canal(df: pd.DataFrame, capa: dict) -> pd.DataFrame:
    """Agrupa ventas netas, participación y tasa de devolución por canal de venta."""
    if df.empty:
        return pd.DataFrame(columns=["canal", "venta_mm", "pct", "tx", "tasa_dev", "grupo", "etiqueta"])

    canales_dig = capa["metricas"]["participacion_digital"]["canales_digitales"]
    can = (
        df.groupby("canal", as_index=False)
        .agg(
            venta_mm=("monto_neto", lambda s: s.sum() / 1e6),
            tx=("id_venta", "count"),
            tasa_dev=("estado", lambda s: (s == "DEVUELTA").mean() * 100),
        )
        .sort_values("venta_mm", ascending=True)
        .reset_index(drop=True)
    )
    total_v = can["venta_mm"].sum()
    can["pct"] = (can["venta_mm"] / total_v * 100) if total_v > 0 else 0.0
    dec = 1 if can["venta_mm"].max() < 100 else 0
    can["etiqueta"] = can.apply(
        lambda r: f"{fmt_mm(r['venta_mm'], dec=dec)} ({fmt_pct(r['pct'], 1)})", axis=1
    )
    can["grupo"] = can["canal"].apply(lambda c: "Digital" if c in canales_dig else "Físico")
    return can


def calcular_desglose_geografia(df: pd.DataFrame, nivel: str = "Región") -> pd.DataFrame:
    """
    Agrupa ventas netas para el Drill-down geográfico:
    'Región' (3 regiones) -> 'Comuna / Sucursal' (6 comunas/sucursales).
    """
    if df.empty:
        return pd.DataFrame(columns=["entidad", "region_ref", "venta_mm", "pct", "tx", "tasa_dev", "etiqueta"])

    col_dim = "region" if nivel == "Región" else "sucursal"
    geo = (
        df.groupby(col_dim, as_index=False)
        .agg(
            region_ref=("region", "first"),
            venta_mm=("monto_neto", lambda s: s.sum() / 1e6),
            tx=("id_venta", "count"),
            tasa_dev=("estado", lambda s: (s == "DEVUELTA").mean() * 100),
        )
        .rename(columns={col_dim: "entidad"})
        .sort_values("venta_mm", ascending=True)
        .reset_index(drop=True)
    )
    total_v = geo["venta_mm"].sum()
    geo["pct"] = (geo["venta_mm"] / total_v * 100) if total_v > 0 else 0.0
    dec = 1 if geo["venta_mm"].max() < 100 else 0
    geo["etiqueta"] = geo.apply(
        lambda r: f"{fmt_mm(r['venta_mm'], dec=dec)} ({fmt_pct(r['pct'], 1)})", axis=1
    )
    return geo


def calcular_matriz_devoluciones(df: pd.DataFrame, capa: dict) -> tuple[pd.DataFrame, dict]:
    """
    Genera la matriz Canal x Día de la semana con Tasa de devolución (%).
    Mantiene solo los canales presentes en el filtro activo para evitar filas falsas en 0%.
    """
    canales_orden = capa["dimensiones"]["canal"]["valores_validos"]
    dias_orden = capa["dimensiones"]["dia_semana"]["valores_validos"]
    umbral_alerta = float(capa["metricas"]["tasa_devolucion"]["umbral_alerta_pct"])

    if df.empty:
        vacia = pd.DataFrame(0.0, index=[], columns=dias_orden)
        return vacia, {"n_alertas": 0, "total_celdas": 0, "max_canal": None, "max_dia": None, "max_val": 0.0}

    canales_presentes = [c for c in canales_orden if c in set(df["canal"].unique())]
    tmp = df.assign(es_dev=(df["estado"] == "DEVUELTA").astype(float) * 100.0)
    hm_df = tmp.groupby(["canal", "dia_semana"], as_index=False)["es_dev"].mean()
    matriz = (
        hm_df.pivot(index="canal", columns="dia_semana", values="es_dev")
        .reindex(index=canales_presentes, columns=dias_orden)
        .round(2)
    )

    total_celdas = int(matriz.notna().sum().sum())
    n_alertas = int((matriz > umbral_alerta).sum().sum())
    stacked = matriz.stack()
    if stacked.empty:
        max_canal, max_dia, max_val = None, None, 0.0
    else:
        (max_canal, max_dia) = stacked.idxmax()
        max_val = float(stacked.max())

    return matriz, {
        "n_alertas": n_alertas,
        "total_celdas": total_celdas,
        "max_canal": max_canal,
        "max_dia": max_dia,
        "max_val": max_val,
    }


def calcular_tabla_sku(df: pd.DataFrame) -> pd.DataFrame:
    """Resumen comercial por producto (SKU) con unidades OK, venta neta, % aporte y tasa de devolución."""
    if df.empty:
        return pd.DataFrame(columns=["SKU", "Producto", "Categoría", "Unidades", "Venta neta (MM)", "% venta", "Tasa dev. (%)"])

    totales_tx = (
        df.sort_values("es_categoria_vigente")
        .groupby(["sku", "producto"], as_index=False)
        .agg(
            categoria=("categoria_historica", "last"),
            tx_total=("id_venta", "count"),
            tasa_dev=("estado", lambda s: round((s == "DEVUELTA").mean() * 100, 2)),
            venta_mm=("monto_neto", lambda s: s.sum() / 1e6),
        )
    )
    ok_unidades = (
        df[df["estado"] == "OK"]
        .groupby("sku", as_index=False)
        .agg(unidades=("cantidad", "sum"))
    )
    prod = totales_tx.merge(ok_unidades, on="sku", how="left")
    prod["unidades"] = prod["unidades"].fillna(0).astype(int)
    prod = prod.sort_values("venta_mm", ascending=False).reset_index(drop=True)

    total_mm = prod["venta_mm"].sum()
    prod["participacion"] = ((prod["venta_mm"] / total_mm) * 100).round(1) if total_mm > 0 else 0.0
    prod["venta_mm"] = prod["venta_mm"].round(1)

    return prod[["sku", "producto", "categoria", "unidades", "venta_mm", "participacion", "tasa_dev"]].rename(
        columns={
            "sku": "SKU",
            "producto": "Producto",
            "categoria": "Categoría",
            "unidades": "Unidades",
            "venta_mm": "Venta neta (MM)",
            "participacion": "% venta",
            "tasa_dev": "Tasa dev. (%)",
        }
    )


# ==============================================================================
# DRILL-THROUGH: FICHA DE DETALLE DE PRODUCTO (SKU)
# ==============================================================================
def calcular_ficha_producto(
    df: pd.DataFrame,
    df_total: pd.DataFrame,
    df_dim_producto: pd.DataFrame,
    sku: str,
    capa: dict,
) -> dict:
    """Calcula todos los indicadores, desgloses e historial SCD2 para la ficha de un producto."""
    df_sku = df[df["sku"] == sku].copy()
    if df_sku.empty:
        return {"vacio": True, "sku": sku}

    total_ventas_filtro = calcular_metrica_valor(df, "ventas_netas", capa)
    venta_sku_mm = calcular_metrica_valor(df_sku, "ventas_netas", capa)
    part_sku = round((venta_sku_mm / total_ventas_filtro) * 100, 1) if total_ventas_filtro > 0 else 0.0
    unidades_ok = int(df_sku.loc[df_sku["estado"] == "OK", "cantidad"].sum())
    ticket_sku = calcular_metrica_valor(df_sku, "ticket_promedio_neto", capa)
    tasa_dev_sku = round(calcular_metrica_valor(df_sku, "tasa_devolucion", capa), 2)
    share_dig_sku = round(calcular_metrica_valor(df_sku, "participacion_digital", capa), 1)
    precio_unit = float(df_sku["precio_unitario"].iloc[0])
    nombre_prod = str(df_sku["producto"].iloc[0])

    por_canal = calcular_desglose_canal(df_sku, capa)
    por_sucursal = calcular_desglose_geografia(df_sku, nivel="Comuna / Sucursal")

    dias_orden = capa["dimensiones"]["dia_semana"]["valores_validos"]
    por_dia = (
        df_sku.groupby("dia_semana", as_index=False)
        .agg(
            tasa_dev=("estado", lambda s: round((s == "DEVUELTA").mean() * 100, 2)),
            tx=("id_venta", "count"),
        )
    )
    orden_d = {d: i for i, d in enumerate(dias_orden)}
    por_dia["_ord"] = por_dia["dia_semana"].map(orden_d).fillna(99)
    por_dia = por_dia.sort_values("_ord").drop(columns="_ord").reset_index(drop=True)

    hist_dim = df_dim_producto[df_dim_producto["sku"] == sku].copy()
    ventas_hist = (
        df_total[df_total["sku"] == sku]
        .groupby("categoria_historica", as_index=False)
        .agg(
            tx_historicas=("id_venta", "count"),
            venta_hist_mm=("monto_neto", lambda s: round(s.sum() / 1e6, 1)),
        )
        .rename(columns={"categoria_historica": "categoria"})
    )
    hist_scd = hist_dim.merge(ventas_hist, on="categoria", how="left")
    hist_scd["valido_hasta"] = hist_scd["valido_hasta"].fillna("Vigente")
    hist_scd["estado_version"] = hist_scd["es_actual"].map({1: "Vigente", 0: "Histórica"})

    return {
        "vacio": False,
        "sku": sku,
        "producto": nombre_prod,
        "precio_unitario": precio_unit,
        "tx_totales": len(df_sku),
        "unidades_ok": unidades_ok,
        "venta_mm": venta_sku_mm,
        "participacion_pct": part_sku,
        "ticket_promedio": ticket_sku,
        "tasa_devolucion": tasa_dev_sku,
        "participacion_digital": share_dig_sku,
        "por_canal": por_canal,
        "por_sucursal": por_sucursal,
        "por_dia": por_dia,
        "historial_scd": hist_scd[
            ["sku", "categoria", "valido_desde", "valido_hasta", "estado_version", "tx_historicas", "venta_hist_mm"]
        ].rename(
            columns={
                "sku": "SKU",
                "categoria": "Categoría",
                "valido_desde": "Válido desde",
                "valido_hasta": "Válido hasta",
                "estado_version": "Versión",
                "tx_historicas": "Transacciones (Q1)",
                "venta_hist_mm": "Venta neta Q1 (MM)",
            }
        ),
        "tiene_cambio_scd": len(hist_scd) > 1,
    }


# ==============================================================================
# ASISTENTE IA (CONSULTA ESTRUCTURADA POR CAPA SEMÁNTICA)
# ==============================================================================
def consultar_por_capa_semantica(
    df: pd.DataFrame,
    capa: dict,
    metrica_id: str,
    dimension_id: str | None = None,
    filtros: dict | None = None,
) -> tuple[pd.DataFrame, dict]:
    """
    Ejecuta una consulta estructurada (metrica, dimension, filtro) sobre el DataFrame
    usando únicamente las definiciones de capa_semantica.yaml y genera un hallazgo explícito.
    """
    if metrica_id not in capa["metricas"]:
        raise ValueError(f"Métrica '{metrica_id}' no existe en la capa semántica.")

    dims = capa["dimensiones"]
    mapa_tecnico = {cfg["campo_tecnico"]: k for k, cfg in dims.items()}

    df_filtrado = df.copy()
    filtros_aplicados = {}

    if filtros and isinstance(filtros, dict):
        for clave, valor in filtros.items():
            if valor is None or valor == "" or valor == []:
                continue
            dim_key = clave if clave in dims else mapa_tecnico.get(clave)
            if not dim_key:
                continue

            col_tec = dims[dim_key]["campo_tecnico"]
            valores_lista = valor if isinstance(valor, list) else [valor]
            valores_norm = {
                _normalizar_texto(v)
                for v in valores_lista
                if _normalizar_texto(v) not in ("", "todos", "todas", "all", "ninguno")
            }
            if not valores_norm:
                continue

            serie_norm = df_filtrado[col_tec].astype(str).map(_normalizar_texto)
            df_filtrado = df_filtrado[serie_norm.isin(valores_norm)]
            filtros_aplicados[dims[dim_key]["nombre_negocio"]] = ", ".join(map(str, valores_lista))

    cfg_m = capa["metricas"][metrica_id]
    meta_info = {
        "metrica_id": metrica_id,
        "nombre_metrica": cfg_m["nombre_negocio"],
        "unidad": cfg_m["unidad"],
        "interpretacion": cfg_m["interpretacion"],
        "filtros_aplicados": filtros_aplicados,
        "registros": len(df_filtrado),
        "dimension_id": None,
        "nombre_dimension": None,
        "hallazgo": "",
    }

    if df_filtrado.empty:
        return pd.DataFrame(), meta_info

    if not dimension_id or str(dimension_id).lower() in ("none", "null", "ninguna", ""):
        val_total = calcular_metrica_valor(df_filtrado, metrica_id, capa)
        fmt_val = formatear_valor_metrica(val_total, metrica_id, capa)
        meta_info["hallazgo"] = f"Resultado certificado para {cfg_m['nombre_negocio']}: <strong>{fmt_val}</strong>."
        res = pd.DataFrame([{
            "Indicador": cfg_m["nombre_negocio"],
            "Valor": round(val_total, 2),
            "Formato": fmt_val,
        }])
        return res, meta_info

    dim_key = dimension_id if dimension_id in dims else mapa_tecnico.get(dimension_id)
    if not dim_key:
        raise ValueError(f"Dimensión '{dimension_id}' no existe en la capa semántica.")

    cfg_d = dims[dim_key]
    col_tec = cfg_d["campo_tecnico"]
    col_neg = cfg_d["nombre_negocio"]
    meta_info["dimension_id"] = dim_key
    meta_info["nombre_dimension"] = col_neg

    filas = []
    for valor_dim, grupo in df_filtrado.groupby(col_tec, observed=False):
        val_calc = calcular_metrica_valor(grupo, metrica_id, capa)
        filas.append({
            col_neg: valor_dim,
            "Valor": round(val_calc, 2),
            "Formato": formatear_valor_metrica(val_calc, metrica_id, capa),
        })

    res = pd.DataFrame(filas)
    if res.empty:
        return res, meta_info

    if dim_key in ("mes", "dia_semana") and "valores_validos" in cfg_d:
        orden = {v: i for i, v in enumerate(cfg_d["valores_validos"])}
        res["_ord"] = res[col_neg].map(orden).fillna(99)
        res = res.sort_values("_ord").drop(columns="_ord").reset_index(drop=True)
    else:
        res = res.sort_values("Valor", ascending=False).reset_index(drop=True)

    fila_max = res.loc[res["Valor"].idxmax()]
    fila_min = res.loc[res["Valor"].idxmin()]
    if len(res) == 1:
        meta_info["hallazgo"] = f"{col_neg} <strong>{fila_max[col_neg]}</strong> registra <strong>{fila_max['Formato']}</strong>."
    else:
        meta_info["hallazgo"] = (
            f"Valor más alto: <strong>{fila_max[col_neg]} ({fila_max['Formato']})</strong> · "
            f"Valor más bajo: <strong>{fila_min[col_neg]} ({fila_min['Formato']})</strong>."
        )

    return res, meta_info


# ==============================================================================
# PESTAÑA 3: AUDITORÍA ETL (RECHAZOS) Y SCD TIPO 2
# ==============================================================================
def resumir_rechazos_etl(df_rechazos: pd.DataFrame) -> pd.DataFrame:
    """Agrupa los registros rechazados durante la limpieza Silver por motivo."""
    if df_rechazos.empty:
        return pd.DataFrame(columns=["Motivo de rechazo", "Registros", "% del total"])

    res = (
        df_rechazos.groupby("motivo_rechazo", as_index=False)
        .size()
        .rename(columns={"motivo_rechazo": "Motivo de rechazo", "size": "Registros"})
        .sort_values("Registros", ascending=False)
        .reset_index(drop=True)
    )
    total = res["Registros"].sum()
    res["% del total"] = ((res["Registros"] / total) * 100).round(1) if total > 0 else 0.0
    return res


def resumir_scd_productos(df_dim_producto: pd.DataFrame, df_total: pd.DataFrame) -> pd.DataFrame:
    """Tabla completa de dim_producto con trazabilidad SCD Tipo 2 y volumen de ventas."""
    ventas_cat = (
        df_total.groupby(["sku", "categoria_historica"], as_index=False)
        .agg(
            tx=("id_venta", "count"),
            venta_mm=("monto_neto", lambda s: round(s.sum() / 1e6, 1)),
        )
        .rename(columns={"categoria_historica": "categoria"})
    )
    out = df_dim_producto.merge(ventas_cat, on=["sku", "categoria"], how="left")
    out["valido_hasta"] = out["valido_hasta"].fillna("Vigente")
    out["Estado versión"] = out["es_actual"].map({1: "Vigente", 0: "Histórica"})
    return out[
        ["sku", "producto", "categoria", "valido_desde", "valido_hasta", "Estado versión", "tx", "venta_mm"]
    ].rename(
        columns={
            "sku": "SKU",
            "producto": "Producto",
            "categoria": "Categoría",
            "valido_desde": "Válido desde",
            "valido_hasta": "Válido hasta",
            "tx": "Transacciones",
            "venta_mm": "Venta neta (MM)",
        }
    )


def resumir_scd_clientes(df_dim_cliente: pd.DataFrame, df_total: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Identifica clientes con cambio histórico SCD Tipo 2 y métricas de seudonimización."""
    conteo_versiones = df_dim_cliente.groupby("id_cliente_hash").size()
    hashes_cambiados = set(conteo_versiones[conteo_versiones > 1].index)

    cambios = df_dim_cliente[df_dim_cliente["id_cliente_hash"].isin(hashes_cambiados)].copy()
    ventas_cli = (
        df_total[df_total["id_cliente_hash"].isin(hashes_cambiados)]
        .groupby(["id_cliente_hash", "region_historica_cliente"], as_index=False)
        .agg(
            tx=("id_venta", "count"),
            venta_mm=("monto_neto", lambda s: round(s.sum() / 1e6, 2)),
        )
        .rename(columns={"region_historica_cliente": "region"})
    )
    cambios = cambios.merge(ventas_cli, on=["id_cliente_hash", "region"], how="left")
    cambios["valido_hasta"] = cambios["valido_hasta"].fillna("Vigente")
    cambios["Estado versión"] = cambios["es_actual"].map({1: "Vigente", 0: "Histórica"})

    tabla = cambios[
        ["id_cliente_hash", "region", "valido_desde", "valido_hasta", "Estado versión", "tx", "venta_mm"]
    ].rename(
        columns={
            "id_cliente_hash": "ID Cliente (Hash SHA-256)",
            "region": "Región histórica",
            "valido_desde": "Válido desde",
            "valido_hasta": "Válido hasta",
            "tx": "Transacciones",
            "venta_mm": "Venta neta (MM)",
        }
    )
    resumen = {
        "clientes_unicos": int(df_dim_cliente["id_cliente_hash"].nunique()),
        "registros_dim_cliente": len(df_dim_cliente),
        "clientes_con_cambio_scd2": len(hashes_cambiados),
    }
    return tabla, resumen


# --- Prueba rápida directa en terminal ---
if __name__ == "__main__":
    import sqlite3

    capa = cargar_capa_semantica()
    db_path = BASE_DIR / capa["modelo"]["base_datos"]
    with sqlite3.connect(str(db_path)) as con:
        df_prueba = pd.read_sql_query(f"SELECT * FROM {capa['modelo']['fuente_principal']}", con)
        df_prueba["fecha_dt"] = pd.to_datetime(df_prueba["fecha"])

    kpis = calcular_resumen_kpis(df_prueba, df_prueba, capa)
    print("=== PRUEBA DE KPIS DESDE capa_semantica.yaml ===")
    print("Ventas netas:         ", fmt_mm(kpis["ventas_netas"]["valor"]), f"({kpis['ventas_netas']['variacion']:+.1f}%) [{kpis['ventas_netas']['tipo']}]")
    print("Participación digital:", fmt_pct(kpis["participacion_digital"]["valor"], 1), f"[{kpis['participacion_digital']['tipo']}]")
    print("Ticket promedio neto: ", fmt_clp(kpis["ticket_promedio_neto"]["valor"]), f"[{kpis['ticket_promedio_neto']['tipo']}]")
    print("Tasa de devolución:   ", fmt_pct(kpis["tasa_devolucion"]["valor"], 2), f"[{kpis['tasa_devolucion']['tipo']}]")

    mat, info_hm = calcular_matriz_devoluciones(df_prueba, capa)
    print(f"\n=== MAPA DE CALOR: {info_hm['n_alertas']} de {info_hm['total_celdas']} cruces en alerta (>5%) ===")
    print(mat)