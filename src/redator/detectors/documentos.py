"""Detectores de documentos conferidos por dígito verificador.

Cada detector casa um candidato por regex tolerante a pontuação e só devolve a
entidade se o DV fechar. Número que não valida não é documento — não sai nada.

O PIS exige mais (Fase 14, decisão do DPO): o DV dele fecha para cerca de 1
em cada 11 números de 11 dígitos, e sem rótulo ele era sobretudo falso
positivo. Só sai com um rótulo de PIS (PIS, PASEP, NIT, NIS) que governa o
número, ou que está na janela de âncora sem dígito nem âncora negativa
entre ele e o número (:func:`_rotulo_aceito`).

Valores em reais lado a lado numa fileira de tabela (Fase 16): a extração
une as células com espaço, e o fim de um valor com o começo do outro
(``…148,41 284.933.415,19`` → ``41 284.933.415``) pode fechar um DV. Um
candidato fora do formato canônico colado a uma vírgula decimal é recusado
(:func:`_colado_a_decimal`), em todos os tipos. O CPF sem rótulo e fora do
formato canônico também é recusado numa linha com valor em reais
(:func:`_linha_monetaria`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..anchors import buscar_ancora, tem_ancora_negativa, tipo_ancorado
from ..entities import Entity, EntityType
from ..validators import (
    is_valid_cnpj,
    is_valid_cns,
    is_valid_cpf,
    is_valid_luhn,
    is_valid_pis,
    is_valid_processo_cnj,
    is_valid_titulo_eleitor,
)
from ._fronteiras import ANTES as _ANTES
from ._fronteiras import ANTES_SO_ALFANUMERICO as _ANTES_SO_ALFANUMERICO
from ._fronteiras import DEPOIS as _DEPOIS
from ._fronteiras import SO_DIGITOS as _SO_DIGITOS
from ._fronteiras import tolerante as _tolerante
from ._rotulo import (
    COLADO_AO_ROTULO_CPF,
    COLADO_AO_ROTULO_PIS,
    ROTULO_PIS,
    rotulo_ao_lado,
    rotulo_que_governa,
)

__all__ = [
    "CONFIANCA_AMBIGUA",
    "CONFIANCA_ANCORADA",
    "CONFIANCA_CANONICA",
    "CONFIANCA_IRREGULAR",
    "DETECTORES_DOCUMENTOS",
    "DetectorDocumento",
    "detector_cartao_credito",
    "detector_cnpj",
    "detector_cns",
    "detector_cpf",
    "detector_pis",
    "detector_processo_cnj",
    "detector_titulo_eleitor",
]

# Rotulo explicito antes do numero: a evidencia mais forte que existe aqui.
CONFIANCA_ANCORADA = 0.99
CONFIANCA_CANONICA = 0.95
CONFIANCA_IRREGULAR = 0.85
# O numero fecha o DV de mais de um tipo e nao ha ancora para desempatar.
CONFIANCA_AMBIGUA = 0.6


#: Vírgula decimal encostada no candidato: dígito + vírgula logo antes, ou
#: vírgula + dígito logo depois. O candidato é pedaço de um valor (Fase 16).
_DECIMAL_ANTES = re.compile(r"\d,\Z")
_DECIMAL_DEPOIS = re.compile(r",\d")

#: Valor em reais: ``R$`` ou um número com milhar por ponto e 2 casas
#: decimais por vírgula (``1.234,56``, ``905.904.148,41``).
_VALOR_MONETARIO = re.compile(r"R\$|(?<![\d.])\d{1,3}(?:\.\d{3})+,\d{2}(?!\d)")


def _colado_a_decimal(texto: str, inicio: int, fim: int) -> bool:
    """Se o candidato ``[inicio, fim)`` encosta numa vírgula decimal."""
    return (
        _DECIMAL_ANTES.search(texto, max(0, inicio - 2), inicio) is not None
        or _DECIMAL_DEPOIS.match(texto, fim) is not None
    )


def _linha_monetaria(texto: str, inicio: int, fim: int) -> bool:
    """Se a linha do candidato — numa tabela, a fileira — tem valor em reais."""
    comeco = texto.rfind("\n", 0, inicio) + 1
    final = texto.find("\n", fim)
    linha = texto[comeco : len(texto) if final == -1 else final]
    return _VALOR_MONETARIO.search(linha) is not None


def _mascaras(*padroes: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(padrao) for padrao in padroes)


# Cartao nao usa a regra tolerante dos demais. O Luhn e fraco — numero curto
# qualquer passa nele com ~10% de chance — entao a forma escrita precisa puxar
# o peso. Aceita so digitos corridos ou o agrupamento real de cartao: quatro
# grupos de quatro, ou o 4-6-5 do Amex, sempre com o MESMO separador. Isso e o
# que impede um CNPJ (46.634.044/0001-74, que por acaso fecha o Luhn) ou um
# telefone com DDI de virar cartao.
_PADRAO_CARTAO = re.compile(
    rf"{_ANTES}(?:"
    rf"\d{{13,19}}"
    rf"|\d{{4}}([ -])\d{{4}}\1\d{{4}}\1\d{{4}}"
    rf"|\d{{4}}([ -])\d{{6}}\2\d{{5}}"
    rf"){_DEPOIS}"
)


@dataclass(frozen=True)
class _ColadoAoRotulo:
    """Número colado ao rótulo do tipo por um separador (``CPF-529...``).

    ``padrao`` é o mesmo do tipo, mas aceitando letra + separador antes; o
    candidato só vale se ``rotulo`` casar exatamente antes dele.
    """

    padrao: re.Pattern[str]
    rotulo: re.Pattern[str]


@dataclass(frozen=True)
class _Especificacao:
    """Como reconhecer e conferir um tipo de documento."""

    entity_type: EntityType
    name: str
    validador: Callable[[str], bool]
    comprimentos: frozenset[int]
    padrao: re.Pattern[str]
    canonicas: tuple[re.Pattern[str], ...]
    colado_ao_rotulo: _ColadoAoRotulo | None = None
    #: Se preenchido, o tipo só é emitido quando um destes rótulos governa o
    #: número (``_rotulo.rotulo_que_governa``). É o caso do PIS (Fase 14).
    rotulo_obrigatorio: re.Pattern[str] | None = None


_ESPECIFICACOES: tuple[_Especificacao, ...] = (
    _Especificacao(
        EntityType.CPF,
        "cpf_dv",
        is_valid_cpf,
        frozenset({11}),
        _tolerante(11),
        _mascaras(r"\d{3}\.\d{3}\.\d{3}-\d{2}", r"\d{11}"),
        _ColadoAoRotulo(
            _tolerante(11, antes=_ANTES_SO_ALFANUMERICO), COLADO_AO_ROTULO_CPF
        ),
    ),
    _Especificacao(
        EntityType.CNPJ,
        "cnpj_dv",
        is_valid_cnpj,
        frozenset({14}),
        _tolerante(14),
        _mascaras(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", r"\d{14}"),
    ),
    _Especificacao(
        EntityType.PIS,
        "pis_dv",
        is_valid_pis,
        frozenset({11}),
        _tolerante(11),
        _mascaras(r"\d{3}\.\d{5}\.\d{2}-\d", r"\d{11}"),
        _ColadoAoRotulo(
            _tolerante(11, antes=_ANTES_SO_ALFANUMERICO), COLADO_AO_ROTULO_PIS
        ),
        # Decisão do DPO (Fase 14): o DV de PIS fecha para 1 em cada 11
        # números quaisquer, e sem rótulo o PIS era sobretudo falso positivo.
        rotulo_obrigatorio=ROTULO_PIS,
    ),
    _Especificacao(
        EntityType.TITULO_ELEITOR,
        "titulo_eleitor_dv",
        is_valid_titulo_eleitor,
        frozenset({12}),
        _tolerante(12),
        _mascaras(r"\d{4} \d{4} \d{4}", r"\d{12}"),
    ),
    _Especificacao(
        EntityType.CNS,
        "cns_dv",
        is_valid_cns,
        frozenset({15}),
        _tolerante(15),
        _mascaras(r"\d{3} \d{4} \d{4} \d{4}", r"\d{15}"),
    ),
    _Especificacao(
        EntityType.PROCESSO_CNJ,
        "processo_cnj_dv",
        is_valid_processo_cnj,
        frozenset({20}),
        _tolerante(20),
        _mascaras(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", r"\d{20}"),
    ),
    _Especificacao(
        EntityType.CARTAO_CREDITO,
        "cartao_credito_luhn",
        is_valid_luhn,
        frozenset(range(13, 20)),
        _PADRAO_CARTAO,
        _mascaras(r"\d{4} \d{4} \d{4} \d{4}", r"\d{13,19}"),
    ),
)


#: CPF e PIS: os dois tipos de 11 dígitos com DV, que um rótulo errado ou
#: ambíguo confunde (``DECISOES.md``, Fase 12). Cada um aponta o rival.
_RIVAL_DE_11_DIGITOS: dict[EntityType, EntityType] = {
    EntityType.CPF: EntityType.PIS,
    EntityType.PIS: EntityType.CPF,
}


def _pedir_revisao(
    texto: str, start: int, meu_tipo: EntityType, tipos: set[EntityType]
) -> bool:
    """Se a escolha entre CPF e PIS é frágil o bastante para pedir revisão.

    Só sinaliza; não muda tipo, confiança nem geometria. Três casos:

    - o número fecha os dois DVs e nenhum rótulo decide;
    - fecha os dois e há rótulo dos DOIS na janela (``CPF/PIS:``, ou um
      cabeçalho de tabela na linha de cima) — o mais à direita venceu, mas
      ele não diz a que coluna o número pertence;
    - fecha só o DV deste tipo, e o rótulo na janela é do rival — o caso do
      CPF digitado errado na origem que por acaso fecha o DV de PIS.
    """
    rival = _RIVAL_DE_11_DIGITOS.get(meu_tipo)
    if rival is None:
        return False
    com_rotulo = {
        tipo
        for tipo in (meu_tipo, rival)
        if buscar_ancora(texto, start, tipo=tipo) is not None
    }
    if rival in tipos:
        return len(com_rotulo) != 1
    return com_rotulo == {rival}


def _rotulo_aceito(rotulo: re.Pattern[str], texto: str, start: int) -> bool:
    """Se o rótulo obrigatório do tipo está lá, por uma das duas vias (Fase 14).

    - **governa:** o rótulo logo antes, só conectivos no meio
      (``_rotulo.rotulo_que_governa``) — ``PIS: 747...``, ``NIT 747...``;
    - **ao lado:** o rótulo na janela de âncora, com palavras no meio,
      desde que (trava 1) nenhum dígito o separe do número
      (``_rotulo.rotulo_ao_lado``) e (trava 2) nenhuma âncora negativa venha
      depois dele — ``PIS do servidor João: 747...`` passa;
      ``PIS: 120..., matrícula 747...`` e ``PIS/PASEP e protocolo 747...``
      não.

    Vale só para o DV válido: o PIS de DV inválido continua exigindo o rótulo
    que governa (``contextual.detector_pis_dv_invalido``).
    """
    if rotulo_que_governa(texto, start, rotulo) is not None:
        return True
    if rotulo_ao_lado(texto, start, rotulo) is None:
        return False
    return not tem_ancora_negativa(texto, start)


def _emitido(tipo: EntityType, texto: str, start: int) -> bool:
    """Se o detector de ``tipo`` emitiria o número em ``start``, quanto a rótulo.

    O desempate CPF × PIS só pode ceder a vez a um rival que de fato sai: um
    número que fecha os dois DVs, com rótulo de PIS na janela que não é
    aceito, continua CPF — antes ele não saía como nada.
    """
    for especificacao in _ESPECIFICACOES:
        if especificacao.entity_type is tipo:
            obrigatorio = especificacao.rotulo_obrigatorio
            return obrigatorio is None or _rotulo_aceito(obrigatorio, texto, start)
    return True


def _tipos_que_validam(bruto: str, digitos: str) -> set[EntityType]:
    """Tipos que reconheceriam ESTE literal e cujo DV fecha.

    Exige que o padrão do outro tipo também case o texto como escrito, não só
    que o comprimento e o DV batam. Sem isso um CNPJ seria "ambíguo" com cartão
    — 46634044000174 fecha o Luhn —, mesmo o detector de cartão jamais casando
    um literal com pontos e barra.
    """
    return {
        especificacao.entity_type
        for especificacao in _ESPECIFICACOES
        if len(digitos) in especificacao.comprimentos
        and especificacao.padrao.fullmatch(bruto)
        and especificacao.validador(digitos)
    }


class DetectorDocumento:
    """Detector de um tipo de documento conferido por DV.

    Os offsets devolvidos são do texto que o detector recebeu — o normalizado,
    quando chamado pelo pipeline.
    """

    def __init__(self, especificacao: _Especificacao) -> None:
        self._especificacao = especificacao
        self.name = especificacao.name
        self.entity_type = especificacao.entity_type

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def _formato_canonico(self, bruto: str) -> bool:
        return any(m.fullmatch(bruto) for m in self._especificacao.canonicas)

    def _candidatos(self, texto: str) -> list[re.Match[str]]:
        """Os casamentos do padrão, mais os colados ao rótulo do tipo.

        Os dois conjuntos não se sobrepõem: o padrão comum recusa justamente
        o número precedido de letra + separador, e o colado só aceita esse
        caso quando a letra é o fim do rótulo.
        """
        especificacao = self._especificacao
        candidatos = list(especificacao.padrao.finditer(texto))
        colado = especificacao.colado_ao_rotulo
        if colado is not None:
            candidatos.extend(
                match
                for match in colado.padrao.finditer(texto)
                if colado.rotulo.search(texto, 0, match.start())
            )
            candidatos.sort(key=lambda match: match.start())
        return candidatos

    def detect(self, texto: str) -> list[Entity]:
        especificacao = self._especificacao
        meu_tipo = especificacao.entity_type
        achadas: list[Entity] = []

        for match in self._candidatos(texto):
            bruto = match.group()
            digitos = _SO_DIGITOS.sub("", bruto)
            if len(digitos) not in especificacao.comprimentos:
                continue
            if not especificacao.validador(digitos):
                continue
            canonico = self._formato_canonico(bruto)
            # Pedaço de valor em reais: o formato canônico (um CPF numa lista
            # separada por vírgula) continua valendo.
            if not canonico and _colado_a_decimal(texto, match.start(), match.end()):
                continue
            obrigatorio = especificacao.rotulo_obrigatorio
            if obrigatorio is not None and not _rotulo_aceito(
                obrigatorio, texto, match.start()
            ):
                continue

            ancora = buscar_ancora(texto, match.start(), tipo=meu_tipo)
            # Rotulo administrativo manda mais que o DV: numero de serie nao
            # vira CPF so porque o modulo 11 fecha. A ancora do proprio tipo,
            # quando existe, cancela a supressao.
            if ancora is None and tem_ancora_negativa(texto, match.start()):
                continue
            # CPF sem rótulo, fora do canônico, numa fileira de valores em
            # reais: o mais provável é um número de outra coluna. O canônico
            # fica — numa folha de pagamento o CPF divide a linha com o valor.
            if (
                meu_tipo is EntityType.CPF
                and ancora is None
                and not canonico
                and _linha_monetaria(texto, match.start(), match.end())
            ):
                continue

            tipos = _tipos_que_validam(bruto, digitos)
            rival_sem_rotulo = False
            if len(tipos) > 1:
                escolhido = tipo_ancorado(texto, match.start(), tipos=tipos)
                if escolhido is not None and escolhido[0] is not meu_tipo:
                    if _emitido(escolhido[0], texto, match.start()):
                        # Outro tipo tem o rotulo: este aqui nem se candidata.
                        continue
                    # O rotulo e do rival, mas nao basta para o rival sair:
                    # este fica, como se nao houvesse rotulo, e para revisao.
                    escolhido, rival_sem_rotulo = None, True
                confianca = (
                    CONFIANCA_ANCORADA if escolhido is not None else CONFIANCA_AMBIGUA
                )
            elif ancora is not None:
                confianca = CONFIANCA_ANCORADA
            elif canonico:
                confianca = CONFIANCA_CANONICA
            else:
                confianca = CONFIANCA_IRREGULAR

            achadas.append(
                Entity(
                    type=meu_tipo,
                    start=match.start(),
                    end=match.end(),
                    text=bruto,
                    confidence=confianca,
                    detector=especificacao.name,
                    validated=True,
                    context=ancora,
                    requires_review=rival_sem_rotulo
                    or _pedir_revisao(texto, match.start(), meu_tipo, tipos),
                )
            )
        return achadas


def _por_tipo(entity_type: EntityType) -> DetectorDocumento:
    for especificacao in _ESPECIFICACOES:
        if especificacao.entity_type is entity_type:
            return DetectorDocumento(especificacao)
    raise KeyError(entity_type)


detector_cpf = _por_tipo(EntityType.CPF)
detector_cnpj = _por_tipo(EntityType.CNPJ)
detector_pis = _por_tipo(EntityType.PIS)
detector_titulo_eleitor = _por_tipo(EntityType.TITULO_ELEITOR)
detector_cns = _por_tipo(EntityType.CNS)
detector_processo_cnj = _por_tipo(EntityType.PROCESSO_CNJ)
detector_cartao_credito = _por_tipo(EntityType.CARTAO_CREDITO)

DETECTORES_DOCUMENTOS: list[DetectorDocumento] = [
    detector_cpf,
    detector_cnpj,
    detector_pis,
    detector_titulo_eleitor,
    detector_cns,
    detector_processo_cnj,
    detector_cartao_credito,
]
