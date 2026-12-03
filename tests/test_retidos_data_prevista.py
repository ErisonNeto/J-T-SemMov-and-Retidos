"""Retidos JMS: A remessa unica, C/D base, N prevista, U/V motivos."""
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from importar_excel import (
    localizar_layout_retidos, retidos_records,
    processar_arquivo, resolver_base_retidos, _indice_nomes_gestao,
)

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
GESTAO = {
    "961446": {
        "base_nome_gestao": "LRJ-AP", "rm": "ORLEAN",
        "sc": "Coordenador Teste", "uf": "AP", "regional": "GP-PA",
    },
    "961999": {
        "base_nome_gestao": "BASE DIFERENTE", "rm": "ORLEAN",
        "sc": "Outro S/C", "uf": "PA", "regional": "GP-PA",
    },
}


def criar_xlsx(pasta, duplicado=False, divergente=False):
    destino = Path(pasta) / (
        "Estatística de itens retidos na base (dias corridos)"
        "(Detalhes)33620020261201115444.xlsx"
    )
    cab = {
        "A": "Número da Remessa", "B": "Pedidos",
        "C": "Nome da base de entrega",
        "D": "Código da base de entrega",
        "L": "Horário de Coleta",
        "N": "Data prevista de entrega",
        "U": "Tipos de problemas de primeiro nível",
        "V": "Tipos de problemas de segundo nível",
        "X": "Tempo de retenção",
    }

    def celula(col, n, value, string=False):
        if string:
            return (
                f'<c r="{col}{n}" t="inlineStr"><is><t>'
                f'{escape(str(value))}</t></is></c>'
            )
        return f'<c r="{col}{n}"><v>{value}</v></c>'

    def row(n, valores):
        return f'<row r="{n}">' + "".join(
            celula(c, n, v, isinstance(v, str))
            for c,v in valores.items()
        ) + "</row>"

    def serial(d):
        return (d - date(1899,12,30)).days

    c_nome = "BASE DIFERENTE" if divergente else "LRJ-AP"
    linhas = [
        row(1, cab),
        row(2, {
            "A":"888002771086416", "B":999, "C":c_nome, "D":961446.0,
            "L":serial(date(2026,11,27)), "N":serial(date(2026,11,23)),
            "U":"Problema 1", "V":"Problema 2", "X":"99天滞留",
        }),
        row(3, {
            "A":"888002795581762", "B":350, "C":"LRJ-AP", "D":961446.0,
            "L":serial(date(2026,11,27)), "N":serial(date(2026,11,29)),
            "U":"", "V":"", "X":"15天滞留",
        }),
    ]
    if duplicado:
        linhas.append(row(4, {
            "A":"888002771086416", "B":10, "C":"LRJ-AP", "D":961446.0,
            "L":serial(date(2026,11,27)), "N":serial(date(2026,11,23)),
            "U":"Problema 1", "V":"Problema 2", "X":"100天滞留",
        }))

    xml = (
        f'<worksheet xmlns="{NS}"><sheetData>'
        f'{"".join(linhas)}</sheetData></worksheet>'
    )
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", xml)
    return destino


class TestRetidosDataPrevista(unittest.TestCase):
    def test_colunas_jms_e_aging_por_prazo(self):
        with tempfile.TemporaryDirectory() as pasta:
            caminho = criar_xlsx(pasta)
            _, _, mapa = localizar_layout_retidos(caminho)
            self.assertEqual(mapa["remessa"], "A")
            self.assertEqual(mapa["base_nome"], "C")
            self.assertEqual(mapa["base_codigo"], "D")
            self.assertEqual(mapa["data_prevista_entrega"], "N")
            self.assertEqual(mapa["motivo_1"], "U")
            self.assertEqual(mapa["motivo_2"], "V")
            r = list(retidos_records(caminho, GESTAO, date(2026,11,27)))
            self.assertEqual(len(r), 2)
            self.assertEqual([x["pedidos"] for x in r], [1, 1])
            self.assertEqual([x["aging_valor"] for x in r], [4, 0])
            self.assertEqual(r[0]["base_codigo"], "961446")
            self.assertEqual(r[0]["sc"], "Coordenador Teste")
            self.assertIn("Nivel 1: Problema 1", r[0]["motivo"])
            self.assertIn("Nivel 2: Problema 2", r[0]["motivo"])
            self.assertEqual(r[0]["acima_3"], 1)
            self.assertEqual(r[1]["acima_3"], 0)

    def test_mesma_remessa_duplicada_no_dia_so_conta_uma_vez(self):
        with tempfile.TemporaryDirectory() as pasta:
            caminho = criar_xlsx(pasta, duplicado=True)
            r = list(retidos_records(caminho, GESTAO, date(2026,11,27)))
            self.assertEqual(len(r), 3)
            linhas, pedidos, enviados, sem_gestao = processar_arquivo(
                caminho, "retidos", date(2026,11,27), GESTAO, None, True
            )
            self.assertEqual((linhas, pedidos, enviados, sem_gestao), (2,2,2,0))

    def test_nome_c_contradiz_codigo_d_bloqueia(self):
        with tempfile.TemporaryDirectory() as pasta:
            caminho = criar_xlsx(pasta, divergente=True)
            with self.assertRaisesRegex(ValueError, "aponta outra base"):
                list(retidos_records(caminho, GESTAO, date(2026,11,27)))

    def test_nome_c_sem_codigo_d_pode_resolver_pelo_nome(self):
        indice = _indice_nomes_gestao(GESTAO)
        codigo, nome = resolver_base_retidos("", "LRJ-AP", GESTAO, indice)
        self.assertEqual((codigo, nome), ("961446", "LRJ-AP"))


if __name__ == "__main__":
    unittest.main()
