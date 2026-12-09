# -*- coding: utf-8 -*-
"""Regressao da auditoria Retidos/SEM MOV no recorte exato de Orlean."""
import io
from contextlib import redirect_stdout
import unittest

from auditar_recorte_orlean_retidos import (
    RETIDOS_ORLEAN_SQL, RETIDOS_FORMATOS_X_SQL,
    SEM_MOV_AGING_O_SQL, executar
)


class CursorFalso:
    def __init__(self):
        self.sqls = []
        self.sql = None

    def execute(self, sql):
        self.sql = sql
        self.sqls.append(sql)

    def fetchone(self):
        return ("jt_indicadores",)

    def fetchall(self):
        if self.sql == RETIDOS_ORLEAN_SQL:
            return [("2026-11-27", 5, 4, 1, 3, 2, 1, 1, 4, 3, 2)]
        if self.sql == RETIDOS_FORMATOS_X_SQL:
            return [("(vazio)", 1)]
        if self.sql == SEM_MOV_AGING_O_SQL:
            return [("Exceed 3 days with no track", 7, 4, 3, 0)]
        raise AssertionError("Consulta inesperada")


class TestOrleanAudit(unittest.TestCase):
    def test_mantem_scope_e_campos_separados(self):
        self.assertIn("jt_reconstrucao.painel_detalhe_v1", RETIDOS_ORLEAN_SQL)
        self.assertIn("r.data = v.data AND r.remessa = v.remessa", RETIDOS_ORLEAN_SQL)
        self.assertIn("WHERE v.indicador='retidos'", RETIDOS_ORLEAN_SQL)
        self.assertIn("dados_originais->>'X'", RETIDOS_ORLEAN_SQL)
        self.assertIn("dias_x >= 3", RETIDOS_ORLEAN_SQL)
        self.assertIn("atraso_dias >= 4", RETIDOS_ORLEAN_SQL)
        self.assertIn("COUNT(DISTINCT remessa)", RETIDOS_ORLEAN_SQL)
        self.assertIn("dados_originais->>'O'", SEM_MOV_AGING_O_SQL)
        self.assertIn("texto_x !~*", RETIDOS_FORMATOS_X_SQL)
        self.assertNotIn("OUTLET", RETIDOS_ORLEAN_SQL.upper())
        try:
            from pglast import parse_sql
        except ImportError:
            return
        for sql in (RETIDOS_ORLEAN_SQL, RETIDOS_FORMATOS_X_SQL, SEM_MOV_AGING_O_SQL):
            parse_sql(sql)

    def test_ambos_kpis_seguem_intocados(self):
        cur = CursorFalso()
        with redirect_stdout(io.StringIO()) as stream:
            totais = executar(cur)
        self.assertEqual(totais[0], 5)
        self.assertEqual(totais[2], 1)
        self.assertEqual(totais[3], 3)
        self.assertEqual(totais[5], 1)
        self.assertIn("NENHUM KPI FOI ALTERADO", stream.getvalue())
        self.assertEqual(len(cur.sqls), 4)
        for sql in cur.sqls:
            self.assertFalse(any(cmd in sql.upper() for cmd in
                                ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE")))


if __name__ == "__main__":
    unittest.main()
