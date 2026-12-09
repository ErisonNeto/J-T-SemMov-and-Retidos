# -*- coding: utf-8 -*-
"""Comparacao das remessas UNICAS pelo periodo selecionado, nao pelo acumulado."""
from datetime import date, timedelta
import unittest
from unittest.mock import patch

import pandas as pd
import app


def montar_snapshot_duas_semanas():
    inicio = date(2026, 11, 23)
    linhas = []
    for i in range(14):
        dia = (inicio + timedelta(days=i)).isoformat()
        # Um agrupamento por dia representa muitas remessas/pedidos.
        # O banco guarda os identificadores individuais, o DataFrame eh agregado.
        pedidos = (900 if i == 0 else 700 if i == 7 else 0)
        linhas.append({
            "indicador": "sem_mov", "data": dia,
            "base_codigo": "961621", "base_nome": "F TCM-PA",
            "uf": "PA", "rm": "ORLEAN", "sc": "FERNANDO SILVA OLIVEIRA",
            "aging_valor": 4, "pedidos": pedidos, "linhas": 1,
        })
    return pd.DataFrame(linhas)


class TestVariacaoRemessasUnicas(unittest.TestCase):
    def setUp(self):
        self.raw = montar_snapshot_duas_semanas()
        self.contagem = {
            "anterior": {
                "unicos_4": 300, "unicos_11": 0,
                "acumulado_4": 900, "acumulado_11": 0,
                "sem_remessa_4": 0, "sem_remessa_11": 0,
            },
            "atual": {
                "unicos_4": 400, "unicos_11": 0,
                "acumulado_4": 700, "acumulado_11": 0,
                "sem_remessa_4": 0, "sem_remessa_11": 0,
            },
        }

    def chamar(self, raw=None, contagem=None, inicio="2026-11-30",
               fim="2026-12-06"):
        with patch.object(app, "carregar", return_value=self.raw if raw is None else raw), patch.object(
            app, "consultar_remessas_unicas_semanas",
            return_value=self.contagem if contagem is None else contagem
        ) as query:
            resp = app.comparacao_pacotes_unicos(
                indicador="sem_mov", data_inicial=inicio, data_final=fim,
                uf="", sc="", base=""
            )
        return resp, query.call_args.args

    def test_exemplo_usuario_300_para_400_com_900_para_700(self):
        resp, parametros = self.chamar()
        self.assertEqual(resp["anterior"]["acima_3"], 300)
        self.assertEqual(resp["atual"]["acima_3"], 400)
        self.assertEqual(resp["variacao"]["acima_3"], 33.33)
        self.assertEqual(resp["variacao"]["acima_10"], 0.0)
        self.assertEqual(resp["aviso"], "")
        self.assertEqual(parametros[:4], (
            "sem_mov", "2026-11-23", "2026-11-30", "2026-12-06"
        ))
        # A variacao do ACUMULADO (900 -> 700 = -22.22%) pertence
        # ao endpoint dashboard e nao deve contaminar os UNICOS.
        self.assertNotEqual(resp["variacao"]["acima_3"], -22.22)

    def test_dias_faltantes_nao_exibem_variacao_enganosa(self):
        raw = self.raw[self.raw.data != "2026-11-28"].copy()
        resp, _ = self.chamar(raw=raw)
        self.assertEqual(resp["anterior"]["acima_3"], 300)
        self.assertEqual(resp["atual"]["acima_3"], 400)
        self.assertIsNone(resp["variacao"]["acima_3"])
        self.assertFalse(resp["periodos"]["anterior_completo"])
        self.assertIn("sem todos os dias", resp["aviso"])

    def test_anterior_zero_nao_divide_por_zero(self):
        contagem = {
            "anterior": {**self.contagem["anterior"], "unicos_4": 0},
            "atual": {**self.contagem["atual"]},
        }
        resp, _ = self.chamar(contagem=contagem)
        self.assertIsNone(resp["variacao"]["acima_3"])
        self.assertIn("variacao percentual indefinida", resp["aviso"])


if __name__ == "__main__":
    unittest.main()
