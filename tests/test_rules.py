"""Pruebas de las tres reglas criticas del DW."""

import sys
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from src import rules


class TestMatchId(unittest.TestCase):
    def test_formato_exacto(self):
        kickoff = datetime(2019, 8, 9, 19, 0)
        partido_id = rules.construir_match_id(kickoff, "TM_AAAAAAAA", "TM_BBBBBBBB")
        self.assertEqual(partido_id, "20190809_TM_AAAAAAAA_TM_BBBBBBBB")

    def test_fecha_utc_no_fecha_local(self):
        # 22:00 en Londres con BST son las 21:00 UTC del mismo dia.
        kickoff, estimada = rules.resolver_kickoff_utc(date(2019, 8, 9), datetime(2019, 8, 9, 22, 0).time())
        self.assertFalse(estimada)
        self.assertEqual(kickoff, datetime(2019, 8, 9, 21, 0))
        self.assertEqual(
            rules.construir_match_id(kickoff, "TM_AAAAAAAA", "TM_BBBBBBBB"),
            "20190809_TM_AAAAAAAA_TM_BBBBBBBB",
        )

    def test_invierno_sin_desfase(self):
        kickoff, estimada = rules.resolver_kickoff_utc(date(2020, 1, 1), datetime(2020, 1, 1, 20, 0).time())
        self.assertFalse(estimada)
        self.assertEqual(kickoff, datetime(2020, 1, 1, 20, 0))

    def test_sin_hora_usa_mediodia_y_marca_estimada(self):
        kickoff, estimada = rules.resolver_kickoff_utc(date(2019, 8, 10), None)
        self.assertTrue(estimada)
        self.assertEqual(kickoff, datetime(2019, 8, 10, 12, 0))

    def test_hora_de_metricas_manda(self):
        kickoff, estimada = rules.resolver_kickoff_utc(
            date(2019, 8, 9), datetime(2019, 8, 9, 20, 0).time(), datetime(2019, 8, 9, 18, 55)
        )
        self.assertFalse(estimada)
        self.assertEqual(kickoff, datetime(2019, 8, 9, 18, 55))

    def test_equipos_iguales_falla(self):
        with self.assertRaises(rules.ReglaViolada):
            rules.construir_match_id(datetime(2019, 8, 9, 19, 0), "TM_AAAAAAAA", "TM_AAAAAAAA")


class TestLineaCentinela(unittest.TestCase):
    def test_1x2_usa_centinela(self):
        self.assertEqual(rules.linea_para_mercado("1X2"), -999.0)
        self.assertEqual(rules.linea_para_mercado("1x2"), -999.0)

    def test_mercado_con_linea_la_conserva(self):
        self.assertEqual(rules.linea_para_mercado("OU", 2.5), 2.5)
        self.assertEqual(rules.linea_para_mercado("AH", -0.75), -0.75)

    def test_mercado_con_linea_sin_valor_falla(self):
        with self.assertRaises(rules.ReglaViolada):
            rules.linea_para_mercado("AH", None)


class TestCorteFbref(unittest.TestCase):
    def _partidos(self):
        return pd.DataFrame(
            {
                "partido_id": ["P1", "P2", "P3"],
                "fecha": [date(2025, 12, 31), date(2026, 1, 1), date(2026, 2, 1)],
                "fuente_metricas": ["FBREF_HIST", "FBREF_HIST", "UNDERSTAT"],
                "estado_metricas": ["COMPLETE", "COMPLETE", "PARCIAL"],
                "xg_local": [1.4, 1.2, 0.9],
                "npxg_local": [1.1, 1.0, 0.8],
                "xg_visitante": [0.7, 0.6, 1.1],
                "npxg_visitante": [0.6, 0.5, 1.0],
                "xa_local": [1.0, 1.1, 2.0],
                "xa_visitante": [0.4, 0.3, 0.7],
                "sca_local": [20.0, 19.0, 30.0],
                "sca_visitante": [12.0, 11.0, 15.0],
                "gca_local": [3.0, 2.0, 4.0],
                "gca_visitante": [1.0, 1.0, 2.0],
                "gk_psxg_local": [0.2, 0.3, 0.1],
                "gk_psxg_visitante": [0.5, 0.4, 0.6],
            }
        )

    def test_corte_anula_solo_desde_2026(self):
        partidos, _ = rules.aplicar_regla_corte_fbref(self._partidos())
        self.assertEqual(partidos.loc[0, "xg_local"], 1.4)  # antes del corte
        self.assertTrue(pd.isna(partidos.loc[1, "xg_local"]))  # en el corte
        self.assertTrue(pd.isna(partidos.loc[1, "npxg_local"]))
        self.assertTrue(pd.isna(partidos.loc[1, "gk_psxg_visitante"]))
        self.assertEqual(partidos.loc[1, "estado_metricas"], "BASIC_ONLY")
        self.assertEqual(partidos.loc[2, "xg_local"], 0.9)  # otra fuente

    def test_corte_aplica_a_jugador_partidos(self):
        jugadores = pd.DataFrame(
            {
                "partido_id": ["P1", "P2"],
                "fuente_metricas": ["FBREF_HIST", "FBREF_HIST"],
                "xg": [0.8, 0.5],
                "npxg": [0.7, 0.4],
                "xa": [0.1, 0.2],
                "sca": [5.0, 4.0],
                "gca": [1.0, 1.0],
                "gk_psxg": [None, None],
            }
        )
        _, jugadores = rules.aplicar_regla_corte_fbref(self._partidos(), jugadores)
        self.assertEqual(jugadores.loc[0, "xg"], 0.8)
        self.assertTrue(pd.isna(jugadores.loc[1, "xg"]))

    def test_idempotente(self):
        una_vez, _ = rules.aplicar_regla_corte_fbref(self._partidos())
        dos_veces, _ = rules.aplicar_regla_corte_fbref(una_vez)
        pd.testing.assert_frame_equal(una_vez, dos_veces)


class TestProbabilidades(unittest.TestCase):
    def test_probabilidad_y_margen(self):
        self.assertAlmostEqual(rules.probabilidad_implicita(2.0), 0.5)
        self.assertIsNone(rules.probabilidad_implicita(1.0))
        self.assertIsNone(rules.probabilidad_implicita(None))
        self.assertAlmostEqual(rules.margen_mercado([2.0, 4.0, 4.0]), 0.0)


if __name__ == "__main__":
    unittest.main()

