"""Detectores que só existem com âncora.

RG não tem DV universal, agência e conta são dígitos soltos, CID é uma letra e
dois números, data de nascimento é uma data como outra qualquer. Nenhum desses
padrões se sustenta sozinho: sem o rótulo antes, o detector não devolve nada.

O mesmo vale para o CPF e o PIS cujo DV não fecha (Fases 13 e 14): sem o
rótulo do tipo governando o número, 11 dígitos inválidos não são nada.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from ..anchors import buscar_ancora, tem_ancora_negativa, trecho_apos_ancora
from ..entities import Entity, EntityType
from ..validators import is_valid_cpf, is_valid_pis
from ._fronteiras import ANTES, ANTES_SO_ALFANUMERICO, DEPOIS, SO_DIGITOS, tolerante
from ._rotulo import ROTULO_CPF, ROTULO_PIS, rotulo_que_governa

__all__ = [
    "CONFIANCA_ANCORADA",
    "CONFIANCA_ANCORADA_FRACA",
    "CONFIANCA_DV_INVALIDO",
    "DETECTORES_CONTEXTUAIS",
    "DetectorContextual",
    "DetectorDvInvalidoRotulado",
    "detector_agencia_conta",
    "detector_chave_pix",
    "detector_cid",
    "detector_cpf_dv_invalido",
    "detector_cpf_virgula",
    "detector_data_nascimento",
    "detector_pis_dv_invalido",
    "detector_rg",
    "detector_telefone_sem_ddd",
]

CONFIANCA_ANCORADA = 0.99
# Ancora presente, mas o valor tambem seria reconhecido por outro tipo.
CONFIANCA_ANCORADA_FRACA = 0.7
# Rotulo de CPF ou de PIS governando 11 digitos cujo DV nao fecha: provavel
# numero digitado ou lido errado, nunca certeza. Perde para qualquer deteccao
# validada e para contextual ancorada no mesmo trecho.
CONFIANCA_DV_INVALIDO = 0.7

# 42.815.739-6 / 428157396 / 33.742.918-2. O orgao emissor (SSP/SP) pode vir
# depois, mas nao entra no span: o dado e o numero.
# Fase 21 (A12): o DV e opcional na forma pontuada (12.345.678, 1.234.567),
# e a UF pode vir colada antes (MG-12.345.678); a UF tambem fica fora do span.
_PADRAO_RG = re.compile(
    rf"(?:(?<=(?<![^\W_])[A-Z]{{2}}-)|{ANTES})"
    rf"(?:\d{{1,2}}\.\d{{3}}\.\d{{3}}(?:-?[0-9Xx]|(?!\s?-\s?[0-9Xx](?![^\W_])))"
    rf"|\d{{7,9}}[Xx]?){DEPOIS}"
)
# Sem DV, a forma pontuada nao pode ser so o comeco de um RG cujo DV o OCR
# separou com espaco (35.501.201 -9): esse e do detector de ruido, inteiro.

# 1847-3 / 0001 / 00284715-9 / 847291-5 / 9182746-2
_PADRAO_AGENCIA_CONTA = re.compile(rf"{ANTES}\d{{3,12}}(?:-[0-9Xx])?{DEPOIS}")

# Entre a âncora de agência/conta e o número: os marcadores que podem ficar
# (nº já normalizado para "no", n°, n., número). Qualquer outra letra que
# sobrar é palavra, e a âncora não é deste número (Fase 16).
_MARCADORES_AGENCIA = re.compile(
    r"(?<![^\W_])(?:n[o°]\.?|n\.|n|n[uú]mero)(?![^\W_])", re.IGNORECASE
)
_LETRA = re.compile(r"[^\W\d_]")

# Mês por extenso ou abreviado, ou "de", logo antes de um ano: "jul. 2025",
# "junho de 2025".
_MESES = (
    "janeiro|fevereiro|março|abril|maio|junho|julho|agosto|setembro|outubro"
    "|novembro|dezembro|jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez"
)
_ANTES_DE_ANO = re.compile(rf"(?<![^\W_])(?:{_MESES}|de)\.?[\s,]*\Z", re.IGNORECASE)
_ANO_MINIMO, _ANO_MAXIMO = 1900, 2100

# 111.444.777,35: CPF com vírgula antes dos 2 últimos dígitos, a forma de um
# valor em reais. Só vale com rótulo de CPF governando (Fase 16).
_PADRAO_CPF_VIRGULA = re.compile(
    rf"{ANTES_SO_ALFANUMERICO}(?<!\d,)\d{{3}}\.?\d{{3}}\.?\d{{3}},\d{{2}}{DEPOIS}(?!,\d)"
)

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_EMAIL = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}"
_CPF = r"\d{3}\.\d{3}\.\d{3}-\d{2}|\d{11}"
_TELEFONE = r"\+?\s?(?:55[\s.-]?)?(?:\(\d{2}\)|\d{2})[\s.-]?\d{4,5}[\s.-]?\d{4}"
_PADRAO_CHAVE_PIX = re.compile(rf"(?<![\w.+-])(?:{_UUID}|{_EMAIL}|{_CPF}|{_TELEFONE})")

_PADRAO_CID = re.compile(r"(?<![^\W_])[A-Z]\d{2}(?:\.\d)?(?![^\W_])")

_MESES_EXTENSO = (
    "janeiro|fevereiro|mar[cç]o|abril|maio|junho|julho|agosto|setembro"
    "|outubro|novembro|dezembro"
)
# Fase 21 (A12): ano com 2 digitos (03/03/80) e data por extenso
# ("3 de marco de 1980"). Continua so com rotulo de nascimento.
_PADRAO_DATA = re.compile(
    rf"{ANTES}(?:\d{{2}}/\d{{2}}/\d{{4}}|\d{{2}}\.\d{{2}}\.\d{{4}}|\d{{4}}-\d{{2}}-\d{{2}}"
    rf"|\d{{2}}/\d{{2}}/\d{{2}}"
    rf"|\d{{1,2}}o?\s+de\s+(?:{_MESES_EXTENSO})\s+de\s+\d{{4}}){DEPOIS}",
    re.IGNORECASE,
)

# Fase 21 (A12): telefone sem DDD (3222-1234, 99876-5432), so com rotulo de
# telefone. Fixo de 8 digitos comeca entre 2 e 5; celular de 9, em 9.
_PADRAO_TELEFONE_SEM_DDD = re.compile(
    rf"{ANTES}(?:[2-5]\d{{3}}|9\d{{4}})-\d{{4}}{DEPOIS}"
)
# O mesmo numero com DDD antes ja e do detector de telefone com DDD.
_DDD_ANTES = re.compile(r"(?:\(\d{2,3}\)|(?<![^\W_])\d{2})[\s.-]?\Z")
# "na conta", "em conta", "por conta": "conta" como palavra comum.
_CONTA_COMO_PALAVRA = re.compile(
    r"(?<![^\W_])(?:na|em|por|pela|de|da|levar em|levando em)\s+conta\W*\Z",
    re.IGNORECASE,
)

# Tipos cujo valor a chave PIX so toma emprestado. Quando a chave e um desses,
# o detector proprio (CPF com DV, EMAIL, TELEFONE) descreve melhor o dado, e o
# golden set anota assim; CHAVE_PIX sai com confianca menor de proposito, para
# perder a disputa de span e sobrar so na chave aleatoria.
_FORMATOS_EMPRESTADOS = re.compile(rf"(?:{_EMAIL}|{_CPF}|{_TELEFONE})\Z")


class DetectorContextual:
    """Detector cujo padrão só vale acompanhado do rótulo certo."""

    def __init__(
        self, entity_type: EntityType, name: str, padrao: re.Pattern[str]
    ) -> None:
        self.entity_type = entity_type
        self.name = name
        self._padrao = padrao

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def _confianca(self, bruto: str) -> float:
        return CONFIANCA_ANCORADA

    def _aceita(self, texto: str, match: re.Match[str]) -> bool:
        """Trava extra do tipo, depois da âncora. Por padrão, nenhuma."""
        return True

    def detect(self, texto: str) -> list[Entity]:
        achadas: list[Entity] = []
        for match in self._padrao.finditer(texto):
            ancora = buscar_ancora(texto, match.start(), tipo=self.entity_type)
            if ancora is None:
                continue
            if tem_ancora_negativa(texto, match.start()):
                continue
            if not self._aceita(texto, match):
                continue
            achadas.append(
                Entity(
                    type=self.entity_type,
                    start=match.start(),
                    end=match.end(),
                    text=match.group(),
                    confidence=self._confianca(match.group()),
                    detector=self.name,
                    context=ancora,
                )
            )
        return achadas


class _DetectorChavePix(DetectorContextual):
    def _confianca(self, bruto: str) -> float:
        if _FORMATOS_EMPRESTADOS.match(bruto):
            return CONFIANCA_ANCORADA_FRACA
        return CONFIANCA_ANCORADA


class _DetectorAgenciaConta(DetectorContextual):
    """Agência e conta só com a âncora encostada no número (Fase 16).

    "Agência" também é agência de notícias: em ``Agência IBGE, 10 jul.
    2025.`` o ano saía conta. Duas travas:

    1. entre a âncora mais próxima e o número, nenhuma palavra — só
       espaço, pontuação, dígitos e os marcadores ``nº``/``n.``/``número``.
       Dígito pode: em ``Agência/Conta: 1234 / 56789-0`` a conta vem depois
       da agência;
    2. um ano (4 dígitos de 1900 a 2100, sem DV) logo depois de mês ou de
       "de" não é conta. A trava 1 já cobre os casos conhecidos; esta é
       defesa a mais.
    """

    def _aceita(self, texto: str, match: re.Match[str]) -> bool:
        entre = trecho_apos_ancora(texto, match.start(), self.entity_type)
        if entre is None or _LETRA.search(_MARCADORES_AGENCIA.sub("", entre)):
            return False
        valor = match.group()
        if len(valor) == 4 and _ANO_MINIMO <= int(valor) <= _ANO_MAXIMO:
            inicio = max(0, match.start() - 20)
            if _CONTA_COMO_PALAVRA.search(texto, inicio, match.start()):
                return False  # Fase 21 (A13): "Na conta 2025"
            return _ANTES_DE_ANO.search(texto, inicio, match.start()) is None
        return True


class _DetectorTelefoneSemDdd(DetectorContextual):
    def _aceita(self, texto: str, match: re.Match[str]) -> bool:
        inicio = max(0, match.start() - 6)
        return _DDD_ANTES.search(texto, inicio, match.start()) is None


class DetectorDvInvalidoRotulado:
    """CPF ou PIS com rótulo, cujo DV não fecha: sai não validado e para revisão.

    Um número digitado errado no documento, ou lido errado pelo OCR, não
    fecha o DV e o detector de documentos o ignora — e ele ficava visível.
    Este o devolve só quando o rótulo do tipo GOVERNA o número
    (:func:`redator.detectors._rotulo.rotulo_que_governa`): entre os dois,
    só conectivos. Uma matrícula que venha depois de um CPF na mesma linha
    não é governada por aquele rótulo.

    Fica de fora o número de dígitos todos iguais (``000.000.000-00`` é
    marcador, não dado), o que vem depois de âncora negativa e o que algum
    detector de documentos já emite — ``ja_emitido`` lista os DVs que, se
    fecharem, mandam o número para lá:

    - **CPF:** só o DV de CPF. O PIS só sai com rótulo de PIS (Fase 14), e
      sob rótulo de CPF não há rótulo de PIS governando; um número que fecha
      só o DV de PIS cai aqui, como CPF não validado.
    - **PIS:** o DV de PIS e o de CPF — o CPF é emitido mesmo sem rótulo, e
      sob rótulo de PIS continua CPF (validado, para revisão; Fase 12).

    Sai com ``validated=False`` e ``requires_review=True``. A tarja é inteira
    nos dois tipos (``redator.pdf.pipeline.bboxes_for_entity``): o número
    pode não ser o que o rótulo diz.

    ``padrao`` troca a forma procurada. É o caso do CPF com vírgula antes dos
    2 últimos dígitos (``CPF 111.444.777,35``, Fase 16): a forma de valor em
    reais, que o detector de documentos nunca casa. Sob rótulo de CPF sai
    pelo mesmo caminho, com ``ja_emitido`` vazio: não validado, para revisão
    e tarja inteira, feche o DV ou não.
    """

    _PADRAO = tolerante(11, antes=ANTES_SO_ALFANUMERICO)

    def __init__(
        self,
        entity_type: EntityType,
        name: str,
        rotulo: re.Pattern[str],
        ja_emitido: tuple[Callable[[str], bool], ...],
        padrao: re.Pattern[str] | None = None,
    ) -> None:
        self.entity_type = entity_type
        self.name = name
        self._rotulo = rotulo
        self._ja_emitido = ja_emitido
        self._padrao = self._PADRAO if padrao is None else padrao

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def detect(self, texto: str) -> list[Entity]:
        achadas: list[Entity] = []
        for match in self._padrao.finditer(texto):
            digitos = SO_DIGITOS.sub("", match.group())
            if any(valida(digitos) for valida in self._ja_emitido):
                continue
            if len(set(digitos)) == 1:
                continue
            rotulo = rotulo_que_governa(texto, match.start(), self._rotulo)
            if rotulo is None or tem_ancora_negativa(texto, match.start()):
                continue
            achadas.append(
                Entity(
                    type=self.entity_type,
                    start=match.start(),
                    end=match.end(),
                    text=match.group(),
                    confidence=CONFIANCA_DV_INVALIDO,
                    detector=self.name,
                    validated=False,
                    context=rotulo,
                    requires_review=True,
                )
            )
        return achadas


detector_rg = DetectorContextual(EntityType.RG, "rg_contextual", _PADRAO_RG)
detector_agencia_conta = _DetectorAgenciaConta(
    EntityType.AGENCIA_CONTA, "agencia_conta_contextual", _PADRAO_AGENCIA_CONTA
)
detector_chave_pix = _DetectorChavePix(
    EntityType.CHAVE_PIX, "chave_pix_contextual", _PADRAO_CHAVE_PIX
)
detector_cid = DetectorContextual(EntityType.CID, "cid_contextual", _PADRAO_CID)
detector_data_nascimento = DetectorContextual(
    EntityType.DATA_NASCIMENTO, "data_nascimento_contextual", _PADRAO_DATA
)
detector_telefone_sem_ddd = _DetectorTelefoneSemDdd(
    EntityType.TELEFONE, "telefone_sem_ddd_contextual", _PADRAO_TELEFONE_SEM_DDD
)
detector_cpf_dv_invalido = DetectorDvInvalidoRotulado(
    EntityType.CPF, "cpf_rotulado_dv_invalido", ROTULO_CPF, (is_valid_cpf,)
)
detector_pis_dv_invalido = DetectorDvInvalidoRotulado(
    EntityType.PIS,
    "pis_rotulado_dv_invalido",
    ROTULO_PIS,
    (is_valid_pis, is_valid_cpf),
)
detector_cpf_virgula = DetectorDvInvalidoRotulado(
    EntityType.CPF, "cpf_rotulado_virgula", ROTULO_CPF, (), _PADRAO_CPF_VIRGULA
)

DETECTORES_CONTEXTUAIS: list[DetectorContextual | DetectorDvInvalidoRotulado] = [
    detector_rg,
    detector_agencia_conta,
    detector_chave_pix,
    detector_cid,
    detector_data_nascimento,
    detector_telefone_sem_ddd,
    detector_cpf_dv_invalido,
    detector_pis_dv_invalido,
    detector_cpf_virgula,
]
