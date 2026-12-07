# -*- coding: utf-8 -*-
"""Regressao: nao exibir percentual quando o JMS possui numerador sem Outlet."""
import unittest
from unittest.mock import patch

import pandas as pd

import app


class TestCoberturaOutletReconstrucao(unittest.TestCase):
    def setUp(self):
        self.raw = pd.DataFrame([
            {"indicador": "sem_mov", "data": "2026-11-23", "base_codigo": "961621",
             "sc": "SC TESTE", "uf": "PA", "rm": "ORLEAN", "aging_valor": 4, "pedidos": 2},
            {"indicador": "sem_mov", "data": "2026-11-23", "base_codigo": "88000",
             "sc": "SC TESTE", "uf": "PA", "rm": "ORLEAN", "aging_valor": 5, "pedidos": 5},
            {"indicador": "retidos", "data": "2026-11-23", "base_codigo": "961621",
             "sc": "SC TESTE", "uf": "PA", "rm": "ORLEAN", "aging_valor": 6, "pedidos": 1},
        ])
        self.vol = pd.DataFrame([
            {"data": "2026-11-23", "base_codigo": "961621", "sc": "SC TESTE",
             "uf": "PA", "coletada": 50, "saida_entrega": 50},
        ])

    def consultar(self, volume=None):
        with patch.object(app.arquivos, "_DATA_SOURCE", "reconstrucao"):
            return app.percentuais_da_volumetria(
                self.raw, self.vol if volume is None else volume,
                "2026-11-23", "2026-11-23",
            )

    def test_sem_mov_nao_publica_taxa_ao_faltar_volume_de_outra_base(self):
        res = self.consultar()
        self.assertEqual(res["sem_mov"]["pedidos"], 7)
        self.assertIsNone(res["sem_mov"]["percentual"])
        self.assertIsNone(res["sem_mov"]["dentro_meta"])
        self.assertEqual(res["sem_mov"]["pedidos_sem_volume"], 5)
        self.assertEqual(res["sem_mov"]["pendencias_outlet"], 1)
        self.assertIn("88000", res["aviso"])
        self.assertEqual(res["retidos"]["percentual"], 1.0)

    def test_volume_zerado_tambem_bloqueia(self):
        z = pd.concat([self.vol, pd.DataFrame([{
            "data": "2026-11-23", "base_codigo": "88000",
            "sc": "SC TESTE", "uf": "PA",
            "coletada": 0, "saida_entrega": 0,
        }])], ignore_index=True)
        res = self.consultar(z)
        self.assertIsNone(res["sem_mov"]["percentual"])
        self.assertEqual(res["sem_mov"]["pedidos_sem_volume"], 5)

    def test_numero_compativel_por_data_base_libera_percentual(self):
        v = pd.concat([self.vol, pd.DataFrame([{
            "data": "2026-11-23", "base_codigo": "88000",
            "sc": "SC TESTE", "uf": "PA",
            "coletada": 10, "saida_entrega": 90,
        }])], ignore_index=True)
        res = self.consultar(v)
        self.assertEqual(res["sem_mov"]["pedidos"], 7)
        self.assertEqual(res["sem_mov"]["percentual"], 3.5)
        self.assertEqual(res["retidos"]["percentual"], 0.5)
        self.assertNotIn("pendencias_outlet", res["sem_mov"])
        self.assertIn("Recorte DC/CD nao confirmado", res["aviso"])

    def test_legado_nao_e_alterado(self):
        with patch.object(app.arquivos, "_DATA_SOURCE", "legado"):
            res = app.percentuais_da_volumetria(
                self.raw, self.vol, "2026-11-23", "2026-11-23"
            )
        self.assertEqual(res["sem_mov"]["percentual"], 7.0)


if __name__ == "__main__":
    unittest.main()
