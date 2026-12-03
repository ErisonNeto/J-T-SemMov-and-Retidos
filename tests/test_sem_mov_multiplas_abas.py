"""Regressao Sem Mov: layout A/B/K/M/N/U, sem usar C/I/J/O."""
import tempfile
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from importar_excel import (
    localizar_layout_sem_mov, mapear_abas_sem_mov,
    sem_mov_records, processar_arquivo, resolver_unidade_sem_mov,
)

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def arquivo_falso(pasta, dias, repetir=False, v_cab="Unidade Responsável"):
    destino = Path(pasta) / (
        "Monitoramento de movimentação em tempo real (novo)(Detalhes)"
        "33620020261201090000.xlsx"
    )
    cabecalhos = {
        "A": "Data do relatório", "B": "Número da Remessa",
        "C": "Pedidos", "I": "Código da base mais recente",
        "J": "Nome da base mais recente", "K": "Tipo da última operação",
        "M": "Data da última movimentação", "N": "Dias sem movimento",
        "O": "Aging antigo", "U": v_cab,
    }

    def celula(letra, linha, valor, texto=False):
        if texto:
            return (
                f'<c r="{letra}{linha}" t="inlineStr"><is>'
                f'<t>{escape(str(valor))}</t></is></c>'
            )
        return f'<c r="{letra}{linha}"><v>{valor}</v></c>'

    with zipfile.ZipFile(destino, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for numero, dia in enumerate(dias, 1):
            dias_linha = dia if isinstance(dia, list) else [dia] * 12
            cabecalho = "".join(
                celula(col, 1, nome, texto=True)
                for col, nome in cabecalhos.items()
            )
            linhas = [f'<row r="1">{cabecalho}</row>']
            for r in range(2, 14):
                d = dias_linha[r - 2]
                serial = (d - date(1899, 12, 30)).days
                dias_antes = d - timedelta(days=5)
                remessa = 999000000000000 + (0 if repetir else numero * 100) + r
                dados = (
                    celula("A", r, serial),
                    celula("B", r, str(remessa), texto=True),
                    celula("C", r, "999"), # nunca usar C como quantidade
                    celula("I", r, "961999"), # base errada, nunca usar I/J
                    celula("J", r, "Base mais recente ERRADA", texto=True),
                    celula("K", r, "Recebimento na base", texto=True),
                    celula("M", r, dias_antes.isoformat(), texto=True),
                    celula("N", r, "5"), # aging escolhido
                    celula("O", r, "99"), # aging antigo incorreto
                    celula("U", r, "961001"),
                )
                linhas.append(f'<row r="{r}">{"".join(dados)}</row>')
            xml = (
                f'<worksheet xmlns="{NS}"><sheetData>'
                f'{"".join(linhas)}</sheetData></worksheet>'
            )
            z.writestr(f"xl/worksheets/sheet{numero}.xml", xml)
    return destino


GESTAO = {
    "961001": {
        "base_nome_gestao": "BASE RESPONSAVEL CORRETA",
        "rm": "ORLEAN", "sc": "S/C Teste", "uf": "TO",
    }
}


class TestSemMovLayoutNovo(unittest.TestCase):
    def test_tres_dias_abas_e_nova_base(self):
        with tempfile.TemporaryDirectory() as pasta:
            dias = [date(2026, 11, 27), date(2026, 11, 28),
                    date(2026, 11, 29)]
            path = arquivo_falso(pasta, dias)
            self.assertEqual(
                mapear_abas_sem_mov(path),
                {
                    "2026-11-27": ["xl/worksheets/sheet1.xml"],
                    "2026-11-28": ["xl/worksheets/sheet2.xml"],
                    "2026-11-29": ["xl/worksheets/sheet3.xml"],
                },
            )
            for dia in dias:
                with self.subTest(dia=dia):
                    regs = list(sem_mov_records(path, GESTAO, dia))
                    self.assertEqual(len(regs), 12)
                    self.assertTrue(all(r["base_codigo"] == "961001" for r in regs))
                    self.assertTrue(all(r["sc"] == "S/C Teste" for r in regs))
                    self.assertTrue(all(r["pedidos"] == 1 for r in regs))
                    self.assertTrue(all(r["aging_valor"] == 5 for r in regs))
                    self.assertTrue(all(r["motivo"] == "Recebimento na base" for r in regs))
                    a, pedidos, _, sem_gestao = processar_arquivo(
                        path, "sem_mov", dia, GESTAO, None, True
                    )
                    self.assertEqual((a, pedidos, sem_gestao), (12, 12, 0))

    def test_duas_abas_mesmo_dia_remessas_repetidas_nao_duplicam(self):
        with tempfile.TemporaryDirectory() as pasta:
            dia = date(2026, 11, 30)
            path = arquivo_falso(pasta, [dia, dia], repetir=True)
            self.assertEqual(len(mapear_abas_sem_mov(path)[dia.isoformat()]), 2)
            rows = list(sem_mov_records(path, GESTAO, dia))
            self.assertEqual(len(rows), 24)
            linhas, pedidos, _, sem_gestao = processar_arquivo(
                path, "sem_mov", dia, GESTAO, None, True
            )
            self.assertEqual((linhas, pedidos, sem_gestao), (12, 12, 0))

    def test_varios_dias_misturados_em_aba(self):
        with tempfile.TemporaryDirectory() as pasta:
            a, b, c = date(2026,11,27), date(2026,11,28), date(2026,11,29)
            path = arquivo_falso(pasta, [
                [a]*7 + [b]*5, [b]*6 + [c]*6, [c]*12,
            ])
            self.assertEqual(mapear_abas_sem_mov(path), {
                "2026-11-27": ["xl/worksheets/sheet1.xml"],
                "2026-11-28": ["xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"],
                "2026-11-29": ["xl/worksheets/sheet2.xml", "xl/worksheets/sheet3.xml"],
            })
            for dia, esperado in ((a,7),(b,11),(c,18)):
                self.assertEqual(len(list(sem_mov_records(path, GESTAO, dia))), esperado)

    def test_sem_v_responsavel_reprovado(self):
        with tempfile.TemporaryDirectory() as pasta:
            path = arquivo_falso(pasta, [date(2026,11,27)],
                                 v_cab="Código da base mais recente")
            with self.assertRaisesRegex(ValueError, "layout A/B/K/M/N/U"):
                localizar_layout_sem_mov(path)

    def test_proc_nome_exato_e_nao_inferir_base_mais_recente(self):
        cod, _ = resolver_unidade_sem_mov("BASE RESPONSAVEL CORRETA", GESTAO)
        self.assertEqual(cod, "961001")
        cod, nome = resolver_unidade_sem_mov("BASE NACIONAL DESCONHECIDA", GESTAO)
        self.assertEqual(cod, "")
        self.assertEqual(nome, "BASE NACIONAL DESCONHECIDA")

    def test_dia_ausente_bloqueado(self):
        with tempfile.TemporaryDirectory() as pasta:
            path = arquivo_falso(pasta, [date(2026, 11, 27)])
            with self.assertRaisesRegex(ValueError, "nao possui dados"):
                list(sem_mov_records(path, GESTAO, date(2026,11,30)))


if __name__ == "__main__":
    unittest.main()
