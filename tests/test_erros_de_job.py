"""Mensagem de erro de job: fixa, em português, sem caminho nem id (A19, Fase 18).

Antes, o ``erro`` do ``estado.json`` (e da resposta da API) era
``"<Tipo>: <mensagem da biblioteca>"``, e a mensagem do PyMuPDF traz o
caminho do arquivo — com o nome de usuário do Windows e o ``job_id``. Agora
cada falha conhecida vira uma frase fixa, e o resto vira uma genérica. O log
fica só com o tipo da exceção.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from redator.api import jobs
from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import (
    MENSAGEM_FALHA_GENERICA,
    MENSAGEM_PDF_COM_SENHA,
    MENSAGEM_PDF_ILEGIVEL,
    MENSAGEM_PDF_SEM_PAGINAS,
    processar_documento,
)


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
    return Config(diretorio_base=tmp_path / "jobs", ttl_segundos=1800)


@pytest.fixture
def cliente(config: Config) -> Iterator[TestClient]:
    aplicacao = criar_app(config, ProcessadorSincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def _pdf_valido() -> bytes:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), "CPF 529.982.247-25", fontname="helv")
    dados = io.BytesIO()
    documento.save(dados)
    documento.close()
    return dados.getvalue()


def _pdf_com_senha() -> bytes:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), "Despacho.", fontname="helv")
    dados = io.BytesIO()
    documento.save(
        dados, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="abc", owner_pw="xyz"
    )
    documento.close()
    return dados.getvalue()


_ZERO_PAGINAS = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)

CASOS = {
    "truncado": (
        lambda: _pdf_valido()[: len(_pdf_valido()) // 3],
        MENSAGEM_PDF_ILEGIVEL,
    ),
    "so_cabecalho": (lambda: b"%PDF-1.4\n%%EOF\n", MENSAGEM_PDF_ILEGIVEL),
    "zero_paginas": (lambda: _ZERO_PAGINAS, MENSAGEM_PDF_SEM_PAGINAS),
    "com_senha": (_pdf_com_senha, MENSAGEM_PDF_COM_SENHA),
}


def _enviar(cliente: TestClient, conteudo: bytes) -> dict[str, Any]:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": ("documento.pdf", conteudo, "application/pdf")},
    )
    assert resposta.status_code == 202
    corpo = cliente.get(f"/api/documentos/{resposta.json()['id']}")
    assert corpo.status_code == 200
    return dict(corpo.json())


def _sem_rastro(corpo: dict[str, Any], tmp_path: Path) -> None:
    """Nem caminho, nem usuário, nem id fora do próprio campo ``id``."""
    job_id = corpo["id"]
    resto = json.dumps({k: v for k, v in corpo.items() if k != "id"})
    erro = corpo["erro"]
    assert job_id not in resto
    assert job_id[:8] not in erro
    assert "C:\\" not in erro and ":\\" not in erro
    assert "\\" not in erro and "/" not in erro
    assert str(tmp_path) not in resto
    assert Path.home().name not in erro


@pytest.mark.parametrize("caso", sorted(CASOS))
def test_pdf_com_problema_vira_mensagem_fixa(
    cliente: TestClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    caso: str,
) -> None:
    gerar, mensagem = CASOS[caso]

    with caplog.at_level(logging.ERROR, logger="redator.api.jobs"):
        corpo = _enviar(cliente, gerar())

    assert corpo["status"] == "erro"
    assert corpo["erro"] == mensagem
    _sem_rastro(corpo, tmp_path)
    falhas = [r.getMessage() for r in caplog.records if "falhou" in r.getMessage()]
    assert len(falhas) == 1
    assert str(tmp_path) not in falhas[0]
    assert "\\" not in falhas[0]


def test_falha_inesperada_vira_mensagem_generica_sem_o_texto_dela(
    cliente: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    segredo = r"C:\Users\fulano\AppData\segredo 529.982.247-25"

    def quebrar(*_: Any, **__: Any) -> Any:
        raise RuntimeError(segredo)

    monkeypatch.setattr(jobs, "extrair", quebrar)

    with caplog.at_level(logging.DEBUG):
        corpo = _enviar(cliente, _pdf_valido())

    assert corpo["erro"] == MENSAGEM_FALHA_GENERICA
    _sem_rastro(corpo, tmp_path)
    assert segredo not in caplog.text
    assert "RuntimeError" in caplog.text


def test_pdf_valido_continua_pronto(cliente: TestClient) -> None:
    corpo = _enviar(cliente, _pdf_valido())

    assert corpo["status"] == "pronto"
    assert corpo["erro"] is None
