# -*- coding: utf-8 -*-
"""Teste offline: sem JT API real, sem PostgreSQL, sem publicar no Render."""
import importlib
import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace


class Response:
    ok = True
    status_code = 200
    text = ""
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return {"rows": self._payload}


class Session:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, *, json, **kwargs):
        self.calls.append(json)
        return Response(self.responses.pop(0))


class TestReconstructionSource(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"JT_DATA_SOURCE": "reconstrucao"})
        self.env.start()
        import arquivos
        self.arquivos = importlib.reload(arquivos)

    def tearDown(self):
        self.env.stop()
        importlib.reload(self.arquivos)

    def test_schema_e_legado_separados(self):
        a = self.arquivos
        self.assertEqual(a._DETALHE_TABLE, "jt_reconstrucao.painel_detalhe_v1")
        self.assertEqual(a._VOLUME_TABLE, "jt_reconstrucao.volume_diario")
        self.assertEqual(a._SQL_EXCLUSAO, "")

    def test_status_reconstrucao_exige_homologacao(self):
        st = self.arquivos.status_fonte()
        self.assertEqual(st["modo_fonte"], "reconstrucao")
        self.assertEqual(st["homologacao"], "pendente")
        self.assertIn("datas", st["aviso_homologacao"].lower())
        self.assertIn("entrega prevista N", st["aviso_homologacao"])
        self.assertIn("RETENCAO", st["aviso_homologacao"])
        self.assertIn("Outlet", st["aviso_homologacao"])

    def test_fonte_antiga_alerta_carga_desatualizada(self):
        import pandas as pd
        self.arquivos._cache_df = pd.DataFrame([
            {"data": "2026-12-02", "indicador": "sem_mov"}
        ])
        st = self.arquivos.status_fonte()
        self.assertEqual(st["ultima_data_snapshot"], "2026-12-02")
        self.assertIn("2026-12-02", st["aviso_atualizacao"])

    def test_resumo_novo_so_orlean_e_ftcm_fernando(self):
        source = self.arquivos
        session = Session([
            [["961621", "F TCM-PA", "ORLEAN", "SC ANTIGO", "PA", "GP-PA"]],
            [{"indicador": "sem_mov", "data": "2026-11-27",
              "base_codigo": "961621", "aging_valor": 4,
              "pedidos": 5, "linhas": 5}],
        ])
        with patch.object(source.requests, "Session", return_value=session):
            df = source._consultar_resumo()
        self.assertEqual(df.iloc[0]["sc"], "FERNANDO SILVA OLIVEIRA")
        sql = session.calls[1]["sql"]
        self.assertIn("FROM jt_reconstrucao.painel_detalhe_v1 AS d", sql)
        self.assertNotIn("FROM public.sem_mov_retidos_detalhe AS d", sql)
        self.assertNotIn("NOT EXISTS", sql)
        self.assertIn("SUM(d.pedidos)", sql)
        self.assertNotIn("COUNT(DISTINCT NULLIF(BTRIM(d.remessa)", sql)
        codigos = session.calls[1]["params"][1]
        self.assertIn("961621", codigos)
        self.assertIn("961273", codigos)
        self.assertIn("961640", codigos)
        self.assertNotIn("961642", codigos)  # F NPG sem gestao confirmada
        self.assertNotIn("961446", source._OVERRIDES_ORLEAN)

    def test_volumetria_nova_sem_mudar_denominador(self):
        source = self.arquivos
        session = Session([
            [["2026-11-27", "961621", 5, 95]],
            [["961621", "ORLEAN", "SC ANTIGO", "PA"]],
        ])
        with patch.object(source.requests, "Session", return_value=session):
            source._vol_cache = None
            df, aviso = source.carregar_volumetria()
        self.assertIsNone(aviso)
        self.assertEqual(len(df), 1)
        self.assertEqual(df.iloc[0]["sc"], "FERNANDO SILVA OLIVEIRA")
        self.assertEqual(int(df.iloc[0]["coletada"] + df.iloc[0]["saida_entrega"]), 100)
        self.assertIn("FROM jt_reconstrucao.volume_diario", session.calls[0]["sql"])

    def test_remessas_unicas_usam_a_mesma_fonte(self):
        source = self.arquivos
        session = Session([
            [[None, 8, 11, 0], ["2026-11-27", 8, 11, 0]],
        ])
        with patch.object(source.requests, "Session", return_value=session):
            saida = source.consultar_contagem_remessas(
                "sem_mov", "2026-11-27", "2026-11-27", ["961621"], 4, None
            )
        self.assertEqual(saida["pacotes_unicos"], 8)
        self.assertEqual(saida["acumulado"], 11)
        self.assertIn("FILTER (WHERE d.pedidos >= 0)",
                      session.calls[0]["sql"])
        self.assertIn("FROM jt_reconstrucao.painel_detalhe_v1 AS d",
                      session.calls[0]["sql"])

    def test_semana_nao_mistura_legado(self):
        source = self.arquivos
        session = Session([
            [["atual", 5, 1, 10, 2, 0, 0]],
        ])
        with patch.object(source.requests, "Session", return_value=session):
            result = source.consultar_remessas_unicas_semanas(
                "sem_mov", "2026-11-23", "2026-11-30",
                "2026-12-02", ["961621"]
            )
        self.assertEqual(result["atual"]["unicos_4"], 5)
        self.assertIn("aging > 3 AND pedidos >= 0", session.calls[0]["sql"])
        self.assertIn("aging > 10 AND pedidos >= 0", session.calls[0]["sql"])
        self.assertIn("FROM jt_reconstrucao.painel_detalhe_v1 AS d",
                      session.calls[0]["sql"])


class TestLegacyDefault(unittest.TestCase):
    def test_legado_continua_padrao(self):
        with patch.dict(os.environ, {"JT_DATA_SOURCE": "legado"}):
            import arquivos
            a = importlib.reload(arquivos)
            self.assertEqual(a._DETALHE_TABLE, "public.sem_mov_retidos_detalhe")
            self.assertEqual(a._VOLUME_TABLE, "public.jt_outlet_volume_diario")
            self.assertIn("COUNT(DISTINCT", a._EXPRESSAO_PEDIDOS_RESUMO)
            self.assertEqual(a._CONDICAO_UNICO, "COALESCE(d.pedidos, 0) > 0")
            self.assertIn("NOT EXISTS", a._SQL_EXCLUSAO)
            self.assertNotIn("aviso_homologacao", a.status_fonte())


if __name__ == "__main__":
    unittest.main()
