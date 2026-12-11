"""O rótulo que governa o número logo depois dele (Fases 13 e 14).

Dois usos, nos dois o texto já normalizado (``nº`` virou ``no`` e ``–``
virou ``-``):

- ``COLADO_AO_ROTULO_*``: o número colado ao rótulo por um separador,
  ``CPF-529.982.247-25``. A fronteira comum (``_fronteiras.ANTES``) recusa
  número precedido de letra + separador, para barrar código como
  ``A-52998224725``; quando o que vem antes é o rótulo do tipo, o número é
  aceito;
- :func:`rotulo_que_governa`: o rótulo só "governa" o número se entre os dois
  houver apenas conectivos — espaço, ``:``, ``-``, ``/MF``, ``nº``/``n°``/``no``,
  ``sob o``, ``do titular``. É o que separa ``CPF nº 529.982.247-20`` (um CPF
  digitado errado) de ``CPF nº 529.982.247-25, matrícula 12345678901`` (o
  rótulo é do primeiro número, não da matrícula).

Os rótulos são os do CPF (Fase 13) e os do PIS (Fase 14). A lista de
conectivos é a mesma para os dois.

Para o PIS com DV válido há uma segunda via, mais larga
(:func:`rotulo_ao_lado`): o rótulo pode estar em qualquer ponto da janela de
âncora, com palavras no meio (``PIS do servidor João: ...``), desde que
nenhum dígito o separe do número.
"""

from __future__ import annotations

import re

from ..anchors import janela_de_ancora

__all__ = [
    "COLADO_AO_ROTULO_CPF",
    "COLADO_AO_ROTULO_PIS",
    "ROTULO_CPF",
    "ROTULO_PIS",
    "rotulo_ao_lado",
    "rotulo_que_governa",
]

_CPF = r"(?<![^\W_])(?:C\.P\.F\.?|CPF)"
_PIS = r"(?<![^\W_])(?:PIS/PASEP/NIT|PIS/PASEP|PASEP|PIS|NIT|NIS)"

#: O rótulo terminando exatamente antes do número, colado por um separador
#: (``CPF-``, ``CPF/MF-``, ``C.P.F.-``; ``PIS-``, ``NIT/``). Usar com
#: ``search(texto, 0, inicio_do_numero)``. ``CPE`` é como o OCR costuma ler
#: ``CPF``: vale só aqui, colado ao número, e o DV ainda tem de fechar.
COLADO_AO_ROTULO_CPF = re.compile(
    rf"(?:{_CPF}|(?<![^\W_])CPE)(?:/MF)?[.\-/]\Z", re.IGNORECASE
)
COLADO_AO_ROTULO_PIS = re.compile(rf"{_PIS}[.\-/]\Z", re.IGNORECASE)

#: O rótulo como palavra inteira, para :func:`rotulo_que_governa`.
ROTULO_CPF = re.compile(rf"{_CPF}(?![^\W_])", re.IGNORECASE)
ROTULO_PIS = re.compile(rf"{_PIS}(?![^\W_])", re.IGNORECASE)

#: O que pode haver entre o rótulo e o número, e nada mais.
_CONECTIVOS = re.compile(
    r"(?:\s|:|-|/MF|n[o°]\.?|n\.o|sob o|do titular)*\Z", re.IGNORECASE
)

#: Até onde, antes do número, se procura o rótulo. A mesma janela das âncoras.
_JANELA = 40


def rotulo_que_governa(
    texto: str, inicio: int, rotulo: re.Pattern[str] = ROTULO_CPF
) -> str | None:
    """O ``rotulo`` que governa o número em ``inicio``, ou ``None``.

    É o rótulo mais próximo antes do número, desde que entre os dois só haja
    conectivos e no máximo uma quebra de linha (``CPF:`` no fim de uma linha,
    o número na seguinte). Linha em branco no meio não conta.
    """
    trecho = texto[max(0, inicio - _JANELA) : inicio]
    ultimo = None
    for match in rotulo.finditer(trecho):
        ultimo = match
    if ultimo is None:
        return None
    entre = trecho[ultimo.end() :]
    if entre.count("\n") > 1 or not _CONECTIVOS.match(entre):
        return None
    return ultimo.group()


def rotulo_ao_lado(texto: str, inicio: int, rotulo: re.Pattern[str]) -> str | None:
    """O ``rotulo`` na janela de âncora antes do número, sem dígito no meio.

    A janela é a das âncoras (``anchors.janela_de_ancora``): a linha até o
    número, ou a linha de cima quando o número abre a linha — o cabeçalho
    ``Nome CPF PIS`` sobre a linha de dados. Entre o rótulo mais próximo e o
    número pode haver palavras, mas nenhum dígito: com outro número no meio,
    o rótulo é desse outro (``PIS: 120..., matrícula 747...``).

    Não olha âncora negativa; quem chama confere (Fase 14).
    """
    trecho = janela_de_ancora(texto, inicio)
    ultimo = None
    for match in rotulo.finditer(trecho):
        ultimo = match
    if ultimo is None:
        return None
    if any(char.isdigit() for char in trecho[ultimo.end() :]):
        return None
    return ultimo.group()
