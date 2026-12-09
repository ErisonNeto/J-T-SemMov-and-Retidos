# -*- coding: utf-8 -*-
"""SQL de auditoria deve diferenciar retencao X do atraso pela data N."""
import contextlib
import io
import unittest

from auditar_criterios_operacionais import (
    RETIDOS_X_VS_N_SQL, SEM_MOV_FAIXAS_SQL, CONSISTENCIA_VIEW_SQL,
    auditoria
)


class CursorFake:
    def __init__(self):
        self.query = ""
        self.queries = []

    def execute(self, sql):
        self.query = sql
        self.queries.append(sql)

    def fetchone(self):
        return ("jt_indicadores",)

    def fetchall(self):
        if self.query == SEM_MOV_FAIXAS_SQL:
            return [("Exceed 4 days with no track", 8, 5, 6)]
        if self.query == RETIDOS_X_VS_N_SQL:
            return [("2026-11-23", 20, 20, 18, 2, 11, 10,
                     6, 5, 9, 7, 6)]
        if self.query == CONSISTENCIA_VIEW_SQL:
            return [
                ("sem_mov", 10, 8, 16, 7, 5, 1, 0),
                ("retidos", 20, 18, 24, 13, 10, 4, 0),
            ]
        raise AssertionError("Consulta inesperada")


class TestAuditoriaCriterios(unittest.TestCase):
    def test_sql_separa_coluna_x_de_data_prevista_e_nao_exclui_outlet(self):
        sql = RETIDOS_X_VS_N_SQL
        self.assertIn("dados_originais->>'X'", sql)
        self.assertIn("atraso_dias >= 3", sql)
        self.assertIn("dias_retencao_x >= 3", sql)
        self.assertIn("dias_retencao_x >= 4", sql)
        self.assertIn("GROUP BY data ORDER BY data", sql)
        self.assertNotIn("outlet", sql.lower())
        self.assertNotIn("DELETE", sql.upper())
        self.assertIn("COUNT(DISTINCT remessa)", sql)
        self.assertIn("dados_originais->>'O'", SEM_MOV_FAIXAS_SQL)
        try:
            from pglast import parse_sql
        except ImportError:
            pass
        else:
            for query in (RETIDOS_X_VS_N_SQL, SEM_MOV_FAIXAS_SQL,
                          CONSISTENCIA_VIEW_SQL):
                parse_sql(query)

    def test_auditoria_relata_divergencia_sem_escrever(self):
        c = CursorFake()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            auditoria(c)
        self.assertIn("X difere de N=9", out.getvalue())
        self.assertIn("nao homologacao", out.getvalue())
        self.assertEqual(len(c.queries), 4)
        self.assertTrue(all("INSERT" not in sql.upper() for sql in c.queries))


if __name__ == "__main__":
    unittest.main()
