"""Reglas de negocio que no admiten excepcion.

Tres invariantes viven aqui y solo aqui:

1. `partido_id` se deriva siempre de la hora UTC, nunca de la fecha local.
2. `mercado_cuotas.linea` jamas es NULL: los mercados sin linea usan -999.0.
3. Corte FBref: desde 2026-01-01 las metricas avanzadas historicas se anulan
   y el partido queda etiquetado como BASIC_ONLY.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta, timezone

import pandas as pd

FECHA_CORTE_FBREF = date(2026, 1, 1)
LINEA_SIN_VALOR = -999.0

# Nombres canonicos que exige la regla de corte.
METRICAS_AVANZADAS = ("xg", "npxg", "xa", "sca", "gca", "gk_psxg")

# En `partidos` la metrica existe por equipo, con sufijo _local / _visitante.
METRICAS_POR_TABLA: dict[str, tuple[str, ...]] = {
    "partidos": tuple(
        f"{metrica}_{lado}" for metrica in METRICAS_AVANZADAS for lado in ("local", "visitante")
    ),
    "jugador_partidos": METRICAS_AVANZADAS,
}

# Mercados sin linea cotizada; el centinela mantiene la PK compuesta sin NULL.
MERCADOS_SIN_LINEA = ("1X2", "BTTS", "DC")

HORA_ESTIMADA_UTC = time(12, 0)

try:  # En Colab y Linux existe tzdata; en Windows puede faltar.
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        _TZ_LONDRES: ZoneInfo | None = ZoneInfo("Europe/London")
    except (ZoneInfoNotFoundError, KeyError):
        _TZ_LONDRES = None
except ImportError:  # pragma: no cover - solo en Python sin zoneinfo
    _TZ_LONDRES = None


class ReglaViolada(ValueError):
    """Se lanza cuando un dato no puede cumplir el contrato del DW."""


def _ultimo_domingo(anio: int, mes: int) -> date:
    ultimo = date(anio, mes, calendar.monthrange(anio, mes)[1])
    return ultimo - timedelta(days=(ultimo.weekday() + 1) % 7)


def _en_horario_de_verano(dt_local: datetime) -> bool:
    """Regla britanica: ultimo domingo de marzo 01:00 UTC al de octubre."""
    inicio = datetime.combine(_ultimo_domingo(dt_local.year, 3), time(1, 0))
    fin = datetime.combine(_ultimo_domingo(dt_local.year, 10), time(1, 0))
    return inicio <= dt_local < fin


def londres_a_utc(dt_local: datetime) -> datetime:
    """Convierte una hora local britanica a UTC naive (la representacion del DW)."""
    if dt_local.tzinfo is not None:
        dt_local = dt_local.astimezone(_TZ_LONDRES).replace(tzinfo=None) if _TZ_LONDRES else dt_local.replace(tzinfo=None)
    if _TZ_LONDRES is not None:
        return dt_local.replace(tzinfo=_TZ_LONDRES).astimezone(timezone.utc).replace(tzinfo=None)
    return dt_local - (timedelta(hours=1) if _en_horario_de_verano(dt_local) else timedelta())


def a_utc(dt: datetime) -> datetime:
    """Normaliza a UTC naive; una hora sin zona se interpreta como UTC."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def construir_match_id(kickoff_utc: datetime, local_team_id: str, visitante_team_id: str) -> str:
    """`YYYYMMDD_home_team_id_away_team_id` sobre la fecha UTC estricta."""
    if not kickoff_utc:
        raise ReglaViolada("Sin hora UTC no hay partido_id")
    if not local_team_id or not visitante_team_id:
        raise ReglaViolada("Faltan IDs canonicos de equipo")
    if local_team_id == visitante_team_id:
        raise ReglaViolada("Un partido no puede enfrentar a un equipo consigo mismo")
    return f"{a_utc(kickoff_utc):%Y%m%d}_{local_team_id}_{visitante_team_id}"


def resolver_kickoff_utc(
    fecha_local: date,
    hora_local: time | None = None,
    kickoff_fuente_utc: datetime | None = None,
) -> tuple[datetime, bool]:
    """Devuelve (hora UTC, hora_estimada).

    Prioridad: hora exacta de la fuente de metricas, hora local britanica de la
    fuente de cuotas, y por ultimo el mediodia UTC de la fecha local. El tercer
    caso se marca como estimado y nunca inventa una hora de juego.
    """
    if kickoff_fuente_utc is not None:
        return a_utc(kickoff_fuente_utc), False
    if hora_local is not None:
        return londres_a_utc(datetime.combine(fecha_local, hora_local)), False
    return datetime.combine(fecha_local, HORA_ESTIMADA_UTC), True


def linea_para_mercado(mercado: str, linea: float | None = None) -> float:
    """Centinela -999.0 para mercados sin linea; error si falta una linea real."""
    clave = (mercado or "").strip().upper()
    if not clave:
        raise ReglaViolada("Mercado vacio en mercado_cuotas")
    if clave in MERCADOS_SIN_LINEA:
        return LINEA_SIN_VALOR
    if linea is None or pd.isna(linea):
        raise ReglaViolada(f"El mercado {clave} exige linea explicita")
    return float(linea)


def probabilidad_implicita(cuota: float | None) -> float | None:
    """1/cuota. Devuelve None si la cuota no es utilizable."""
    if cuota is None or pd.isna(cuota):
        return None
    cuota = float(cuota)
    if cuota <= 1.0:
        return None
    return 1.0 / cuota


def margen_mercado(cuotas: list[float]) -> float | None:
    """Overround: suma de probabilidades implicitas menos uno."""
    probabilidades = [probabilidad_implicita(c) for c in cuotas]
    if not probabilidades or any(p is None for p in probabilidades):
        return None
    return float(sum(probabilidades) - 1.0)


def aplicar_regla_corte_fbref(
    partidos: pd.DataFrame,
    jugador_partidos: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """Anula metricas avanzadas de FBREF_HIST desde el corte y marca BASIC_ONLY.

    Es idempotente: correrla dos veces produce el mismo resultado.
    """
    partidos = partidos.copy()
    if "fecha" not in partidos.columns or "fuente_metricas" not in partidos.columns:
        raise ReglaViolada("partidos necesita fecha y fuente_metricas para el corte FBref")

    fecha = pd.to_datetime(partidos["fecha"]).dt.date
    fuente = partidos["fuente_metricas"].astype("string").str.upper()
    afectados = (fuente == "FBREF_HIST") & (fecha >= FECHA_CORTE_FBREF)

    columnas = [c for c in METRICAS_POR_TABLA["partidos"] if c in partidos.columns]
    if columnas:
        partidos.loc[afectados, columnas] = None
    if "estado_metricas" in partidos.columns:
        partidos.loc[afectados, "estado_metricas"] = "BASIC_ONLY"

    if jugador_partidos is None:
        return partidos, None

    jugador_partidos = jugador_partidos.copy()
    if "fuente_metricas" not in jugador_partidos.columns:
        return partidos, jugador_partidos

    ids_afectados = set(partidos.loc[afectados, "partido_id"]) if "partido_id" in partidos.columns else set()
    fuente_jugador = jugador_partidos["fuente_metricas"].astype("string").str.upper()
    mascara = (fuente_jugador == "FBREF_HIST") & jugador_partidos["partido_id"].isin(ids_afectados)
    columnas_jugador = [c for c in METRICAS_POR_TABLA["jugador_partidos"] if c in jugador_partidos.columns]
    if columnas_jugador:
        jugador_partidos.loc[mascara, columnas_jugador] = None
    return partidos, jugador_partidos
