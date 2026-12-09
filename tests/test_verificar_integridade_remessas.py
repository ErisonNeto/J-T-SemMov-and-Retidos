# -*- coding: utf-8 -*-
"""Verificacao offline: retencao real X nao pode ser confundida com atraso N."""
import unittest

from verificar_integridade_remessas import (
    interpretar_retencao_x,
    amostrar_tempo_retencao,
)


class CursorFalso:
    def __init__(self, linhas):
        self.linhas = linhas
        self.sql = None
        self.params = None

    def execute(self, sql, params):
        self.sql, self.params = sql, params

    def fetchall(self):
        return self.linhas


class TestDiagnosticoRetidos(unittest.TestCase):
    def test_leitura_conservadora_de_x(self):
        self.assertEqual(interpretar_retencao_x("15天滞留"), 15)
        self.assertEqual(interpretar_retencao_x("99天滞留"), 99)
        self.assertEqual(interpretar_retencao_x("3 dias"), 3)
        self.assertEqual(interpretar_retencao_x("4 days"), 4)
        self.assertEqual(interpretar_retencao_x("8"), 8)
        for invalido in ("", "mais de 4 dias", "3 a 5 dias", "X: 9", None):
            with self.subTest(invalido=invalido):
                self.assertIsNone(interpretar_retencao_x(invalido))

    def test_tempo_x_e_atraso_n_sao_indicadores_diferentes(self):
        cur = CursorFalso([
            ("15天滞留", 4), ("2 dias", 9), ("3 dias", 3), ("ambíguo", 8)
        ])
        m = amostrar_tempo_retencao(cur, limite=4)
        self.assertEqual(m["lidos"], 4)
        self.assertEqual(m["interpretados"], 3)
        self.assertEqual(m["divergentes"], 2)
        self.assertEqual(m["x3"], 2)
        self.assertEqual(m["x4"], 1)
        self.assertEqual(m["n3"], 3)
        self.assertEqual(m["n4"], 2)
        self.assertIn("jt_reconstrucao.retidos", cur.sql)
        self.assertEqual(cur.params, (4,))


if __name__ == "__main__":
    unittest.main()
