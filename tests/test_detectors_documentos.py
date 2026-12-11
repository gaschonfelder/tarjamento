"""Testes dos detectores de documentos conferidos por dígito verificador."""

from __future__ import annotations

from pathlib import Path

import pytest

from redator.detectors import TODOS_DETECTORES, Detector
from redator.detectors.documentos import (
    CONFIANCA_AMBIGUA,
    CONFIANCA_ANCORADA,
    CONFIANCA_CANONICA,
    CONFIANCA_IRREGULAR,
    DETECTORES_DOCUMENTOS,
    DetectorDocumento,
    detector_cartao_credito,
    detector_cnpj,
    detector_cns,
    detector_cpf,
    detector_pis,
    detector_processo_cnj,
    detector_titulo_eleitor,
)
from redator.entities import EntityType
from redator.pipeline import detect_all
from redator.validators import is_valid_cpf, is_valid_pis

TEXTOS = Path(__file__).parent / "fixtures" / "textos"

# Tipos sob responsabilidade desta tarefa.
TIPOS_DESTA_TAREFA = frozenset(
    {
        EntityType.CPF,
        EntityType.CNPJ,
        EntityType.PIS,
        EntityType.TITULO_ELEITOR,
        EntityType.CNS,
        EntityType.PROCESSO_CNJ,
        EntityType.CARTAO_CREDITO,
    }
)
NOMES_DESTA_TAREFA = frozenset(tipo.name for tipo in TIPOS_DESTA_TAREFA)

# Valores validos. Os de 11/12/14/15 digitos vem dos fixtures (DV conferido
# por tests/fixtures/conferir_numeros.py); CNJ e cartao foram gerados, porque
# nenhum fixture tem esses tipos.
CPF_VALIDO = "529.982.247-25"
CNPJ_VALIDO = "46.634.044/0001-74"
PIS_VALIDO = "120.44567.89-1"
TITULO_VALIDO = "0425 5879 0141"
CNS_VALIDO = "174 5987 4356 0003"
CNJ_VALIDO = "0001234-08.2023.8.26.0100"
CARTAO_VALIDO = "4111 1111 1111 1111"


def so_digitos(valor: str) -> str:
    return "".join(c for c in valor if c.isdigit())


# --------------------------------------------------------------------------- #
# Contrato
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("detector", DETECTORES_DOCUMENTOS, ids=lambda d: d.name)
def test_satisfaz_o_protocolo(detector: DetectorDocumento) -> None:
    assert isinstance(detector, Detector)
    assert detector.name
    assert detector.entity_type in TIPOS_DESTA_TAREFA


def test_os_sete_tipos_tem_detector() -> None:
    assert {d.entity_type for d in DETECTORES_DOCUMENTOS} == TIPOS_DESTA_TAREFA


# --------------------------------------------------------------------------- #
# Cada detector acha o seu
# --------------------------------------------------------------------------- #

# O PIS nao entra aqui desde a Fase 14: sem rotulo ele nao e emitido. Os
# equivalentes com rotulo estao em tests/test_pis_rotulo.py.
CASOS_VALIDOS = [
    (detector_cpf, CPF_VALIDO, EntityType.CPF),
    (detector_cnpj, CNPJ_VALIDO, EntityType.CNPJ),
    (detector_titulo_eleitor, TITULO_VALIDO, EntityType.TITULO_ELEITOR),
    (detector_cns, CNS_VALIDO, EntityType.CNS),
    (detector_processo_cnj, CNJ_VALIDO, EntityType.PROCESSO_CNJ),
    (detector_cartao_credito, CARTAO_VALIDO, EntityType.CARTAO_CREDITO),
]


@pytest.mark.parametrize(
    ("detector", "valor", "tipo"), CASOS_VALIDOS, ids=lambda a: getattr(a, "name", "")
)
def test_acha_valor_valido_isolado(
    detector: DetectorDocumento, valor: str, tipo: EntityType
) -> None:
    achadas = detector.detect(valor)
    assert len(achadas) == 1
    entidade = achadas[0]
    assert entidade.type is tipo
    assert entidade.text == valor
    assert entidade.span == (0, len(valor))
    assert entidade.validated is True
    assert entidade.detector == detector.name


@pytest.mark.parametrize(("detector", "valor", "tipo"), CASOS_VALIDOS)
def test_acha_valor_valido_no_meio_da_frase(
    detector: DetectorDocumento, valor: str, tipo: EntityType
) -> None:
    texto = f"Conforme o documento {valor}, fica acordado."
    achadas = detector.detect(texto)
    assert len(achadas) == 1
    assert achadas[0].text == valor
    assert texto[achadas[0].start : achadas[0].end] == valor


@pytest.mark.parametrize(("detector", "valor", "tipo"), CASOS_VALIDOS)
def test_dv_errado_nao_vira_entidade(
    detector: DetectorDocumento, valor: str, tipo: EntityType
) -> None:
    """Numero que nao valida nao e documento: o detector devolve lista vazia."""
    digitos = so_digitos(valor)
    quebrado = digitos[:-1] + str((int(digitos[-1]) + 1) % 10)
    assert detector.detect(quebrado) == []


# --------------------------------------------------------------------------- #
# Tolerância a formatação
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "variante",
    [
        "529.982.247-25",
        "52998224725",
        "529 982 247 25",
        "529-982-247.25",
        "529.982.247.25",
        "529/982/247-25",
    ],
)
def test_cpf_tolera_as_variantes_dos_fixtures(variante: str) -> None:
    achadas = detector_cpf.detect(f"CPF {variante} fim")
    assert len(achadas) == 1, variante
    assert achadas[0].text == variante


@pytest.mark.parametrize(
    ("variante", "esperada"),
    [
        ("529.982.247-25", CONFIANCA_CANONICA),  # mascara oficial
        ("52998224725", CONFIANCA_CANONICA),  # so digitos
        ("529 982 247 25", CONFIANCA_IRREGULAR),
        ("529-982-247.25", CONFIANCA_IRREGULAR),
        ("529.982.247.25", CONFIANCA_IRREGULAR),
    ],
)
def test_confianca_do_cpf_por_formatacao(variante: str, esperada: float) -> None:
    achadas = detector_cpf.detect(variante)
    assert achadas[0].confidence == esperada


@pytest.mark.parametrize(
    ("detector", "valor"),
    [
        (detector_cnpj, CNPJ_VALIDO),
        (detector_titulo_eleitor, TITULO_VALIDO),
        (detector_cns, CNS_VALIDO),
        (detector_processo_cnj, CNJ_VALIDO),
        (detector_cartao_credito, CARTAO_VALIDO),
    ],
)
def test_mascara_oficial_tem_confianca_canonica(
    detector: DetectorDocumento, valor: str
) -> None:
    assert detector.detect(valor)[0].confidence == CONFIANCA_CANONICA


def test_so_existem_os_niveis_declarados_de_confianca() -> None:
    niveis = set()
    for txt in sorted(TEXTOS.glob("*.txt")):
        with txt.open(encoding="utf-8", newline="") as arquivo:
            texto = arquivo.read()
        for detector in DETECTORES_DOCUMENTOS:
            niveis |= {e.confidence for e in detector.detect(texto)}
    assert niveis <= {
        CONFIANCA_ANCORADA,
        CONFIANCA_CANONICA,
        CONFIANCA_IRREGULAR,
        CONFIANCA_AMBIGUA,
    }


# --------------------------------------------------------------------------- #
# Fronteira alfanumérica
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        "52998224725-A",  # sufixo alfabetico
        "A-52998224725",  # prefixo alfabetico
        "BR52998224725SP",  # prefixo e sufixo
        "52998224725SP",
        "BR52998224725",
        "529982247250",  # um digito a mais
        "052998224725",  # um digito a mais na frente
        "52998224725.0",  # continua num grupo numerico
        "0.52998224725",
        "04.122.7001.2001.3.3.90.39.00",  # dotacao orcamentaria
        "529.982.247-25-03",  # continua depois do DV
    ],
)
def test_fronteira_rejeita_candidato_colado(texto: str) -> None:
    assert detector_cpf.detect(texto) == [], texto


@pytest.mark.parametrize(
    "texto",
    [
        "52998224725",
        "CPF 52998224725",
        "52998224725 cadastrado",
        "CPF: 52998224725.",
        "(52998224725)",
        "CPF:52998224725",
        "cpf=52998224725;",
        "linha\n52998224725\nlinha",
    ],
)
def test_fronteira_aceita_vizinho_nao_alfanumerico(texto: str) -> None:
    assert len(detector_cpf.detect(texto)) == 1, texto


def test_versao_de_sistema_nao_vira_documento() -> None:
    """10.24.7.25 tem grupos demais e digitos de menos."""
    assert detector_cpf.detect("Versao do sistema: 10.24.7.25") == []


def test_cnpj_nao_vira_cartao() -> None:
    """46634044000174 fecha o Luhn por acaso; a forma escrita e que decide."""
    from redator.validators import is_valid_luhn

    assert is_valid_luhn(so_digitos(CNPJ_VALIDO)) is True
    assert detector_cartao_credito.detect(CNPJ_VALIDO) == []
    assert len(detector_cnpj.detect(CNPJ_VALIDO)) == 1


def test_telefone_com_ddi_nao_vira_cartao() -> None:
    assert detector_cartao_credito.detect("+55 15 99842-7316") == []


@pytest.mark.parametrize(
    "variante", ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111"]
)
def test_cartao_aceita_agrupamento_real(variante: str) -> None:
    assert len(detector_cartao_credito.detect(variante)) == 1


@pytest.mark.parametrize("variante", ["4111 1111-1111 1111", "41.111.111/1111-111"])
def test_cartao_rejeita_agrupamento_que_nao_e_de_cartao(variante: str) -> None:
    assert detector_cartao_credito.detect(variante) == []


# --------------------------------------------------------------------------- #
# Fase 10 — CNH removida: regressao
#
# Os numeros de CNH sao GERADOS aqui pelo algoritmo do DV de CNH, so para o
# teste provar que o numero e uma CNH valida; o projeto nao tem mais esse
# validador. Nenhum documento real aparece no arquivo.
# --------------------------------------------------------------------------- #


def _gen_cnh(base: str) -> str:
    """CNH valida a partir de 9 digitos (dois DVs por modulo 11, pesos 9..1 e 1..9)."""
    resto = sum(int(d) * w for d, w in zip(base, range(9, 0, -1))) % 11
    desconto = 2 if resto >= 10 else 0
    dv1 = 0 if resto >= 10 else resto
    descontado = (
        sum(int(d) * w for d, w in zip(base, range(1, 10))) % 11 - desconto
    ) % 11
    dv2 = 0 if descontado >= 10 else descontado
    return f"{base}{dv1}{dv2}"


#: Fecha o DV de CNH, e nao o de CPF nem o de PIS: o caso comum (~81%).
CNH_SO_CNH = _gen_cnh("987654321")
#: Fecha o DV de CNH e TAMBEM o de PIS (~10% das CNHs).
CNH_E_PIS = "02650306461"
#: Fecha o DV de CNH e TAMBEM o de CPF (~9% das CNHs).
CNH_E_CPF = "36084852955"


def test_premissas_dos_numeros_de_cnh() -> None:
    assert CNH_SO_CNH == _gen_cnh(CNH_SO_CNH[:9])
    assert not is_valid_cpf(CNH_SO_CNH) and not is_valid_pis(CNH_SO_CNH)
    assert CNH_E_PIS == _gen_cnh(CNH_E_PIS[:9]) and is_valid_pis(CNH_E_PIS)
    assert not is_valid_cpf(CNH_E_PIS)
    assert CNH_E_CPF == _gen_cnh(CNH_E_CPF[:9]) and is_valid_cpf(CNH_E_CPF)


def test_nao_ha_mais_tipo_nem_detector_de_cnh() -> None:
    assert "CNH" not in EntityType.__members__
    assert all(d.entity_type.name != "CNH" for d in DETECTORES_DOCUMENTOS)


@pytest.mark.parametrize(
    "rotulo",
    [
        "",
        "Registro: ",
        "CNH: ",
        "Registro CNH: ",
        "Carteira Nacional de Habilitação nº ",
    ],
)
def test_numero_que_so_fecha_o_dv_de_cnh_nao_gera_entidade(rotulo: str) -> None:
    """(1) e (3): com ou sem rotulo de CNH, nada — fica para a tarja manual."""
    assert detect_all(f"{rotulo}{CNH_SO_CNH}", list(TODOS_DETECTORES)) == []


def test_cpf_valido_continua_cpf() -> None:
    """(2): o CPF de teste nao fecha o DV de CNH, e nada muda para ele."""
    (cpf,) = detect_all(f"CPF nº {CPF_VALIDO}", list(TODOS_DETECTORES))
    assert cpf.type is EntityType.CPF
    assert cpf.confidence == CONFIANCA_ANCORADA


@pytest.mark.parametrize("rotulo", ["CNH: ", "Carteira Nacional de Habilitação nº "])
def test_rotulo_de_cnh_com_numero_que_e_cpf_valido_vira_cpf(rotulo: str) -> None:
    """(3), risco aceito na Fase 10: o numero fecha o DV de CPF, entao e CPF.

    Sai sem ancora (o rotulo de CNH nao e ancora de CPF) e, na redacao, com a
    tarja parcial do CPF — os 6 digitos do meio dessa CNH ficam visiveis.
    """
    (achada,) = detect_all(f"{rotulo}{CNH_E_CPF}", list(TODOS_DETECTORES))
    assert achada.type is EntityType.CPF
    assert achada.context is None
    assert achada.confidence == CONFIANCA_CANONICA


def test_rotulo_de_cnh_com_numero_que_e_pis_valido_nao_gera_entidade() -> None:
    """Na Fase 10 este numero virava PIS (tarja inteira). Desde a Fase 14 o PIS
    exige rotulo de PIS, e "CNH" nao e: fica para a tarja manual, como os
    outros ~81% das CNHs."""
    assert detect_all(f"CNH: {CNH_E_PIS}", list(TODOS_DETECTORES)) == []


# --------------------------------------------------------------------------- #
# Âncora negativa suprime, âncora positiva eleva
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "linha",
    [
        "Código interno: 52998224725",
        "Código patrimonial: 11144477735",
        "Número de série: 529-982-247-25",
        "Total de registros processados: 52998224725",
        "Identificador do lote: 12345678909",
        "Chave de integração: 98765432100",
        "Protocolo: 52998224725",
        "Nota de Empenho: 52998224725",
    ],
)
def test_ancora_negativa_suprime_mesmo_com_dv_valido(linha: str) -> None:
    assert detector_cpf.detect(linha) == [], linha


@pytest.mark.parametrize(
    "linha",
    [
        "CPF: 52998224725",
        "CPF nº 529.982.247-25",
        "inscrito no CPF sob o nº 529.982.247-25",
        "CPF do titular: 529.982.247-25",
    ],
)
def test_ancora_positiva_eleva_confianca_e_preenche_context(linha: str) -> None:
    achadas = detector_cpf.detect(linha)
    assert len(achadas) == 1, linha
    assert achadas[0].confidence == CONFIANCA_ANCORADA
    assert achadas[0].context is not None


def test_ancora_do_proprio_tipo_cancela_a_supressao() -> None:
    """ "Processo" e ancora negativa, mas e o rotulo natural do CNJ."""
    achadas = detector_processo_cnj.detect(f"Processo nº {CNJ_VALIDO}")
    assert len(achadas) == 1
    assert achadas[0].confidence == CONFIANCA_ANCORADA


def test_pis_dos_fixtures_nao_colide() -> None:
    """O outro numero de 11 digitos do fixture valida so como PIS.

    Com rotulo (desde a Fase 14 o PIS so sai assim), e nunca como CPF.
    """
    do_pis = detector_pis.detect(f"PIS: {PIS_VALIDO}")
    assert len(do_pis) == 1
    assert do_pis[0].confidence == CONFIANCA_ANCORADA
    assert detector_cpf.detect(PIS_VALIDO) == []
    assert detector_pis.detect(PIS_VALIDO) == []


# --------------------------------------------------------------------------- #
# Fase 12 — escolha fragil entre CPF e PIS pede revisao
#
# Numeros ficticios: 657.956.308-70 fecha os dois DVs, 747.639.674-36 so o de
# PIS, 089.629.843-42 so o de CPF. O tipo e a confianca de cada linha sao os
# medidos ANTES desta fase: a revisao so liga requires_review.
# --------------------------------------------------------------------------- #

_AMBOS = "657.956.308-70"
_SO_PIS = "747.639.674-36"
_SO_CPF = "089.629.843-42"


def test_premissa_dos_numeros_da_fase_12() -> None:
    def dv(n: str) -> tuple[bool, bool]:
        d = "".join(c for c in n if c.isdigit())
        return is_valid_cpf(d), is_valid_pis(d)

    assert dv(_AMBOS) == (True, True)
    assert dv(_SO_PIS) == (False, True)
    assert dv(_SO_CPF) == (True, False)


@pytest.mark.parametrize(
    ("texto", "tipo", "confianca", "revisar"),
    [
        # os dois DVs, nenhum rotulo decide
        (f"Assinado por Maria Ficticia {_AMBOS}", EntityType.CPF, 0.6, True),
        (
            f"NIT informado no cadastro anterior do servidor: {_AMBOS}",
            EntityType.CPF,
            0.6,
            True,
        ),
        # os dois DVs, um rotulo so: decide, sem revisao
        (f"CPF nº {_AMBOS}", EntityType.CPF, 0.99, False),
        (f"PIS: {_AMBOS}", EntityType.PIS, 0.99, False),
        # os dois DVs, rotulo dos dois na janela
        (f"CPF/PIS: {_AMBOS}", EntityType.PIS, 0.99, True),
        (f"PIS 123 do servidor, CPF {_AMBOS}", EntityType.CPF, 0.99, True),
        (f"Nome   CPF   PIS\n{_AMBOS}  Maria", EntityType.PIS, 0.99, True),
        # um DV so, sem rotulo ou com o rotulo do proprio tipo. O PIS sem
        # rotulo nao sai desde a Fase 14 (ver o teste logo abaixo).
        (f"Assinado por Maria Ficticia {_SO_CPF}", EntityType.CPF, 0.95, False),
        (f"CPF nº {_SO_CPF}", EntityType.CPF, 0.99, False),
        # um DV so, rotulo do rival. Desde a Fase 14 o numero que so fecha o
        # DV de PIS, sob rotulo de CPF, segue a regra do CPF nao validado
        # (antes: PIS 0,85 com revisao).
        (f"CPF nº {_SO_PIS}", EntityType.CPF, 0.7, True),
        (f"PIS: {_SO_CPF}", EntityType.CPF, 0.95, True),
    ],
)
def test_escolha_fragil_entre_cpf_e_pis_pede_revisao(
    texto: str, tipo: EntityType, confianca: float, revisar: bool
) -> None:
    (entidade,) = detect_all(texto, list(TODOS_DETECTORES))
    assert entidade.type is tipo
    assert entidade.confidence == confianca
    assert entidade.requires_review is revisar


def test_so_o_dv_de_pis_sem_rotulo_nao_gera_entidade() -> None:
    """Fase 12 media PIS 0,85 aqui; desde a Fase 14, sem rotulo, nada."""
    assert (
        detect_all(f"Assinado por Maria Ficticia {_SO_PIS}", list(TODOS_DETECTORES))
        == []
    )


def test_revisao_nao_vale_para_outros_tipos_de_documento() -> None:
    """CNPJ, CNS e afins nao tem rival de 11 digitos: nada muda para eles."""
    for entidade in detect_all(
        f"CNPJ {CNPJ_VALIDO}, CPF nº {_AMBOS}", list(TODOS_DETECTORES)
    ):
        assert entidade.requires_review is False
