"""``bbox_campo``: o campo inteiro da entidade, só para a interface (Fase 15).

A prévia de um CPF de tarja parcial desenha UMA caixa sobre o campo inteiro
(área de clique) e o preenchimento só nas 5 caixas das pontas. O campo novo
é aditivo: ``bboxes`` continua sendo a geometria de redação, e a exportação
nunca lê ``bbox_campo``. Os testes daqui provam as duas metades: o que o
campo é, e que a exportação não depende dele — com uma sabotagem que mostra
que, se dependesse, o meio do CPF sumiria e um teste quebraria.

Números fictícios: ``529.982.247-25`` é CPF válido; ``529.982.247-20`` não
fecha o DV.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import redator.redacao
from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import _converter, processar_documento
from redator.api.schemas import EntidadeResponse, PaginaResponse
from redator.api.storage import Armazenamento
from redator.detectors import TODOS_DETECTORES
from redator.entities import Entity, EntityType
from redator.ocr import extract_pdf_scanned, montar_pagina_de_dados
from redator.pdf import (
    CharBox,
    DocumentExtraction,
    PageExtraction,
    bboxes_for_entity,
    bboxes_for_span,
    extract_pdf,
    process_pdf,
)
from redator.pdf.extract import BBox
from redator.perfil import PERFIL_PADRAO, AcaoRedacao
from redator.pipeline import detect_all

DETECTORES = list(TODOS_DETECTORES)
INVALIDO = "529.982.247-20"

# --------------------------------------------------------------------------- #
# fixtures — mesmo desenho de test_exportar.py, autossuficiente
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
def config(tmp_path: Path) -> Config:
    # O PDF escaneado de fixture passa de 1 MB.
    return Config(
        diretorio_base=tmp_path / "jobs", tamanho_maximo_bytes=10 * 1024 * 1024
    )


@pytest.fixture
def cliente(config: Config) -> Iterator[TestClient]:
    aplicacao = criar_app(config, _Sincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def _job(cliente: TestClient, pdf: Path) -> tuple[str, dict[str, Any]]:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": (pdf.name, pdf.read_bytes(), "application/pdf")},
    )
    assert resposta.status_code == 202
    job_id = str(resposta.json()["id"])
    return job_id, dict(cliente.get(f"/api/documentos/{job_id}").json())


def _entidades(corpo: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for pagina in corpo["paginas"] for e in pagina["entidades"]]


def _pdf(caminho: Path, texto: str) -> Path:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), texto, fontname="helv", fontsize=11)
    documento.save(caminho)
    documento.close()
    return caminho


def _frescas(pdf: Path) -> list[tuple[PageExtraction, Entity]]:
    """As entidades na ordem da API, cada uma com a sua página."""
    documento = extract_pdf(pdf)
    por_pagina = process_pdf(pdf, DETECTORES, extrator=lambda _: documento)
    return [(p, e) for p in documento.pages for e in por_pagina[p.page]]


def _contem(fora: list[float], dentro: list[float]) -> bool:
    folga = 1e-6
    return (
        fora[0] - folga <= dentro[0]
        and fora[1] - folga <= dentro[1]
        and dentro[2] <= fora[2] + folga
        and dentro[3] <= fora[3] + folga
    )


# --------------------------------------------------------------------------- #
# o que o campo é
# --------------------------------------------------------------------------- #


def test_campo_e_o_span_inteiro_de_toda_entidade(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    """Para TODA entidade, o campo é ``bboxes_for_span`` do span inteiro."""
    _, corpo = _job(cliente, pdf_documentos)
    achadas = _entidades(corpo)
    frescas = _frescas(pdf_documentos)
    assert achadas and len(achadas) == len(frescas)

    for recebida, (pagina, entidade) in zip(achadas, frescas, strict=True):
        assert recebida["type"] == entidade.type.name
        esperado = bboxes_for_span(pagina, entidade.start, entidade.end)
        assert len(recebida["bbox_campo"]) == len(esperado)
        for caixa, linha in zip(recebida["bbox_campo"], esperado, strict=True):
            assert caixa == pytest.approx(list(linha))


def _pagina_em_duas_linhas(texto: str, quebra: int) -> PageExtraction:
    """Uma caixa por caractere; de ``quebra`` em diante, na linha de baixo.

    Sem ``\\n`` no texto: a detecção vê o CPF inteiro, e só a geometria
    o parte — como numa célula estreita que o PDF quebrou sem separador.
    """
    caixas = []
    for i, c in enumerate(texto):
        coluna, topo = (i, 10.0) if i < quebra else (i - quebra, 30.0)
        caixas.append(
            CharBox(
                char=c,
                bbox=(10.0 + 6 * coluna, topo, 16.0 + 6 * coluna, topo + 10.0),
                page=0,
            )
        )
    return PageExtraction(page=0, text=texto, char_boxes=caixas)


def test_campo_de_cpf_em_duas_linhas_tem_as_mesmas_linhas_do_span() -> None:
    texto = "CPF nº 529.982.247-25"
    pagina = _pagina_em_duas_linhas(texto, texto.index("247"))
    (cpf,) = detect_all(texto, DETECTORES)
    assert cpf.type is EntityType.CPF and cpf.validated is True

    resposta = _converter(cpf, pagina)

    assert resposta.bbox_campo == bboxes_for_span(pagina, cpf.start, cpf.end)
    assert len(resposta.bbox_campo) == 2
    assert len(resposta.bboxes) == 5
    for caixa in resposta.bboxes:
        assert any(_contem(list(linha), list(caixa)) for linha in resposta.bbox_campo)
    for alternativa in resposta.tipos_alternativos:
        assert alternativa.bbox_campo == resposta.bbox_campo


def test_cpf_validado_nativo_tem_5_caixas_dentro_de_um_campo(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    _, corpo = _job(cliente, pdf_documentos)
    (cpf,) = [e for e in _entidades(corpo) if e["type"] == "CPF"]

    assert cpf["validated"] is True
    assert len(cpf["bboxes"]) == 5
    (campo,) = cpf["bbox_campo"]
    for caixa in cpf["bboxes"]:
        assert _contem(campo, caixa)
    assert cpf["bboxes"] != cpf["bbox_campo"]


def test_demais_entidades_tem_campo_igual_a_tarja(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    _, corpo = _job(cliente, pdf_documentos)
    outras = [e for e in _entidades(corpo) if e["type"] != "CPF"]
    assert {e["type"] for e in outras} >= {"CNPJ", "TELEFONE"}
    for entidade in outras:
        assert entidade["bbox_campo"] == entidade["bboxes"]


def test_cpf_nao_validado_tem_campo_igual_a_tarja(
    cliente: TestClient, tmp_path: Path
) -> None:
    _, corpo = _job(cliente, _pdf(tmp_path / "doc.pdf", f"CPF nº {INVALIDO}"))
    (cpf,) = _entidades(corpo)
    assert cpf["type"] == "CPF" and cpf["validated"] is False
    assert len(cpf["bboxes"]) == 1
    assert cpf["bbox_campo"] == cpf["bboxes"]


class _MotorOcrFalso:
    """``CPF 529.982.247-25`` como duas palavras, sem Tesseract."""

    def extract_text(self, imagem: Image.Image) -> PageExtraction:
        return montar_pagina_de_dados(
            {
                "text": ["CPF", "529.982.247-25"],
                "conf": [95.0, 95.0],
                "block_num": [1, 1],
                "par_num": [1, 1],
                "line_num": [1, 1],
                "word_num": [1, 2],
                "left": [40, 160],
                "top": [40, 40],
                "width": [100, 400],
                "height": [40, 40],
            }
        )


def _extrator_ocr_falso(caminho: str | Path, **opcoes: Any) -> DocumentExtraction:
    return extract_pdf_scanned(caminho, engine=_MotorOcrFalso(), **opcoes)


def test_cpf_de_ocr_tem_campo_igual_a_tarja(
    cliente: TestClient, pdf_escaneado: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("redator.ocr.hibrido.extract_pdf_scanned", _extrator_ocr_falso)
    _, corpo = _job(cliente, pdf_escaneado)
    (cpf,) = [e for e in _entidades(corpo) if e["type"] == "CPF"]
    assert len(cpf["bboxes"]) == 1
    assert cpf["bbox_campo"] == cpf["bboxes"]


def test_alternativas_tem_o_mesmo_campo(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    """A troca de tipo muda a tarja, não o campo: o span é o mesmo."""
    _, corpo = _job(cliente, pdf_documentos)
    (cpf,) = [e for e in _entidades(corpo) if e["type"] == "CPF"]
    ((pagina, entidade),) = [
        (p, e) for p, e in _frescas(pdf_documentos) if e.type is EntityType.CPF
    ]

    assert cpf["tipos_alternativos"]
    for alternativa in cpf["tipos_alternativos"]:
        assert alternativa["bbox_campo"] == cpf["bbox_campo"]
        trocada = replace(entidade, type=EntityType[alternativa["type"]])
        esperada = bboxes_for_entity(pagina, trocada)
        assert len(alternativa["bboxes"]) == len(esperada)
        # Um tipo de tarja inteira: a tarja da alternativa é o próprio campo.
        if alternativa["type"] != "CPF":
            assert alternativa["bboxes"] == alternativa["bbox_campo"]


def test_resultado_gravado_antes_do_campo_continua_valido() -> None:
    entidade = EntidadeResponse.model_validate(
        {
            "id": "a" * 32,
            "type": "CPF",
            "confidence": 0.99,
            "context": "CPF",
            "requires_review": False,
            "validated": True,
            "bboxes": [[0, 0, 1, 1]],
            "texto_original": "x",
            "pagina": 0,
            "tipos_alternativos": [{"type": "PIS", "bboxes": [[0, 0, 2, 1]]}],
        }
    )
    assert entidade.bbox_campo == []
    assert entidade.tipos_alternativos[0].bbox_campo == []


# --------------------------------------------------------------------------- #
# a exportação não usa o campo
# --------------------------------------------------------------------------- #


def _decisoes_padrao(corpo: dict[str, Any]) -> list[dict[str, Any]]:
    decisoes = []
    for pagina in corpo["paginas"]:
        for entidade in pagina["entidades"]:
            acao = PERFIL_PADRAO[EntityType[entidade["type"]]]
            decisoes.append(
                {
                    "entidade_id": entidade["id"],
                    "pagina": pagina["numero"],
                    "acao": "TARJAR" if acao is AcaoRedacao.TARJAR else "PUBLICAR",
                }
            )
    return decisoes


def _regravar_campo(
    armazenamento: Armazenamento,
    job_id: str,
    corpo: dict[str, Any],
    campo: list[list[float]],
) -> None:
    """Troca o ``bbox_campo`` de TODA entidade (e alternativa) no resultado."""
    paginas = []
    for pagina in corpo["paginas"]:
        for entidade in pagina["entidades"]:
            entidade["bbox_campo"] = campo
            for alternativa in entidade["tipos_alternativos"]:
                alternativa["bbox_campo"] = campo
        paginas.append(PaginaResponse.model_validate(pagina))
    armazenamento.escrever_resultado(job_id, paginas)


def _exportar(cliente: TestClient, job_id: str, corpo: dict[str, Any]) -> bytes:
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar",
        json={"decisoes": _decisoes_padrao(corpo)},
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.content


def _texto(conteudo: bytes, tmp_path: Path, nome: str) -> str:
    caminho = tmp_path / nome
    caminho.write_bytes(conteudo)
    return "\n".join(p.text for p in extract_pdf(caminho).pages)


def _conferir_cpf_parcial(texto: str) -> None:
    """O CPF saiu ``***.982.247-**``: o meio fica, as pontas não."""
    assert ".982.247-" in texto, "o meio do CPF sumiu do PDF exportado"
    assert "529" not in texto and "-25" not in texto


def test_exportacao_identica_com_e_sem_campo(
    cliente: TestClient, config: Config, pdf_documentos: Path, tmp_path: Path
) -> None:
    """Campo verdadeiro, vazio (backend antigo) ou adulterado para a página
    inteira: o PDF exportado tem o mesmo texto nos três casos."""
    armazenamento = Armazenamento(config.diretorio_base)
    textos = []
    for indice, campo in enumerate([None, [], [[0.0, 0.0, 595.0, 842.0]]]):
        job_id, corpo = _job(cliente, pdf_documentos)
        if campo is not None:
            _regravar_campo(armazenamento, job_id, corpo, campo)
            relido = cliente.get(f"/api/documentos/{job_id}").json()
            assert all(e["bbox_campo"] == campo for e in _entidades(relido))
        textos.append(
            _texto(_exportar(cliente, job_id, corpo), tmp_path, f"{indice}.pdf")
        )

    assert textos[0] == textos[1] == textos[2]
    _conferir_cpf_parcial(textos[0])


def test_sabotagem_exportar_pelo_campo_apaga_o_meio_do_cpf(
    cliente: TestClient,
    pdf_documentos: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sabotagem: a redação passa a tarjar pela geometria do campo.

    ``bbox_campo`` é ``bboxes_for_span`` do span inteiro; trocar a geometria
    da redação por ela some com o meio do CPF. A verificação independente
    aprova mesmo assim (tarja a mais não vaza nada), então quem acusa é a
    conferência do texto exportado — a mesma de
    :func:`test_exportacao_identica_com_e_sem_campo`.
    """

    def pelo_campo(pagina: PageExtraction, entidade: Entity) -> list[BBox]:
        return bboxes_for_span(pagina, entidade.start, entidade.end)

    monkeypatch.setattr(redator.redacao, "bboxes_for_entity", pelo_campo)
    job_id, corpo = _job(cliente, pdf_documentos)

    texto = _texto(_exportar(cliente, job_id, corpo), tmp_path, "sabotado.pdf")

    assert "982" not in texto
    with pytest.raises(AssertionError, match="meio do CPF sumiu"):
        _conferir_cpf_parcial(texto)
