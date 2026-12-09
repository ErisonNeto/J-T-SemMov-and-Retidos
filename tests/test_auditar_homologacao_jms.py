# -*- coding: utf-8 -*-
"""Testes offline do manifest de datas do JMS. Sem banco, sem API e sem XLSX."""
import unittest

from auditar_homologacao_jms import data_exportacao


class TestDatesJMS(unittest.TestCase):
    def test_data_em_nome_com_prefixo_numerico(self):
        nome = ("Estatística de itens retidos na base (dias corridos)(Detalhes)"
                "33620020261203115326.xlsx")
        self.assertEqual(data_exportacao(nome), "2026-12-03 11:53:26")

    def test_data_nao_prova_dia_de_referencia(self):
        # Extrai apenas a hora da exportacao no nome, NUNCA confirma snapshot.
        nome = "Relatorio-33620020261203115552.xlsx"
        self.assertEqual(data_exportacao(nome), "2026-12-03 11:55:52")

    def test_sem_data_valida(self):
        self.assertEqual(data_exportacao("Retidos_sem_data.xlsx"), "")

    def test_dois_timestamps_escolhe_ultimo_valido(self):
        nome = "Retidos20260101123000__20261203115326.xlsx"
        self.assertEqual(data_exportacao(nome), "2026-12-03 11:53:26")


if __name__ == "__main__":
    unittest.main()
