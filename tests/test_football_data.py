"""Pruebas del conector de cuotas y de la lectura del CSV crudo."""

import shutil
import sys
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from src.sources import football_data


def _carpeta_temporal() -> Path:
    """Directorio de trabajo dentro del repo: el sandbox no permite usar %TEMP%."""
    base = Path.cwd() / "_dwtest"
    base.mkdir(parents=True, exist_ok=True)
    ruta = base / f"dw_{uuid4().hex[:8]}"
    ruta.mkdir()
    return ruta


class TestMercadoCuotas(unittest.TestCase):
    def _partido(self):
        return pd.DataFrame(
            [
                {
                    "partido_id": "20190809_TM_AAAAAAAA_TM_BBBBBBBB",
                    "B365H": 1.5,
                    "B365D": 4.0,
                    "B365A": 6.0,
                    "B365CH": 1.45,
                    "B365CD": 4.2,
                    "B365CA": 6.5,
                    "B365>2.5": 1.7,
                    "B365<2.5": 2.2,
                    "B365C>2.5": 1.75,
                    "B365C<2.5": 2.15,
                    "AHh": -1.0,
                    "B365AHH": 1.9,
                    "B365AHA": 1.95,
                    "AHCh": -1.25,
                    "B365CAHH": 1.8,
                    "B365CAHA": 2.05,
                }
            ]
        )

    def test_filas_y_lineas(self):
        mercado = football_data.construir_mercado_cuotas(self._partido())
        clave = ["partido_id", "casa_apuestas", "mercado", "seleccion", "linea"]
        self.assertFalse(mercado.duplicated(subset=clave).any())

        uno_x_dos = mercado[mercado["mercado"] == "1X2"]
        self.assertEqual(len(uno_x_dos), 3)
        self.assertTrue((uno_x_dos["linea"] == -999.0).all())

        over_under = mercado[mercado["mercado"] == "OU"]
        self.assertEqual(len(over_under), 2)
        self.assertTrue((over_under["linea"] == 2.5).all())

        handicap = mercado[mercado["mercado"] == "AH"]
        self.assertEqual(sorted(handicap["linea"].unique()), [-1.25, -1.0])
        self.assertEqual(len(handicap), 4)

    def test_margen_y_probabilidad(self):
        mercado = football_data.construir_mercado_cuotas(self._partido())
        local = mercado[(mercado["mercado"] == "1X2") & (mercado["seleccion"] == "LOCAL")].iloc[0]
        self.assertAlmostEqual(local["probabilidad_implicita"], 1 / 1.5)
        esperado = (1 / 1.5) + (1 / 4.0) + (1 / 6.0) - 1
        self.assertAlmostEqual(local["margen"], esperado, places=5)

    def test_apertura_y_cierre(self):
        mercado = football_data.construir_mercado_cuotas(self._partido())
        local = mercado[(mercado["mercado"] == "1X2") & (mercado["seleccion"] == "LOCAL")].iloc[0]
        self.assertEqual(local["cuota_apertura"], 1.5)
        self.assertEqual(local["cuota_cierre"], 1.45)

    def test_misma_linea_ah_no_duplica(self):
        partido = self._partido()
        partido["AHCh"] = partido["AHh"]
        partido["B365CAHH"] = partido["B365AHH"]
        partido["B365CAHA"] = partido["B365AHA"]
        mercado = football_data.construir_mercado_cuotas(partido)
        handicap = mercado[mercado["mercado"] == "AH"]
        self.assertEqual(len(handicap), 2)
        self.assertTrue(handicap["cuota_cierre"].notna().all())

    def test_sin_partido_id_falla(self):
        with self.assertRaises(ValueError):
            football_data.construir_mercado_cuotas(pd.DataFrame([{"B365H": 1.5}]))


class TestLecturaCsv(unittest.TestCase):
    def setUp(self):
        self.carpeta = _carpeta_temporal()
        self.ruta = self.carpeta / "E0.csv"
        self.ruta.write_text(
            "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,Referee,HS,AS,B365H,B365D,B365A\n"
            "E0,09/08/2019,20:00,Liverpool,Norwich,4,1,H,M Oliver,15,12,1.14,10,19\n"
            "E0,10/08/2019,,West Ham,Man City,0,5,A,M Dean,5,14,12,6.5,1.22\n",
            encoding="latin-1",
        )

    def tearDown(self):
        shutil.rmtree(self.carpeta, ignore_errors=True)

    def test_parseo_de_fecha_y_hora(self):
        datos = football_data.leer_partidos(self.ruta)
        self.assertEqual(len(datos), 2)
        self.assertEqual(str(datos.loc[0, "fecha"]), "2019-08-09")
        self.assertEqual(datos.loc[0, "hora"].hour, 20)
        self.assertIsNone(datos.loc[1, "hora"])
        self.assertEqual(datos.loc[0, "goles_local"], 4)
        self.assertEqual(datos.loc[0, "arbitro"], "M Oliver")

    def test_arbitro_vacio_es_nulo(self):
        self.ruta.write_text(
            "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,Referee\n"
            "E0,09/08/2019,20:00,Liverpool,Norwich,4,1,H,\n",
            encoding="latin-1",
        )
        datos = football_data.leer_partidos(self.ruta)
        self.assertIsNone(datos.loc[0, "arbitro"])


class TestCodigoTemporada(unittest.TestCase):
    def test_formatos(self):
        self.assertEqual(football_data.codigo_temporada("2019-2020"), "1920")
        self.assertEqual(football_data.codigo_temporada("2019/2020"), "1920")
        self.assertEqual(football_data.codigo_temporada("2019"), "1920")
        with self.assertRaises(ValueError):
            football_data.codigo_temporada("temporada")


if __name__ == "__main__":
    unittest.main()
