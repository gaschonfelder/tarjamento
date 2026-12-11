"""Fase 20: a extração do job vai para o disco, e a exportação a reaproveita.

O que precisa valer:

- a extração gravada e relida é IGUAL à original, campo a campo, em PDF
  nativo e em PDF digitalizado (OCR, com palavras de baixa confiança);
- arquivo de outro PDF, de outra versão ou corrompido é recusado, e a
  exportação volta a extrair do original;
- a exportação não faz OCR do original quando a extração está gravada;
- com ou sem a extração gravada, o PDF exportado é o mesmo.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pymupdf
import pytest
from fastapi.testclient import TestClient

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import extrair, processar_documento
from redator.api.storage import Armazenamento
from redator.entities import EntityType
from redator.pdf import DocumentExtraction
from redator.pdf.serializacao import (
    VERSAO_FORMATO,
    ExtracaoInvalida,
    de_bytes,
    para_bytes,
)
from redator.perfil import PERFIL_PADRAO, AcaoRedacao


class ProcessadorSincrono:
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
    return Config(diretorio_base=tmp_path / "jobs")


@pytest.fixture
def armazenamento(config: Config) -> Armazenamento:
    return Armazenamento(config.diretorio_base)


@pytest.fixture
def cliente(config: Config) -> Iterator[TestClient]:
    aplicacao = criar_app(config, ProcessadorSincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def _enviar(cliente: TestClient, caminho: Path) -> str:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": (caminho.name, caminho.read_bytes(), "application/pdf")},
    )
    assert resposta.status_code == 202
    return str(resposta.json()["id"])


def _decisoes(paginas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "entidade_id": entidade["id"],
            "pagina": pagina["numero"],
            "acao": (
                "TARJAR"
                if PERFIL_PADRAO[EntityType[entidade["type"]]] is AcaoRedacao.TARJAR
                else "PUBLICAR"
            ),
        }
        for pagina in paginas
        for entidade in pagina["entidades"]
    ]


def _exportar(cliente: TestClient, job_id: str) -> Any:
    paginas = cliente.get(f"/api/documentos/{job_id}").json()["paginas"]
    return cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": _decisoes(paginas)}
    )


def _paginas_do_pdf(conteudo: bytes) -> list[tuple[str, bytes]]:
    """Texto e renderização de cada página: o que o PDF mostra."""
    with pymupdf.open(stream=conteudo, filetype="pdf") as documento:
        return [
            (pagina.get_text(), pagina.get_pixmap(dpi=72).samples)
            for pagina in documento
        ]


# --------------------------------------------------------------------------- #
# serialização
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "fixture", ["pdf_documentos", "pdf_escaneado", "pdf_so_imagem"]
)
def test_extracao_volta_identica(fixture: str, request: pytest.FixtureRequest) -> None:
    caminho: Path = request.getfixturevalue(fixture)
    original = extrair(caminho)
    relida = de_bytes(para_bytes(original, sha256_original="x"), sha256_original="x")
    assert relida == original
    # Tipos também: caixa é tupla, como a extração cria.
    for pagina_a, pagina_b in zip(original.pages, relida.pages, strict=True):
        assert [type(c.bbox) for c in pagina_b.char_boxes] == [
            type(c.bbox) for c in pagina_a.char_boxes
        ]


def test_ocr_com_palavras_de_baixa_confianca_volta_identico(
    pdf_escaneado: Path,
) -> None:
    original = extrair(pdf_escaneado)
    assert any(p.origem_ocr for p in original.pages)
    relida = de_bytes(para_bytes(original, sha256_original="h"), sha256_original="h")
    assert [p.low_confidence_words for p in relida.pages] == [
        p.low_confidence_words for p in original.pages
    ]
    assert relida == original


def test_extracao_de_outro_pdf_e_recusada(pdf_documentos: Path) -> None:
    dados = para_bytes(extrair(pdf_documentos), sha256_original="aaa")
    with pytest.raises(ExtracaoInvalida):
        de_bytes(dados, sha256_original="bbb")


def test_extracao_de_outra_versao_e_recusada() -> None:
    corpo = {"versao": VERSAO_FORMATO + 1, "sha256_original": "h", "paginas": []}
    dados = gzip.compress(json.dumps(corpo).encode())
    with pytest.raises(ExtracaoInvalida):
        de_bytes(dados, sha256_original="h")


@pytest.mark.parametrize("dados", [b"", b"lixo", gzip.compress(b"{nao e json")])
def test_extracao_corrompida_e_recusada(dados: bytes) -> None:
    with pytest.raises(ExtracaoInvalida):
        de_bytes(dados, sha256_original="h")


def test_extracao_incompleta_e_recusada() -> None:
    corpo = {
        "versao": VERSAO_FORMATO,
        "sha256_original": "h",
        "paginas": [{"page": 0, "text": "ab", "origem_ocr": False}],
    }
    with pytest.raises(ExtracaoInvalida):
        de_bytes(gzip.compress(json.dumps(corpo).encode()), sha256_original="h")


# --------------------------------------------------------------------------- #
# o job grava; o armazenamento confere
# --------------------------------------------------------------------------- #


def test_job_grava_a_extracao_que_a_deteccao_viu(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    assert armazenamento.caminho_extracao(job_id).is_file()
    gravada = armazenamento.ler_extracao(job_id)
    assert gravada == extrair(armazenamento.caminho_pdf(job_id))


def test_extracao_some_com_o_job(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    assert cliente.delete(f"/api/documentos/{job_id}").status_code == 204
    assert not armazenamento.caminho_extracao(job_id).parent.exists()


def test_extracao_nao_bate_com_original_trocado(
    cliente: TestClient,
    pdf_documentos: Path,
    pdf_cep: Path,
    armazenamento: Armazenamento,
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    armazenamento.caminho_pdf(job_id).write_bytes(pdf_cep.read_bytes())
    assert armazenamento.ler_extracao(job_id) is None


def test_falha_ao_gravar_extracao_nao_derruba_o_job(
    cliente: TestClient,
    pdf_documentos: Path,
    armazenamento: Armazenamento,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def falhar(self: Armazenamento, job_id: str, documento: DocumentExtraction) -> None:
        raise OSError("disco cheio (simulado)")

    monkeypatch.setattr(Armazenamento, "escrever_extracao", falhar)
    job_id = _enviar(cliente, pdf_documentos)
    assert cliente.get(f"/api/documentos/{job_id}").json()["status"] == "pronto"
    assert not armazenamento.caminho_extracao(job_id).exists()
    # Com o disco ainda recusando, a exportação (que precisa gravar a
    # extração de reserva e o PDF tarjado) falha com mensagem clara, e o job
    # fica para outra tentativa.
    resposta = _exportar(cliente, job_id)
    assert resposta.status_code == 500
    assert "falhou antes de terminar" in resposta.json()["detail"]["mensagem"]
    assert armazenamento.ler_estado(job_id) is not None
    # Com o disco de volta, a mesma exportação passa.
    monkeypatch.undo()
    assert _exportar(cliente, job_id).status_code == 200


# --------------------------------------------------------------------------- #
# a exportação reaproveita
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("fixture", ["pdf_documentos", "pdf_escaneado"])
def test_exportacao_nao_extrai_o_original_de_novo(
    fixture: str,
    request: pytest.FixtureRequest,
    cliente: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id = _enviar(cliente, request.getfixturevalue(fixture))
    extraidos: list[Path] = []

    def espiar(caminho: Any, **_: Any) -> DocumentExtraction:
        extraidos.append(Path(caminho))
        raise AssertionError("a exportacao extraiu o original de novo")

    # As duas leituras do original que a Fase 20 elimina: a de
    # ``_entidades_conhecidas`` (via jobs.extrair) e a de ``redigir_pdf``.
    monkeypatch.setattr("redator.api.jobs.extrair", espiar)
    monkeypatch.setattr("redator.redacao.extrair_documento", espiar)
    resposta = _exportar(cliente, job_id)
    assert resposta.status_code == 200, resposta.text
    assert extraidos == []


@pytest.mark.parametrize("estrago", ["apagar", "corromper"])
@pytest.mark.parametrize("fixture", ["pdf_documentos", "pdf_escaneado"])
def test_sem_extracao_gravada_a_exportacao_sai_igual(
    fixture: str,
    estrago: str,
    request: pytest.FixtureRequest,
    cliente: TestClient,
    armazenamento: Armazenamento,
) -> None:
    caminho: Path = request.getfixturevalue(fixture)
    com = _exportar(cliente, _enviar(cliente, caminho))
    assert com.status_code == 200, com.text

    job_id = _enviar(cliente, caminho)
    arquivo = armazenamento.caminho_extracao(job_id)
    if estrago == "apagar":
        arquivo.unlink()
    else:
        arquivo.write_bytes(b"corrompido")
    sem = _exportar(cliente, job_id)
    assert sem.status_code == 200, sem.text

    assert _paginas_do_pdf(com.content) == _paginas_do_pdf(sem.content)


def test_extracao_de_reserva_passa_pelo_exportador(
    config: Config, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    """Sem extração gravada, quem a refaz é o exportador (fila e tempo limite)."""
    from redator.api.exportacao import ExportadorEmProcessos

    class Espiao(ExportadorEmProcessos):
        preparos: ClassVar[list[str]] = []

        def preparar_extracao(self, job_id: str, paginas: int) -> None:
            self.preparos.append(job_id)
            super().preparar_extracao(job_id, paginas)

    aplicacao = criar_app(
        config, ProcessadorSincrono(config), acesso=Acesso(), exportador=Espiao(config)
    )
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        com = _enviar(cliente, pdf_documentos)
        assert _exportar(cliente, com).status_code == 200
        assert Espiao.preparos == []

        sem = _enviar(cliente, pdf_documentos)
        armazenamento.caminho_extracao(sem).unlink()
        assert _exportar(cliente, sem).status_code == 200
        assert Espiao.preparos == [sem]


def test_extracao_que_nao_pode_ser_preparada_vira_500(
    config: Config, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    from redator.api.exportacao import ExportadorEmProcessos

    class SemGravar(ExportadorEmProcessos):
        def preparar_extracao(self, job_id: str, paginas: int) -> None:
            pass  # como se a gravação tivesse falhado no filho

    aplicacao = criar_app(
        config,
        ProcessadorSincrono(config),
        acesso=Acesso(),
        exportador=SemGravar(config),
    )
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        job_id = _enviar(cliente, pdf_documentos)
        armazenamento.caminho_extracao(job_id).unlink()
        resposta = _exportar(cliente, job_id)
        assert resposta.status_code == 500
        assert "falhou antes de terminar" in resposta.json()["detail"]["mensagem"]
        assert armazenamento.ler_estado(job_id) is not None
