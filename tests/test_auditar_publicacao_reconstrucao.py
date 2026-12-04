# -*- coding: utf-8 -*-
"""Testes offline: candidatos do Outlet nao mudam automaticamente RM/S/C."""
import unittest

from auditar_publicacao_reconstrucao import catalogo_outlet, sugerir


class TestConciliacaoConservadora(unittest.TestCase):
    def setUp(self):
        self.por_nome, self.por_codigo = catalogo_outlet([
            ("961273", "F LRJ-AP"),
            ("961446", "LRJ-AP"),
            ("961642", "F NPG-PA"),
            ("961621", "F TCM-PA"),
        ])

    def test_franchise_lrj_que_nao_e_lrj(self):
        status, codigos, no_outlet, _, _ = sugerir(
            "F LRJ-AP", "", "", self.por_nome, self.por_codigo, {}, {}
        )
        self.assertEqual(status, "somente_outlet_confirmar_rm_sc")
        self.assertEqual(codigos, "961273")
        self.assertEqual(no_outlet, "961273")

    def test_lrj_nao_vira_f_lrj(self):
        status, codigos, *_ = sugerir(
            "LRJ-AP", "", "", self.por_nome, self.por_codigo, {}, {}
        )
        self.assertEqual(status, "somente_outlet_confirmar_rm_sc")
        self.assertEqual(codigos, "961446")

    def test_f_npg_so_outlet_nao_define_responsavel(self):
        status, codigos, *_ = sugerir(
            "F NPG-PA", "", "", self.por_nome, self.por_codigo, {}, {}
        )
        self.assertEqual(status, "somente_outlet_confirmar_rm_sc")
        self.assertEqual(codigos, "961642")

    def test_base_com_gestao_confirmada(self):
        gestao = {"961621": {
            "nome": "F TCM-PA", "rm": "ORLEAN", "sc": "FERNANDO SILVA OLIVEIRA"
        }}
        status, codigos, _, detalhe, orlean = sugerir(
            "F TCM-PA", "", "", self.por_nome, self.por_codigo,
            gestao, gestao
        )
        self.assertEqual(status, "candidato_unico_na_gestao_conferir_nome")
        self.assertEqual(codigos, "961621")
        self.assertIn("FERNANDO SILVA OLIVEIRA", detalhe)
        self.assertEqual(orlean, "961621")

    def test_ambiguo_nao_incluir(self):
        por_nome = {"TESTE-PA": {"961273", "961446"}}
        status, codigos, *_ = sugerir(
            "TESTE-PA", "", "", por_nome, self.por_codigo, {}, {}
        )
        self.assertEqual(status, "multiplos_codigos_outlet_nao_incluir")
        self.assertEqual(codigos, "961273,961446")


if __name__ == "__main__":
    unittest.main()
