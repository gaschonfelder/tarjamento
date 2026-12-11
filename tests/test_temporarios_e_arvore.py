"""Temporários do OCR e a árvore de processos do job (A04, Fase 18).

- o job grava os temporários do OCR na pasta ``tmp`` dele, e não no
  ``%TEMP%`` do sistema, e devolve o ``tempfile.tempdir`` como estava;
- o servidor usa ``<base>/tmp``, esvaziada na subida e apagada no fim;
- no Windows, encerrar o job à força derruba também os netos (o
  ``tesseract.exe``), pelo Job Object ou, na falta dele, por ``taskkill /T``.

Os netos aqui são um ``ping`` do sistema (``_alvos_processo.abrir_neto``),
que dura o bastante para ser encerrado no meio.
"""

from __future__ import annotations

import logging
import multiprocessing
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import _alvos_processo
import pytesseract.pytesseract
import pytest
from fastapi.testclient import TestClient

import redator.api.arvore
from redator.api import jobs
from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.arvore import ArvoreDeProcessos
from redator.api.config import Config
from redator.api.executor import ProcessadorEmProcessos, _encerrar_a_forca
from redator.api.jobs import processar_documento
from redator.api.schemas import JobStatus
from redator.api.storage import Armazenamento, novo_job_id

so_windows = pytest.mark.skipif(
    sys.platform != "win32", reason="Job Object e taskkill sao do Windows"
)


def _vivo(pid: int) -> bool:
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    sincronizar, esgotou = 0x00100000, 0x00000102  # SYNCHRONIZE, WAIT_TIMEOUT
    handle = kernel32.OpenProcess(sincronizar, False, pid)
    if not handle:
        return False
    try:
        return bool(kernel32.WaitForSingleObject(handle, 0) == esgotou)
    finally:
        kernel32.CloseHandle(handle)


def _esperar(condicao: Callable[[], bool], segundos: float = 60) -> bool:
    fim = time.monotonic() + segundos
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.1)
    return condicao()


def _pid_do_neto(caminho: Path) -> int:
    assert _esperar(caminho.exists), "o neto nao nasceu"
    return int(caminho.read_text())


# --------------------------------------------------------------------------- #
# temporários do job
# --------------------------------------------------------------------------- #


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(diretorio_base=tmp_path / "jobs", ttl_segundos=1800)


def test_job_grava_temporarios_na_pasta_dele_e_devolve_o_tempdir(
    config: Config, pdf_documentos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = novo_job_id()
    armazenamento.criar(job_id, pdf_documentos.read_bytes(), 600)
    vistos: list[str] = []
    extrair_de_verdade = jobs.extrair

    def espiao(*argumentos: Any, **opcoes: Any) -> Any:
        vistos.append(tempfile.gettempdir())
        # Como o pytesseract: um arquivo que só sai no fim da página.
        with tempfile.NamedTemporaryFile(prefix="tess_", delete=False):
            pass
        return extrair_de_verdade(*argumentos, **opcoes)

    monkeypatch.setattr(jobs, "extrair", espiao)
    antes = tempfile.tempdir

    processar_documento(job_id, config)

    estado = armazenamento.ler_estado(job_id)
    assert estado is not None and estado.status is JobStatus.PRONTO
    assert vistos == [str(armazenamento.caminho_temporario(job_id))]
    assert tempfile.tempdir == antes
    assert not armazenamento.caminho_temporario(job_id).exists()


def test_tempdir_volta_e_a_pasta_some_mesmo_com_erro(
    config: Config, pdf_documentos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = novo_job_id()
    armazenamento.criar(job_id, pdf_documentos.read_bytes(), 600)

    def quebrar(*_: Any, **__: Any) -> Any:
        Path(tempfile.gettempdir(), "tess_resto.png").write_bytes(b"x")
        raise RuntimeError("falha no meio do OCR")

    monkeypatch.setattr(jobs, "extrair", quebrar)
    antes = tempfile.tempdir

    processar_documento(job_id, config)

    estado = armazenamento.ler_estado(job_id)
    assert estado is not None and estado.status is JobStatus.ERRO
    assert tempfile.tempdir == antes
    assert not armazenamento.caminho_temporario(job_id).exists()


def test_ocr_de_verdade_nao_grava_no_temp_do_sistema(
    config: Config, pdf_escaneado: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Os ``tess_*`` do pytesseract nascem na pasta do job."""
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = novo_job_id()
    armazenamento.criar(job_id, pdf_escaneado.read_bytes(), 600)
    pastas: list[Path] = []
    original = pytesseract.pytesseract.NamedTemporaryFile

    def espiao(*argumentos: Any, **opcoes: Any) -> Any:
        arquivo = original(*argumentos, **opcoes)
        pastas.append(Path(arquivo.name).parent)
        return arquivo

    monkeypatch.setattr(pytesseract.pytesseract, "NamedTemporaryFile", espiao)

    processar_documento(job_id, config)

    estado = armazenamento.ler_estado(job_id)
    assert estado is not None and estado.status is JobStatus.PRONTO
    assert pastas, "premissa: o OCR rodou"
    assert set(pastas) == {armazenamento.caminho_temporario(job_id)}


# --------------------------------------------------------------------------- #
# temporários do servidor
# --------------------------------------------------------------------------- #


class _Inerte:
    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        pass

    def encerrar(self) -> None:
        pass


def test_servidor_esvazia_tmp_na_subida_e_apaga_no_fim(config: Config) -> None:
    pasta = config.diretorio_base / "tmp"
    pasta.mkdir(parents=True)
    (pasta / "tess_de_exportacao_interrompida.png").write_bytes(b"x")
    antes = tempfile.tempdir

    aplicacao = criar_app(config, _Inerte(), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)):
        assert pasta.is_dir()
        assert list(pasta.iterdir()) == []
        assert tempfile.gettempdir() == str(pasta)

    assert tempfile.tempdir == antes
    assert not pasta.exists()


def test_servidor_sobe_mesmo_sem_conseguir_limpar_tmp(
    config: Config,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def falhar(self: Armazenamento, **_: Any) -> Path:
        raise OSError("disco")

    monkeypatch.setattr(Armazenamento, "limpar_pasta_temporaria_do_servidor", falhar)
    antes = tempfile.tempdir

    with (
        caplog.at_level(logging.CRITICAL),
        TestClient(
            criar_app(config, _Inerte(), acesso=Acesso()), client=("127.0.0.1", 50000)
        ),
    ):
        # Subiu; os temporários ficam onde o sistema os põe.
        assert tempfile.tempdir == antes

    assert any("pasta temporaria" in r.getMessage() for r in caplog.records)


# --------------------------------------------------------------------------- #
# árvore de processos (Windows)
# --------------------------------------------------------------------------- #


@pytest.fixture
def filho_com_neto(tmp_path: Path) -> Iterator[tuple[Any, Path]]:
    contexto = multiprocessing.get_context("spawn")
    caminho = tmp_path / "neto.pid"
    filho = contexto.Process(
        target=_alvos_processo.abrir_neto, args=(str(caminho),), daemon=True
    )
    filho.start()
    yield filho, caminho
    if filho.is_alive():
        filho.kill()
    filho.join(5)


@so_windows
def test_encerrar_a_forca_derruba_o_neto(filho_com_neto: tuple[Any, Path]) -> None:
    filho, caminho = filho_com_neto
    arvore = ArvoreDeProcessos.do_processo(filho.pid)
    try:
        assert arvore.tem_job_object
        neto = _pid_do_neto(caminho)
        assert _vivo(neto)

        _encerrar_a_forca(filho, arvore)

        assert not filho.is_alive()
        assert _esperar(lambda: not _vivo(neto), 10), "o neto sobreviveu"
    finally:
        arvore.fechar()


@so_windows
def test_sem_job_object_o_taskkill_derruba_o_neto(
    filho_com_neto: tuple[Any, Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(redator.api.arvore, "_criar_job_object", lambda _pid: None)
    filho, caminho = filho_com_neto
    with caplog.at_level(logging.WARNING):
        arvore = ArvoreDeProcessos.do_processo(filho.pid)
    try:
        assert not arvore.tem_job_object
        assert any("taskkill" in r.getMessage() for r in caplog.records)
        neto = _pid_do_neto(caminho)

        _encerrar_a_forca(filho, arvore)

        assert not filho.is_alive()
        assert _esperar(lambda: not _vivo(neto), 10), "o neto sobreviveu"
    finally:
        arvore.fechar()


@so_windows
def test_fechar_o_job_object_derruba_o_que_sobrou(
    filho_com_neto: tuple[Any, Path],
) -> None:
    """``KILL_ON_JOB_CLOSE``: fechar já basta, até se o servidor morrer."""
    filho, caminho = filho_com_neto
    arvore = ArvoreDeProcessos.do_processo(filho.pid)
    neto = _pid_do_neto(caminho)

    arvore.fechar()

    assert _esperar(lambda: not _vivo(neto), 10)
    assert _esperar(lambda: not filho.is_alive(), 10)
    assert arvore.encerrar() is False, "depois de fechar, o pid nao e mais nosso"


@so_windows
def test_tempo_limite_do_job_derruba_o_neto_e_apaga_os_temporarios(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    config = Config(
        diretorio_base=tmp_path / "jobs", maximo_jobs=1, timeout_job_segundos=8
    )
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = novo_job_id()
    armazenamento.criar(job_id, pdf_documentos.read_bytes(), 600)
    processador = ProcessadorEmProcessos(
        config, alvo=_alvos_processo.abrir_neto_e_travar
    )
    processador.iniciar()
    try:
        processador.submeter(job_id)
        neto = _pid_do_neto(tmp_path / "netos" / job_id)
        assert (armazenamento.caminho_temporario(job_id) / "tess_simulado.png").exists()

        def em_erro() -> bool:
            estado = armazenamento.ler_estado(job_id)
            return estado is not None and estado.status is JobStatus.ERRO

        assert _esperar(em_erro, 60)
        estado = armazenamento.ler_estado(job_id)
        assert estado is not None and "tempo limite" in (estado.erro or "")
        assert _esperar(lambda: not _vivo(neto), 10), "o neto sobreviveu"
        assert _esperar(lambda: not armazenamento.caminho_temporario(job_id).exists())
        assert (config.diretorio_base / job_id).is_dir(), "o job em si continua"
    finally:
        processador.encerrar()
