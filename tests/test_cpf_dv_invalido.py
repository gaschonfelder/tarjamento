"""CPF com rótulo e DV inválido, e rótulo colado ao número (Fase 13).

Um CPF digitado (ou lido) errado não fecha o DV e ficava visível. Agora, se
o rótulo "CPF" governa o número — entre os dois só conectivos —, ele sai CPF,
não validado, para revisão, com tarja INTEIRA. E o número colado ao rótulo
por separador (``CPF-529...``) passou a ser aceito.

Números fictícios: ``529.982.247-25`` é CPF válido; ``529.982.247-20`` não
fecha nem o DV de CPF nem o de PIS.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

import redator.redacao
from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import processar_documento
from redator.detectors import TODOS_DETECTORES
from redator.detectors.contextual import CONFIANCA_DV_INVALIDO
from redator.entities import Entity, EntityType
from redator.masking import cpf_char_indices_to_hide
from redator.pdf import PageExtraction, bboxes_for_entity, extract_pdf, process_pdf
from redator.pdf.extract import BBox
from redator.perfil import aplicar_perfil
from redator.pipeline import detect_all
from redator.redacao import redigir_pdf
from redator.troca import tipos_permitidos
from redator.validators import is_valid_cpf, is_valid_pis

DETECTORES = list(TODOS_DETECTORES)
VALIDO = "529.982.247-25"
INVALIDO = "529.982.247-20"


def test_premissa_dos_numeros() -> None:
    assert is_valid_cpf("52998224725")
    assert not is_valid_cpf("52998224720") and not is_valid_pis("52998224720")


# --------------------------------------------------------------------------- #
# rótulo colado ao número: o CPF válido
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        f"CPF-{VALIDO}",
        f"CPF - {VALIDO}",
        f"CPF:{VALIDO}",
        f"CPF/MF {VALIDO}",
        f"CPF/MF-{VALIDO}",
        f"C.P.F.-{VALIDO}",
        f"Fulano - CPF-{VALIDO} - Rua X",
    ],
)
def test_cpf_valido_com_rotulo_colado_ou_conectivo(texto: str) -> None:
    (cpf,) = detect_all(texto, DETECTORES)
    assert cpf.type is EntityType.CPF and cpf.text == VALIDO
    assert cpf.validated is True and cpf.context is not None


@pytest.mark.parametrize(
    "texto", ["A-52998224725", "RG-52998224725", "X/529.982.247-25"]
)
def test_codigo_colado_que_nao_e_rotulo_de_cpf_continua_barrado(texto: str) -> None:
    assert detect_all(texto, DETECTORES) == []


# --------------------------------------------------------------------------- #
# DV inválido com rótulo que governa
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        f"CPF-{INVALIDO}",
        f"CPF - {INVALIDO}",
        f"CPF:{INVALIDO}",
        f"CPF: {INVALIDO}",
        f"CPF/MF {INVALIDO}",
        f"CPF nº {INVALIDO}",
        f"CPF n° {INVALIDO}",
        f"CPF no {INVALIDO}",
        f"CPF – {INVALIDO}",
        f"inscrito no CPF sob o nº {INVALIDO}",
        f"CPF do titular: {INVALIDO}",
        f"CPF:\n{INVALIDO}",
        "CPF nº 52998224720",
    ],
)
def test_cpf_com_dv_invalido_e_rotulo_que_governa(texto: str) -> None:
    (cpf,) = detect_all(texto, DETECTORES)
    assert cpf.type is EntityType.CPF
    assert cpf.validated is False
    assert cpf.requires_review is True
    assert cpf.confidence == CONFIANCA_DV_INVALIDO
    assert cpf.detector == "cpf_rotulado_dv_invalido"


@pytest.mark.parametrize(
    "texto",
    [
        # o rótulo é do primeiro número, não do segundo
        f"CPF nº {VALIDO}, matrícula 12345678901",
        "Cadastro (CPF) atualizado; NIS 12345678902",
        # marcador, âncora negativa, sem rótulo, linha em branco no meio
        "CPF: 000.000.000-00",
        "CPF conferido. Protocolo 12345678901",
        f"Assinado por Maria Ficticia {INVALIDO}",
        f"CPF:\n\n{INVALIDO}",
        # colado sem separador: fora do escopo desta fase
        "CPF52998224720",
    ],
)
def test_sem_rotulo_que_governa_nao_vira_cpf(texto: str) -> None:
    novos = [e for e in detect_all(texto, DETECTORES) if not e.validated]
    assert [e for e in novos if e.type is EntityType.CPF] == []


def test_dv_que_fecha_so_o_de_pis_sob_rotulo_de_cpf_vira_cpf_nao_validado() -> None:
    """Na Fase 13 este número saía PIS (o DV vencia o rótulo). Desde a Fase 14
    o PIS só sai com rótulo de PIS, e aqui o rótulo é de CPF: segue a regra
    do CPF não validado, com tarja inteira."""
    (cpf,) = detect_all("CPF nº 529.982.247-26", DETECTORES)
    assert cpf.type is EntityType.CPF
    assert cpf.validated is False and cpf.requires_review is True


def test_rotulo_de_outro_tipo_ganha_no_mesmo_trecho() -> None:
    """Contextual ancorado (0,99) ganha do CPF não validado (0,7)."""
    (conta,) = detect_all("CPF conta 52998224720", DETECTORES)
    assert conta.type is EntityType.AGENCIA_CONTA


def test_troca_de_cpf_invalido_so_para_rg() -> None:
    (cpf,) = detect_all(f"CPF nº {INVALIDO}", DETECTORES)
    assert tipos_permitidos(cpf) == [EntityType.RG]


# --------------------------------------------------------------------------- #
# tarja inteira e verificação
# --------------------------------------------------------------------------- #


def _pdf(caminho: Path, texto: str) -> Path:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), texto, fontname="helv", fontsize=11)
    documento.save(caminho)
    documento.close()
    return caminho


@pytest.mark.parametrize(("numero", "caixas"), [(VALIDO, 5), (INVALIDO, 1)])
def test_tarja_parcial_so_com_dv_valido(
    tmp_path: Path, numero: str, caixas: int
) -> None:
    pdf = _pdf(tmp_path / "doc.pdf", f"CPF nº {numero}")
    documento = extract_pdf(pdf)
    (cpf,) = process_pdf(pdf, DETECTORES, extrator=lambda _: documento)[0]
    assert len(bboxes_for_entity(documento.pages[0], cpf)) == caixas


def test_cpf_invalido_sai_inteiro_e_a_verificacao_aprova(tmp_path: Path) -> None:
    entrada = _pdf(tmp_path / "entrada.pdf", f"CPF nº {INVALIDO}")
    esperadas = {
        p: aplicar_perfil(e) for p, e in process_pdf(entrada, DETECTORES).items()
    }
    saida = tmp_path / "saida.pdf"

    relatorio = redigir_pdf(entrada, saida, esperadas)

    assert relatorio.verificacao.aprovado is True, relatorio.verificacao.vazamentos
    assert not any(c.isdigit() for c in extract_pdf(saida).pages[0].text)


def test_tarja_parcial_num_cpf_invalido_e_reprovada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sabotagem: a redação volta a tarjar parcial o CPF de DV inválido.

    Sobra o meio (``.982.247-``), sem dígito colado: ``_restos_de_cpf`` não
    acusa nada, e só a conferência do meio — que agora só aceita o meio de
    CPF cujo DV fecha — reprova.
    """

    def parcial_sempre(pagina: PageExtraction, entidade: Entity) -> list[BBox]:
        if entidade.type is EntityType.CPF:
            indices = cpf_char_indices_to_hide(entidade.text)
            return [pagina.char_boxes[entidade.start + i].bbox for i in indices]
        return bboxes_for_entity(pagina, entidade)

    monkeypatch.setattr(redator.redacao, "bboxes_for_entity", parcial_sempre)
    entrada = _pdf(tmp_path / "entrada.pdf", f"CPF nº {INVALIDO}")
    esperadas = {
        p: aplicar_perfil(e) for p, e in process_pdf(entrada, DETECTORES).items()
    }

    relatorio = redigir_pdf(entrada, tmp_path / "saida.pdf", esperadas)

    assert ".982.247-" in extract_pdf(tmp_path / "saida.pdf").pages[0].text
    assert relatorio.verificacao.aprovado is False


# --------------------------------------------------------------------------- #
# pela API
# --------------------------------------------------------------------------- #


class _Sincrono:
    def __init__(self, config: Config) -> None:
        self._config = config

    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        processar_documento(job_id, self._config)

    def encerrar(self) -> None:
        pass


@pytest.fixture
def cliente(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(diretorio_base=tmp_path / "jobs")
    aplicacao = criar_app(config, _Sincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def test_api_mostra_e_exporta_o_cpf_invalido_com_tarja_inteira(
    cliente: TestClient, tmp_path: Path
) -> None:
    pdf = _pdf(tmp_path / "doc.pdf", f"CPF nº {INVALIDO}")
    job = cliente.post(
        "/api/documentos",
        files={"arquivo": ("doc.pdf", pdf.read_bytes(), "application/pdf")},
    ).json()["id"]
    corpo = cliente.get(f"/api/documentos/{job}").json()
    (entidade,) = [e for p in corpo["paginas"] for e in p["entidades"]]
    assert entidade["type"] == "CPF"
    assert entidade["requires_review"] is True and entidade["validated"] is False
    assert len(entidade["bboxes"]) == 1

    decisao: dict[str, Any] = {
        "entidade_id": entidade["id"],
        "pagina": 0,
        "acao": "TARJAR",
    }
    resposta = cliente.post(
        f"/api/documentos/{job}/exportar", json={"decisoes": [decisao]}
    )

    assert resposta.status_code == 200, resposta.text
    saida = tmp_path / "baixado.pdf"
    saida.write_bytes(resposta.content)
    assert not any(c.isdigit() for c in extract_pdf(saida).pages[0].text)
