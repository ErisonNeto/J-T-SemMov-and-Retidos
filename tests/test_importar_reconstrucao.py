# -*- coding: utf-8 -*-
"""Testes offline para importar_reconstrucao; NUNCA acessa PostgreSQL."""
import tempfile
from datetime import date
from pathlib import Path
import unittest
import zipfile

import importar_reconstrucao as i


def xlsx_minimo(path, linhas):
    """Escreve sheet XML suficiente para testar o leitor streaming (sem Excel)."""
    def cel(col, num, val):
        from xml.sax.saxutils import escape
        return (
            f'<c r="{col}{num}" t="inlineStr"><is><t>'
            f'{escape(str(val))}</t></is></c>'
        )
    dados = "".join(
        f'<row r="{j}">'
        + "".join(cel(k, j, v) for k, v in linha.items())
        + "</row>"
        for j, linha in enumerate(linhas, start=1)
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>' + dados + '</sheetData></worksheet>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", xml)


class TestReconstrucao(unittest.TestCase):
    def test_conflitos_duplicidade_falham_fechado(self):
        for indicador in ("sem_mov", "retidos"):
            with self.subTest(indicador=indicador):
                mesma_fonte, ja_importada = i.consultas_conflito(indicador)
                self.assertIn("GROUP BY data, remessa", mesma_fonte)
                self.assertIn("COUNT(DISTINCT ROW(", mesma_fonte)
                self.assertIn(" > 1", mesma_fonte)
                self.assertIn("IS DISTINCT FROM", ja_importada)
                self.assertIn(f"jt_reconstrucao.{indicador}", ja_importada)
                self.assertIn("atual.data = s.data", ja_importada)
                try:
                    from pglast import parse_sql
                except ImportError:
                    pass
                else:
                    parse_sql(mesma_fonte)
                    parse_sql(ja_importada)
        self.assertIn("ultima_movimentacao", i.consultas_conflito("sem_mov")[0])
        self.assertIn("prevista_entrega", i.consultas_conflito("retidos")[0])
        # A mesma remessa pode representar pesos de pedidos diferentes
        # (C para Sem Mov, B para Retidos). Nao ignorar a divergencia.
        for indicador, coluna in (("sem_mov", "C"), ("retidos", "B")):
            dentro, existente = i.consultas_conflito(indicador)
            self.assertIn(f"dados_originais->>'{coluna}'", dentro)
            self.assertIn(f"s.dados_originais->>'{coluna}'", existente)
            self.assertIn(f"atual.dados_originais->>'{coluna}'", existente)
        with self.assertRaises(ValueError):
            i.consultas_conflito("fonte_invalida")

    def test_retidos_exige_data_com_evidencia_por_arquivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "datas.csv"
            nome = "retidos20261203115552.xlsx"
            cabe = (
                "arquivo_xlsx;data_real_confirmada_no_jms;evidencia_jms\n"
            )
            p.write_text(cabe + f"{nome};2026-12-02;JMS consulta D-1\n",
                         encoding="utf-8-sig")
            datas = i.ler_datas_retidos_confirmadas(
                p, [Path(tmp) / nome]
            )
            self.assertEqual(datas[nome], date(2026, 12, 2))

            with self.assertRaisesRegex(ValueError, "nao confirmadas"):
                i.ler_datas_retidos_confirmadas(p, [
                    Path(tmp) / "outro_retidos.xlsx"
                ])

            p.write_text(cabe + f"{nome};2026-12-02;\n",
                         encoding="utf-8-sig")
            with self.assertRaisesRegex(ValueError, "obrigatorias juntas"):
                i.ler_datas_retidos_confirmadas(p, [Path(tmp) / nome])

    def test_retidos_ignora_data_de_exportacao_no_nome(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "datas.csv"
            nome = "Retidos33620020261203115326.xlsx"
            p.write_text(
                "arquivo_xlsx;data_real_confirmada_no_jms;evidencia_jms\n"
                f"{nome};2026-11-23;Filtro JMS 23-11\n",
                encoding="utf-8",
            )
            result = i.ler_datas_retidos_confirmadas(p, [Path(tmp) / nome])
            self.assertEqual(result[nome], date(2026, 11, 23))

    def test_sem_mov_usa_A_B_K_M_e_nunca_N_como_aging(self):
        row = {
            "A": "2026-11-23", "B": "888002834952817",
            "C": "999", "I": "999999", "J": "OUTRA BASE",
            "K": "Recebimento", "M": "2026-11-20",
            "N": "F ARS 09-TO", "U": "961560 - ARS-TO",
            "O": "Exceed 2 days with no track",
        }
        vals, falta = i.montar_registro(
            "sem_mov", row, "sheet1", 2, "fonte.xlsx",
            date(2026, 11, 23), None
        )
        self.assertEqual(vals[0], date(2026, 11, 23))
        self.assertEqual(vals[1], "888002834952817")
        self.assertEqual(vals[2], "961560")
        self.assertEqual(vals[5], "Recebimento")
        self.assertEqual(vals[7], 3)  # A-M, NAO os 9 de N
        self.assertFalse(falta)

    def test_sem_mov_calcula_por_M_com_N_proxima_parada(self):
        vals, falta = i.montar_registro(
            "sem_mov",
            {"A": "2026-11-28", "B": "888002834952817",
             "U": "ARS-TO", "M": "2026-11-23", "K": "teste",
             "N": "F ARS 02-TO", "O": "Exceed 4 days with no track"},
            "sheet1", 2, "f.xlsx", date(2026, 11, 23), None
        )
        self.assertEqual(vals[7], 5)
        self.assertEqual(vals[8], "A-M (N=proxima_parada; O=faixa)")
        self.assertFalse(falta)

    def test_retidos_usa_A_C_D_N_U_V_e_nao_B_X(self):
        vals, falta = i.montar_registro(
            "retidos", {
                "A": "888002834952817", "B": "999",
                "C": "ARS-TO", "D": "961560",
                "N": "2026-11-22", "U": "Problema n1",
                "V": "Problema n2", "X": "90"
            },
            "sheet1", 2, "retido.xlsx",
            date(2026, 11, 23), date(2026, 11, 27),
        )
        self.assertEqual(vals[0], date(2026, 11, 27))
        self.assertEqual(vals[1], "888002834952817")
        self.assertEqual(vals[2], "961560")
        self.assertEqual(vals[5], 5)  # atraso por N, NAO X
        self.assertEqual(vals[6], "Problema n1")
        self.assertFalse(falta)

    def test_read_xlsx_sem_mov_e_ignora_zip_externo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "sem_mov").mkdir()
            (base / "retidos").mkdir()
            path = (base / "sem_mov" /
                    "Monitoramento de movimentação em tempo real (novo)(Detalhes)20261203120000.xlsx")
            xlsx_minimo(path, [
                {"A": "Data", "B": "Número da Remessa",
                 "K": "Tipo última operação", "M": "Data última movimentação",
                 "N": "Próxima parada", "O": "Aging",
                 "U": "Unidade Responsável"},
                {"A": "2026-11-23", "B": "888002834952817",
                 "K": "Ultima", "M": "2026-11-22",
                 "N": "F ARS 09-TO", "O": "Exceed 1 day with no track",
                 "U": "961560"},
            ])
            registros = list(i.fonte_xlsx(path, "sem_mov"))
            self.assertEqual(len(registros), 1)
            self.assertEqual(registros[0][2]["B"], "888002834952817")
            (base / "sem_mov.zip").write_bytes(b"conteudo ignora")
            grupos = i.somente_xlsx(base, "20261203", estrito=False)
            self.assertEqual(grupos["sem_mov"], [path])
            self.assertEqual(grupos["retidos"], [])
            with self.assertRaisesRegex(RuntimeError, "esperados 10"):
                i.somente_xlsx(base, "20261203", estrito=True)


if __name__ == "__main__":
    unittest.main()
