"""Pruebas de integridad: el mismo SQL se ejecuta sobre DataFrames en memoria."""

import sys
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
import pandas as pd

from src import validations
from tests import fixtures


def _chequeos(datos):
    con = duckdb.connect()
    try:
        return validations.ejecutar_en_memoria(con, datos)
    finally:
        con.close()


def _fallidos(chequeos):
    return [c.nombre for c in chequeos if not c.ok]


class TestDatasetValido(unittest.TestCase):
    def test_las_12_tablas_pasan_todas_las_reglas(self):
        chequeos = _chequeos(fixtures.dataset_minimo())
        self.assertGreater(len(chequeos), 100)
        self.assertEqual(_fallidos(chequeos), [])

    def test_exigir_no_lanza(self):
        validations.exigir(_chequeos(fixtures.dataset_minimo()))


class TestMutantes(unittest.TestCase):
    def test_duplicado_de_pk(self):
        datos = fixtures.copia_completa()
        datos["partidos"] = datos["partidos"].loc[
            datos["partidos"].index.repeat(2)
        ].reset_index(drop=True)
        self.assertIn("pk_unica__partidos", _fallidos(_chequeos(datos)))

    def test_fk_huerfana(self):
        datos = fixtures.copia_completa()
        datos["partidos"].loc[0, "local_team_id"] = "TM_ZZZZZZZZ"
        fallidos = _fallidos(_chequeos(datos))
        self.assertIn("fk_huerfana__partidos__local_team_id", fallidos)

    def test_linea_1x2_sin_centinela(self):
        datos = fixtures.copia_completa()
        datos["mercado_cuotas"].loc[0, "linea"] = -1.5
        self.assertIn("mercado_linea_centinela_1x2", _fallidos(_chequeos(datos)))

    def test_linea_nula_viola_obligatoriedad(self):
        datos = fixtures.copia_completa()
        datos["mercado_cuotas"].loc[0, "linea"] = None
        self.assertIn("not_null__mercado_cuotas__linea", _fallidos(_chequeos(datos)))

    def test_corte_fbref(self):
        datos = fixtures.copia_completa()
        partido = datos["partidos"].iloc[0].to_dict()
        partido.update(
            {
                "partido_id": "20260115_TM_AAAAAAAA_TM_BBBBBBBB",
                "fecha": date(2026, 1, 15),
                "hora_kickoff_utc": datetime(2026, 1, 15, 19, 0),
                "fuente_metricas": "FBREF_HIST",
                "estado_metricas": "COMPLETE",
                "xg_local": 1.2,
            }
        )
        datos["partidos"] = pd.concat(
            [datos["partidos"], pd.DataFrame([partido])], ignore_index=True
        )
        fallidos = _fallidos(_chequeos(datos))
        self.assertIn("fbref_corte_partidos", fallidos)

    def test_basico_only_con_metricas(self):
        datos = fixtures.copia_completa()
        datos["partidos"].loc[0, "estado_metricas"] = "BASIC_ONLY"
        self.assertIn("basico_sin_metricas_avanzadas", _fallidos(_chequeos(datos)))

    def test_partido_id_no_derivado(self):
        datos = fixtures.copia_completa()
        datos["partidos"].loc[0, "partido_id"] = "20190810_TM_AAAAAAAA_TM_BBBBBBBB"
        fallidos = _fallidos(_chequeos(datos))
        self.assertIn("partido_id_derivado_de_utc", fallidos)

    def test_cuarentena_fuera_de_rango(self):
        datos = fixtures.copia_completa()
        datos["entity_crosswalk"].loc[0, "needs_review"] = True
        datos["entity_crosswalk"].loc[0, "aprobado"] = False
        datos["entity_crosswalk"].loc[0, "similitud"] = 0.95
        self.assertIn("crosswalk_cuarentena_en_rango", _fallidos(_chequeos(datos)))

    def test_exigir_lanza_con_fallas(self):
        datos = fixtures.copia_completa()
        datos["mercado_cuotas"].loc[0, "linea"] = -1.5
        with self.assertRaises(validations.ErrorIntegridadDW):
            validations.exigir(_chequeos(datos))


if __name__ == "__main__":
    unittest.main()
