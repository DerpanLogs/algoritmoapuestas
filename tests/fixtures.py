"""Fixtures compartidas: un DW minimo pero completo, listo para validar."""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd

from src import schema

AHORA = datetime(2020, 8, 1, 12, 0)
PARTIDO_ID = "20190809_TM_AAAAAAAA_TM_BBBBBBBB"
LOCAL = "TM_AAAAAAAA"
VISITANTE = "TM_BBBBBBBB"
ESTADIO = "STD_11111111"
ARBITRO = "REF_11111111"
JUGADOR = "PLY_11111111"
ENTRENADOR = "MGR_11111111"


def dataset_minimo() -> dict[str, pd.DataFrame]:
    return {
        "estadios": pd.DataFrame(
            [
                {
                    "estadio_id": ESTADIO,
                    "nombre": "Stadium Test",
                    "nombre_normalizado": "stadium test",
                    "ciudad": "Test",
                    "pais": "Inglaterra",
                    "capacidad": 40000,
                    "fuente_origen": "TEST",
                    "created_at": AHORA,
                }
            ]
        ),
        "equipos": pd.DataFrame(
            [
                {
                    "equipo_id": LOCAL,
                    "nombre": "Equipo Local",
                    "nombre_normalizado": "equipo local",
                    "nombre_corto": "LOC",
                    "ciudad": "Test",
                    "pais": "Inglaterra",
                    "estadio_id": ESTADIO,
                    "fuente_origen": "TEST",
                    "created_at": AHORA,
                },
                {
                    "equipo_id": VISITANTE,
                    "nombre": "Equipo Visitante",
                    "nombre_normalizado": "equipo visitante",
                    "nombre_corto": "VIS",
                    "ciudad": "Test",
                    "pais": "Inglaterra",
                    "estadio_id": ESTADIO,
                    "fuente_origen": "TEST",
                    "created_at": AHORA,
                },
            ]
        ),
        "jugadores": pd.DataFrame(
            [
                {
                    "jugador_id": JUGADOR,
                    "nombre": "Jugador Uno",
                    "nombre_normalizado": "jugador uno",
                    "nombre_completo": "Jugador Uno",
                    "fecha_nacimiento": None,
                    "nacionalidad": None,
                    "posicion": "FW",
                    "pie": None,
                    "altura_cm": None,
                    "equipo_actual_id": LOCAL,
                    "fuente_origen": "TEST",
                    "created_at": AHORA,
                }
            ]
        ),
        "entrenadores": pd.DataFrame(
            [
                {
                    "entrenador_id": ENTRENADOR,
                    "nombre": "Entrenador Uno",
                    "nombre_normalizado": "entrenador uno",
                    "fecha_nacimiento": None,
                    "nacionalidad": None,
                    "fuente_origen": "TEST",
                    "created_at": AHORA,
                }
            ]
        ),
        "arbitros": pd.DataFrame(
            [
                {
                    "arbitro_id": ARBITRO,
                    "nombre": "Arbitro Uno",
                    "nombre_normalizado": "arbitro uno",
                    "pais": "Inglaterra",
                    "fuente_origen": "TEST",
                    "created_at": AHORA,
                }
            ]
        ),
        "partidos": pd.DataFrame(
            [
                {
                    "partido_id": PARTIDO_ID,
                    "temporada": "2019-2020",
                    "liga": "Premier League",
                    "fecha": date(2019, 8, 9),
                    "hora_kickoff_utc": datetime(2019, 8, 9, 19, 0),
                    "hora_estimada": False,
                    "local_team_id": LOCAL,
                    "visitante_team_id": VISITANTE,
                    "estadio_id": ESTADIO,
                    "arbitro_id": ARBITRO,
                    "goles_local": 4,
                    "goles_visitante": 1,
                    "resultado": "H",
                    "estado_partido": "FINALIZADO",
                    "fuente_resultado": "TEST",
                    "fuente_metricas": "UNDERSTAT",
                    "estado_metricas": "PARCIAL",
                    "xg_local": 2.1,
                    "xg_visitante": 0.5,
                    "updated_at": AHORA,
                }
            ]
        ),
        "mercado_cuotas": pd.DataFrame(
            [
                {
                    "partido_id": PARTIDO_ID,
                    "casa_apuestas": "bet365",
                    "mercado": "1X2",
                    "seleccion": seleccion,
                    "linea": -999.0,
                    "cuota": cuota,
                    "cuota_apertura": cuota,
                    "cuota_cierre": cuota,
                    "probabilidad_implicita": 1.0 / cuota,
                    "margen": 0.05,
                    "timestamp_captura": AHORA,
                    "fuente": "TEST",
                }
                for seleccion, cuota in (("LOCAL", 1.5), ("EMPATE", 4.0), ("VISITANTE", 6.0))
            ]
        ),
        "jugador_partidos": pd.DataFrame(
            [
                {
                    "partido_id": PARTIDO_ID,
                    "jugador_id": JUGADOR,
                    "equipo_id": LOCAL,
                    "titular": True,
                    "minutos": 90,
                    "posicion": "FW",
                    "goles": 2,
                    "asistencias": 0,
                    "tiros": 4,
                    "tiros_a_puerta": 3,
                    "pases_clave": 1,
                    "xg": 1.4,
                    "npxg": 1.4,
                    "xa": 0.1,
                    "sca": None,
                    "gca": None,
                    "gk_psxg": None,
                    "tarjetas_amarillas": 0,
                    "tarjetas_rojas": 0,
                    "rating": None,
                    "fuente_metricas": "UNDERSTAT",
                }
            ]
        ),
        "disponibilidad_partidos": pd.DataFrame(
            [
                {
                    "partido_id": PARTIDO_ID,
                    "jugador_id": JUGADOR,
                    "equipo_id": LOCAL,
                    "estado": "DISPONIBLE",
                    "motivo": "ALINEACION_OFICIAL",
                    "probabilidad_jugar": None,
                    "fecha_actualizacion": AHORA,
                    "fuente": "TEST",
                }
            ]
        ),
        "entrenador_partidos": pd.DataFrame(
            [
                {
                    "partido_id": PARTIDO_ID,
                    "equipo_id": equipo,
                    "entrenador_id": ENTRENADOR,
                    "rol": "PRINCIPAL",
                }
                for equipo in (LOCAL, VISITANTE)
            ]
        ),
        "arbitro_partidos": pd.DataFrame(
            [
                {
                    "partido_id": PARTIDO_ID,
                    "arbitro_id": ARBITRO,
                    "rol": "PRINCIPAL",
                    "tarjetas_amarillas": 3,
                    "tarjetas_rojas": 0,
                }
            ]
        ),
        "entity_crosswalk": pd.DataFrame(
            [
                {
                    "crosswalk_id": "XW_0000000000000001",
                    "entidad_tipo": "EQUIPO",
                    "id_canonico": LOCAL,
                    "fuente": "TEST",
                    "id_fuente": "Equipo Local",
                    "nombre_fuente": "Equipo Local",
                    "nombre_canonico": "Equipo Local",
                    "similitud": 1.0,
                    "metodo": "EXACTO",
                    "needs_review": False,
                    "aprobado": True,
                    "fecha_registro": AHORA,
                }
            ]
        ),
    }


def copia_completa() -> dict[str, pd.DataFrame]:
    """Copia independiente para que un test no contamine a otro."""
    return {nombre: tabla.copy() for nombre, tabla in dataset_minimo().items()}


def columnas(nombre: str) -> list[str]:
    return [c.nombre for c in schema.tabla(nombre).columnas]
