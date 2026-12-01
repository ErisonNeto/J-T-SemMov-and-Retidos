"""Regressao: JMS exporta Sem Mov 27/28/29 em tres worksheets."""
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from importar_excel import (
    mapear_abas_sem_mov, sem_mov_records, processar_arquivo,
)

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def arquivo_falso(pasta, dias):
    destino = Path(pasta) / "Monitoramento de movimentação em tempo real (novo)(Detalhes)33620020261201090000.xlsx"
    cabecalhos = {
        "A": "Data", "B": "Número da Remessa", "C": "Pedidos",
        "I": "Código da base mais recente",
        "J": "Nome da base mais recente", "O": "Aging",
        "T": "Nome de pacote problemático",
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
                serial = (dias_linha[r - 2] - date(1899, 12, 30)).days
                dados = (
                    celula("A", r, serial),
                    celula("B", r, str(999000000000000 + numero * 100 + r)),
                    celula("C", r, "1"),
                    celula("I", r, "961001"),
                    celula("J", r, "Base Teste", texto=True),
                    celula("O", r, "Exceed 4 days with no track", texto=True),
                )
                linhas.append(f'<row r="{r}">{"".join(dados)}</row>')
            xml = (
                f'<worksheet xmlns="{NS}"><sheetData>'
                f'{"".join(linhas)}</sheetData></worksheet>'
            )
            z.writestr(f"xl/worksheets/sheet{numero}.xml", xml)
    return destino


class TestSemMovMultiplasAbas(unittest.TestCase):
    def test_tres_dias_num_arquivo_sem_perder_28_29(self):
        with tempfile.TemporaryDirectory() as pasta:
            dias = [date(2026, 11, 27), date(2026, 11, 28),
                    date(2026, 11, 29)]
            path = arquivo_falso(pasta, dias)
            mapa = mapear_abas_sem_mov(path)
            self.assertEqual(
                mapa, {
                    "2026-11-27": ["xl/worksheets/sheet1.xml"],
                    "2026-11-28": ["xl/worksheets/sheet2.xml"],
                    "2026-11-29": ["xl/worksheets/sheet3.xml"],
                }
            )
            gestao = {"961001": {"rm": "ORLEAN", "sc": "S/C Teste", "uf": "PA"}}
            for dia in dias:
                with self.subTest(dia=dia):
                    linhas = list(sem_mov_records(path, gestao, dia))
                    self.assertEqual(len(linhas), 12)
                    self.assertTrue(all(r["data"] == dia.isoformat() for r in linhas))
                    a, pedidos, _, sem_gestao = processar_arquivo(
                        path, "sem_mov", dia, gestao, None, True
                    )
                    self.assertEqual((a, pedidos, sem_gestao), (12, 12, 0))

    def test_duas_abas_mesmo_dia_somadas_com_segurança(self):
        with tempfile.TemporaryDirectory() as pasta:
            dia = date(2026, 11, 30)
            path = arquivo_falso(pasta, [dia, dia])
            self.assertEqual(mapear_abas_sem_mov(path)[dia.isoformat()], [
                "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"
            ])
            gestao = {"961001": {"rm": "ORLEAN", "sc": "Teste"}}
            linhas = list(sem_mov_records(path, gestao, dia))
            self.assertEqual(len(linhas), 24)
            self.assertEqual(len({r["remessa"] for r in linhas}), 24)

    def test_multiplos_dias_misturados_dentro_da_mesma_aba(self):
        with tempfile.TemporaryDirectory() as pasta:
            d27, d28, d29 = (
                date(2026, 11, 27), date(2026, 11, 28), date(2026, 11, 29)
            )
            path = arquivo_falso(pasta, [
                [d27] * 7 + [d28] * 5,
                [d28] * 6 + [d29] * 6,
                [d29] * 12,
            ])
            self.assertEqual(
                mapear_abas_sem_mov(path), {
                    "2026-11-27": ["xl/worksheets/sheet1.xml"],
                    "2026-11-28": [
                        "xl/worksheets/sheet1.xml",
                        "xl/worksheets/sheet2.xml",
                    ],
                    "2026-11-29": [
                        "xl/worksheets/sheet2.xml",
                        "xl/worksheets/sheet3.xml",
                    ],
                }
            )
            gestao = {"961001": {"rm": "ORLEAN", "sc": "Teste"}}
            for dia, esperado in [(d27, 7), (d28, 11), (d29, 18)]:
                with self.subTest(dia=dia):
                    registros = list(sem_mov_records(path, gestao, dia))
                    self.assertEqual(len(registros), esperado)
                    self.assertTrue(
                        all(item["data"] == dia.isoformat()
                            for item in registros)
                    )
                    linhas, pedidos, _, sem_gestao = processar_arquivo(
                        path, "sem_mov", dia, gestao, None, True
                    )
                    self.assertEqual(
                        (linhas, pedidos, sem_gestao),
                        (esperado, esperado, 0)
                    )

    def test_falha_ao_pedir_dia_ausente(self):
        with tempfile.TemporaryDirectory() as pasta:
            path = arquivo_falso(pasta, [date(2026, 11, 27),
                                        date(2026, 11, 28)])
            with self.assertRaisesRegex(ValueError, "nao possui dados"):
                list(sem_mov_records(path, {}, date(2026, 11, 30)))


if __name__ == "__main__":
    unittest.main()
