"""Testes da API de revisão.

O processador de jobs é injetado, e não o de produção (um processo filho por
job, testado à parte em ``test_servidor.py``). Duas montagens, porque os
testes precisam das duas metades do assíncrono:

- ``cliente`` usa :class:`ProcessadorSincrono`: o job roda ali mesmo, antes
  de o POST responder. Serve para ver o resultado sem processo nenhum.
- ``cliente_enfileirado`` usa :class:`ProcessadorInerte`: aceita o job e não
  roda nada. É a única forma de observar o estado que a interface vê entre o
  POST e o fim do processamento.

Os dois clientes se apresentam como loopback (``LOCAL``): sem senha
configurada, a API só atende a própria máquina.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import extrair, processar_documento, purgar_expirados
from redator.api.schemas import JobStatus
from redator.api.storage import Armazenamento, ErroLimpeza, novo_job_id
from redator.detectors import TODOS_DETECTORES
from redator.entities import Entity, EntityType
from redator.ocr import extract_pdf_scanned, montar_pagina_de_dados
from redator.pdf import DocumentExtraction, PageExtraction, bboxes_for_span, extract_pdf
from redator.pipeline import detect_all

PDF_REAL = (
    Path(__file__).parent
    / "fixtures"
    / "pdf_manual"
    / "FUNSERV_Ata_Conselho_Fiscal_DADOS_FICTICIOS_TESTE.pdf"
)


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #


LOCAL = ("127.0.0.1", 50000)


class ProcessadorSincrono:
    """Roda o job na hora, na mesma thread de quem submeteu."""

    def __init__(self, config: Config) -> None:
        self._config = config

    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        processar_documento(job_id, self._config)

    def encerrar(self) -> None:
        pass


class ProcessadorInerte:
    """Aceita o job e não roda nada: ele fica em RECEBIDO."""

    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        pass

    def encerrar(self) -> None:
        pass


def _app(config: Config, *, sincrono: bool) -> FastAPI:
    processador = ProcessadorSincrono(config) if sincrono else ProcessadorInerte()
    return criar_app(config, processador, acesso=Acesso())


@pytest.fixture
def config(tmp_path: Path) -> Config:
    """Diretório descartável e TTL folgado — quem testa TTL o encurta."""
    return Config(
        diretorio_base=tmp_path / "jobs",
        tamanho_maximo_bytes=1024 * 1024,
        ttl_segundos=1800,
    )


@pytest.fixture
def armazenamento(config: Config) -> Armazenamento:
    return Armazenamento(config.diretorio_base)


@pytest.fixture
def cliente(config: Config) -> Iterator[TestClient]:
    """POST processa o documento antes de responder."""
    with TestClient(_app(config, sincrono=True), client=LOCAL) as cliente:
        yield cliente


@pytest.fixture
def cliente_enfileirado(config: Config) -> Iterator[TestClient]:
    """POST só enfileira: nada processa."""
    with TestClient(_app(config, sincrono=False), client=LOCAL) as cliente:
        yield cliente


def enviar(
    cliente: TestClient, caminho: Path, nome: str = "documento.pdf"
) -> httpx.Response:
    return cliente.post(
        "/api/documentos",
        files={"arquivo": (nome, caminho.read_bytes(), "application/pdf")},
    )


def entidades(corpo: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for pagina in corpo["paginas"] for e in pagina["entidades"]]


# --------------------------------------------------------------------------- #
# POST /api/documentos
# --------------------------------------------------------------------------- #


def test_post_devolve_recebido_com_id(
    cliente_enfileirado: TestClient, pdf_documentos: Path
) -> None:
    resposta = enviar(cliente_enfileirado, pdf_documentos)

    assert resposta.status_code == 202
    corpo = resposta.json()
    assert corpo["status"] == JobStatus.RECEBIDO.value
    assert len(corpo["id"]) == 32
    assert corpo["paginas"] is None
    assert corpo["erro"] is None
    assert datetime.fromisoformat(corpo["expira_em"]) > datetime.now(UTC)


def test_post_nao_espera_o_processamento(
    cliente_enfileirado: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    """Sem worker, o job fica em RECEBIDO — prova de que o POST não processou."""
    job_id = enviar(cliente_enfileirado, pdf_documentos).json()["id"]

    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    assert estado.status is JobStatus.RECEBIDO


def test_pdf_vai_para_fora_do_repositorio(
    cliente_enfileirado: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = enviar(cliente_enfileirado, pdf_documentos).json()["id"]

    destino = armazenamento.caminho_pdf(job_id)
    assert destino.is_file()
    assert destino.read_bytes() == pdf_documentos.read_bytes()
    assert Path(__file__).parents[1] not in destino.parents


def test_arquivo_que_nao_e_pdf_e_recusado(
    cliente_enfileirado: TestClient, tmp_path: Path
) -> None:
    falso = tmp_path / "documento.pdf"
    falso.write_bytes(b"PK\x03\x04 isto e um zip com nome de pdf")

    resposta = enviar(cliente_enfileirado, falso)

    assert resposta.status_code == 415


def test_extensao_e_content_type_nao_bastam(
    cliente_enfileirado: TestClient, tmp_path: Path, armazenamento: Armazenamento
) -> None:
    """A recusa é por magic bytes: nome e content-type vêm do cliente."""
    falso = tmp_path / "documento.pdf"
    falso.write_bytes(b"%PD\xc3 quase")

    assert enviar(cliente_enfileirado, falso).status_code == 415
    # Nenhum diretório de job; além da trava de instância (arquivo), só a
    # pasta temporária do servidor, que não é job (Fase 18).
    assert not [
        p for p in armazenamento.base.iterdir() if p.is_dir() and p.name != "tmp"
    ]


def test_arquivo_acima_do_maximo_e_recusado(
    tmp_path: Path, config: Config, pdf_documentos: Path
) -> None:
    apertado = Config(diretorio_base=config.diretorio_base, tamanho_maximo_bytes=64)
    with TestClient(_app(apertado, sincrono=False), client=LOCAL) as cliente:
        assert enviar(cliente, pdf_documentos).status_code == 413


# --------------------------------------------------------------------------- #
# GET /api/documentos/{job_id}
# --------------------------------------------------------------------------- #


def test_get_antes_de_processar(
    cliente_enfileirado: TestClient, pdf_documentos: Path
) -> None:
    job_id = enviar(cliente_enfileirado, pdf_documentos).json()["id"]

    corpo = cliente_enfileirado.get(f"/api/documentos/{job_id}").json()

    assert corpo["status"] in {
        JobStatus.RECEBIDO.value,
        JobStatus.PROCESSANDO.value,
    }
    assert corpo["paginas"] is None


def test_get_depois_de_processar(cliente: TestClient, pdf_documentos: Path) -> None:
    """O worker síncrono já rodou dentro do POST; aqui só se lê o resultado."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]

    corpo = cliente.get(f"/api/documentos/{job_id}").json()

    assert corpo["status"] == JobStatus.PRONTO.value
    assert corpo["progresso"] == 1.0
    assert corpo["erro"] is None
    assert len(corpo["paginas"]) == 1


def test_entidades_do_pdf_conhecido(cliente: TestClient, pdf_documentos: Path) -> None:
    """As três linhas do fixture: CPF validado, CNPJ validado e telefone."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    achadas = entidades(cliente.get(f"/api/documentos/{job_id}").json())

    por_tipo = {e["type"]: e for e in achadas}
    assert {"CPF", "CNPJ", "TELEFONE"} <= set(por_tipo)

    cpf = por_tipo["CPF"]
    assert cpf["texto_original"] == "529.982.247-25"
    assert cpf["validated"] is True
    assert cpf["confidence"] == 0.99
    assert cpf["context"] is not None
    assert cpf["pagina"] == 0
    assert len(cpf["id"]) == 32
    assert por_tipo["CNPJ"]["texto_original"] == "46.634.044/0001-74"


def test_cada_entidade_tem_id_proprio(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    achadas = entidades(cliente.get(f"/api/documentos/{job_id}").json())

    ids = [e["id"] for e in achadas]
    assert len(ids) == len(set(ids))


def test_bboxes_caem_dentro_da_pagina(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    """Sem isso a interface não teria onde desenhar a tarja."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    corpo = cliente.get(f"/api/documentos/{job_id}").json()

    for pagina in corpo["paginas"]:
        assert pagina["largura"] > 0 and pagina["altura"] > 0
        for entidade in pagina["entidades"]:
            assert entidade["bboxes"], "entidade sem caixa nao e tarjavel"
            for x0, y0, x1, y1 in entidade["bboxes"]:
                assert 0 <= x0 < x1 <= pagina["largura"]
                assert 0 <= y0 < y1 <= pagina["altura"]


def _cpf_da_pagina(documento: DocumentExtraction) -> tuple[PageExtraction, Entity]:
    """A página 0 e o seu único CPF, na extração dada."""
    pagina = documento.pages[0]
    (cpf,) = [
        e
        for e in detect_all(
            pagina.text, list(TODOS_DETECTORES), origem_ocr=pagina.origem_ocr
        )
        if e.type is EntityType.CPF
    ]
    return pagina, cpf


def _caixa_do_cpf(documento: DocumentExtraction) -> list[tuple[float, ...]]:
    """O span inteiro do unico CPF da pagina 0, na extracao dada."""
    pagina, cpf = _cpf_da_pagina(documento)
    return bboxes_for_span(pagina, cpf.start, cpf.end)


def test_previa_do_cpf_nativo_e_5_caixas_nos_digitos_ocultos(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    """A previa ja e o ***.982.247-**: uma caixa por digito oculto, 5 ao todo —

    o que o revisor ve e exatamente o que redigir_pdf desenha no final.
    Nenhuma delas cobre os 6 digitos do meio nem a pontuacao.
    """
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    achadas = entidades(cliente.get(f"/api/documentos/{job_id}").json())

    (cpf,) = [e for e in achadas if e["type"] == "CPF"]
    pagina, entidade = _cpf_da_pagina(extract_pdf(pdf_documentos))
    ocultos = [pagina.char_boxes[entidade.start + i].bbox for i in (0, 1, 2, 12, 13)]
    assert len(cpf["bboxes"]) == 5
    for recebida, esperada in zip(cpf["bboxes"], ocultos, strict=True):
        assert recebida == pytest.approx(list(esperada))
    meio = {pagina.char_boxes[entidade.start + i].bbox for i in range(3, 12)}
    assert not {tuple(b) for b in cpf["bboxes"]} & meio


class _MotorOcrFalso:
    """``CPF 529.982.247-25`` como duas palavras, sem Tesseract.

    Mesma granularidade do motor real: cada caractere do CPF carrega a caixa
    da palavra inteira.
    """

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


def test_previa_do_cpf_ocr_e_uma_caixa_no_span_inteiro(
    config: Config, pdf_escaneado: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PDF so imagem: o job cai no OCR, e ai o CPF e tarjado inteiro.

    Fallback conservador da Fase 9: a granularidade do OCR e por palavra, sem
    como isolar os 5 digitos — uma caixa so, a do span inteiro.
    """
    monkeypatch.setattr("redator.ocr.hibrido.extract_pdf_scanned", _extrator_ocr_falso)
    # O PDF escaneado de fixture passa de 1 MB, o teto do ``config`` padrao.
    folgado = Config(
        diretorio_base=config.diretorio_base,
        tamanho_maximo_bytes=10 * 1024 * 1024,
    )

    with TestClient(_app(folgado, sincrono=True), client=LOCAL) as cliente:
        job_id = enviar(cliente, pdf_escaneado).json()["id"]
        achadas = entidades(cliente.get(f"/api/documentos/{job_id}").json())

    (cpf,) = [e for e in achadas if e["type"] == "CPF"]
    assert cpf["texto_original"] == "529.982.247-25"
    (esperada,) = _caixa_do_cpf(_extrator_ocr_falso(pdf_escaneado))
    assert len(cpf["bboxes"]) == 1
    assert cpf["bboxes"][0] == pytest.approx(list(esperada))


def test_cpf_mascarado_requer_revisao_na_api(
    cliente: TestClient, gerador: ModuleType, tmp_path: Path
) -> None:
    caminho = gerador.gerar_pdf(tmp_path / "mascarado.pdf", ["CPF: ***.982.247-**"])
    job_id = enviar(cliente, caminho).json()["id"]
    achadas = entidades(cliente.get(f"/api/documentos/{job_id}").json())

    (mascarado,) = [e for e in achadas if e["type"] == "CPF_MASCARADO"]
    assert mascarado["requires_review"] is True


def test_pagina_sem_entidade_aparece_mesmo_assim(
    cliente: TestClient, pdf_vazio: Path
) -> None:
    job_id = enviar(cliente, pdf_vazio).json()["id"]
    corpo = cliente.get(f"/api/documentos/{job_id}").json()

    assert corpo["status"] == JobStatus.PRONTO.value
    assert len(corpo["paginas"]) == 1
    assert corpo["paginas"][0]["entidades"] == []


def test_get_de_id_inexistente_devolve_404(cliente: TestClient) -> None:
    assert cliente.get(f"/api/documentos/{novo_job_id()}").status_code == 404


@pytest.mark.parametrize(
    "job_id", ["..", "nao-e-um-id", "%2e%2e", "a" * 31, "A" * 32, "../../etc"]
)
def test_id_malformado_nao_vira_caminho(cliente: TestClient, job_id: str) -> None:
    """O id vira nome de diretório: aceitar ``..`` seria leitura arbitrária."""
    resposta = cliente.get(f"/api/documentos/{job_id}")
    assert resposta.status_code == 404


# --------------------------------------------------------------------------- #
# DELETE /api/documentos/{job_id}
# --------------------------------------------------------------------------- #


def test_delete_remove_job_e_get_devolve_404(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    assert cliente.get(f"/api/documentos/{job_id}").status_code == 200

    assert cliente.delete(f"/api/documentos/{job_id}").status_code == 204

    assert cliente.get(f"/api/documentos/{job_id}").status_code == 404
    assert not (armazenamento.base / job_id).exists()


def test_delete_apaga_pdf_e_resultado(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    diretorio = armazenamento.base / job_id
    assert list(diretorio.iterdir()), "o job deveria ter deixado arquivos"

    cliente.delete(f"/api/documentos/{job_id}")

    assert not diretorio.exists()


def test_delete_de_id_inexistente_devolve_404(cliente: TestClient) -> None:
    assert cliente.delete(f"/api/documentos/{novo_job_id()}").status_code == 404


# --------------------------------------------------------------------------- #
# TTL e expiração
# --------------------------------------------------------------------------- #


def test_purga_apaga_tudo_do_job_vencido(
    cliente: TestClient,
    pdf_documentos: Path,
    config: Config,
    armazenamento: Armazenamento,
) -> None:
    """O que a varredura periódica faz, chamado direto — sem esperar o tempo."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    diretorio = armazenamento.base / job_id
    assert (diretorio / "original.pdf").is_file()
    assert (diretorio / "resultado.json").is_file()

    vencido = armazenamento.ler_estado(job_id)
    assert vencido is not None
    armazenamento.escrever_estado(
        vencido.model_copy(update={"expira_em": datetime.now(UTC) - timedelta(1)})
    )

    assert purgar_expirados(config) == [job_id]
    assert not diretorio.exists()
    assert cliente.get(f"/api/documentos/{job_id}").status_code == 404


def test_purga_respeita_prazo_ainda_valido(
    cliente: TestClient,
    pdf_documentos: Path,
    config: Config,
    armazenamento: Armazenamento,
) -> None:
    job_id = enviar(cliente, pdf_documentos).json()["id"]

    assert purgar_expirados(config) == []
    assert (armazenamento.base / job_id).is_dir()
    assert cliente.get(f"/api/documentos/{job_id}").status_code == 200


def test_job_vencido_nao_e_servido_mesmo_sem_scheduler(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    """A rede de segurança: o GET destrói o que venceu, ninguém precisa varrer."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    armazenamento.escrever_estado(
        estado.model_copy(
            update={"expira_em": datetime.now(UTC) - timedelta(seconds=1)}
        )
    )

    assert cliente.get(f"/api/documentos/{job_id}").status_code == 404
    assert not (armazenamento.base / job_id).exists()


def test_purgar_expirados_varre_so_o_vencido(
    cliente: TestClient,
    pdf_documentos: Path,
    config: Config,
    armazenamento: Armazenamento,
) -> None:
    vencido = enviar(cliente, pdf_documentos).json()["id"]
    vivo = enviar(cliente, pdf_documentos).json()["id"]
    estado = armazenamento.ler_estado(vencido)
    assert estado is not None
    armazenamento.escrever_estado(
        estado.model_copy(update={"expira_em": datetime.now(UTC) - timedelta(1)})
    )

    assert purgar_expirados(config) == [vencido]

    assert not (armazenamento.base / vencido).exists()
    assert (armazenamento.base / vivo).is_dir()


# --------------------------------------------------------------------------- #
# Armazenamento.remover — retentativa e falha visível (Windows)
#
# Achado intermitente: no Windows, ``shutil.rmtree`` pode falhar mesmo com
# todo arquivo do nosso próprio código fechado corretamente — o SO demora um
# instante a mais para liberar o lock depois do close(), e nesse intervalo um
# antivírus/indexador que tenha aberto o arquivo pode segurá-lo por mais um
# punhado de milissegundos. Ver DECISOES.md, Fase 3, item 11.
# --------------------------------------------------------------------------- #


def test_remocao_sobrevive_a_handle_momentaneamente_aberto(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    """Reproduz o cenário do achado: um handle aberto no instante da remoção.

    Simula o antivírus/indexador (ou o instante entre o ``close()`` do nosso
    código e o SO liberar o lock de verdade): o arquivo está aberto quando
    ``remover`` é chamado, e é fechado pouco depois, ainda dentro da janela de
    retentativa. Antes desta correção (``shutil.rmtree(..., ignore_errors=True)``
    numa tentativa só), isso apagava o diretório pela metade e devolvia
    sucesso de qualquer jeito; a asserção abaixo falha nesse regime.
    """
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    diretorio = armazenamento.base / job_id
    handle = (diretorio / "original.pdf").open("rb")
    try:
        liberador = threading.Timer(0.15, handle.close)
        liberador.start()

        assert armazenamento.remover(job_id) is True
        assert not diretorio.exists()
    finally:
        liberador.join()
        if not handle.closed:
            handle.close()


def test_remocao_levanta_erro_se_handle_nunca_libera(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    """Esgotadas as retentativas, o erro sobe — nunca mais é engolido."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    diretorio = armazenamento.base / job_id
    handle = (diretorio / "original.pdf").open("rb")
    try:
        with pytest.raises(ErroLimpeza):
            armazenamento.remover(job_id)
        # A falha foi visível, mas nao destruiu o que ainda podia ser
        # limpo depois: o diretorio continua la para a proxima tentativa.
        assert diretorio.is_dir()
    finally:
        handle.close()

    # Com o handle liberado, uma nova tentativa resolve sozinha.
    assert armazenamento.remover(job_id) is True
    assert not diretorio.exists()


# --------------------------------------------------------------------------- #
# Escrita atomica de estado com leitor concorrente (Windows) — Fase 10
#
# No Windows, os.replace por cima de um arquivo que outro processo tem aberto
# falha com PermissionError. O servidor le estado.json a cada consulta de
# estado enquanto o processo filho o reescreve: sem retentativa, o filho
# morria e o job virava ERRO ao acaso.
# --------------------------------------------------------------------------- #

so_windows = pytest.mark.skipif(
    sys.platform != "win32",
    reason="so o Windows bloqueia o replace sobre arquivo aberto",
)


@so_windows
def test_escrita_de_estado_sobrevive_a_leitor_concorrente(
    cliente_enfileirado: TestClient,
    pdf_documentos: Path,
    armazenamento: Armazenamento,
) -> None:
    job_id = enviar(cliente_enfileirado, pdf_documentos).json()["id"]
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    leitor = (armazenamento.base / job_id / "estado.json").open("rb")
    try:
        liberador = threading.Timer(0.15, leitor.close)
        liberador.start()

        armazenamento.escrever_estado(
            estado.model_copy(update={"status": JobStatus.PROCESSANDO})
        )
    finally:
        liberador.join()
        if not leitor.closed:
            leitor.close()

    relido = armazenamento.ler_estado(job_id)
    assert relido is not None and relido.status is JobStatus.PROCESSANDO


@so_windows
def test_escrita_de_estado_desiste_se_o_leitor_nunca_solta(
    cliente_enfileirado: TestClient,
    pdf_documentos: Path,
    armazenamento: Armazenamento,
) -> None:
    """Esgotadas as retentativas o erro sobe, o estado antigo fica e o .tmp some."""
    job_id = enviar(cliente_enfileirado, pdf_documentos).json()["id"]
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    diretorio = armazenamento.base / job_id
    leitor = (diretorio / "estado.json").open("rb")
    try:
        with pytest.raises(PermissionError):
            armazenamento.escrever_estado(
                estado.model_copy(update={"status": JobStatus.PROCESSANDO})
            )
    finally:
        leitor.close()

    relido = armazenamento.ler_estado(job_id)
    assert relido is not None and relido.status is JobStatus.RECEBIDO
    assert not (diretorio / "estado.json.tmp").exists()


def test_obter_de_job_vencido_devolve_404_mesmo_se_limpeza_falhar(
    cliente: TestClient,
    pdf_documentos: Path,
    armazenamento: Armazenamento,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET nunca serve o que venceu, nem quando a limpeza física falha.

    O job já está logicamente morto (TTL vencido); a API responde 404 de
    qualquer jeito. Mas a falha de limpeza não pode desaparecer: tem de virar
    log crítico, porque é dado pessoal potencialmente retido além do TTL
    prometido.
    """
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    armazenamento.escrever_estado(
        estado.model_copy(
            update={"expira_em": datetime.now(UTC) - timedelta(seconds=1)}
        )
    )

    def _sempre_falha(self: Armazenamento, job_id: str) -> bool:
        raise ErroLimpeza("simulado: handle nunca libera")

    monkeypatch.setattr(Armazenamento, "remover", _sempre_falha)

    with caplog.at_level(logging.CRITICAL, logger="redator.api.storage"):
        resposta = cliente.get(f"/api/documentos/{job_id}")

    assert resposta.status_code == 404
    assert any(r.levelno == logging.CRITICAL for r in caplog.records)


def test_delete_devolve_500_se_limpeza_falhar_persistentemente(
    cliente: TestClient,
    pdf_documentos: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DELETE pediu destruição explícita: não pode fingir sucesso (204)."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]

    def _sempre_falha(self: Armazenamento, job_id: str) -> bool:
        raise ErroLimpeza("simulado: handle nunca libera")

    monkeypatch.setattr(Armazenamento, "remover", _sempre_falha)

    assert cliente.delete(f"/api/documentos/{job_id}").status_code == 500


def test_purgar_expirados_pula_job_cuja_limpeza_falha_e_continua(
    cliente: TestClient,
    pdf_documentos: Path,
    config: Config,
    armazenamento: Armazenamento,
) -> None:
    """Um job preso não trava a varredura dos outros, nem finge removido."""
    preso = enviar(cliente, pdf_documentos).json()["id"]
    vivo_mas_vencido = enviar(cliente, pdf_documentos).json()["id"]
    for job_id in (preso, vivo_mas_vencido):
        estado = armazenamento.ler_estado(job_id)
        assert estado is not None
        armazenamento.escrever_estado(
            estado.model_copy(update={"expira_em": datetime.now(UTC) - timedelta(1)})
        )

    diretorio_preso = armazenamento.base / preso
    handle = (diretorio_preso / "original.pdf").open("rb")
    try:
        removidos = purgar_expirados(config)
        assert removidos == [vivo_mas_vencido]
        assert diretorio_preso.is_dir()
    finally:
        handle.close()

    # liberado o handle, a proxima varredura termina o servico
    assert purgar_expirados(config) == [preso]


def test_ttl_configuravel_chega_ao_job(tmp_path: Path, pdf_documentos: Path) -> None:
    curto = Config(diretorio_base=tmp_path / "jobs", ttl_segundos=60)
    with TestClient(_app(curto, sincrono=False), client=LOCAL) as cliente:
        corpo = enviar(cliente, pdf_documentos).json()

    faltando = datetime.fromisoformat(corpo["expira_em"]) - datetime.now(UTC)
    assert timedelta(seconds=30) < faltando <= timedelta(seconds=60)


# --------------------------------------------------------------------------- #
# erro no worker
# --------------------------------------------------------------------------- #


def test_pdf_corrompido_vira_status_erro(cliente: TestClient, tmp_path: Path) -> None:
    """Passa no magic byte e quebra na extração: o job reporta, não some."""
    corrompido = tmp_path / "corrompido.pdf"
    corrompido.write_bytes(b"%PDF-1.7\nisto nao e a estrutura de um PDF\n")

    job_id = enviar(cliente, corrompido).json()["id"]
    corpo = cliente.get(f"/api/documentos/{job_id}").json()

    assert corpo["status"] == JobStatus.ERRO.value
    assert corpo["erro"]
    assert corpo["paginas"] is None


def test_erro_nao_trava_a_fila(
    cliente: TestClient, tmp_path: Path, pdf_documentos: Path
) -> None:
    corrompido = tmp_path / "corrompido.pdf"
    corrompido.write_bytes(b"%PDF-1.7\nlixo\n")
    enviar(cliente, corrompido)

    job_id = enviar(cliente, pdf_documentos).json()["id"]

    assert cliente.get(f"/api/documentos/{job_id}").json()["status"] == (
        JobStatus.PRONTO.value
    )


def test_job_cancelado_antes_do_worker_nao_ressuscita(
    cliente_enfileirado: TestClient,
    pdf_documentos: Path,
    config: Config,
    armazenamento: Armazenamento,
) -> None:
    job_id = enviar(cliente_enfileirado, pdf_documentos).json()["id"]
    cliente_enfileirado.delete(f"/api/documentos/{job_id}")

    processar_documento(job_id, config)

    assert not (armazenamento.base / job_id).exists()


# --------------------------------------------------------------------------- #
# escolha de extrator
# --------------------------------------------------------------------------- #


def test_pdf_com_texto_nativo_nao_chama_ocr(
    pdf_documentos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def nunca(*_: object, **__: object) -> None:
        raise AssertionError("OCR chamado para PDF com camada de texto")

    monkeypatch.setattr("redator.ocr.hibrido.extract_pdf_scanned", nunca)

    assert extrair(pdf_documentos).pages[0].text.strip()


def test_pdf_sem_texto_algum_cai_no_ocr(
    pdf_so_imagem: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rota testada sem Tesseract: o que importa é qual função é escolhida."""
    chamadas: list[Path] = []

    def sentinela(caminho: Path, **_: object) -> str:
        chamadas.append(caminho)
        return "ocr"

    monkeypatch.setattr("redator.ocr.hibrido.extract_pdf_scanned", sentinela)

    assert extrair(pdf_so_imagem) == "ocr"
    assert chamadas == [pdf_so_imagem]


# --------------------------------------------------------------------------- #
# segurança das respostas
# --------------------------------------------------------------------------- #


def test_nenhuma_resposta_e_cacheavel(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    """O corpo carrega CPF em texto claro: cache guardaria o dado além do TTL."""
    resposta = enviar(cliente, pdf_documentos)
    job_id = resposta.json()["id"]

    for atual in (resposta, cliente.get(f"/api/documentos/{job_id}")):
        assert atual.headers["cache-control"] == "no-store"


def test_api_nao_libera_origem_nenhuma(cliente: TestClient) -> None:
    """Sem CORS: uma página de terceiro não pode ler documento em revisão."""
    resposta = cliente.get(
        f"/api/documentos/{novo_job_id()}",
        headers={"Origin": "https://exemplo.invalido"},
    )
    assert "access-control-allow-origin" not in resposta.headers


def test_bind_padrao_e_loopback() -> None:
    config = Config(diretorio_base=Path("."))
    assert config.host == "127.0.0.1"
    assert config.exposto_na_rede is False
    aberto = Config(diretorio_base=Path("."), host="0.0.0.0")
    assert aberto.exposto_na_rede is True


# --------------------------------------------------------------------------- #
# PDF real (fora do controle de versão)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not PDF_REAL.is_file(), reason="PDF real nao esta nesta maquina")
def test_ata_real_de_ponta_a_ponta(cliente: TestClient) -> None:
    """Os 10 CPF e 7 EMAIL que a Fase 2 registrou, agora pela API."""
    job_id = enviar(cliente, PDF_REAL).json()["id"]
    corpo = cliente.get(f"/api/documentos/{job_id}").json()

    assert corpo["status"] == JobStatus.PRONTO.value
    assert len(corpo["paginas"]) == 4
    achadas = entidades(corpo)
    assert sum(e["type"] == "CPF" for e in achadas) == 10
    assert sum(e["type"] == "EMAIL" for e in achadas) == 7


# --------------------------------------------------------------------------- #
# GET /api/documentos/{id}/original — o PDF de volta, para a interface renderizar
# --------------------------------------------------------------------------- #


def test_original_devolve_o_pdf_enviado(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    """Byte a byte igual ao que subiu: e o mesmo arquivo, nao uma reescrita."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    resposta = cliente.get(f"/api/documentos/{job_id}/original")
    assert resposta.status_code == 200
    assert resposta.headers["content-type"] == "application/pdf"
    assert resposta.content == pdf_documentos.read_bytes()


def test_original_nao_e_cacheavel(cliente: TestClient, pdf_documentos: Path) -> None:
    """Serve dado pessoal em claro: nao pode ficar em cache de browser."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    resposta = cliente.get(f"/api/documentos/{job_id}/original")
    assert resposta.headers["cache-control"] == "no-store"
    assert resposta.headers["x-content-type-options"] == "nosniff"


def test_original_de_id_inexistente_devolve_404(cliente: TestClient) -> None:
    assert cliente.get(f"/api/documentos/{novo_job_id()}/original").status_code == 404


@pytest.mark.parametrize("job_id", ["..", "nao-e-um-id", "%2e%2e", "a" * 31, "A" * 32])
def test_original_com_id_malformado_nao_vira_caminho(
    cliente: TestClient, job_id: str
) -> None:
    assert cliente.get(f"/api/documentos/{job_id}/original").status_code == 404


def test_original_some_com_o_descarte(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    """O DELETE explicito leva o original junto — nao ha como rebaixa-lo."""
    job_id = enviar(cliente, pdf_documentos).json()["id"]
    assert cliente.get(f"/api/documentos/{job_id}/original").status_code == 200
    assert cliente.delete(f"/api/documentos/{job_id}").status_code == 204
    assert cliente.get(f"/api/documentos/{job_id}/original").status_code == 404


def test_original_disponivel_antes_de_processar(
    cliente_enfileirado: TestClient, pdf_documentos: Path
) -> None:
    """A interface pode buscar o PDF enquanto a deteccao ainda roda."""
    job_id = enviar(cliente_enfileirado, pdf_documentos).json()["id"]
    corpo = cliente_enfileirado.get(f"/api/documentos/{job_id}").json()
    assert corpo["status"] == "recebido"
    assert (
        cliente_enfileirado.get(f"/api/documentos/{job_id}/original").status_code == 200
    )
