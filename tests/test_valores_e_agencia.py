"""Falsos positivos em relatório de investimentos e em referências (Fase 16).

Fixtures sintéticas, com a mesma estrutura dos documentos do piloto:

- **Valores em reais lado a lado numa fileira de tabela.** A extração une
  as células com espaço, e o fim de um valor com o começo do vizinho
  (``…148,41 284.933.415,19`` → ``41 284.933.415``) fechava o DV de CPF —
  ou, com um vizinho de 10 dígitos, o de título de eleitor.
- **"Agência" de notícias.** Em ``Agência IBGE, 10 jul. 2025.`` o ano saía
  agência/conta.

Números fictícios: ``111.444.777-35`` e ``529.982.247-25`` são CPFs
válidos; os valores monetários são gerados aqui.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pymupdf
import pytest

import redator.redacao
from redator.detectors import TODOS_DETECTORES, contextual
from redator.entities import Entity, EntityType
from redator.masking import cpf_char_indices_to_hide
from redator.pdf import PageExtraction, bboxes_for_entity, extract_pdf, process_pdf
from redator.pdf.extract import BBox
from redator.perfil import aplicar_perfil
from redator.pipeline import detect_all
from redator.redacao import redigir_pdf
from redator.validators import is_valid_cpf, is_valid_titulo_eleitor

DETECTORES = list(TODOS_DETECTORES)
VALORES_DO_PILOTO = [
    "905.904.148,41",
    "284.933.415,19",
    "239.096.601,06",
    "1.221.480.439,38",
    "91.159.904,77",
]


def _digitos(texto: str) -> str:
    return re.sub(r"\D", "", texto)


def _em_reais(inteiro: int, centavos: int) -> str:
    return f"{inteiro:,}".replace(",", ".") + f",{centavos:02d}"


def _valores_cujo_dv_fecha(quantos: int) -> list[str]:
    """``XXX.XXX.XXX,XX`` cujos 11 dígitos fecham o DV de CPF."""
    achados = []
    for inteiro in range(284_933_000, 285_000_000):
        for centavos in range(100):
            if is_valid_cpf(f"{inteiro}{centavos:02d}"):
                achados.append(_em_reais(inteiro, centavos))
                break
        if len(achados) == quantos:
            return achados
    raise AssertionError("loop nao achou valores suficientes")


def _par_que_atravessa(
    validador: Callable[[str], bool], inicio: int
) -> tuple[str, str]:
    """Dois valores vizinhos: centavos do 1º + inteiro do 2º fecham o DV."""
    for inteiro in range(inicio, inicio + 100_000):
        for centavos in range(100):
            if validador(f"{centavos:02d}{inteiro}"):
                return _em_reais(905_904_148, centavos), _em_reais(inteiro, 19)
    raise AssertionError("loop nao achou par")


def _pdf(caminho: Path, texto: str) -> Path:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), texto, fontname="helv", fontsize=11)
    documento.save(caminho)
    documento.close()
    return caminho


def _tipos(texto: str) -> list[EntityType]:
    return [e.type for e in detect_all(texto, DETECTORES)]


# --------------------------------------------------------------------------- #
# A — valores em reais
# --------------------------------------------------------------------------- #


def test_premissas_dos_numeros() -> None:
    # O par do piloto: centavos de um + inteiro do vizinho fecham o DV de CPF.
    assert is_valid_cpf("41284933415")
    assert is_valid_cpf("11144477735") and is_valid_cpf("52998224725")
    for valor in _valores_cujo_dv_fecha(5):
        assert is_valid_cpf(_digitos(valor))


def test_par_do_piloto_virava_cpf_e_nao_vira_mais() -> None:
    assert _tipos("Fundo X 905.904.148,41 284.933.415,19") == []


@pytest.mark.parametrize(
    "texto",
    [
        *VALORES_DO_PILOTO,
        *_valores_cujo_dv_fecha(5),
        *(f"R$ {v}" for v in _valores_cujo_dv_fecha(5)),
        " ".join(VALORES_DO_PILOTO),
        " ".join(_par_que_atravessa(is_valid_cpf, 284_933_000)),
        # vizinho de 10 dígitos: o atravessamento fecha título de eleitor
        " ".join(_par_que_atravessa(is_valid_titulo_eleitor, 1_221_480_000)),
    ],
)
def test_valores_em_reais_nao_geram_entidade(texto: str) -> None:
    assert _tipos(texto) == []


def test_tabela_de_investimentos_nao_gera_entidade(
    gerador: ModuleType, tmp_path: Path
) -> None:
    """Fileiras de valores por coordenada, como no relatório do piloto."""
    cpf_a, cpf_b = _par_que_atravessa(is_valid_cpf, 284_933_000)
    tit_a, tit_b = _par_que_atravessa(is_valid_titulo_eleitor, 1_221_480_000)
    fechados = _valores_cujo_dv_fecha(3)
    fileiras = [
        ("Ativo", "Saldo inicial (R$)", "Aportes (R$)", "Saldo final (R$)"),
        ("Fundo A", *VALORES_DO_PILOTO[:3]),
        ("Fundo B", VALORES_DO_PILOTO[3], VALORES_DO_PILOTO[4], VALORES_DO_PILOTO[0]),
        ("Fundo C", *fechados),
        ("Fundo D", cpf_a, cpf_b, VALORES_DO_PILOTO[1]),
        ("Fundo E", tit_a, tit_b, VALORES_DO_PILOTO[2]),
    ]
    pdf = gerador.gerar_pdf_tabela_posicionada(
        tmp_path / "investimentos.pdf", fileiras, colunas_x=(50.0, 170.0, 300.0, 430.0)
    )
    documento = extract_pdf(pdf)
    # Premissa: as células de uma fileira viram uma linha só de texto.
    assert f"{cpf_a} {cpf_b}" in documento.pages[0].text

    por_pagina = process_pdf(pdf, DETECTORES, extrator=lambda _: documento)

    assert por_pagina == {0: []}


def test_cpf_com_hifen_continua_detectado_com_tarja_parcial(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path / "doc.pdf", "CPF: 111.444.777-35")
    documento = extract_pdf(pdf)
    (cpf,) = process_pdf(pdf, DETECTORES, extrator=lambda _: documento)[0]
    assert cpf.type is EntityType.CPF and cpf.validated is True
    assert cpf.text == "111.444.777-35"
    assert len(bboxes_for_entity(documento.pages[0], cpf)) == 5


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        # Lista separada por vírgula: o formato canônico encosta na vírgula
        # e continua CPF.
        ("CPFs 529.982.247-25,111.444.777-35", ["529.982.247-25", "111.444.777-35"]),
        # Folha de pagamento: CPF canônico sem rótulo na linha do valor.
        ("Maria Ficticia 529.982.247-25 R$ 1.500,00", ["529.982.247-25"]),
        ("Maria Ficticia 52998224725 1.500,00", ["52998224725"]),
        # Fora do canônico, mas com rótulo: o rótulo manda.
        ("CPF 529 982 247 25 R$ 1.500,00", ["529 982 247 25"]),
        # Fora do canônico, sem rótulo e sem valor em reais: como antes.
        ("Maria Ficticia 529 982 247 25", ["529 982 247 25"]),
    ],
)
def test_cpf_real_perto_de_valor_continua_detectado(
    texto: str, esperado: list[str]
) -> None:
    achados = [
        e.text for e in detect_all(texto, DETECTORES) if e.type is EntityType.CPF
    ]
    assert achados == esperado


def test_cpf_fora_do_canonico_sem_rotulo_em_linha_monetaria_e_recusado() -> None:
    assert _tipos("Fundo X 529 982 247 25 R$ 1.500,00") == []
    assert _tipos("Fundo X 529.982.247.25 1.500,00") == []


# --------------------------------------------------------------------------- #
# A — vírgula com rótulo de CPF
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        "CPF 111.444.777,35",
        "CPF: 111.444.777,35",
        "CPF/MF 111444777,35",
        "C.P.F. 111.444.777,35",
    ],
)
def test_cpf_com_virgula_e_rotulo_vai_para_revisao(texto: str) -> None:
    (cpf,) = detect_all(texto, DETECTORES)
    assert cpf.type is EntityType.CPF
    assert cpf.validated is False and cpf.requires_review is True
    assert cpf.detector == "cpf_rotulado_virgula"
    assert "," in cpf.text


@pytest.mark.parametrize(
    "texto",
    ["111.444.777,35", "Saldo 111.444.777,35", "CPF conferido. Saldo 111.444.777,35"],
)
def test_cpf_com_virgula_sem_rotulo_nao_e_nada(texto: str) -> None:
    assert _tipos(texto) == []


def test_cpf_com_virgula_sai_com_tarja_inteira_e_a_verificacao_aprova(
    tmp_path: Path,
) -> None:
    entrada = _pdf(tmp_path / "entrada.pdf", "CPF 111.444.777,35")
    documento = extract_pdf(entrada)
    (cpf,) = process_pdf(entrada, DETECTORES, extrator=lambda _: documento)[0]
    assert len(bboxes_for_entity(documento.pages[0], cpf)) == 1
    esperadas = {
        p: aplicar_perfil(e) for p, e in process_pdf(entrada, DETECTORES).items()
    }
    saida = tmp_path / "saida.pdf"

    relatorio = redigir_pdf(entrada, saida, esperadas)

    assert relatorio.verificacao.aprovado is True, relatorio.verificacao.vazamentos
    assert not any(c.isdigit() for c in extract_pdf(saida).pages[0].text)


def test_tarja_parcial_no_cpf_com_virgula_e_reprovada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sabotagem: a redação tarja parcial o CPF com vírgula, cujo DV fecha.

    Sobra ``.444.777,``. Só a conferência do meio de tarja inteira acusa, e
    ela agora exige a tarja inteira do CPF escrito com vírgula.
    """

    def parcial_sempre(pagina: PageExtraction, entidade: Entity) -> list[BBox]:
        if entidade.type is EntityType.CPF:
            indices = cpf_char_indices_to_hide(entidade.text)
            return [pagina.char_boxes[entidade.start + i].bbox for i in indices]
        return bboxes_for_entity(pagina, entidade)

    monkeypatch.setattr(redator.redacao, "bboxes_for_entity", parcial_sempre)
    entrada = _pdf(tmp_path / "entrada.pdf", "CPF 111.444.777,35")
    esperadas = {
        p: aplicar_perfil(e) for p, e in process_pdf(entrada, DETECTORES).items()
    }

    relatorio = redigir_pdf(entrada, tmp_path / "saida.pdf", esperadas)

    assert ".444.777," in extract_pdf(tmp_path / "saida.pdf").pages[0].text
    assert relatorio.verificacao.aprovado is False


# --------------------------------------------------------------------------- #
# B — agência e conta
# --------------------------------------------------------------------------- #

REFERENCIA = "IPCA – junho de 2025. Agência IBGE, 10 jul. 2025."


@pytest.mark.parametrize(
    "texto",
    [
        REFERENCIA,
        "Agência IBGE, 10 jul. 2025.",
        "Agência Brasil, 2024.",
        "Agência Senado, 12 de março de 2025.",
        "Agência Câmara de Notícias, 3 jun. 2025, p. 4567",
        "Conta de luz 2025",
    ],
)
def test_agencia_de_noticias_nao_e_agencia_conta(texto: str) -> None:
    assert EntityType.AGENCIA_CONTA not in _tipos(texto)


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("Agência: 1234-5 Conta: 12345-6", ["1234-5", "12345-6"]),
        ("Ag. 1234 c/c 12345-6", ["1234", "12345-6"]),
        ("Agência nº 1234, conta corrente nº 12345-6", ["1234", "12345-6"]),
        ("Conta número 12345-6", ["12345-6"]),
        ("Agência n. 0001", ["0001"]),
        # dígito entre a âncora e o número não é palavra
        ("Agência/Conta: 1234 / 56789-0", ["1234", "56789-0"]),
        # ano sem mês antes: agência real
        ("Agência: 2001", ["2001"]),
        ("Agência:\n1847-3", ["1847-3"]),
    ],
)
def test_agencia_e_conta_reais_continuam_detectadas(
    texto: str, esperado: list[str]
) -> None:
    achados = [
        e.text
        for e in detect_all(texto, DETECTORES)
        if e.type is EntityType.AGENCIA_CONTA
    ]
    assert achados == esperado


def test_trava_do_ano_sozinha_barra_a_referencia(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defesa a mais: sem a trava da palavra no meio, o ano ainda cai."""
    monkeypatch.setattr(contextual, "_LETRA", re.compile(r"(?!)"))
    assert EntityType.AGENCIA_CONTA not in _tipos(REFERENCIA)
    assert EntityType.AGENCIA_CONTA in _tipos("Agência IBGE 4567")


def test_trava_da_palavra_sozinha_barra_a_referencia(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(contextual, "_ANTES_DE_ANO", re.compile(r"(?!)"))
    assert EntityType.AGENCIA_CONTA not in _tipos(REFERENCIA)
