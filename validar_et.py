"""
Script de validación independiente por SQL · Examen Transversal (IDY1102)
Proyecto: DataRetail 360 (Q1 2025)

Verifica de forma autónoma que los cálculos de Python (metricas.py) y la
capa semántica (capa_semantica.yaml) coincidan exactamente con consultas SQL
directas sobre dataretail360_dwh.db, además de auditar calidad ETL y SCD Tipo 2.
"""

import sqlite3
import sys
from pathlib import Path

import pandas as pd

from metricas import (
    calcular_matriz_devoluciones,
    calcular_resumen_kpis,
    cargar_capa_semantica,
    consultar_por_capa_semantica,
    fmt_clp,
    fmt_mm,
    fmt_pct,
)

BASE_DIR = Path(__file__).resolve().parent
TOLERANCIA = 0.02


def verificar(nombre: str, ok: bool, detalle: str, fallos: list[str]) -> None:
    estado = "OK" if ok else "FALLO"
    print(f"  [{estado}] {nombre}: {detalle}")
    if not ok:
        fallos.append(f"{nombre}: {detalle}")


def main() -> int:
    capa = cargar_capa_semantica()
    db_path = BASE_DIR / capa["modelo"]["base_datos"]
    vista = capa["modelo"]["fuente_principal"]

    if not db_path.exists():
        print(f"[ERROR] No se encontró la base de datos en: {db_path}")
        return 1

    fallos: list[str] = []

    with sqlite3.connect(str(db_path)) as con:
        df = pd.read_sql_query(f"SELECT * FROM {vista}", con)
        df["fecha_dt"] = pd.to_datetime(df["fecha"])

        print("=" * 72)
        print("VALIDACIÓN INDEPENDIENTE SQL vs PYTHON · DATARETAIL 360 (ET)")
        print("=" * 72)

        # ------------------------------------------------------------------
        # 1. VALIDACIÓN DE LOS 4 KPIS GLOBALES (SQL directo vs metricas.py)
        # ------------------------------------------------------------------
        print("\n1. KPIs globales Q1 2025 (SQL directo vs metricas.py)")
        sql_kpis = pd.read_sql_query(
            f"""
            SELECT
                COUNT(*) AS total_tx,
                SUM(monto_neto) / 1000000.0 AS ventas_netas_mm,
                100.0 * SUM(CASE WHEN canal IN ('E-commerce', 'App') THEN monto_neto ELSE 0 END)
                    / SUM(monto_neto) AS part_digital_pct,
                SUM(monto_neto) / SUM(CASE WHEN estado = 'OK' THEN 1 ELSE 0 END) AS ticket_prom_clp,
                AVG(CASE WHEN estado = 'DEVUELTA' THEN 100.0 ELSE 0.0 END) AS tasa_dev_pct
            FROM {vista};
            """,
            con,
        ).iloc[0]

        kpis_py = calcular_resumen_kpis(df, df, capa)

        checks_kpi = [
            (
                "Ventas netas (MM CLP)",
                float(sql_kpis["ventas_netas_mm"]),
                float(kpis_py["ventas_netas"]["valor"]),
                fmt_mm(float(sql_kpis["ventas_netas_mm"]), dec=1),
                0.1,
            ),
            (
                "Participación digital (%)",
                round(float(sql_kpis["part_digital_pct"]), 1),
                float(kpis_py["participacion_digital"]["valor"]),
                fmt_pct(float(sql_kpis["part_digital_pct"]), dec=1),
                0.05,
            ),
            (
                "Ticket promedio neto (CLP)",
                float(sql_kpis["ticket_prom_clp"]),
                float(kpis_py["ticket_promedio_neto"]["valor"]),
                fmt_clp(float(sql_kpis["ticket_prom_clp"])),
                1.0,
            ),
            (
                "Tasa de devolución (%)",
                round(float(sql_kpis["tasa_dev_pct"]), 2),
                float(kpis_py["tasa_devolucion"]["valor"]),
                fmt_pct(float(sql_kpis["tasa_dev_pct"]), dec=2),
                TOLERANCIA,
            ),
        ]

        for nombre, v_sql, v_py, txt, tol in checks_kpi:
            diff = abs(v_sql - v_py)
            verificar(
                nombre,
                diff <= tol,
                f"SQL={v_sql:.2f} | Python={v_py:.2f} ({txt}) | diff={diff:.4f}",
                fallos,
            )

        # ------------------------------------------------------------------
        # 2. VALIDACIÓN DE LAS 21 CELDAS DEL MAPA DE CALOR (Canal x Día)
        # ------------------------------------------------------------------
        print("\n2. Mapa de calor · Tasa de devolución (21 cruces Canal x Día)")
        sql_hm = pd.read_sql_query(
            f"""
            SELECT canal, dia_semana,
                   ROUND(AVG(CASE WHEN estado = 'DEVUELTA' THEN 100.0 ELSE 0.0 END), 2) AS tasa_sql
            FROM {vista}
            GROUP BY canal, dia_semana;
            """,
            con,
        )
        matriz_py, info_hm = calcular_matriz_devoluciones(df, capa)

        max_diff_hm = 0.0
        for _, r in sql_hm.iterrows():
            v_py = float(matriz_py.loc[r["canal"], r["dia_semana"]])
            diff = abs(float(r["tasa_sql"]) - v_py)
            if diff > max_diff_hm:
                max_diff_hm = diff

        verificar(
            "Coincidencia 21 celdas Canal x Día",
            len(sql_hm) == 21 and max_diff_hm <= TOLERANCIA,
            f"celdas={len(sql_hm)} | max_diff={max_diff_hm:.4f} pp",
            fallos,
        )
        verificar(
            "Conteo de cruces en alerta (> 5%)",
            info_hm["n_alertas"] == 11 and info_hm["total_celdas"] == 21,
            f"{info_hm['n_alertas']} de {info_hm['total_celdas']} cruces > 5% (máximo: {info_hm['max_canal']} / {info_hm['max_dia']} = {info_hm['max_val']:.2f}%)",
            fallos,
        )

        # ------------------------------------------------------------------
        # 3. CALIDAD ETL, INTEGRIDAD Y TRAZABILIDAD SCD TIPO 2
        # ------------------------------------------------------------------
        print("\n3. Calidad ETL, integridad referencial y SCD Tipo 2")
        nulos_totales = int(df.isnull().sum().sum())
        verificar("Cero nulos en vw_ventas_dashboard", nulos_totales == 0, f"nulos={nulos_totales}", fallos)

        reglas_neg = pd.read_sql_query(
            f"""
            SELECT
                SUM(CASE WHEN estado = 'DEVUELTA' AND monto_neto != 0 THEN 1 ELSE 0 END) AS dev_con_neto,
                SUM(CASE WHEN estado = 'OK' AND monto_neto != monto_bruto THEN 1 ELSE 0 END) AS ok_descuadre
            FROM {vista};
            """,
            con,
        ).iloc[0]
        verificar(
            "Regla de negocio monto_neto = 0 en devoluciones",
            int(reglas_neg["dev_con_neto"]) == 0 and int(reglas_neg["ok_descuadre"]) == 0,
            f"dev_con_neto={int(reglas_neg['dev_con_neto'])} | ok_descuadre={int(reglas_neg['ok_descuadre'])}",
            fallos,
        )

        n_rechazos = int(pd.read_sql_query("SELECT COUNT(*) FROM tbl_rechazos_auditoria;", con).iloc[0, 0])
        verificar(
            "Auditoría de limpieza Silver (tbl_rechazos_auditoria)",
            n_rechazos == 2490,
            f"registros rechazados trazables={n_rechazos:,}".replace(",", "."),
            fallos,
        )

        scd_prod = pd.read_sql_query(
            """
            SELECT p.sku, COUNT(DISTINCT p.producto_key) AS versiones,
                   SUM(CASE WHEN d.fecha < p.valido_desde OR (p.valido_hasta IS NOT NULL AND d.fecha >= p.valido_hasta)
                            THEN 1 ELSE 0 END) AS fuera_rango
            FROM fact_ventas f
            JOIN dim_producto p ON f.producto_key = p.producto_key
            JOIN dim_fecha d ON f.fecha_key = d.fecha_key
            WHERE p.sku = 'AU-002'
            GROUP BY p.sku;
            """,
            con,
        ).iloc[0]
        verificar(
            "SCD Tipo 2 en dim_producto (AU-002 Audífonos Bluetooth)",
            int(scd_prod["versiones"]) == 2 and int(scd_prod["fuera_rango"]) == 0,
            f"versiones={int(scd_prod['versiones'])} | ventas fuera de vigencia={int(scd_prod['fuera_rango'])}",
            fallos,
        )

        scd_cli = pd.read_sql_query(
            """
            SELECT COUNT(*) AS clientes_cambiados
            FROM (
                SELECT id_cliente_hash FROM dim_cliente
                GROUP BY id_cliente_hash HAVING COUNT(*) > 1
            );
            """,
            con,
        ).iloc[0, 0]
        verificar(
            "SCD Tipo 2 y seudonimización en dim_cliente (Ley 21.719)",
            int(scd_cli) == 1,
            f"clientes con historial SCD2={int(scd_cli)} | hashes únicos={df['id_cliente_hash'].nunique()}",
            fallos,
        )

        # ------------------------------------------------------------------
        # 4. CONSULTAS DE CONTROL CAPA SEMÁNTICA / NLQ (INCLUYE FILTRO COMBINADO)
        # ------------------------------------------------------------------
        print("\n4. Consultas de control NLQ (capa semántica vs SQL directo)")

        # Prueba A: Región con mayor tasa de devolución en marzo
        res_a, _ = consultar_por_capa_semantica(df, capa, "tasa_devolucion", "region", {"mes": "Marzo"})
        sql_a = pd.read_sql_query(
            f"""
            SELECT region, ROUND(AVG(CASE WHEN estado = 'DEVUELTA' THEN 100.0 ELSE 0.0 END), 2) AS val
            FROM {vista}
            WHERE nombre_mes = 'Marzo'
            GROUP BY region ORDER BY val DESC LIMIT 1;
            """,
            con,
        ).iloc[0]
        verificar(
            "NLQ Prueba 1 (Tasa devolución por región en Marzo)",
            res_a.iloc[0]["Región"] == sql_a["region"] and abs(float(res_a.iloc[0]["Valor"]) - float(sql_a["val"])) <= TOLERANCIA,
            f"Líder={res_a.iloc[0]['Región']} ({res_a.iloc[0]['Formato']}) | SQL={sql_a['region']} ({sql_a['val']:.2f}%)",
            fallos,
        )

        # Prueba B: Filtro combinado (Ventas netas por sucursal en Febrero para canal App)
        res_b, _ = consultar_por_capa_semantica(
            df, capa, "ventas_netas", "sucursal", {"mes": "Febrero", "canal": "App"}
        )
        sql_b = pd.read_sql_query(
            f"""
            SELECT sucursal, ROUND(SUM(monto_neto) / 1000000.0, 2) AS val
            FROM {vista}
            WHERE nombre_mes = 'Febrero' AND canal = 'App'
            GROUP BY sucursal ORDER BY val DESC LIMIT 1;
            """,
            con,
        ).iloc[0]
        verificar(
            "NLQ Prueba 2 (Filtro combinado: Ventas por sucursal · Febrero + App)",
            res_b.iloc[0]["Sucursal"] == sql_b["sucursal"] and abs(float(res_b.iloc[0]["Valor"]) - float(sql_b["val"])) <= 0.1,
            f"Líder={res_b.iloc[0]['Sucursal']} ({res_b.iloc[0]['Formato']}) | SQL={sql_b['sucursal']} (${sql_b['val']:.2f} MM)",
            fallos,
        )

        # Prueba C: Ticket promedio neto por canal
        res_c, _ = consultar_por_capa_semantica(df, capa, "ticket_promedio_neto", "canal", {})
        sql_c = pd.read_sql_query(
            f"""
            SELECT canal, ROUND(SUM(monto_neto) / SUM(CASE WHEN estado = 'OK' THEN 1 ELSE 0 END), 2) AS val
            FROM {vista}
            GROUP BY canal ORDER BY val DESC LIMIT 1;
            """,
            con,
        ).iloc[0]
        verificar(
            "NLQ Prueba 3 (Ticket promedio neto por canal)",
            res_c.iloc[0]["Canal de venta"] == sql_c["canal"] and abs(float(res_c.iloc[0]["Valor"]) - float(sql_c["val"])) <= 1.0,
            f"Líder={res_c.iloc[0]['Canal de venta']} ({res_c.iloc[0]['Formato']}) | SQL={sql_c['canal']} (${sql_c['val']:,.0f})",
            fallos,
        )

        # Prueba D: Rechazo controlado de métrica fuera de alcance (margen_utilidad)
        rechazo_ok = False
        try:
            consultar_por_capa_semantica(df, capa, "margen_utilidad", "categoria", {})
        except ValueError:
            rechazo_ok = True
        verificar(
            "NLQ Prueba 4 (Control anti-alucinación: métrica fuera de alcance)",
            rechazo_ok,
            "Rechazó correctamente 'margen_utilidad' por no existir en capa_semantica.yaml",
            fallos,
        )

    print("\n" + "=" * 72)
    if fallos:
        print(f"RESULTADO FINAL: {len(fallos)} FALLO(S) DETECTADO(S)")
        for f in fallos:
            print("  -", f)
        return 1

    print("RESULTADO FINAL: TODAS LAS VALIDACIONES PASARON (100% CONSISTENTE)")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())