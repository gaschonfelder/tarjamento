"""Quais caracteres de um CPF ficam ocultos na tarja parcial.

Política da Fase 9 (``DECISOES.md``; Manual de Pseudonimização da FUNSERV,
jun/2026, item 2.5): o CPF sai como ``***.456.789-**`` — os 3 primeiros e os
2 últimos dígitos ocultos, os 6 do meio e a pontuação visíveis.
:func:`cpf_char_indices_to_hide` devolve os ÍNDICES desses dígitos no texto
original, que é o que a redação por caractere
(``redator.pdf.pipeline.bboxes_for_entity``) precisa para tarjar só eles.
"""

from __future__ import annotations

__all__ = ["cpf_char_indices_to_hide"]

#: Índices DENTRO DA SEQUÊNCIA DE 11 DÍGITOS (não do texto com pontuação) que
#: ficam ocultos: os 3 primeiros e os 2 últimos. Os 6 do meio — índices 3 a
#: 8 — permanecem visíveis. Fonte única da regra.
_INDICES_OCULTOS_NOS_DIGITOS = (0, 1, 2, 9, 10)


def _posicoes_dos_digitos(cpf: str) -> list[int]:
    """Os índices de ``cpf`` que são dígitos, na ordem em que aparecem.

    Levanta se não houver exatamente 11 — um CPF, com ou sem pontuação, tem
    sempre 11 dígitos.
    """
    posicoes = [indice for indice, char in enumerate(cpf) if char.isdigit()]
    if len(posicoes) != 11:
        raise ValueError(f"CPF deve ter 11 dígitos, recebido {len(posicoes)}: {cpf!r}")
    return posicoes


def cpf_char_indices_to_hide(cpf: str) -> list[int]:
    """Os índices de ``cpf`` (com pontuação, se houver) a deixar OCULTOS.

    Os 3 primeiros e os 2 últimos dígitos, em posições do texto original.
    Pontuação nunca entra: só índices de dígitos podem aparecer aqui.
    """
    posicoes = _posicoes_dos_digitos(cpf)
    return sorted(posicoes[i] for i in _INDICES_OCULTOS_NOS_DIGITOS)
