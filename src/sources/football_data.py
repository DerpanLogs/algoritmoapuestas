"""Fuente de resultados y cuotas: football-data.co.uk.

El CSV es la base del piloto porque trae resultado, arbitro, estadisticas de
tiro y cuotas de varias casas en una sola descarga. La hora es local britanica;
la conversion a UTC la resuelve `rules.resolver_kickoff_utc`.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

import pandas as pd

from .. import rules
from ..config import (
    AGENTE_USUARIO,
    DIVISION_FOOTBALL_DATA,
    REINTENTOS,
    TIMEOUT_SEGUNDOS,
    Rutas,
)

LOG = logging.getLogger(__name__)

URL_PLANTILLA = "https://www.football-data.co.uk/mmz4281/{codigo}/{division}.csv"

MAPA_COLUMNAS = {
    "Date": "fecha",
    "Time": "hora",
    "HomeTeam": "local",
    "AwayTeam": "visitante",
    "FTHG": "goles_local",
    "FTAG": "goles_visitante",
    "FTR": "resultado",
    "Referee": "arbitro",
    "HS": "tiros_local",
    "AS": "tiros_visitante",
    "HST": "tiros_a_puerta_local",
    "AST": "tiros_a_puerta_visitante",
    "HC": "corners_local",
    "AC": "corners_visitante",
    "HY": "amarillas_local",
    "AY": "amarillas_visitante",
    "HR": "rojas_local",
    "AR": "rojas_visitante",
}

# (prefijo de columnas, nombre de casa)
CASAS_1X2: tuple[tuple[str, str], ...] = (
    ("B365", "bet365"),
    ("BW", "bet_and_win"),
    ("IW", "interwetten"),
    ("PS", "pinnacle"),
    ("WH", "william_hill"),
    ("VC", "vc_bet"),
    ("Max", "max_mercado"),
    ("Avg", "promedio_mercado"),
)

# (prefijo apertura, nombre de casa, prefijo cierre)
CASAS_OU: tuple[tuple[str, str, str], ...] = (
    ("B365", "bet365", "B365C"),
    ("P", "pinnacle", "PC"),
    ("Max", "max_mercado", "MaxC"),
    ("Avg", "promedio_mercado", "AvgC"),
)

LINEA_OU = 2.5

# (columnas local/visitante, nombre de casa)
CASAS_AH: tuple[tuple[str, str, str], ...] = (
    ("B365AHH", "B365AHA", "bet365"),
    ("PAHH", "PAHA", "pinnacle"),
    ("MaxAHH", "MaxAHA", "max_mercado"),
    ("AvgAHH", "AvgAHA", "promedio_mercado"),
)

CASAS_AH_CIERRE: tuple[tuple[str, str, str], ...] = (
    ("B365CAHH", "B365CAHA", "bet365"),
    ("PCAHH", "PCAHA", "pinnacle"),
    ("MaxCAHH", "MaxCAHA", "max_mercado"),
    ("AvgCAHH", "AvgCAHA", "promedio_mercado"),
)


class ErrorFuente(RuntimeError):
    """La fuente no respondio o entrego datos inutilizables."""


def codigo_temporada(temporada: str) -> str:
    """'2019-2020' -> '1920'; admite tambien '2019/2020' o '2019'."""
    inicio = temporada.replace("/", "-").split("-")[0].strip()
    try:
        anio = int(inicio)
    except ValueError as exc:
        raise ValueError(f"Temporada no interpretable: {temporada!r}") from exc
    return f"{anio % 100:02d}{(anio + 1) % 100:02d}"


def ruta_cache(rutas: Rutas, temporada: str, division: str = DIVISION_FOOTBALL_DATA) -> Path:
    return rutas.raw / "football_data" / codigo_temporada(temporada) / f"{division}.csv"


def _descargar(url: str, destino: Path) -> bytes:
    import requests

    ultimo_error: Exception | None = None
    for intento in range(1, REINTENTOS + 1):
        try:
            respuesta = requests.get(
                url,
                timeout=TIMEOUT_SEGUNDOS,
                headers={"User-Agent": AGENTE_USUARIO, "Accept": "text/csv,*/*"},
            )
            respuesta.raise_for_status()
            if len(respuesta.content) < 500:
                raise ErrorFuente(f"Respuesta sospechosamente corta ({len(respuesta.content)} bytes)")
            destino.parent.mkdir(parents=True, exist_ok=True)
            temporal = destino.with_suffix(destino.suffix + ".tmp")
            temporal.write_bytes(respuesta.content)
            temporal.replace(destino)
            return respuesta.content
        except Exception as exc:  # red, HTTP o validacion
            ultimo_error = exc
            LOG.warning("Descarga fallida (%s/%s) %s: %s", intento, REINTENTOS, url, exc)
            time.sleep(min(2 ** intento, 8))
    raise ErrorFuente(f"No se pudo descargar {url}: {ultimo_error}")


def descargar_temporada(
    temporada: str,
    rutas: Rutas,
    division: str = DIVISION_FOOTBALL_DATA,
    permitir_descarga: bool = True,
    forzar: bool = False,
) -> Path:
    """Descarga (o reutiliza) el CSV de la temporada y deja una ficha de origen."""
    destino = ruta_cache(rutas, temporada, division)
    if destino.exists() and not forzar:
        LOG.info("football-data: cache %s (%s bytes)", destino, destino.stat().st_size)
        return destino

    if not permitir_descarga:
        raise ErrorFuente(f"Sin cache en {destino} y la descarga esta deshabilitada")

    url = URL_PLANTILLA.format(codigo=codigo_temporada(temporada), division=division)
    LOG.info("football-data: descargando %s", url)
    contenido = _descargar(url, destino)
    meta = {
        "url": url,
        "temporada": temporada,
        "division": division,
        "descargado_en_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "bytes": len(contenido),
        "sha256": hashlib.sha256(contenido).hexdigest(),
    }
    destino.with_suffix(".meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return destino


def leer_partidos(ruta: Path) -> pd.DataFrame:
    """Normaliza el CSV crudo a columnas del DW, sin perder las cuotas."""
    if not Path(ruta).exists():
        raise ErrorFuente(f"No existe el CSV {ruta}")
    crudo = pd.read_csv(ruta, encoding="latin-1", dtype=str, keep_default_na=False)
    if crudo.empty:
        raise ErrorFuente(f"El CSV {ruta} no tiene filas")

    datos = crudo.rename(columns=MAPA_COLUMNAS)
    requeridas = ("fecha", "local", "visitante")
    faltantes = [c for c in requeridas if c not in datos.columns]
    if faltantes:
        raise ErrorFuente(f"Columnas ausentes en {ruta}: {faltantes}")

    datos["fecha"] = pd.to_datetime(datos["fecha"].str.strip(), dayfirst=True, errors="coerce").dt.date
    datos["hora"] = (
        datos["hora"].map(_parsear_hora) if "hora" in datos.columns else pd.Series([None] * len(datos))
    )

    for columna in ("goles_local", "goles_visitante", "tiros_local", "tiros_visitante"):
        if columna in datos.columns:
            datos[columna] = pd.to_numeric(datos[columna], errors="coerce").astype("Int64")
    for columna in (
        "amarillas_local",
        "amarillas_visitante",
        "rojas_local",
        "rojas_visitante",
        "corners_local",
        "corners_visitante",
        "tiros_a_puerta_local",
        "tiros_a_puerta_visitante",
    ):
        if columna in datos.columns:
            datos[columna] = pd.to_numeric(datos[columna], errors="coerce").astype("Int64")

    for columna in datos.columns:
        if columna not in MAPA_COLUMNAS.values() and columna != "Div":
            datos[columna] = pd.to_numeric(datos[columna], errors="coerce")

    datos["local"] = datos["local"].str.strip()
    datos["visitante"] = datos["visitante"].str.strip()
    datos["arbitro"] = datos.get("arbitro", pd.Series([""] * len(datos))).fillna("").str.strip()
    datos.loc[datos["arbitro"] == "", "arbitro"] = None
    datos = datos.dropna(subset=["fecha"])
    LOG.info("football-data: %s partidos parseados de %s", len(datos), ruta.name)
    return datos


def _parsear_hora(valor: Any) -> dt.time | None:
    texto = str(valor or "").strip()
    if not texto or texto.lower() in ("nan", "none"):
        return None
    partes = texto.split(":")
    try:
        return dt.time(int(partes[0]), int(partes[1]) if len(partes) > 1 else 0)
    except (ValueError, IndexError):
        return None


def _cuota(valor: Any) -> float | None:
    if valor is None or pd.isna(valor):
        return None
    numero = float(valor)
    return numero if numero > 1.0 else None


def _fila(
    partido_id: str,
    casa: str,
    mercado: str,
    seleccion: str,
    linea: float,
    cuota: float | None,
    cuota_apertura: float | None,
    cuota_cierre: float | None,
    timestamp: dt.datetime,
) -> dict[str, Any]:
    return {
        "partido_id": partido_id,
        "casa_apuestas": casa,
        "mercado": mercado,
        "seleccion": seleccion,
        "linea": linea,
        "cuota": cuota,
        "cuota_apertura": cuota_apertura,
        "cuota_cierre": cuota_cierre,
        "probabilidad_implicita": rules.probabilidad_implicita(cuota),
        "margen": None,
        "timestamp_captura": timestamp,
        "fuente": "FOOTBALL_DATA",
    }


def construir_mercado_cuotas(
    partidos: pd.DataFrame,
    timestamp_captura: dt.datetime | None = None,
) -> pd.DataFrame:
    """Convierte las columnas anchas de cuotas en filas de `mercado_cuotas`.

    - 1X2 y OU llevan apertura y cierre en la misma fila.
    - AH se emite dos veces cuando la linea se mueve: una por linea, porque
      emparejar cuotas de cierre con el handicap de apertura seria un error.
    """
    if "partido_id" not in partidos.columns:
        raise ValueError("Se necesita partido_id para construir el mercado")
    timestamp = timestamp_captura or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)

    registros: list[dict[str, Any]] = []
    for fila in partidos.to_dict("records"):
        partido_id = fila.get("partido_id")
        if not isinstance(partido_id, str) or not partido_id:
            continue

        for prefijo, casa in CASAS_1X2:
            apertura = [
                _cuota(fila.get(f"{prefijo}H")),
                _cuota(fila.get(f"{prefijo}D")),
                _cuota(fila.get(f"{prefijo}A")),
            ]
            cierre = [
                _cuota(fila.get(f"{prefijo}CH")),
                _cuota(fila.get(f"{prefijo}CD")),
                _cuota(fila.get(f"{prefijo}CA")),
            ]
            selecciones = ("LOCAL", "EMPATE", "VISITANTE")
            for indice, seleccion in enumerate(selecciones):
                cuota = apertura[indice] or cierre[indice]
                if cuota is None:
                    continue
                registros.append(
                    _fila(
                        partido_id,
                        casa,
                        "1X2",
                        seleccion,
                        rules.LINEA_SIN_VALOR,
                        cuota,
                        apertura[indice],
                        cierre[indice],
                        timestamp,
                    )
                )

        for prefijo, casa, prefijo_cierre in CASAS_OU:
            apertura = [
                _cuota(fila.get(f"{prefijo}>2.5")),
                _cuota(fila.get(f"{prefijo}<2.5")),
            ]
            cierre = [
                _cuota(fila.get(f"{prefijo_cierre}>2.5")),
                _cuota(fila.get(f"{prefijo_cierre}<2.5")),
            ]
            for indice, seleccion in enumerate(("OVER", "UNDER")):
                cuota = apertura[indice] or cierre[indice]
                if cuota is None:
                    continue
                registros.append(
                    _fila(
                        partido_id,
                        casa,
                        "OU",
                        seleccion,
                        LINEA_OU,
                        cuota,
                        apertura[indice],
                        cierre[indice],
                        timestamp,
                    )
                )

        linea_apertura = fila.get("AHh")
        linea_cierre = fila.get("AHCh")
        hay_apertura = linea_apertura is not None and pd.notna(linea_apertura)
        hay_cierre = linea_cierre is not None and pd.notna(linea_cierre)
        misma_linea = (
            hay_apertura
            and hay_cierre
            and abs(float(linea_apertura) - float(linea_cierre)) < 1e-9
        )

        cierre_por_casa: dict[str, tuple[float | None, float | None]] = {}
        if hay_cierre:
            for col_local, col_visitante, casa in CASAS_AH_CIERRE:
                cierre_por_casa[casa] = (
                    _cuota(fila.get(col_local)),
                    _cuota(fila.get(col_visitante)),
                )

        if hay_apertura:
            linea = rules.linea_para_mercado("AH", float(linea_apertura))
            for col_local, col_visitante, casa in CASAS_AH:
                local = _cuota(fila.get(col_local))
                visitante = _cuota(fila.get(col_visitante))
                if local is None and visitante is None:
                    continue
                cierre_local, cierre_visitante = (
                    cierre_por_casa.get(casa, (None, None)) if misma_linea else (None, None)
                )
                for seleccion, cuota, cuota_cierre in (
                    ("LOCAL", local, cierre_local),
                    ("VISITANTE", visitante, cierre_visitante),
                ):
                    if cuota is None:
                        continue
                    registros.append(
                        _fila(
                            partido_id,
                            casa,
                            "AH",
                            seleccion,
                            linea,
                            cuota,
                            cuota,
                            cuota_cierre,
                            timestamp,
                        )
                    )

        if hay_cierre and not misma_linea:
            linea = rules.linea_para_mercado("AH", float(linea_cierre))
            for col_local, col_visitante, casa in CASAS_AH_CIERRE:
                local = _cuota(fila.get(col_local))
                visitante = _cuota(fila.get(col_visitante))
                if local is None and visitante is None:
                    continue
                for seleccion, cuota in (("LOCAL", local), ("VISITANTE", visitante)):
                    if cuota is None:
                        continue
                    registros.append(
                        _fila(partido_id, casa, "AH", seleccion, linea, cuota, None, cuota, timestamp)
                    )

    mercado = pd.DataFrame(registros)
    if mercado.empty:
        raise ErrorFuente("No se pudo construir ninguna cuota; revisa las columnas del CSV")

    clave = ["partido_id", "casa_apuestas", "mercado", "seleccion", "linea"]
    duplicadas = mercado[mercado.duplicated(subset=clave, keep=False)]
    if not duplicadas.empty:
        muestra = duplicadas[clave].head(3).to_dict("records")
        raise ErrorFuente(f"Cuotas duplicadas en la PK, revisa la conversion: {muestra}")

    margenes = mercado.groupby(["partido_id", "casa_apuestas", "mercado", "linea"], dropna=False)[
        "probabilidad_implicita"
    ].transform("sum")
    mercado["margen"] = (margenes - 1.0).round(6)
    LOG.info(
        "football-data: %s filas de cuotas en %s partidos",
        len(mercado),
        mercado["partido_id"].nunique(),
    )
    return mercado
