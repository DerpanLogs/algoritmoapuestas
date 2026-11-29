"""Pruebas del parser de Understat con HTML simulado (sin red)."""

import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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


class TestDescargaDeLiga(unittest.TestCase):
    def test_parseo_sin_libreria(self):
        with mock.patch.object(understat, "_descargar", return_value=_html("datesData", PARTIDOS)):
            tabla = understat.descargar_liga(usar_libreria=False)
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
                understat.descargar_liga(usar_libreria=False)


class TestJugadores(unittest.TestCase):
    def test_parseo_de_jugadores(self):
        with mock.patch.object(
            understat, "_descargar", return_value=_html("playersData", JUGADORES)
        ):
            tabla = understat.descargar_jugadores_partido("11663")
        self.assertEqual(len(tabla), 1)
        fila = tabla.iloc[0]
        self.assertEqual(fila["nombre"], "Mohamed Salah")
        self.assertTrue(fila["es_local"])
        self.assertEqual(fila["minutos"], 90)
        self.assertAlmostEqual(fila["xg"], 0.87)
        self.assertAlmostEqual(fila["xg_chain"], 1.2)


if __name__ == "__main__":
    unittest.main()
