"""Pruebas del cliente HTTP con reintentos y cabeceras de navegador."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.sources import http


class RespuestaFalsa:
    def __init__(self, estado: int) -> None:
        self.status_code = estado
        self.text = "ok"
        self._cuerpo = {"ok": True}

    def json(self):
        return self._cuerpo


class SesionFalsa:
    def __init__(self, estados: list[int]) -> None:
        self.estados = list(estados)
        self.llamadas = 0

    def get(self, url, headers=None, timeout=None):
        self.llamadas += 1
        return RespuestaFalsa(self.estados.pop(0))


class TestReintentos(unittest.TestCase):
    def test_reintenta_403_y_luego_200(self):
        sesion = SesionFalsa([403, 200])
        with mock.patch.object(http.time, "sleep") as dormir:
            respuesta = http.obtener("https://ejemplo.test", sesion=sesion, intentos=3)
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(sesion.llamadas, 2)
        dormir.assert_called_once()

    def test_reintenta_503(self):
        sesion = SesionFalsa([503, 502, 200])
        with mock.patch.object(http.time, "sleep"):
            respuesta = http.obtener("https://ejemplo.test", sesion=sesion, intentos=3)
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(sesion.llamadas, 3)

    def test_agota_los_intentos(self):
        sesion = SesionFalsa([403, 403, 403])
        with mock.patch.object(http.time, "sleep"):
            with self.assertRaises(http.ErrorHTTP) as contexto:
                http.obtener("https://ejemplo.test", sesion=sesion, intentos=3)
        self.assertEqual(contexto.exception.estado, 403)
        self.assertEqual(sesion.llamadas, 3)

    def test_404_no_se_reintenta(self):
        sesion = SesionFalsa([404])
        with self.assertRaises(http.ErrorHTTP) as contexto:
            http.obtener("https://ejemplo.test", sesion=sesion, intentos=3)
        self.assertEqual(contexto.exception.estado, 404)
        self.assertEqual(sesion.llamadas, 1)

    def test_fallo_de_red_se_reintenta(self):
        class SesionRota:
            def __init__(self):
                self.llamadas = 0

            def get(self, url, headers=None, timeout=None):
                self.llamadas += 1
                if self.llamadas == 1:
                    raise OSError("conexion cortada")
                return RespuestaFalsa(200)

        sesion = SesionRota()
        with mock.patch.object(http.time, "sleep"):
            respuesta = http.obtener("https://ejemplo.test", sesion=sesion, intentos=2)
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(sesion.llamadas, 2)

    def test_espera_exponencial(self):
        sesion = SesionFalsa([500, 500, 500, 200])
        with mock.patch.object(http.time, "sleep") as dormir:
            http.obtener("https://ejemplo.test", sesion=sesion, intentos=4, espera=2.0)
        pausas = [llamada.args[0] for llamada in dormir.call_args_list]
        self.assertEqual(len(pausas), 3)
        self.assertLess(pausas[0], pausas[1])
        self.assertLess(pausas[1], pausas[2])


class TestSesion(unittest.TestCase):
    def test_cabeceras_de_navegador(self):
        sesion = http.sesion_navegador()
        self.assertIn("Accept-Language", sesion.headers)
        self.assertIn("Sec-Fetch-Mode", sesion.headers)

    def test_sesion_acepta_cabeceras_extra(self):
        sesion = http.sesion_navegador(cabeceras={"Referer": "https://ejemplo.test"})
        self.assertEqual(sesion.headers["Referer"], "https://ejemplo.test")


if __name__ == "__main__":
    unittest.main()
