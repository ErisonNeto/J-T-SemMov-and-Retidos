# -*- coding: utf-8 -*-
"""Testes locais: Outlet da reconstrução, sem acessar a VM."""
from datetime import date
from pathlib import Path
import tempfile
import unittest

from openpyxl import Workbook

import importar_volume_reconstrucao as imp


class TestOutletReconstrucao(unittest.TestCase):
    def _arquivo(self, pasta, duplicado=False):
        file = Path(pasta) / "outlet_teste.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.append([
            "Data", "Nome da regional", "Código da Regional", "Nome do franqueado",
            "Número do franqueado", "Estado", "Cidade", "Município",
            "Nome da filial", "Código da base", "Quantidade coletada",
            "Quantidade expedida", "Quantidade recebida",
            "Quantidade com saída para entrega",
            "Quantidade entregue com assinatura",
        ])
        ws.append([
            date(2026, 11, 23), "GP", "520000", "GP-PA", "866603",
            "PA", "Belém", "MARCO", "F PDR-PA", "961360", 2, 3, 4, 5, 6,
        ])
        ws.append([
            date(2026, 11, 24), "GP", "520000", "GP-PA", "866603",
            "PA", "Belém", "MARCO", "F PDR-PA", "961360", 7, 8, 9, 10, 11,
        ])
        if duplicado:
            ws.append([
                date(2026, 11, 23), "GP", "520000", "GP-PA", "866603",
                "PA", "Belém", "MARCO", "F PDR-PA", "961360", 2, 3, 4, 5, 6,
            ])
        wb.save(file)
        return file

    def test_leitura_confere_datas_codigos_e_j_m(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._arquivo(tmp)
            regs, byfr, datas = imp.extrair(p)
            self.assertEqual(len(regs), 2)
            self.assertEqual(regs[0][0], date(2026, 11, 23))
            self.assertEqual(regs[0][1], "961360")
            self.assertEqual(regs[0][6], 2)  # J=coleta
            self.assertEqual(regs[0][9], 5)  # M=saida entrega
            self.assertEqual(byfr["GP-PA"][1:], [9, 15])
            self.assertEqual(len(datas), 2)

    def test_duplicado_data_base_e_bloqueado(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._arquivo(tmp, duplicado=True)
            with self.assertRaisesRegex(ValueError, "Duplicidade"):
                imp.extrair(p)

    def test_numero_fora_do_padrao(self):
        self.assertEqual(imp.numero("1.234"), 1234)
        self.assertEqual(imp.numero("1,234"), 1234)
        with self.assertRaises(ValueError):
            imp.numero("-1")

    def test_data_xlsx_em_serial(self):
        self.assertEqual(imp.dia(46349), date(2026, 11, 23))


if __name__ == "__main__":
    unittest.main()
