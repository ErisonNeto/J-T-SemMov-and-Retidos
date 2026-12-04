# -*- coding: utf-8 -*-
"""Regressao: F TCM-PA (961621) de Fernando, nunca confundir com TCM-PA (961471)."""
import unittest
from validar_percentuais_orlean import dimensao


class TestGestaoFtcM(unittest.TestCase):
    def setUp(self):
        self.rm = "ORLEAN DA SILVA DO NASCIMENTO"

    def test_corrige_sc_da_f_tcm_sem_mudar_tcm(self):
        rows = [
            ("961621", "F TCM-PA", self.rm, "OUTRO SC", "PA"),
            ("961471", "TCM-PA", self.rm, "OUTRO SC", "PA"),
        ]
        por_codigo, por_nome, orlean, conflitos = dimensao(rows)
        self.assertEqual(conflitos, set())
        self.assertEqual(orlean["961621"]["sc"], "FERNANDO SILVA OLIVEIRA")
        self.assertEqual(por_codigo["961471"]["sc"], "OUTRO SC")
        self.assertEqual(por_codigo["961621"]["nome"], "F TCM-PA")
        self.assertEqual(por_nome["F TCM-PA"], {"961621"})

    def test_se_falta_961621_inclui_somente_essa_base(self):
        rows = [("961471", "TCM-PA", self.rm, "OUTRO SC", "PA")]
        por_codigo, _, orlean, _ = dimensao(rows)
        self.assertEqual(len(por_codigo), 2)
        self.assertEqual(orlean["961621"]["sc"], "FERNANDO SILVA OLIVEIRA")
        self.assertEqual(por_codigo["961471"]["sc"], "OUTRO SC")

    def test_bloqueia_colisao_de_codigo(self):
        rows = [("961621", "F OUTRA-PA", self.rm, "OUTRO SC", "PA")]
        with self.assertRaisesRegex(RuntimeError, "nome/RM diferente"):
            dimensao(rows)


if __name__ == "__main__":
    unittest.main()
