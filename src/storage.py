"""Persistencia del DW: Parquet como fuente de verdad y DuckDB como motor.

El contrato de tipos vive en `schema.py`; aqui se traduce a Arrow para que un
Parquet vacio y uno lleno tengan exactamente el mismo esquema.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

import duckdb
import pandas as pd
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from . import schema
from .config import Rutas, ruta_raiz

LOG = logging.getLogger(__name__)

MAPEO_ARROW: dict[str, pa.DataType] = {
    "VARCHAR": pa.string(),
    "INTEGER": pa.int32(),
    "BIGINT": pa.int64(),
    "DOUBLE": pa.float64(),
    "BOOLEAN": pa.bool_(),
    "DATE": pa.date32(),
    "TIMESTAMP": pa.timestamp("us"),
}


class ErrorEsquema(ValueError):
    """Un DataFrame no respeta el contrato de la tabla."""


def arrow_schema(nombre: str) -> pa.Schema:
    t = schema.tabla(nombre)
    return pa.schema([(c.nombre, MAPEO_ARROW[c.tipo]) for c in t.columnas])


def _es_nulo(valor: Any) -> bool:
    if valor is None:
        return True
    if isinstance(valor, float) and math.isnan(valor):
        return True
    if valor is pd.NaT or valor is pd.NA:
        return True
    return False


def _coercionar(valor: Any, tipo: str, columna: str) -> Any:
    """Convierte tipos Python a lo que Arrow espera, con error contextual."""
    if tipo == "VARCHAR":
        return valor if isinstance(valor, str) else str(valor)
    if tipo in ("INTEGER", "BIGINT"):
        if isinstance(valor, bool):
            return int(valor)
        if isinstance(valor, (int,)):
            return valor
        if isinstance(valor, float):
            if valor != int(valor):
                raise ErrorEsquema(f"{columna}: {valor!r} no es entero")
            return int(valor)
        return int(str(valor).strip())
    if tipo == "DOUBLE":
        return float(valor)
    if tipo == "BOOLEAN":
        if isinstance(valor, str):
            return valor.strip().lower() in ("1", "true", "t", "si", "yes")
        return bool(valor)
    if tipo == "DATE":
        if isinstance(valor, dt.datetime):
            return valor.date()
        if isinstance(valor, dt.date):
            return valor
        return dt.date.fromisoformat(str(valor)[:10])
    if tipo == "TIMESTAMP":
        if isinstance(valor, pd.Timestamp):
            valor = valor.to_pydatetime()
        if isinstance(valor, dt.datetime):
            if valor.tzinfo is not None:
                valor = valor.astimezone(dt.timezone.utc).replace(tzinfo=None)
            return valor
        if isinstance(valor, dt.date):
            return dt.datetime.combine(valor, dt.time())
        if isinstance(valor, (int, float)):
            return dt.datetime.fromtimestamp(valor, tz=dt.timezone.utc).replace(tzinfo=None)
        return dt.datetime.fromisoformat(str(valor))
    raise ErrorEsquema(f"Tipo Arrow no mapeado: {tipo}")


def tabla_arrow(datos: pd.DataFrame | Mapping[str, Any], nombre: str) -> pa.Table:
    """Construye una tabla Arrow con el esquema exacto de `nombre`."""
    t = schema.tabla(nombre)
    if isinstance(datos, pd.DataFrame):
        filas = len(datos)
        columnas_presentes = set(datos.columns)
    else:
        columnas = list(datos)
        filas = len(datos[columnas[0]]) if columnas else 0
        columnas_presentes = set(columnas)
        datos = pd.DataFrame(datos)

    faltantes = set(t.columnas_obligatorias) - columnas_presentes
    if faltantes and filas > 0:
        raise ErrorEsquema(f"{nombre}: faltan columnas obligatorias {sorted(faltantes)}")

    arrays: list[pa.Array] = []
    for col in t.columnas:
        tipo_arrow = MAPEO_ARROW[col.tipo]
        if col.nombre not in columnas_presentes:
            arrays.append(pa.nulls(filas, tipo_arrow))
            continue
        serie = datos[col.nombre]
        if isinstance(serie, pd.Series):
            valores = serie.tolist()
        else:
            valores = list(serie)
        limpios = [
            None if _es_nulo(v) else _coercionar(v, col.tipo, f"{nombre}.{col.nombre}")
            for v in valores
        ]
        try:
            arrays.append(pa.array(limpios, type=tipo_arrow))
        except (pa.ArrowInvalid, pa.ArrowTypeError) as exc:
            raise ErrorEsquema(f"{nombre}.{col.nombre}: {exc}") from exc

    return pa.Table.from_arrays(arrays, schema=arrow_schema(nombre))


def _sql_nulo(tipo: str) -> str:
    return f"CAST(NULL AS {tipo})"


class AlmacenDW:
    """Acceso a las 12 tablas Parquet y a la base DuckDB que las consulta."""

    def __init__(self, raiz: str | Path | None = None, crear: bool = False) -> None:
        self.rutas = Rutas(ruta_raiz(raiz))
        if crear:
            self.rutas.crear()

    # -- archivos ---------------------------------------------------------
    def existe(self, nombre: str) -> bool:
        return self.rutas.archivo_parquet(nombre).exists()

    def escribir(self, nombre: str, datos: pd.DataFrame) -> Path:
        tabla = tabla_arrow(datos, nombre)
        destino = self.rutas.archivo_parquet(nombre)
        destino.parent.mkdir(parents=True, exist_ok=True)
        fd, temporal = tempfile.mkstemp(prefix=f".{nombre}-", suffix=".parquet", dir=str(destino.parent))
        os.close(fd)
        try:
            pq.write_table(tabla, temporal, compression="zstd")
            os.replace(temporal, destino)
        finally:
            if os.path.exists(temporal):
                os.unlink(temporal)
        LOG.debug("Escrito %s (%s filas)", destino, tabla.num_rows)
        return destino

    def escribir_todo(self, datos: Mapping[str, pd.DataFrame]) -> dict[str, int]:
        conteos: dict[str, int] = {}
        for nombre in schema.ORDEN_CARGA:
            if nombre not in datos:
                continue
            self.escribir(nombre, datos[nombre])
            conteos[nombre] = len(datos[nombre])
        return conteos

    def inicializar_tablas(self) -> dict[str, Path]:
        """Crea las 12 tablas vacias, con esquema, si aun no existen."""
        creadas: dict[str, Path] = {}
        for nombre in schema.ORDEN_CARGA:
            if self.existe(nombre):
                continue
            creadas[nombre] = self.escribir(nombre, pd.DataFrame())
        return creadas

    def leer(self, nombre: str) -> pl.DataFrame:
        ruta = self.rutas.archivo_parquet(nombre)
        if not ruta.exists():
            raise FileNotFoundError(f"No existe la tabla {nombre} en {ruta}")
        return pl.read_parquet(ruta)

    # -- DuckDB -----------------------------------------------------------
    def conectar(self) -> duckdb.DuckDBPyConnection:
        self.rutas.duckdb.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(str(self.rutas.base_duckdb))
        con.execute("PRAGMA threads=4")
        self.refrescar_vistas(con)
        self.asegurar_registro(con)
        return con

    def _vista_sql(self, nombre: str) -> str:
        ruta = self.rutas.archivo_parquet(nombre).as_posix().replace("'", "''")
        if self.existe(nombre):
            return (
                f"CREATE OR REPLACE VIEW v_{nombre} AS "
                f"SELECT * FROM read_parquet('{ruta}', union_by_name = true)"
            )
        t = schema.tabla(nombre)
        columnas = ", ".join(f"{_sql_nulo(c.tipo)} AS \"{c.nombre}\"" for c in t.columnas)
        return f"CREATE OR REPLACE VIEW v_{nombre} AS SELECT {columnas} WHERE 1 = 0"

    def refrescar_vistas(self, con: duckdb.DuckDBPyConnection) -> None:
        for nombre in schema.ORDEN_CARGA:
            con.execute(self._vista_sql(nombre))

    def asegurar_registro(self, con: duckdb.DuckDBPyConnection) -> None:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS dw_registro (
                tabla VARCHAR PRIMARY KEY,
                capa VARCHAR,
                filas BIGINT,
                columnas INTEGER,
                ruta_parquet VARCHAR,
                actualizado_en TIMESTAMP
            )
            """
        )

    def registrar_metadatos(self, con: duckdb.DuckDBPyConnection) -> None:
        self.asegurar_registro(con)
        ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        for nombre, t in schema.TABLAS.items():
            filas = self.contar(con, nombre)
            ruta = self.rutas.archivo_parquet(nombre).as_posix()
            con.execute("DELETE FROM dw_registro WHERE tabla = ?", [nombre])
            con.execute(
                "INSERT INTO dw_registro VALUES (?, ?, ?, ?, ?, ?)",
                [nombre, t.capa, filas, len(t.columnas), ruta, ahora],
            )

    def contar(self, con: duckdb.DuckDBPyConnection, nombre: str) -> int:
        return int(con.execute(f"SELECT count(*) FROM v_{nombre}").fetchone()[0])

    def referencia(self, nombre: str) -> str:
        return f"v_{nombre}"

    def cerrar(self, con: duckdb.DuckDBPyConnection) -> None:
        con.close()
