"""Fase 19 (achado A01): resto de CPF medido na página, não no texto.

A tarja parcial deixa ``.982.247-`` visível. A verificação acusa um dígito
das pontas que tenha escapado, e antes acusava qualquer número que viesse
depois do hífen na mesma linha do texto: a coluna seguinte de uma tabela
(matrícula, valor) ou um "7 dias" reprovava o documento inteiro. Agora o
vizinho só conta se estiver na área que os dígitos ocultos ocupavam.

Ponta a ponta, com ``redigir_pdf`` de verdade: a geometria do resultado é a
que a redação deixa, sem caixa montada à mão. Números fictícios:
``529.982.247-25`` e ``111.444.777-35`` são CPFs válidos.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

import redator.redacao
from redator.detectors import TODOS_DETECTORES
from redator.entities import Entity
from redator.pdf import PageExtraction, process_pdf
from redator.pdf.extract import BBox
from redator.perfil import EntidadeComAcao, aplicar_perfil
from redator.redacao import redigir_pdf

DETECTORES = list(TODOS_DETECTORES)

#: Colunas de uma folha de pagamento: Nome | CPF | Matrícula | Valor.
COLUNAS = (72.0, 210.0, 320.0, 400.0)
CABECALHO = ("Nome", "CPF", "Matricula", "Valor")
LINHAS = (
    ("Fulano Ficticio", "529.982.247-25", "12345", "6.933,62"),
    ("Beltrana Exemplo", "111.444.777-35", "28658", "861,76"),
)


def _entidades(caminho: Path) -> dict[int, list[EntidadeComAcao]]:
    return {
        pagina: aplicar_perfil(entidades)
        for pagina, entidades in process_pdf(caminho, DETECTORES).items()
    }


def _tabela(caminho: Path, rotacao: int = 0) -> Path:
    documento = pymupdf.open()
    pagina = documento.new_page()
    for linha, celulas in enumerate((CABECALHO, *LINHAS)):
        for x, celula in zip(COLUNAS, celulas, strict=True):
            pagina.insert_text(
                (x, 100 + 16 * linha), celula, fontname="helv", fontsize=10
            )
    if rotacao:
        pagina.set_rotation(rotacao)
    documento.save(caminho)
    documento.close()
    return caminho


def _frase(caminho: Path, texto: str) -> Path:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), texto, fontname="helv", fontsize=11)
    documento.save(caminho)
    documento.close()
    return caminho


def _redigir(entrada: Path, tmp_path: Path) -> bool:
    relatorio = redigir_pdf(entrada, tmp_path / "saida.pdf", _entidades(entrada))
    return relatorio.verificacao.aprovado


# --------------------------------------------------------------------------- #
# o que reprovava sem vazamento: agora aprova
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rotacao", [0, 90, 180, 270])
def test_coluna_numerica_depois_do_cpf_aprova(tmp_path: Path, rotacao: int) -> None:
    entrada = _tabela(tmp_path / "entrada.pdf", rotacao)
    assert _redigir(entrada, tmp_path) is True


@pytest.mark.parametrize(
    "texto",
    [
        "CPF 529.982.247-25 7 dias",
        "CPF 529.982.247-25 12345",
        "Protocolo 2026 CPF 529.982.247-25",
        "Ref. 77 529.982.247-25 e 30 dias",
    ],
)
def test_numero_separado_por_espaco_aprova(tmp_path: Path, texto: str) -> None:
    entrada = _frase(tmp_path / "entrada.pdf", texto)
    assert _redigir(entrada, tmp_path) is True


# --------------------------------------------------------------------------- #
# o que tem de continuar reprovando: um dígito das pontas que escapou
# --------------------------------------------------------------------------- #


def _sem_a_caixa(monkeypatch: pytest.MonkeyPatch, esquecida: int) -> None:
    real = redator.redacao.bboxes_for_entity

    def sem_uma_caixa(pagina: PageExtraction, entidade: Entity) -> list[BBox]:
        caixas = real(pagina, entidade)
        return caixas[:esquecida] + caixas[esquecida + 1 :]

    monkeypatch.setattr(redator.redacao, "bboxes_for_entity", sem_uma_caixa)


@pytest.mark.parametrize("rotacao", [0, 90])
@pytest.mark.parametrize(
    "esquecida", [0, 1, 2, 3, 4], ids=["1o", "2o", "3o", "DV1", "DV2"]
)
def test_digito_que_escapou_na_tabela_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, esquecida: int, rotacao: int
) -> None:
    """A coluna ao lado não pode esconder um dígito escapado."""
    _sem_a_caixa(monkeypatch, esquecida)
    entrada = _tabela(tmp_path / "entrada.pdf", rotacao)
    assert _redigir(entrada, tmp_path) is False


@pytest.mark.parametrize(
    "esquecida", [0, 1, 2, 3, 4], ids=["1o", "2o", "3o", "DV1", "DV2"]
)
def test_digito_que_escapou_antes_de_7_dias_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, esquecida: int
) -> None:
    _sem_a_caixa(monkeypatch, esquecida)
    entrada = _frase(tmp_path / "entrada.pdf", "Ref. 77 529.982.247-25 7 dias")
    assert _redigir(entrada, tmp_path) is False


def test_cpf_so_com_digitos_que_perde_o_dv_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem pontuação o meio é ``982247``; o eixo e o passo saem dele igual."""
    _sem_a_caixa(monkeypatch, 4)
    entrada = _frase(tmp_path / "entrada.pdf", "CPF 52998224725 12345")
    assert _redigir(entrada, tmp_path) is False


@pytest.mark.parametrize(
    "esquecida", [0, 1, 2, 3, 4], ids=["1o", "2o", "3o", "DV1", "DV2"]
)
def test_cpf_com_espacos_no_meio_que_perde_um_digito_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, esquecida: int
) -> None:
    """``5 2 9.982.247-25``: o 1º dígito fica a ~3,75 passos do meio.

    O alcance sai do CPF esperado (5 caracteres antes do meio), não do
    formato canônico, então o dígito escapado ainda é acusado.
    """
    _sem_a_caixa(monkeypatch, esquecida)
    entrada = _frase(tmp_path / "entrada.pdf", "CPF 5 2 9.982.247-25 12345")
    assert _redigir(entrada, tmp_path) is False


def test_cpf_com_espacos_no_meio_redigido_aprova(tmp_path: Path) -> None:
    entrada = _frase(tmp_path / "entrada.pdf", "CPF 5 2 9.982.247-25 12345")
    assert _redigir(entrada, tmp_path) is True
