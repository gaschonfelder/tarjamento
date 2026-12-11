"""Fase 20: a exportação de verdade num processo filho, como em produção.

O resto da suíte exporta no próprio processo (``conftest.py``). Aqui o
isolamento é ligado explicitamente: o filho nasce por *spawn*, redige,
verifica e devolve o relatório; trava e morre quando o alvo manda.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import _alvos_processo
import pytest
from fastapi.testclient import TestClient

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.exportacao import (
    ExportadorEmProcessos,
    FalhaNaExportacao,
    PedidoDeExportacao,
)
from redator.api.jobs import processar_documento
from redator.api.schemas import JobStatus
from redator.api.storage import Armazenamento, esta_em_uso
from redator.entities import EntityType
from redator.pdf import extract_pdf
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


def _config(tmp_path: Path, **extras: Any) -> Config:
    return Config(diretorio_base=tmp_path / "jobs", ocr_paralelo=2, **extras)


def _cliente(config: Config, exportador: ExportadorEmProcessos) -> TestClient:
    aplicacao = criar_app(
        config, ProcessadorSincrono(config), acesso=Acesso(), exportador=exportador
    )
    return TestClient(aplicacao, client=("127.0.0.1", 50000))


def _enviar(cliente: TestClient, caminho: Path) -> str:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": (caminho.name, caminho.read_bytes(), "application/pdf")},
    )
    assert resposta.status_code == 202
    return str(resposta.json()["id"])


def _exportar(cliente: TestClient, job_id: str) -> Any:
    paginas = cliente.get(f"/api/documentos/{job_id}").json()["paginas"]
    decisoes = [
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
    return cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return _config(tmp_path)


@pytest.fixture
def cliente_isolado(config: Config) -> Iterator[TestClient]:
    with _cliente(config, ExportadorEmProcessos(config, isolar=True)) as cliente:
        yield cliente


@pytest.mark.parametrize("fixture", ["pdf_documentos", "pdf_escaneado"])
def test_exportacao_no_filho_aprova_e_tarja(
    fixture: str,
    request: pytest.FixtureRequest,
    cliente_isolado: TestClient,
    config: Config,
    tmp_path: Path,
) -> None:
    job_id = _enviar(cliente_isolado, request.getfixturevalue(fixture))
    resposta = _exportar(cliente_isolado, job_id)
    assert resposta.status_code == 200, resposta.text
    baixado = tmp_path / "baixado.pdf"
    baixado.write_bytes(resposta.content)
    assert extract_pdf(baixado).pages  # abre e tem páginas
    # O job some depois do download, temporários do OCR inclusive.
    assert not (config.diretorio_base / job_id).exists()
    assert not esta_em_uso(job_id)


def test_exportacao_no_filho_igual_a_no_processo(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    """O filho produz o mesmo PDF que a exportação no próprio processo."""
    import pymupdf

    paginas: list[list[tuple[str, bytes]]] = []
    for isolar in (False, True):
        config = _config(tmp_path / ("isolado" if isolar else "local"))
        with _cliente(config, ExportadorEmProcessos(config, isolar=isolar)) as cliente:
            resposta = _exportar(cliente, _enviar(cliente, pdf_documentos))
            assert resposta.status_code == 200, resposta.text
        with pymupdf.open(stream=resposta.content, filetype="pdf") as documento:
            paginas.append(
                [(p.get_text(), p.get_pixmap(dpi=72).samples) for p in documento]
            )
    assert paginas[0] == paginas[1]


def test_exportacao_travada_e_encerrada_no_tempo_limite(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    config = _config(tmp_path, timeout_job_segundos=3)
    exportador = ExportadorEmProcessos(
        config, isolar=True, alvo=_alvos_processo.exportacao_que_trava
    )
    with _cliente(config, exportador) as cliente:
        job_id = _enviar(cliente, pdf_documentos)
        inicio = time.monotonic()
        resposta = _exportar(cliente, job_id)
        assert resposta.status_code == 504
        assert "tempo limite de 3 s" in resposta.json()["detail"]
        assert time.monotonic() - inicio < 30
        # O job continua, para outra tentativa.
        estado = Armazenamento(config.diretorio_base).ler_estado(job_id)
        assert estado is not None and estado.status is JobStatus.PRONTO
        assert not esta_em_uso(job_id)
        assert not exportador._em_andamento


def test_filho_que_morre_vira_500_com_mensagem_fixa(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    config = _config(tmp_path)
    exportador = ExportadorEmProcessos(
        config, isolar=True, alvo=_alvos_processo.exportacao_que_morre
    )
    with _cliente(config, exportador) as cliente:
        job_id = _enviar(cliente, pdf_documentos)
        resposta = _exportar(cliente, job_id)
        assert resposta.status_code == 500
        assert "falhou antes de terminar" in resposta.json()["detail"]["mensagem"]
        assert not esta_em_uso(job_id)


def test_desligamento_derruba_a_exportacao_em_andamento(tmp_path: Path) -> None:
    config = _config(tmp_path, timeout_job_segundos=60)
    exportador = ExportadorEmProcessos(
        config, isolar=True, alvo=_alvos_processo.exportacao_que_trava
    )
    erros: list[BaseException] = []

    def exportar() -> None:
        try:
            exportador.exportar("0" * 32, PedidoDeExportacao({}, {}, {}, {}), 1)
        except BaseException as erro:  # noqa: BLE001
            erros.append(erro)

    linha = threading.Thread(target=exportar)
    linha.start()
    for _ in range(100):
        if exportador._em_andamento:
            break
        time.sleep(0.05)
    processo, _arvore = next(iter(exportador._em_andamento.values()))
    pid = processo.pid  # type: ignore[attr-defined]
    inicio = time.monotonic()
    exportador.encerrar()
    linha.join(30)
    assert not linha.is_alive()
    assert time.monotonic() - inicio < 20
    assert len(erros) == 1 and isinstance(erros[0], FalhaNaExportacao)
    if os.name != "nt":
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    with pytest.raises(FalhaNaExportacao):
        exportador.exportar("0" * 32, PedidoDeExportacao({}, {}, {}, {}), 1)


def test_filho_morto_sem_fechar_o_pipe_nao_prende_a_espera(tmp_path: Path) -> None:
    """O caso do Windows: a ponta de escrita continua aberta no pai.

    Lá, até o filho assumir a ponta dele na subida, a cópia fica no processo
    pai. Um filho morto antes disso nunca fecharia o ``Pipe``. Aqui a ponta
    de escrita fica aberta de propósito, e o filho já morreu: a espera tem
    de perceber pelo processo, sem ir até o tempo limite.
    """
    import multiprocessing

    contexto = multiprocessing.get_context("spawn")
    entrada, saida = contexto.Pipe(duplex=False)
    processo = contexto.Process(target=time.sleep, args=(0,))
    processo.start()
    processo.join(30)
    exportador = ExportadorEmProcessos(_config(tmp_path), isolar=True)
    inicio = time.monotonic()
    try:
        with pytest.raises(FalhaNaExportacao):
            exportador._esperar(entrada, processo, 60)
    finally:
        saida.close()
        entrada.close()
        processo.close()
    assert time.monotonic() - inicio < 5


def test_sem_extracao_gravada_o_ocr_de_reserva_roda_no_filho(
    tmp_path: Path, pdf_escaneado: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Extração apagada: o filho refaz e grava; o servidor não extrai nada."""
    config = _config(tmp_path)
    with _cliente(config, ExportadorEmProcessos(config, isolar=True)) as cliente:
        job_id = _enviar(cliente, pdf_escaneado)
        Armazenamento(config.diretorio_base).caminho_extracao(job_id).unlink()

        def nunca(*_: Any, **__: Any) -> None:
            raise AssertionError("o servidor extraiu o original")

        # Só vale neste processo, o do servidor; o filho importa o original.
        monkeypatch.setattr("redator.api.jobs.extrair", nunca)
        resposta = _exportar(cliente, job_id)
        assert resposta.status_code == 200, resposta.text
