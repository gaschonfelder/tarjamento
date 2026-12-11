"""Números de formato fixo que não são dado pessoal (Fase 21, A13).

Chave de acesso de NF-e e linha digitável de boleto são longas sequências de
dígitos. Dentro delas os detectores acham CPF, CNPJ, CNS, título e cartão
(Luhn) por coincidência: em 2000 chaves de NF-e aleatórias, 19% davam um
cartão de crédito. Cada um vira um clique a mais na revisão.

Aqui só se reconhece o formato inteiro, que é rígido. Qualquer entidade
inteiramente dentro de um deles é descartada. Uma entidade que só encosta
(começa antes ou termina depois) fica: aí o formato não explica o número.
"""

from __future__ import annotations

import re

__all__ = ["trechos_de_formato_fixo"]

_FIM = r"(?!\d)"
_INICIO = r"(?<!\d)"

_FORMATOS = re.compile(
    "|".join(
        [
            # chave de acesso da NF-e: 44 dígitos, corridos ou em grupos de 4
            rf"{_INICIO}\d{{44}}{_FIM}",
            rf"{_INICIO}\d{{4}}(?:[  ]\d{{4}}){{10}}{_FIM}",
            # linha digitável de boleto bancário (47 dígitos)
            rf"{_INICIO}\d{{5}}\.\d{{5}}\s+\d{{5}}\.\d{{6}}\s+\d{{5}}\.\d{{6}}\s+\d\s+\d{{14}}{_FIM}",
            rf"{_INICIO}\d{{47}}{_FIM}",
            # boleto de arrecadação/convênio (48 dígitos em 4 blocos de 11 + DV)
            rf"{_INICIO}\d{{11}}[- ]?\d(?:\s+\d{{11}}[- ]?\d){{3}}{_FIM}",
            rf"{_INICIO}\d{{48}}{_FIM}",
        ]
    )
)


def trechos_de_formato_fixo(texto: str) -> list[tuple[int, int]]:
    """Os trechos de ``texto`` que são chave de NF-e ou linha de boleto."""
    return [m.span() for m in _FORMATOS.finditer(texto)]
