"""CPF e RG com ruído de leitura, sob rótulo (Fase 21, A12).

O OCR, e às vezes a própria digitação, quebra o número com um espaço junto
ao ponto ou ao hífen (``529. 982.247-25``, ``247 - 25``, ``37.1 67.933-5``) ou
lê o zero como a letra O (``3O1.4O2.5O3-87``). O padrão estrito não casa, e o
número some sem nenhuma sinalização.

Este detector só aceita o número quando:

- tem ruído de verdade (espaço ou letra O no meio). Sem ruído, o detector
  normal do tipo já decide, e este não disputa nada com ele;
- tirado o ruído, o número tem exatamente a forma do tipo;
- para CPF, o rótulo de CPF governa o número (os mesmos conectivos da Fase
  13) e o DV fecha. Com DV que não fecha, nada sai: sem o DV, um número
  ruidoso sob rótulo é palpite demais;
- para RG, há âncora de RG na janela, como no detector contextual.

Tudo sai com ``requires_review=True`` e ``validated=False``. A tarja segue
a regra de sempre (``redator.pdf.pipeline.bboxes_for_entity``): em texto
nativo, com DV que fecha, parcial (``***.982.247-**``, os dígitos contados
pulando espaço e quebra de linha); com a letra O no lugar do zero ou em OCR,
inteira.
"""

from __future__ import annotations

import re

from ..anchors import buscar_ancora, tem_ancora_negativa
from ..entities import Entity, EntityType
from ..validators import is_valid_cpf
from ._rotulo import ROTULO_CPF, rotulo_que_governa

__all__ = [
    "CONFIANCA_RUIDO",
    "DETECTORES_RUIDO",
    "detector_cpf_ruido",
    "detector_rg_ruido",
]

CONFIANCA_RUIDO = 0.7

# Uma corrida de dígitos, O, ponto e hífen, com espaço simples permitido só
# quando o que vem depois ainda é parte do número. Começa e termina em dígito
# (ou O); o RG pode terminar em X.
# O teto de 24 caracteres (o maior CPF com ruído tem uns 20) deixa a busca
# linear: sem ele, uma corrida longa de "O." ou "1 " virava custo quadrático.
_CORRIDA = re.compile(
    r"(?<![^\W_])[0-9Oo](?:[0-9Oo.\-]|[ \n](?=[0-9Oo.\-])){0,24}[0-9OoXx](?![^\W_])"
)
_CPF = re.compile(r"\d{3}\.?\d{3}\.?\d{3}-?\d{2}")
_CPF_PONTUADO = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
_RG = re.compile(r"\d{1,2}\.\d{3}\.\d{3}(?:-?[0-9Xx])?")


def _limpo(trecho: str) -> str:
    return trecho.replace(" ", "").replace("\n", "").replace("O", "0").replace("o", "0")


def _tem_ruido(trecho: str) -> bool:
    return any(c in trecho for c in " \nOo")


def _prefixos(corrida: str) -> list[int]:
    """Os fins possíveis do número dentro da corrida, do maior ao menor.

    A corrida pode ter engolido um número vizinho separado por espaço
    (``247-25 1980``); cada espaço é um ponto onde o número pode acabar.
    """
    fins = [len(corrida)]
    fins += [i for i, c in enumerate(corrida) if c in " \n"]
    return sorted(set(fins), reverse=True)


class _DetectorRuido:
    def __init__(
        self, entity_type: EntityType, name: str, forma: re.Pattern[str]
    ) -> None:
        self.entity_type = entity_type
        self.name = name
        self._forma = forma

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def _vale(self, limpo: str) -> bool:
        return self._forma.fullmatch(limpo) is not None

    def _rotulo(self, texto: str, inicio: int, trecho: str) -> str | None:
        raise NotImplementedError

    def detect(self, texto: str) -> list[Entity]:
        achadas: list[Entity] = []
        for corrida in _CORRIDA.finditer(texto):
            inicio = corrida.start()
            for fim in _prefixos(corrida.group()):
                trecho = corrida.group()[:fim].rstrip(" \n.-")
                if not trecho or not _tem_ruido(trecho) or trecho.count("\n") > 1:
                    continue
                if not self._vale(_limpo(trecho)):
                    continue
                rotulo = self._rotulo(texto, inicio, trecho)
                if rotulo is None or tem_ancora_negativa(texto, inicio):
                    break
                achadas.append(
                    Entity(
                        type=self.entity_type,
                        start=inicio,
                        end=inicio + len(trecho),
                        text=trecho,
                        confidence=CONFIANCA_RUIDO,
                        detector=self.name,
                        validated=False,
                        context=rotulo,
                        requires_review=True,
                    )
                )
                break
        return achadas


class _DetectorCpfRuido(_DetectorRuido):
    def _vale(self, limpo: str) -> bool:
        return super()._vale(limpo) and is_valid_cpf(limpo)

    def _rotulo(self, texto: str, inicio: int, trecho: str) -> str | None:
        rotulo = rotulo_que_governa(texto, inicio, ROTULO_CPF)
        if rotulo is not None:
            return rotulo
        # Sem rótulo, só a quebra de linha da diagramação no meio da forma
        # completa (###.###.###-##): o mesmo que o detector de CPF aceita sem
        # rótulo, com a linha partida depois de um separador. Foi o CPF que
        # escapou no teste.pdf real (11/12/2026).
        # O trecho é o candidato já recortado, e não a corrida inteira: um
        # campo numérico depois do CPF ("...-\n25 1234") não pode derrubá-lo.
        if _quebra_de_layout(trecho):
            return CONTEXTO_QUEBRA
        return None


class _DetectorRgRuido(_DetectorRuido):
    def _rotulo(self, texto: str, inicio: int, trecho: str) -> str | None:
        return buscar_ancora(texto, inicio, tipo=EntityType.RG)


CONTEXTO_QUEBRA = "cpf_quebrado_em_duas_linhas"


def _quebra_de_layout(trecho: str) -> bool:
    """``###.###.###-##`` com uma quebra de linha logo depois de um separador."""
    if trecho.count("\n") != 1 or " " in trecho or "O" in trecho or "o" in trecho:
        return False
    antes = trecho[: trecho.index("\n")]
    return antes[-1:] in (".", "-") and bool(
        _CPF_PONTUADO.match(trecho.replace("\n", ""))
    )


detector_cpf_ruido = _DetectorCpfRuido(EntityType.CPF, "cpf_rotulado_ruido", _CPF)
detector_rg_ruido = _DetectorRgRuido(EntityType.RG, "rg_contextual_ruido", _RG)

DETECTORES_RUIDO = [detector_cpf_ruido, detector_rg_ruido]
