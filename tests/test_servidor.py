"""Testes da consolidação em processo único (Fase 8).

Executor com processo filho por job (de verdade, por *spawn*), login,
recusa de subida insegura, instância única, limpeza na subida, limite de
corpo, log em arquivo e a interface estática.

Credenciais aqui são fictícias e só existem nestes testes.
"""

from __future__ import annotations

import base64
import logging
import multiprocessing
import os
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import _alvos_processo
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from redator.api import servidor
from redator.api.acesso import (
    Acesso,
    ErroDeConfiguracao,
    autenticar,
    ler_basic,
)
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.executor import ProcessadorEmProcessos
from redator.api.instancia import InstanciaJaEmExecucao, TravaDeInstancia
from redator.api.jobs import recuperar_interrompidos
from redator.api.registro import ARQUIVO_LOG, configurar_registro, mascarar
from redator.api.schemas import JobResponse, JobStatus
from redator.api.storage import Armazenamento, novo_job_id
from redator.pdf import extract_pdf

LOCAL = ("127.0.0.1", 50000)
DE_FORA = ("10.20.30.40", 50000)

USUARIO_TESTE = "revisora-teste"
SENHA_TESTE = "senha-ficticia-so-de-teste"
ACESSO_TESTE = Acesso(usuario=USUARIO_TESTE, senha=SENHA_TESTE)


class ProcessadorInerte:
    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        pass

    def encerrar(self) -> None:
        pass


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(diretorio_base=tmp_path / "jobs", tamanho_maximo_bytes=1024 * 1024)


@pytest.fixture
def armazenamento(config: Config) -> Armazenamento:
    return Armazenamento(config.diretorio_base)


@pytest.fixture
def registro_isolado() -> Iterator[None]:
    """Desfaz o que ``configurar_registro`` fizer no logger raiz."""
    raiz = logging.getLogger()
    antes = list(raiz.handlers)
    nivel = raiz.level
    yield
    for handler in list(raiz.handlers):
        if handler not in antes:
            raiz.removeHandler(handler)
            handler.close()
    raiz.setLevel(nivel)


def _app(config: Config, acesso: Acesso | None = None) -> FastAPI:
    return criar_app(config, ProcessadorInerte(), acesso=acesso or Acesso())


def _job(armazenamento: Armazenamento, pdf: Path, *, vencido: bool = False) -> str:
    """Um job criado direto no disco, como se viesse de uma vida anterior."""
    job_id = novo_job_id()
    estado = armazenamento.criar(job_id, pdf.read_bytes(), 1800)
    if vencido:
        armazenamento.escrever_estado(
            estado.model_copy(update={"expira_em": datetime.now(UTC) - timedelta(1)})
        )
    return job_id


def _esperar(
    armazenamento: Armazenamento, job_id: str, limite: float = 90.0
) -> JobResponse:
    """O estado do job assim que ele chegar a PRONTO ou ERRO."""
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        estado = armazenamento.ler_estado(job_id)
        if estado is not None and estado.status in (JobStatus.PRONTO, JobStatus.ERRO):
            return estado
        time.sleep(0.2)
    raise AssertionError(f"job nao terminou em {limite}s")


# --------------------------------------------------------------------------- #
# login
# --------------------------------------------------------------------------- #


def test_sem_credencial_e_401_com_desafio_basic(config: Config) -> None:
    with TestClient(_app(config, ACESSO_TESTE), client=DE_FORA) as cliente:
        resposta = cliente.get(f"/api/documentos/{novo_job_id()}")
    assert resposta.status_code == 401
    assert resposta.headers["www-authenticate"].startswith("Basic ")
    assert resposta.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("usuario", "senha"),
    [(USUARIO_TESTE, "senha-errada"), ("outra-pessoa", SENHA_TESTE), ("", "")],
)
def test_credencial_errada_e_401(config: Config, usuario: str, senha: str) -> None:
    with TestClient(_app(config, ACESSO_TESTE), client=DE_FORA) as cliente:
        resposta = cliente.get(
            f"/api/documentos/{novo_job_id()}", auth=(usuario, senha)
        )
    assert resposta.status_code == 401


def test_credencial_correta_passa(config: Config, tmp_path: Path) -> None:
    front = _front(tmp_path)
    comfront = Config(diretorio_base=config.diretorio_base, diretorio_front=front)
    credencial = (USUARIO_TESTE, SENHA_TESTE)
    with TestClient(_app(comfront, ACESSO_TESTE), client=DE_FORA) as cliente:
        assert cliente.get("/", auth=credencial).status_code == 200
        # passou do login: o 404 é da API, não do login
        assert (
            cliente.get(f"/api/documentos/{novo_job_id()}", auth=credencial).status_code
            == 404
        )


def test_estaticos_tambem_exigem_login(config: Config, tmp_path: Path) -> None:
    comfront = Config(
        diretorio_base=config.diretorio_base, diretorio_front=_front(tmp_path)
    )
    with TestClient(_app(comfront, ACESSO_TESTE), client=DE_FORA) as cliente:
        assert cliente.get("/").status_code == 401
        assert cliente.get("/assets/app.js").status_code == 401


def test_sem_senha_so_loopback_e_atendido(config: Config) -> None:
    with TestClient(_app(config), client=DE_FORA) as cliente:
        assert cliente.get(f"/api/documentos/{novo_job_id()}").status_code == 403
    with TestClient(_app(config), client=LOCAL) as cliente:
        assert cliente.get(f"/api/documentos/{novo_job_id()}").status_code == 404


def test_ler_basic_e_autenticar() -> None:
    valor = base64.b64encode(f"{USUARIO_TESTE}:{SENHA_TESTE}".encode()).decode()
    assert ler_basic(f"Basic {valor}") == (USUARIO_TESTE, SENHA_TESTE)
    assert ler_basic("Bearer xyz") is None
    assert ler_basic("Basic !!!nao-e-base64") is None
    assert ler_basic(None) is None
    usuario = autenticar(USUARIO_TESTE, SENHA_TESTE, ACESSO_TESTE)
    assert usuario is not None and usuario.nome == USUARIO_TESTE
    assert autenticar(USUARIO_TESTE, SENHA_TESTE, Acesso()) is None


def test_senha_nao_aparece_no_repr() -> None:
    assert SENHA_TESTE not in repr(ACESSO_TESTE)


def test_padroes_porta_8731_e_pastas_fora_do_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for nome in ("REDATOR_API_DIR", "REDATOR_LOG_DIR", "REDATOR_API_PORT"):
        monkeypatch.delenv(nome, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    config = Config.do_ambiente()

    assert config.porta == 8731
    assert config.diretorio_base == tmp_path / "redator" / "jobs"
    assert config.diretorio_log == tmp_path / "redator" / "logs"


# --------------------------------------------------------------------------- #
# subida insegura e instância única
# --------------------------------------------------------------------------- #


def test_app_fora_de_loopback_sem_senha_e_recusada(tmp_path: Path) -> None:
    aberto = Config(diretorio_base=tmp_path / "jobs", host="0.0.0.0")
    with pytest.raises(ErroDeConfiguracao, match="REDATOR_SENHA"):
        criar_app(aberto, ProcessadorInerte(), acesso=Acesso())
    # com senha, monta normalmente
    criar_app(aberto, ProcessadorInerte(), acesso=ACESSO_TESTE)


def _ambiente_do_servidor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str
) -> Path:
    monkeypatch.setenv("REDATOR_API_HOST", host)
    monkeypatch.setenv("REDATOR_API_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("REDATOR_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("REDATOR_FRONT_DIR", str(tmp_path / "sem-front"))
    monkeypatch.delenv("REDATOR_SENHA", raising=False)
    monkeypatch.delenv("REDATOR_USUARIO", raising=False)
    return tmp_path / "logs" / ARQUIVO_LOG


@pytest.mark.usefixtures("registro_isolado")
def test_servidor_recusa_subir_fora_de_loopback_sem_senha(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def nunca(*_: object, **__: object) -> None:
        raise AssertionError("uvicorn nao podia ter sido chamado")

    monkeypatch.setattr("uvicorn.run", nunca)
    log = _ambiente_do_servidor(monkeypatch, tmp_path, "0.0.0.0")

    with pytest.raises(SystemExit) as saida:
        servidor.main()

    assert saida.value.code == servidor.SAIDA_CONFIGURACAO_INSEGURA
    assert "subida recusada" in log.read_text(encoding="utf-8")


@pytest.mark.usefixtures("registro_isolado")
def test_servidor_recusa_segunda_instancia_na_mesma_pasta(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    log = _ambiente_do_servidor(monkeypatch, tmp_path, "127.0.0.1")
    primeira = TravaDeInstancia(tmp_path / "jobs")
    primeira.adquirir()
    try:
        with pytest.raises(SystemExit) as saida:
            servidor.main()
    finally:
        primeira.liberar()

    assert saida.value.code == servidor.SAIDA_INSTANCIA_DUPLICADA
    assert "ja existe uma instancia" in log.read_text(encoding="utf-8")


def test_segunda_instancia_nao_toca_em_job_nenhum(
    config: Config, armazenamento: Armazenamento, pdf_documentos: Path
) -> None:
    """A recusa vem ANTES da recuperação e da purga — nada da outra é mexido."""
    pendente = _job(armazenamento, pdf_documentos)
    vencido = _job(armazenamento, pdf_documentos, vencido=True)
    primeira = TravaDeInstancia(config.diretorio_base)
    primeira.adquirir()
    try:
        with (
            pytest.raises(InstanciaJaEmExecucao),
            TestClient(_app(config), client=LOCAL),
        ):
            pass
    finally:
        primeira.liberar()

    estado = armazenamento.ler_estado(pendente)
    assert estado is not None and estado.status is JobStatus.RECEBIDO
    assert (armazenamento.base / vencido).is_dir()


def test_trava_e_liberada_ao_encerrar(config: Config) -> None:
    with TestClient(_app(config), client=LOCAL):
        pass
    segunda = TravaDeInstancia(config.diretorio_base)
    segunda.adquirir()  # não levanta: a primeira soltou
    segunda.liberar()


# --------------------------------------------------------------------------- #
# subida e desligamento: nenhum job sobrevive ao servidor
# --------------------------------------------------------------------------- #

so_windows = pytest.mark.skipif(
    sys.platform != "win32", reason="so o Windows impede apagar arquivo aberto"
)


def _jobs_no_disco(base: Path) -> list[str]:
    """Os diretórios de job que restam.

    A trava é arquivo, não entra; a pasta temporária do servidor (``tmp``,
    Fase 18) não é job, e tem teste próprio.
    """
    return sorted(p.name for p in base.iterdir() if p.is_dir() and p.name != "tmp")


def test_subida_apaga_todos_os_restos(
    config: Config, armazenamento: Armazenamento, pdf_documentos: Path
) -> None:
    """O que uma queda forçada deixou some na subida, vencido ou não."""
    vencido = _job(armazenamento, pdf_documentos, vencido=True)
    valido = _job(armazenamento, pdf_documentos)

    with TestClient(_app(config), client=LOCAL) as cliente:
        assert _jobs_no_disco(armazenamento.base) == []
        for job_id in (vencido, valido):
            assert cliente.get(f"/api/documentos/{job_id}").status_code == 404


@so_windows
def test_subida_com_job_preso_registra_critical_e_sobe(
    config: Config,
    armazenamento: Armazenamento,
    pdf_documentos: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    preso = _job(armazenamento, pdf_documentos)
    handle = (armazenamento.base / preso / "original.pdf").open("rb")
    try:
        with (
            caplog.at_level(logging.INFO),
            TestClient(_app(config), client=LOCAL) as cliente,
        ):
            assert (armazenamento.base / preso).is_dir()
            assert cliente.get(f"/api/documentos/{preso}").status_code == 404
            handle.close()  # o desligamento tem nova chance, e consegue
    finally:
        handle.close()

    criticos = [r for r in caplog.records if r.levelno == logging.CRITICAL]
    assert len(criticos) == 1
    assert criticos[0].getMessage().startswith("subida:")
    assert preso[:8] in criticos[0].getMessage()
    # (o log de acesso do GET acima traz o id: em produção o filtro o encurta)
    assert preso not in criticos[0].getMessage()
    assert criticos[0].exc_info is None
    assert _jobs_no_disco(armazenamento.base) == []


def test_recuperar_interrompidos_marca_o_que_ficou_em_aberto(
    config: Config, armazenamento: Armazenamento, pdf_documentos: Path
) -> None:
    """Na subida só alcança o que não pôde ser apagado; aí vira erro."""
    recebido = _job(armazenamento, pdf_documentos)
    processando = _job(armazenamento, pdf_documentos)
    estado = armazenamento.ler_estado(processando)
    assert estado is not None
    armazenamento.escrever_estado(
        estado.model_copy(update={"status": JobStatus.PROCESSANDO})
    )

    assert sorted(recuperar_interrompidos(config)) == sorted([recebido, processando])
    for job_id in (recebido, processando):
        lido = armazenamento.ler_estado(job_id)
        assert lido is not None and lido.status is JobStatus.ERRO
        assert lido.erro is not None and "reinicio" in lido.erro


def _processo_vivo(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        sincronizar, esgotou = 0x00100000, 0x00000102  # SYNCHRONIZE, WAIT_TIMEOUT
        handle = kernel32.OpenProcess(sincronizar, False, pid)
        if not handle:
            return False
        try:
            return bool(kernel32.WaitForSingleObject(handle, 0) == esgotou)
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_desligamento_apaga_todos_os_jobs_e_nao_deixa_filho(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    """Recebido, processando e pronto, nenhum vencido: todos somem no fim."""
    config = Config(
        diretorio_base=tmp_path / "jobs", maximo_jobs=1, timeout_job_segundos=120
    )
    armazenamento = Armazenamento(config.diretorio_base)
    processador = ProcessadorEmProcessos(
        config, alvo=_alvos_processo.travar_processando
    )
    arquivo = {"arquivo": ("d.pdf", pdf_documentos.read_bytes(), "application/pdf")}

    aplicacao = criar_app(config, processador, acesso=Acesso())
    with TestClient(aplicacao, client=LOCAL) as cliente:
        processando = cliente.post("/api/documentos", files=arquivo).json()["id"]
        fim = time.monotonic() + 60
        while time.monotonic() < fim:
            estado = armazenamento.ler_estado(processando)
            if estado is not None and estado.status is JobStatus.PROCESSANDO:
                break
            time.sleep(0.2)
        # a única despachante está presa no primeiro: este fica na fila
        recebido = cliente.post("/api/documentos", files=arquivo).json()["id"]
        pronto = _job(armazenamento, pdf_documentos)
        armazenamento.escrever_resultado(pronto, [])
        estado = armazenamento.ler_estado(pronto)
        assert estado is not None
        armazenamento.escrever_estado(
            estado.model_copy(update={"status": JobStatus.PRONTO, "progresso": 1.0})
        )

        status: dict[str, JobStatus] = {}
        for job_id in (recebido, processando, pronto):
            lido = armazenamento.ler_estado(job_id)
            assert lido is not None
            status[job_id] = lido.status
        assert status == {
            recebido: JobStatus.RECEBIDO,
            processando: JobStatus.PROCESSANDO,
            pronto: JobStatus.PRONTO,
        }
        pid = int((tmp_path / "pids" / processando).read_text())
        assert _processo_vivo(pid)

    assert _jobs_no_disco(config.diretorio_base) == []
    assert not _processo_vivo(pid)
    assert multiprocessing.active_children() == []


@so_windows
def test_desligamento_com_job_preso_registra_critical_sem_job_id(
    config: Config,
    armazenamento: Armazenamento,
    pdf_documentos: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        with TestClient(_app(config), client=LOCAL):
            preso = _job(armazenamento, pdf_documentos)
            livre = _job(armazenamento, pdf_documentos)
            handle = (armazenamento.base / preso / "original.pdf").open("rb")
        try:
            assert (armazenamento.base / preso).is_dir()
        finally:
            handle.close()

    assert not (armazenamento.base / livre).exists()
    criticos = [r for r in caplog.records if r.levelno == logging.CRITICAL]
    assert len(criticos) == 1
    assert criticos[0].getMessage().startswith("desligamento:")
    assert preso[:8] in criticos[0].getMessage()
    assert preso not in caplog.text
    # o desligamento foi até o fim: a trava foi solta
    segunda = TravaDeInstancia(config.diretorio_base)
    segunda.adquirir()
    segunda.liberar()


def test_trava_e_liberada_depois_dos_filhos_e_dos_jobs(
    monkeypatch: pytest.MonkeyPatch,
    config: Config,
    armazenamento: Armazenamento,
    pdf_documentos: Path,
) -> None:
    """A aplicação que adquiriu a própria trava a solta por último."""
    eventos: list[object] = []

    class ProcessadorEspiao(ProcessadorInerte):
        def encerrar(self) -> None:
            eventos.append("encerrar")

    class TravaEspia(TravaDeInstancia):
        def liberar(self) -> None:
            if self.adquirida:
                eventos.append(("liberar", _jobs_no_disco(self.caminho.parent)))
            super().liberar()

    monkeypatch.setattr("redator.api.app.TravaDeInstancia", TravaEspia)

    aplicacao = criar_app(config, ProcessadorEspiao(), acesso=Acesso())
    with TestClient(aplicacao, client=LOCAL):
        _job(armazenamento, pdf_documentos)

    assert eventos == ["encerrar", ("liberar", [])]


@pytest.mark.usefixtures("registro_isolado")
def test_servidor_libera_a_trava_depois_de_apagar_os_jobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pdf_documentos: Path
) -> None:
    """No ``redator-serve`` a trava é do servidor, e sai depois do lifespan."""
    _ambiente_do_servidor(monkeypatch, tmp_path, "127.0.0.1")
    na_liberacao: list[list[str]] = []

    class TravaEspia(TravaDeInstancia):
        def liberar(self) -> None:
            if self.adquirida:
                na_liberacao.append(_jobs_no_disco(self.caminho.parent))
            super().liberar()

    def rodar(aplicacao: FastAPI, **_: object) -> None:
        with TestClient(aplicacao, client=LOCAL):
            _job(Armazenamento(tmp_path / "jobs"), pdf_documentos)

    monkeypatch.setattr(servidor, "TravaDeInstancia", TravaEspia)
    monkeypatch.setattr("uvicorn.run", rodar)
    servidor.main()

    assert na_liberacao == [[]]


# --------------------------------------------------------------------------- #
# limite de corpo
# --------------------------------------------------------------------------- #


def test_corpo_declarado_acima_do_teto_e_413_sem_ler(config: Config) -> None:
    pequeno = Config(diretorio_base=config.diretorio_base, tamanho_maximo_bytes=1024)
    enorme = b"%PDF-" + b"0" * (200 * 1024)
    with TestClient(_app(pequeno), client=LOCAL) as cliente:
        resposta = cliente.post(
            "/api/documentos",
            files={"arquivo": ("x.pdf", enorme, "application/pdf")},
        )
    assert resposta.status_code == 413


def test_corpo_sem_tamanho_declarado_e_cortado_ao_passar_do_teto(
    config: Config,
) -> None:
    """Chunked, sem Content-Length: a contagem é feita conforme o corpo chega.

    (O ``TestClient`` entrega o corpo de uma vez; o que se prova aqui é o
    caminho sem tamanho declarado, não a interrupção a meio da rede.)
    """
    pequeno = Config(diretorio_base=config.diretorio_base, tamanho_maximo_bytes=1024)

    def pedacos() -> Iterator[bytes]:
        yield b'--limite\r\nContent-Disposition: form-data; name="arquivo";'
        yield b' filename="x.pdf"\r\nContent-Type: application/pdf\r\n\r\n%PDF-'
        for _ in range(1000):
            yield b"0" * 1024

    with TestClient(_app(pequeno), client=LOCAL) as cliente:
        resposta = cliente.post(
            "/api/documentos",
            content=pedacos(),
            headers={"content-type": "multipart/form-data; boundary=limite"},
        )
    assert resposta.status_code == 413
    assert not [p for p in Path(pequeno.diretorio_base).iterdir() if p.is_dir()]


# --------------------------------------------------------------------------- #
# log
# --------------------------------------------------------------------------- #


def test_mascarar_encurta_job_id() -> None:
    job_id = novo_job_id()
    texto = mascarar(f"job {job_id} em C:\\jobs\\{job_id}\\original.pdf")
    assert job_id not in texto
    assert f"{job_id[:8]}…" in texto


@pytest.mark.usefixtures("registro_isolado")
def test_log_em_arquivo_sem_job_id_completo_nem_senha(
    tmp_path: Path, config: Config, pdf_documentos: Path
) -> None:
    arquivo = configurar_registro(tmp_path / "logs")
    credencial = (USUARIO_TESTE, SENHA_TESTE)
    with TestClient(_app(config, ACESSO_TESTE), client=DE_FORA) as cliente:
        job_id = cliente.post(
            "/api/documentos",
            files={"arquivo": ("NOME-SECRETO.pdf", pdf_documentos.read_bytes())},
            auth=credencial,
        ).json()["id"]
        cliente.get(f"/api/documentos/{job_id}", auth=credencial)
        cliente.get(
            f"/api/documentos/{job_id}", auth=(USUARIO_TESTE, "tentativa-errada")
        )

    for handler in logging.getLogger().handlers:
        handler.flush()
    conteudo = arquivo.read_text(encoding="utf-8")

    assert job_id not in conteudo
    assert f"{job_id[:8]}…" in conteudo
    assert "10.20.30.40 GET /api/documentos/" in conteudo
    assert "login recusado: ip=10.20.30.40" in conteudo
    assert "documento recebido" in conteudo
    for proibido in (SENHA_TESTE, "tentativa-errada", "NOME-SECRETO", "Basic "):
        assert proibido not in conteudo


# --------------------------------------------------------------------------- #
# interface estática
# --------------------------------------------------------------------------- #


def _front(tmp_path: Path) -> Path:
    front = tmp_path / "dist"
    (front / "assets").mkdir(parents=True)
    (front / "index.html").write_text("<!doctype html><title>redator</title>")
    (front / "assets" / "app.js").write_text("console.log('ok')")
    return front


def test_interface_e_servida_com_fallback(config: Config, tmp_path: Path) -> None:
    comfront = Config(
        diretorio_base=config.diretorio_base, diretorio_front=_front(tmp_path)
    )
    with TestClient(_app(comfront), client=LOCAL) as cliente:
        raiz = cliente.get("/?job=abc")
        assert raiz.status_code == 200 and "<title>redator</title>" in raiz.text
        assert cliente.get("/assets/app.js").text == "console.log('ok')"
        assert "<title>redator</title>" in cliente.get("/qualquer/rota").text
        inexistente = cliente.get("/api/nao-existe")
        assert inexistente.status_code == 404
        assert "<title>" not in inexistente.text


def test_sem_build_a_api_continua_de_pe(config: Config, tmp_path: Path) -> None:
    semfront = Config(
        diretorio_base=config.diretorio_base, diretorio_front=tmp_path / "x"
    )
    with TestClient(_app(semfront), client=LOCAL) as cliente:
        assert cliente.get("/").status_code == 404
        assert cliente.get(f"/api/documentos/{novo_job_id()}").status_code == 404


# --------------------------------------------------------------------------- #
# executor real: processo filho por job (spawn)
# --------------------------------------------------------------------------- #


def test_fluxo_completo_com_o_executor_real(
    config: Config, armazenamento: Armazenamento, pdf_documentos: Path, tmp_path: Path
) -> None:
    """Upload → processo filho → pronto → exportar → job destruído."""
    with TestClient(criar_app(config, acesso=Acesso()), client=LOCAL) as cliente:
        job_id = cliente.post(
            "/api/documentos",
            files={
                "arquivo": ("d.pdf", pdf_documentos.read_bytes(), "application/pdf")
            },
        ).json()["id"]
        assert _esperar(armazenamento, job_id).status is JobStatus.PRONTO

        corpo = cliente.get(f"/api/documentos/{job_id}").json()
        decisoes = [
            {
                "entidade_id": e["id"],
                "pagina": p["numero"],
                "acao": "PUBLICAR" if e["type"] == "CNPJ" else "TARJAR",
            }
            for p in corpo["paginas"]
            for e in p["entidades"]
        ]
        resposta = cliente.post(
            f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
        )
        assert resposta.status_code == 200
        baixado = tmp_path / "baixado.pdf"
        baixado.write_bytes(resposta.content)
        assert "529.982.247-25" not in extract_pdf(baixado).pages[0].text
        assert cliente.get(f"/api/documentos/{job_id}").status_code == 404


def test_job_travado_e_encerrado_no_timeout(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    curto = Config(diretorio_base=tmp_path / "jobs", timeout_job_segundos=2)
    armazenamento = Armazenamento(curto.diretorio_base)
    job_id = _job(armazenamento, pdf_documentos)
    processador = ProcessadorEmProcessos(curto, alvo=_alvos_processo.dormir)
    processador.iniciar()
    try:
        processador.submeter(job_id)
        estado = _esperar(armazenamento, job_id, limite=60)
    finally:
        processador.encerrar()
    assert estado.status is JobStatus.ERRO
    assert estado.erro is not None and "tempo limite" in estado.erro


def test_tempo_limite_proporcional_as_paginas_gravadas_pelo_filho(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    """Base de 5 s, mais 1 s por página: o filho diz 2 páginas, o limite vira 7 s.

    A base cobre a subida do filho, que grava o número antes de travar.
    """
    config = Config(
        diretorio_base=tmp_path / "jobs",
        timeout_job_base_segundos=5,
        timeout_job_por_pagina_segundos=1,
    )
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = _job(armazenamento, pdf_documentos)
    processador = ProcessadorEmProcessos(
        config, alvo=_alvos_processo.contar_duas_paginas_e_travar
    )
    processador.iniciar()
    inicio = time.monotonic()
    try:
        processador.submeter(job_id)
        estado = _esperar(armazenamento, job_id, limite=60)
    finally:
        processador.encerrar()
    assert time.monotonic() - inicio >= 7
    assert estado.status is JobStatus.ERRO
    assert estado.erro is not None
    assert "tempo limite de 7 s excedido para 2 pagina(s)" in estado.erro
    assert "Divida o PDF" in estado.erro


def test_sem_numero_de_paginas_vale_a_base(
    tmp_path: Path, pdf_documentos: Path
) -> None:
    """O filho trava antes de contar as páginas: o limite fica na base."""
    config = Config(diretorio_base=tmp_path / "jobs", timeout_job_base_segundos=2)
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = _job(armazenamento, pdf_documentos)
    processador = ProcessadorEmProcessos(config, alvo=_alvos_processo.dormir)
    processador.iniciar()
    try:
        processador.submeter(job_id)
        estado = _esperar(armazenamento, job_id, limite=60)
    finally:
        processador.encerrar()
    assert estado.status is JobStatus.ERRO
    assert estado.erro is not None
    assert estado.erro.startswith("tempo limite de 2 s excedido;")
    assert "pagina" not in estado.erro.split(";")[0]


def test_crash_do_filho_vira_erro(tmp_path: Path, pdf_documentos: Path) -> None:
    config = Config(diretorio_base=tmp_path / "jobs")
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = _job(armazenamento, pdf_documentos)
    processador = ProcessadorEmProcessos(config, alvo=_alvos_processo.morrer)
    processador.iniciar()
    try:
        processador.submeter(job_id)
        estado = _esperar(armazenamento, job_id, limite=60)
    finally:
        processador.encerrar()
    assert estado.status is JobStatus.ERRO
    assert estado.erro is not None and "codigo 3" in estado.erro


def test_encerrar_interrompe_e_marca_erro(tmp_path: Path, pdf_documentos: Path) -> None:
    config = Config(diretorio_base=tmp_path / "jobs", timeout_job_segundos=120)
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = _job(armazenamento, pdf_documentos)
    processador = ProcessadorEmProcessos(config, alvo=_alvos_processo.dormir)
    processador.iniciar()
    processador.submeter(job_id)
    time.sleep(1.5)  # o filho já subiu e está "travado"
    processador.encerrar()

    estado = armazenamento.ler_estado(job_id)
    assert estado is not None and estado.status is JobStatus.ERRO
    assert estado.erro is not None and "encerramento" in estado.erro


def test_submeter_sem_iniciar_e_recusado(config: Config) -> None:
    with pytest.raises(RuntimeError):
        ProcessadorEmProcessos(config).submeter(novo_job_id())
