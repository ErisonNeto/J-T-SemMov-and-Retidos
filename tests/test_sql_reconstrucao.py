# -*- coding: utf-8 -*-
"""Evita regressao de SQL quebrado que passa no lint Python mas falha na VM."""
from pathlib import Path
import unittest

from pglast import parse_sql

SQL = (Path(__file__).resolve().parents[1]
       / "sql" / "painel_reconstrucao_v1.sql")


class TestSqlReconstrucao(unittest.TestCase):
    def test_sql_postgresql_parseia(self):
        sql = SQL.read_text(encoding="utf-8")
        statements = parse_sql(sql)
        self.assertEqual(
            len(statements), 2,
            "Esperado CREATE SCHEMA e uma unica CREATE MATERIALIZED VIEW"
        )

    def test_condicao_de_pedidos_completa(self):
        sql = SQL.read_text(encoding="utf-8")
        self.assertIn(
            "WHEN f.pedidos_txt ~ '^[0-9]+([.,]0+)?$'", sql
        )
        self.assertEqual(sql.count("AS pedidos,"), 1)
        self.assertEqual(sql.count("FROM fonte AS f"), 1)
        self.assertEqual(sql.count("WITH NO DATA;"), 1)
        self.assertEqual(sql.count("a.tipo IN ('Avaria'"), 1)

    def test_diagnostico_eh_select_no_sql_real(self):
        from diagnosticar_pedidos_jms import query_fonte
        # Subconsulta em READ ONLY: o diagnostico nao cria a view.
        consulta = """
            SELECT indicador, data, COUNT(*) FROM (
        """ + query_fonte() + """
            ) AS painel GROUP BY indicador, data
        """
        parse_sql(consulta)
        self.assertIn("WHERE NULLIF(BTRIM(f.remessa), '') IS NOT NULL", consulta)

    def test_sem_atualizacao_de_producao(self):
        sql = SQL.read_text(encoding="utf-8").upper()
        self.assertNotIn("UPDATE PUBLIC.", sql)
        self.assertNotIn("DELETE FROM", sql)
        self.assertNotIn("DROP TABLE", sql)


if __name__ == "__main__":
    unittest.main()
