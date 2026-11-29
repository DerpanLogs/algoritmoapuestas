"""Auditoria final del DW: filas, columnas y porcentaje de NULL por tabla.

Se apoya en DuckDB para no traer los Parquet a memoria: una sola consulta por
tabla calcula los nulos de todas sus columnas.

Uso:
    python -m src.audit --raiz ./data
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from pathlib import Path

import duckdb
import pandas as pd

from . import schema
from .config import configurar_logging
from .storage import AlmacenDW

LOG = logging.getLogger(__name__)


def _nulos_por_columna(con: duckdb.DuckDBPyConnection, nombre: str) -> pd.DataFrame:
    t = schema.tabla(nombre)
    partes = [
        f"SELECT '{col.nombre}' AS columna, "
        f"count(*) FILTER (WHERE \"{col.nombre}\" IS NULL) AS nulos, "
        f"count(\"{col.nombre}\") AS no_nulos "
        f"FROM v_{nombre}"
        for col in t.columnas
    ]
    return con.execute(" UNION ALL ".join(partes)).df()


def auditar(almacen: AlmacenDW | None = None, raiz: str | Path | None = None) -> pd.DataFrame:
    """DataFrame con una fila por tabla y el detalle de nulos agregado."""
    almacen = almacen or AlmacenDW(raiz, crear=False)
    con = almacen.conectar()
    try:
        filas = []
        detalles = []
        for nombre, t in schema.TABLAS.items():
            total = int(con.execute(f"SELECT count(*) FROM v_{nombre}").fetchone()[0])
            nulos = _nulos_por_columna(con, nombre)
            detalles.append(nulos.assign(tabla=nombre))
            total_nulos = int(nulos["nulos"].sum())
            celdas = total * len(t.columnas)

            if total:
                con_nulos = nulos[nulos["nulos"] > 0].sort_values("nulos", ascending=False)
                resumen_nulos = ", ".join(
                    f"{columna} ({100.0 * valor / total:.0f}%)"
                    for columna, valor in zip(con_nulos["columna"], con_nulos["nulos"])
                )
            else:
                resumen_nulos = ""

            ruta = almacen.rutas.archivo_parquet(nombre)
            filas.append(
                {
                    "tabla": nombre,
                    "capa": t.capa,
                    "filas": total,
                    "columnas": len(t.columnas),
                    "nulos": total_nulos,
                    "pct_nulos": round(100.0 * total_nulos / celdas, 2) if celdas else 0.0,
                    "columnas_con_nulos": resumen_nulos,
                    "bytes_parquet": ruta.stat().st_size if ruta.exists() else 0,
                }
            )

        auditoria = pd.DataFrame(filas)
        detalle = pd.concat(detalles, ignore_index=True)
        indice_mas_nula = detalle.groupby("tabla")["nulos"].idxmax()
        mas_nula = detalle.loc[indice_mas_nula, ["tabla", "columna"]].rename(
            columns={"columna": "columna_mas_nula"}
        )
        return auditoria.merge(mas_nula, on="tabla", how="left")
    finally:
        con.close()


def imprimir_auditoria(auditoria: pd.DataFrame, detalle_columnas: bool = True) -> None:
    total_filas = int(auditoria["filas"].sum())
    print("\nAuditoria del Data Warehouse")
    print(f"Tablas: {len(auditoria)} | Filas totales: {total_filas:,}")
    print(
        f"Espacio en Parquet: {auditoria['bytes_parquet'].sum() / 1024:.1f} KB\n"
    )
    vista = auditoria[
        ["tabla", "capa", "filas", "columnas", "pct_nulos", "columnas_con_nulos"]
    ].copy()
    vista["pct_nulos"] = vista["pct_nulos"].map(lambda v: f"{v:.2f}%")
    print(vista.to_string(index=False))

    if not detalle_columnas:
        return
    print("\nColumnas con NULL (por tabla):")
    for fila in auditoria.itertuples():
        if not fila.columnas_con_nulos:
            print(f"  {fila.tabla:<26} sin NULL")
        else:
            print(f"  {fila.tabla:<26} {fila.columnas_con_nulos}")


def exportar(auditoria: pd.DataFrame, almacen: AlmacenDW) -> tuple[Path, Path]:
    marca = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    carpeta = almacen.rutas.logs
    carpeta.mkdir(parents=True, exist_ok=True)
    csv = carpeta / f"auditoria_{marca}.csv"
    json_ = carpeta / f"auditoria_{marca}.json"
    auditoria.to_csv(csv, index=False, encoding="utf-8")
    json_.write_text(
        json.dumps(json.loads(auditoria.to_json(orient="records")), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return csv, json_


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Auditoria de filas y NULL del DW")
    parser.add_argument("--raiz", default=None)
    parser.add_argument("--sin-detalle", action="store_true")
    parser.add_argument("--log", default="WARNING")
    args = parser.parse_args(argv)

    configurar_logging(args.log)
    almacen = AlmacenDW(args.raiz, crear=False)
    auditoria = auditar(almacen)
    imprimir_auditoria(auditoria, detalle_columnas=not args.sin_detalle)
    csv, _ = exportar(auditoria, almacen)
    print(f"\nAuditoria exportada a {csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
