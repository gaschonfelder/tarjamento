"""Fase 20: prazo renovado com teto (A08), trava por job (A28) e os desfechos
da exportação isolada na resposta HTTP."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.exportacao import (
    ExportadorEmProcessos,
    FalhaNaExportacao,
    FilaDeExportacaoCheia,
    PedidoDeExportacao,
    TempoLimiteDaExportacao,
)
from redator.api.jobs import processar_documento, purgar_expirados
from redator.api.schemas import JobStatus
from redator.api.storage import Armazenamento, esta_em_uso
from redator.entities import EntityType
from redator.perfil import PERFIL_PADRAO, AcaoRedacao
from redator.redacao import RelatorioRedacao


class ProcessadorSincrono:
    def __init__(self, config: Config) -> None:
        self._config = config

    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        processar_documento(job_id, self._config)

    def encerrar(self) -> None:
        pass


class ProcessadorInerte:
    """Recebe e não processa: o job fica em RECEBIDO."""

    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        pass

    def encerrar(self) -> None:
        pass


class ExportadorQueFalha:
    def __init__(self, erro: Exception) -> None:
        self.erro = erro

    def exportar(
        self, job_id: str, pedido: PedidoDeExportacao, paginas: int
    ) -> RelatorioRedacao:
        raise self.erro

    def encerrar(self) -> None:
        pass


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        diretorio_base=tmp_path / "jobs",
        ttl_segundos=1800,
        ttl_maximo_segundos=7200,
    )


@pytest.fixture
def armazenamento(config: Config) -> Armazenamento:
    return Armazenamento(config.diretorio_base)


def _cliente(config: Config, **extras: Any) -> TestClient:
    aplicacao = criar_app(
        config,
        extras.pop("processador", ProcessadorSincrono(config)),
        acesso=Acesso(),
        **extras,
    )
    return TestClient(aplicacao, client=("127.0.0.1", 50000))


@pytest.fixture
def cliente(config: Config) -> Iterator[TestClient]:
    with _cliente(config) as cliente:
        yield cliente


def _enviar(cliente: TestClient, caminho: Path) -> str:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": (caminho.name, caminho.read_bytes(), "application/pdf")},
    )
    assert resposta.status_code == 202
    return str(resposta.json()["id"])


def _corpo(cliente: TestClient, job_id: str) -> dict[str, Any]:
    paginas = cliente.get(f"/api/documentos/{job_id}").json()["paginas"]
    return {
        "decisoes": [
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
    }


def _mudar_prazo(
    armazenamento: Armazenamento, job_id: str, expira_em: datetime, teto: datetime
) -> None:
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    armazenamento.escrever_estado(
        estado.model_copy(update={"expira_em": expira_em, "expira_no_maximo_em": teto})
    )


# --------------------------------------------------------------------------- #
# prazo (A08)
# --------------------------------------------------------------------------- #


def test_upload_fixa_o_teto_do_prazo(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    antes = datetime.now(UTC)
    job_id = _enviar(cliente, pdf_documentos)
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None and estado.expira_no_maximo_em is not None
    assert (
        timedelta(seconds=7190)
        < estado.expira_no_maximo_em - antes
        < timedelta(seconds=7210)
    )


def test_acesso_a_job_pronto_renova_o_prazo(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    agora = datetime.now(UTC)
    _mudar_prazo(
        armazenamento, job_id, agora + timedelta(minutes=5), agora + timedelta(hours=1)
    )
    for rota in ("", "/original", "/anotacoes"):
        _mudar_prazo(
            armazenamento,
            job_id,
            agora + timedelta(minutes=5),
            agora + timedelta(hours=1),
        )
        assert cliente.get(f"/api/documentos/{job_id}{rota}").status_code == 200
        estado = armazenamento.ler_estado(job_id)
        assert estado is not None
        # De volta a ~30 min, contados de agora.
        assert estado.expira_em - agora > timedelta(minutes=29), rota


def test_resposta_ja_traz_o_prazo_renovado(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    agora = datetime.now(UTC)
    _mudar_prazo(
        armazenamento, job_id, agora + timedelta(minutes=5), agora + timedelta(hours=1)
    )
    corpo = cliente.get(f"/api/documentos/{job_id}").json()
    assert datetime.fromisoformat(corpo["expira_em"]) - agora > timedelta(minutes=29)


def test_renovacao_para_no_teto(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    agora = datetime.now(UTC)
    teto = agora + timedelta(minutes=10)
    _mudar_prazo(armazenamento, job_id, agora + timedelta(minutes=2), teto)
    cliente.get(f"/api/documentos/{job_id}")
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    assert estado.expira_em == teto


def test_job_no_teto_vence_mesmo_sendo_acessado(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    passado = datetime.now(UTC) - timedelta(seconds=1)
    _mudar_prazo(armazenamento, job_id, passado, passado)
    assert cliente.get(f"/api/documentos/{job_id}").status_code == 404
    assert not (armazenamento.base / job_id).exists()


def test_prazo_nao_e_regravado_a_cada_consulta(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    cliente.get(f"/api/documentos/{job_id}")
    arquivo = armazenamento.base / job_id / "estado.json"
    antes = arquivo.read_bytes()
    cliente.get(f"/api/documentos/{job_id}")
    assert arquivo.read_bytes() == antes


def test_job_ainda_processando_nao_tem_prazo_renovado(
    config: Config, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    with _cliente(config, processador=ProcessadorInerte()) as cliente:
        job_id = _enviar(cliente, pdf_documentos)
        agora = datetime.now(UTC)
        _mudar_prazo(
            armazenamento,
            job_id,
            agora + timedelta(minutes=5),
            agora + timedelta(hours=1),
        )
        arquivo = armazenamento.base / job_id / "estado.json"
        antes = arquivo.read_bytes()
        assert cliente.get(f"/api/documentos/{job_id}").json()["status"] == "recebido"
        assert arquivo.read_bytes() == antes


def test_estado_sem_teto_nao_e_renovado(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    cinco = datetime.now(UTC) + timedelta(minutes=5)
    armazenamento.escrever_estado(
        estado.model_copy(update={"expira_em": cinco, "expira_no_maximo_em": None})
    )
    cliente.get(f"/api/documentos/{job_id}")
    relido = armazenamento.ler_estado(job_id)
    assert relido is not None and relido.expira_em == cinco


def test_estado_ocupado_nao_derruba_a_consulta(
    cliente: TestClient,
    pdf_documentos: Path,
    armazenamento: Armazenamento,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    agora = datetime.now(UTC)
    _mudar_prazo(
        armazenamento, job_id, agora + timedelta(minutes=5), agora + timedelta(hours=1)
    )

    def ocupado(self: Armazenamento, estado: object) -> None:
        raise PermissionError("estado.json aberto por outro processo (simulado)")

    monkeypatch.setattr(Armazenamento, "escrever_estado", ocupado)
    assert cliente.get(f"/api/documentos/{job_id}").status_code == 200


# --------------------------------------------------------------------------- #
# job em exportação não é apagado por vencimento
# --------------------------------------------------------------------------- #


def test_job_vencido_em_exportacao_nao_e_apagado(
    cliente: TestClient,
    pdf_documentos: Path,
    armazenamento: Armazenamento,
    config: Config,
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    passado = datetime.now(UTC) - timedelta(seconds=1)
    _mudar_prazo(armazenamento, job_id, passado, passado)
    with armazenamento.em_uso(job_id) as livre:
        assert livre
        assert purgar_expirados(config) == []
        assert armazenamento.obter(job_id) is not None
        assert (armazenamento.base / job_id).is_dir()
    # Liberado, vence como qualquer outro.
    assert purgar_expirados(config) == [job_id]


# --------------------------------------------------------------------------- #
# trava por job (A28)
# --------------------------------------------------------------------------- #


def test_segunda_exportacao_do_mesmo_job_recebe_409(
    cliente: TestClient, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    corpo = _corpo(cliente, job_id)
    assert armazenamento.reservar(job_id)
    try:
        resposta = cliente.post(f"/api/documentos/{job_id}/exportar", json=corpo)
        assert resposta.status_code == 409
        assert "ja esta sendo exportado" in resposta.json()["detail"]
        assert not armazenamento.caminho_redigido(job_id).exists()
    finally:
        armazenamento.liberar(job_id)
    assert (
        cliente.post(f"/api/documentos/{job_id}/exportar", json=corpo).status_code
        == 200
    )


def test_exportacoes_simultaneas_de_duas_abas(
    config: Config, pdf_documentos: Path, armazenamento: Armazenamento
) -> None:
    """A segunda chega enquanto a primeira redige: 409, e a primeira baixa."""
    na_redacao = threading.Event()
    pode_seguir = threading.Event()

    class ExportadorLento:
        def __init__(self) -> None:
            self.real = ExportadorEmProcessos(config, isolar=False)

        def exportar(
            self, job_id: str, pedido: PedidoDeExportacao, paginas: int
        ) -> RelatorioRedacao:
            na_redacao.set()
            assert pode_seguir.wait(10)
            return self.real.exportar(job_id, pedido, paginas)

        def encerrar(self) -> None:
            pass

    with _cliente(config, exportador=ExportadorLento()) as cliente:
        job_id = _enviar(cliente, pdf_documentos)
        corpo = _corpo(cliente, job_id)
        respostas: list[int] = []
        primeira = threading.Thread(
            target=lambda: respostas.append(
                cliente.post(
                    f"/api/documentos/{job_id}/exportar", json=corpo
                ).status_code
            )
        )
        primeira.start()
        assert na_redacao.wait(10)
        segunda = cliente.post(f"/api/documentos/{job_id}/exportar", json=corpo)
        pode_seguir.set()
        primeira.join(20)
        assert segunda.status_code == 409
        assert respostas == [200]
    assert not esta_em_uso(job_id)
    assert not (armazenamento.base / job_id).exists()


def test_reserva_sai_quando_a_exportacao_falha(
    cliente: TestClient, pdf_documentos: Path
) -> None:
    job_id = _enviar(cliente, pdf_documentos)
    resposta = cliente.post(f"/api/documentos/{job_id}/exportar", json={"decisoes": []})
    assert resposta.status_code == 400
    assert not esta_em_uso(job_id)


# --------------------------------------------------------------------------- #
# desfechos da exportação isolada
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("erro", "codigo", "trecho"),
    [
        (FilaDeExportacaoCheia("cheia"), 503, "ocupado com outra exportacao"),
        (TempoLimiteDaExportacao("passou de 80 s"), 504, "NAO foi exportado"),
        (FalhaNaExportacao("falhou"), 500, "falhou antes de terminar"),
    ],
)
def test_falha_da_exportacao_vira_resposta_clara_e_o_job_fica(
    config: Config,
    pdf_documentos: Path,
    armazenamento: Armazenamento,
    erro: Exception,
    codigo: int,
    trecho: str,
) -> None:
    with _cliente(config, exportador=ExportadorQueFalha(erro)) as cliente:
        job_id = _enviar(cliente, pdf_documentos)
        resposta = cliente.post(
            f"/api/documentos/{job_id}/exportar", json=_corpo(cliente, job_id)
        )
        assert resposta.status_code == codigo
        assert trecho in resposta.text
        assert not esta_em_uso(job_id)
        estado = armazenamento.ler_estado(job_id)
        assert estado is not None and estado.status is JobStatus.PRONTO


def test_fila_cheia_espera_e_desiste(config: Config) -> None:
    """Com a única vaga ocupada, a próxima espera o tempo limite e desiste."""
    exportador = ExportadorEmProcessos(
        Config(
            diretorio_base=config.diretorio_base,
            maximo_exportacoes=1,
            timeout_job_segundos=1,
        ),
        isolar=False,
    )
    exportador._vagas.acquire()
    pedido = PedidoDeExportacao({}, {}, {}, {})
    with pytest.raises(FilaDeExportacaoCheia):
        exportador.exportar("0" * 32, pedido, 1)


def test_ler_estado_tenta_de_novo_se_o_windows_negar_a_leitura(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leitura no instante do os.replace do filho: PermissionError passageiro."""
    from redator.api import storage as modulo

    original = Path.read_text
    falhas = {"n": 2}

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "estado.json" and falhas["n"]:
            falhas["n"] -= 1
            raise PermissionError(13, "Permission denied")
        return original(self, *args, **kwargs)

    armazenamento = modulo.Armazenamento(tmp_path)
    job_id = modulo.novo_job_id()
    armazenamento.criar(job_id, b"%PDF-1.4", 600)
    monkeypatch.setattr(modulo, "_INTERVALO_RETENTATIVA_SEGUNDOS", 0)
    monkeypatch.setattr(Path, "read_text", read_text)
    assert armazenamento.ler_estado(job_id) is not None
    assert falhas["n"] == 0
