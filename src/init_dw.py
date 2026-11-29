"""Inicializacion del Data Warehouse v2.0.

Crea el arbol de carpetas, las 12 tablas Parquet con su esquema ya tipado, la
base DuckDB con una vista por tabla y el registro de metadatos.

Uso:
    python -m src.init_dw
    python -m src.init_dw --raiz /content/drive/MyDrive/futbol_dw
    python -m src.init_dw --forzar   # recrea tablas vacias (destructivo)
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd

from . import schema
from .config import Rutas, configurar_logging, en_colab, ruta_raiz
from .storage import AlmacenDW

LOG = logging.getLogger(__name__)


def inicializar(raiz: str | Path | None = None, forzar: bool = False) -> dict[str, object]:
    """Prepara el DW completo y devuelve un resumen serializable."""
    almacen = AlmacenDW(raiz, crear=True)
    rutas: Rutas = almacen.rutas

    if forzar:
        LOG.warning("--forzar activo: se reescriben las 12 tablas vacias en %s", rutas.raiz)
        for nombre in schema.ORDEN_CARGA:
            almacen.escribir(nombre, pd.DataFrame())
        creadas = {n: rutas.archivo_parquet(n) for n in schema.ORDEN_CARGA}
    else:
        creadas = almacen.inicializar_tablas()

    con = almacen.conectar()
    try:
        almacen.registrar_metadatos(con)
        conteos = {nombre: almacen.contar(con, nombre) for nombre in schema.ORDEN_CARGA}
        registro = con.execute(
            "SELECT tabla, capa, filas, columnas, actualizado_en FROM dw_registro ORDER BY capa, tabla"
        ).df()
    finally:
        con.close()

    manifiesto = {
        "version": "2.0",
        "raiz": str(rutas.raiz),
        "entorno": "colab" if en_colab() else "local",
        "tablas": schema.resumen_esquema(),
        "creadas": sorted(creadas),
        "conteos": conteos,
        "duckdb": str(rutas.base_duckdb),
    }
    destino = rutas.logs / "esquema_dw.json"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(manifiesto, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "almacen": almacen,
        "rutas": rutas,
        "creadas": creadas,
        "conteos": conteos,
        "registro": registro,
        "manifiesto": destino,
    }


def imprimir_resumen(resultado: dict[str, object]) -> None:
    rutas: Rutas = resultado["rutas"]  # type: ignore[assignment]
    conteos: dict[str, int] = resultado["conteos"]  # type: ignore[assignment]
    creadas: dict[str, Path] = resultado["creadas"]  # type: ignore[assignment]

    print(f"\nData Warehouse v2.0 en {rutas.raiz}")
    print(f"Parquet: {rutas.parquet}")
    print(f"DuckDB : {rutas.base_duckdb}")
    print(f"Tablas creadas en esta corrida: {len(creadas)}\n")

    filas = []
    for nombre, t in schema.TABLAS.items():
        filas.append(
            {
                "tabla": nombre,
                "capa": t.capa,
                "cols": len(t.columnas),
                "filas": conteos.get(nombre, 0),
                "pk": " + ".join(t.pk),
                "fk": ", ".join(f"{c}->{d}" for c, d in t.fks),
            }
        )
    print(pd.DataFrame(filas).to_string(index=False))
    print(f"\nManifiesto: {resultado['manifiesto']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inicializa el DW v2.0 en Parquet + DuckDB")
    parser.add_argument("--raiz", default=None, help="Ruta del DW (por defecto autodetecta)")
    parser.add_argument(
        "--forzar",
        action="store_true",
        help="Reescribe las 12 tablas vacias, borrando su contenido actual",
    )
    parser.add_argument("--log", default="INFO")
    args = parser.parse_args(argv)

    configurar_logging(args.log)
    resultado = inicializar(args.raiz, forzar=args.forzar)
    imprimir_resumen(resultado)
    return 0


if __name__ == "__main__":
    sys.exit(main())
