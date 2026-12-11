"""Troca de tipo pelo revisor: que tipo uma entidade detectada pode virar.

O detector às vezes acerta o dado e erra o tipo: um número de 11 dígitos que
fecha o DV de CPF e o de PIS vai para o tipo do rótulo mais próximo, e o
rótulo pode enganar (``CPF/PIS:``, cabeçalho de tabela). A política de
redação é por tipo, e a geometria também: CPF em PDF nativo sai parcial
(``***.456.789-**``), os demais saem inteiros. Corrigir o tipo é, portanto,
corrigir a tarja.

**A regra é estreita de propósito.** :func:`tipos_permitidos` é o ponto
único que diz o que pode virar o quê, e o servidor o recalcula na
exportação — nunca confia no que a interface ofereceu:

- só entre :data:`TIPOS_TROCAVEIS`, identificadores numéricos de pessoa
  natural, e só para tipo cuja ação no perfil é ``TARJAR``. Para "não é dado
  pessoal" já existe a rejeição; uma troca nunca publica nada;
- ``CPF_MASCARADO`` fica fora dos dois lados: como origem, o texto tem
  asteriscos no lugar de dígitos; como destino, a redação nunca o tarja, e a
  troca viraria um jeito de publicar;
- o destino que tem dígito verificador precisa fechá-lo. A troca para CPF é
  a única que DIMINUI a tarja, e só existe para um número que é CPF válido.
  Um CPF digitado errado na origem que por acaso feche o DV de PIS continua
  PIS, com tarja inteira: tarja a mais, nunca vazamento. RG não tem DV e é
  aceito como destino — a tarja dele é inteira.

Risco que fica (``DECISOES.md``, Fase 12): um PIS verdadeiro que também
fecha o DV de CPF (cerca de 1 em 11) pode ser trocado para CPF por engano de
quem revisa, e aí 6 dígitos dele ficam visíveis.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from .entities import Entity, EntityType
from .perfil import PERFIL_PADRAO, AcaoRedacao
from .validators import (
    is_valid_cns,
    is_valid_cpf,
    is_valid_pis,
    is_valid_titulo_eleitor,
)

__all__ = ["TIPOS_TROCAVEIS", "tipos_permitidos"]

#: Os tipos entre os quais o revisor pode trocar, na ordem em que a interface
#: os oferece.
TIPOS_TROCAVEIS: tuple[EntityType, ...] = (
    EntityType.CPF,
    EntityType.PIS,
    EntityType.RG,
    EntityType.CNS,
    EntityType.TITULO_ELEITOR,
)

#: Destino com DV: quantos dígitos ele tem e o validador que precisa fechar.
_DV_DO_DESTINO: dict[EntityType, tuple[int, Callable[[str], bool]]] = {
    EntityType.CPF: (11, is_valid_cpf),
    EntityType.PIS: (11, is_valid_pis),
    EntityType.CNS: (15, is_valid_cns),
    EntityType.TITULO_ELEITOR: (12, is_valid_titulo_eleitor),
}


def tipos_permitidos(entidade: Entity) -> list[EntityType]:
    """Os tipos para os quais ``entidade`` pode ser trocada. Vazio = nenhum.

    O tipo atual nunca está na lista.
    """
    if entidade.type not in TIPOS_TROCAVEIS:
        return []
    digitos = re.sub(r"\D", "", entidade.text)
    permitidos: list[EntityType] = []
    for tipo in TIPOS_TROCAVEIS:
        if tipo is entidade.type or PERFIL_PADRAO[tipo] is not AcaoRedacao.TARJAR:
            continue
        regra = _DV_DO_DESTINO.get(tipo)
        if regra is not None:
            comprimento, validador = regra
            if len(digitos) != comprimento or not validador(digitos):
                continue
        permitidos.append(tipo)
    return permitidos
