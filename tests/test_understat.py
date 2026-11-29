"""Pruebas del parser de Understat y del respaldo FPL (sin red)."""

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from src.sources import understat

PARTIDOS = [
    {
        "id": "11663",
        "isResult": True,
        "h": {"id": "10", "title": "Liverpool"},
        "a": {"id": "11", "title": "Norwich"},
        "goals": {"h": "4", "a": "1"},
        "xG": {"h": "2.13", "a": "0.54"},
        "datetime": "2019-08-09 19:00:00",
        "forecast": {"w": 0.9, "d": 0.08, "l": 0.02},
    }
]

JUGADORES = [
    {
        "id": "3402",
        "player": "Mohamed Salah",
        "team": "Liverpool",
        "h_a": "h",
        "position": "RW",
        "time": "90",
        "goals": "1",
        "assists": "0",
        "shots": "3",
        "key_passes": "1",
        "xG": "0.87",
        "xA": "0.05",
        "npxG": "0.87",
        "xGChain": "1.2",
        "xGBuildup": "0.4",
        "yellow_card": "0",
        "red_card": "0",
    }
]

ROSTERS = {
    "h": {
        "title": "Liverpool",
        "players": [
            {"player_id": "3402", "player_name": "Mohamed Salah", "position": "RW", "time": "90"},
        ],
    },
    "a": {
        "title": "Norwich",
        "players": [
            {"player_id": "5000", "player_name": "Teemu Pukki", "position": "FW", "time": "90"},
        ],
    },
}


def _html(variable: str, datos) -> str:
    """Reproduce el escapado de Understat: comillas como \\u0022."""
    carga = json.dumps(datos).replace('"', "\\u0022")
    return f"<html><script>var {variable} = JSON.parse('{carga}');</script></html>"


class TestExtraccion(unittest.TestCase):
    def test_json_escapado(self):
        datos = understat._extraer_json(_html("datesData", PARTIDOS), "datesData")
        self.assertEqual(datos[0]["h"]["title"], "Liverpool")

    def test_json_plano(self):
        html = "var datesData = JSON.parse('{\"a\": 1}');"
        self.assertEqual(understat._extraer_json(html, "datesData"), {"a": 1})

    def test_variable_ausente(self):
        with self.assertRaises(understat.ErrorFuente):
            understat._extraer_json("<html></html>", "datesData")

    def test_muro_anti_bot(self):
        muro = "<html><link href='/css/errors.css' rel='stylesheet'></html>"
        self.assertTrue(understat._es_muro_anti_bot(muro))
        with self.assertRaises(understat.ErrorFuente) as contexto:
            understat._extraer_json(muro, "datesData")
        self.assertIn("muro", str(contexto.exception))

    def test_extraer_varias_variables(self):
        html = _html("datesData", PARTIDOS) + _html("teamsData", {"10": {"title": "Liverpool"}})
        variables = understat.extraer_variables(html, ("datesData", "teamsData", "rostersData"))
        self.assertIn("datesData", variables)
        self.assertIn("teamsData", variables)
        self.assertNotIn("rostersData", variables)


class TestDescargaDeLiga(unittest.TestCase):
    def test_parseo_de_partidos(self):
        with mock.patch.object(understat, "_descargar", return_value=_html("datesData", PARTIDOS)):
            tabla = understat.descargar_liga("2019")
        self.assertEqual(len(tabla), 1)
        fila = tabla.iloc[0]
        self.assertEqual(fila["kickoff_utc"], datetime(2019, 8, 9, 19, 0))
        self.assertEqual(fila["local"], "Liverpool")
        self.assertEqual(fila["goles_local"], 4)
        self.assertAlmostEqual(fila["xg_local"], 2.13)

    def test_partidos_sin_resultado_se_ignoran(self):
        sin_resultado = [dict(PARTIDOS[0], isResult=False)]
        with mock.patch.object(understat, "_descargar", return_value=_html("datesData", sin_resultado)):
            with self.assertRaises(understat.ErrorFuente):
                understat.descargar_liga("2019")

    def test_teams_data_por_partido(self):
        equipos = {
            "10": {
                "title": "Liverpool",
                "history": [
                    {
                        "date": "2019-08-09 20:00:00",
                        "h_a": "h",
                        "xG": 2.1,
                        "xGA": 0.5,
                        "npxG": 1.9,
                        "npxGA": 0.4,
                        "scored": 4,
                        "missed": 1,
                    }
                ],
            }
        }
        with mock.patch.object(understat, "_descargar", return_value=_html("teamsData", equipos)):
            tabla = understat.descargar_equipos_liga("2019")
        self.assertEqual(len(tabla), 1)
        self.assertEqual(tabla.iloc[0]["equipo"], "Liverpool")
        self.assertTrue(bool(tabla.iloc[0]["es_local"]))
        self.assertAlmostEqual(tabla.iloc[0]["xg"], 2.1)


class TestJugadores(unittest.TestCase):
    def test_parseo_de_jugadores(self):
        with mock.patch.object(understat, "_descargar", return_value=_html("playersData", JUGADORES)):
            tabla = understat.descargar_jugadores_partido("11663")
        self.assertEqual(len(tabla), 1)
        fila = tabla.iloc[0]
        self.assertEqual(fila["nombre"], "Mohamed Salah")
        self.assertTrue(fila["es_local"])
        self.assertEqual(fila["minutos"], 90)
        self.assertAlmostEqual(fila["xg"], 0.87)
        self.assertAlmostEqual(fila["xg_chain"], 1.2)

    def test_cae_a_rosters_sin_players(self):
        with mock.patch.object(understat, "_descargar", return_value=_html("rostersData", ROSTERS)):
            tabla = understat.descargar_jugadores_partido("11663")
        self.assertEqual(sorted(tabla["nombre"]), ["Mohamed Salah", "Teemu Pukki"])
        self.assertEqual(len(tabla), 2)
        self.assertTrue(pd.isna(tabla.iloc[0]["xg"]))

    def test_sin_datos_de_jugadores(self):
        with mock.patch.object(understat, "_descargar", return_value="<html></html>"):
            with self.assertRaises(understat.ErrorFuente):
                understat.descargar_jugadores_partido("11663")


class TestRespaldoFPL(unittest.TestCase):
    def _csv(self):
        equipos = pd.DataFrame(
            [
                {"id": 11, "name": "Liverpool"},
                {"id": 13, "name": "Man City"},
            ]
        )
        jugadores = pd.DataFrame(
            [
                {
                    "id": 1,
                    "first_name": "Mohamed",
                    "second_name": "Salah",
                    "web_name": "Salah",
                    "team": 13,
                    "element_type": 3,
                }
            ]
        )
        fixtures = pd.DataFrame(
            [{"id": 100, "team_h": 11, "team_a": 13, "kickoff_time": "2019-08-09T19:00:00Z"}]
        )
        merged = pd.DataFrame(
            [
                {
                    "element": 1,
                    "fixture": 100,
                    "minutes": 90,
                    "goals_scored": 1,
                    "assists": 0,
                    "yellow_cards": 0,
                    "red_cards": 0,
                    "bps": 30,
                    "bonus": 2,
                    "total_points": 9,
                    "was_home": True,
                    "kickoff_time": "2019-08-09T19:00:00Z",
                    "opponent_team": 13,
                }
            ]
        )
        xg = pd.DataFrame(
            [
                {
                    "equipo": "Liverpool",
                    "date": "2019-08-09 20:00:00",
                    "h_a": "h",
                    "xG": 2.1,
                    "xGA": 0.5,
                    "npxG": 1.9,
                    "npxGA": 0.4,
                }
            ]
        )
        return equipos, jugadores, fixtures, merged, xg

    def test_normaliza_jugadores_y_hechos(self):
        respaldo = understat.construir_respaldo(*self._csv())
        self.assertEqual(len(respaldo.jugadores), 1)
        jugador = respaldo.jugadores.iloc[0]
        self.assertEqual(jugador["nombre"], "Mohamed Salah")
        self.assertEqual(jugador["posicion"], "MID")

        self.assertEqual(len(respaldo.partidos_jugador), 1)
        hecho = respaldo.partidos_jugador.iloc[0]
        self.assertEqual(hecho["equipo"], "Liverpool")
        self.assertEqual(hecho["rival"], "Man City")
        self.assertTrue(bool(hecho["es_local"]))
        self.assertEqual(hecho["minutos"], 90)
        self.assertEqual(hecho["goles"], 1)
        self.assertEqual(hecho["kickoff_utc"].date().isoformat(), "2019-08-09")

    def test_el_equipo_sale_del_fixture_no_del_club_actual(self):
        # En players_raw el jugador figura en Man City, pero el fixture lo pone
        # como local de Liverpool: manda el fixture.
        respaldo = understat.construir_respaldo(*self._csv())
        self.assertEqual(respaldo.partidos_jugador.iloc[0]["equipo"], "Liverpool")

    def test_xg_de_equipo(self):
        respaldo = understat.construir_respaldo(*self._csv())
        self.assertEqual(len(respaldo.equipos_xg), 1)
        fila = respaldo.equipos_xg.iloc[0]
        self.assertEqual(fila["equipo"], "Liverpool")
        self.assertTrue(bool(fila["es_local"]))
        self.assertAlmostEqual(fila["xg"], 2.1)
        self.assertAlmostEqual(fila["npxg"], 1.9)

    def test_ignora_minutos_cero(self):
        equipos, jugadores, fixtures, merged, xg = self._csv()
        merged.loc[0, "minutes"] = 0
        respaldo = understat.construir_respaldo(equipos, jugadores, fixtures, merged, xg)
        self.assertTrue(respaldo.partidos_jugador.empty)

    def test_csv_incompleto_falla(self):
        equipos, jugadores, fixtures, merged, xg = self._csv()
        with self.assertRaises(understat.ErrorFuente):
            understat.construir_respaldo(equipos, jugadores, pd.DataFrame(), merged, xg)

    def test_carpeta_temporada(self):
        self.assertEqual(understat.carpeta_fpl("2019-2020"), "2019-20")
        self.assertEqual(understat.carpeta_fpl("2019-20"), "2019-20")


if __name__ == "__main__":
    unittest.main()
