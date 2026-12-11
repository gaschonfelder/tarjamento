"""A exportação fora do processo do servidor, com tempo limite e fila (Fase 20).

Até a Fase 19, ``POST .../exportar`` rodava a redação e a verificação
inteiras numa thread do servidor: sem tempo limite (um PDF que travasse o
PyMuPDF prendia a thread para sempre), sem limite de exportações
simultâneas (cada uma com o pico de memória de um OCR inteiro) e com o OCR
da verificação em série (A06 e A34 da auditoria). Agora:

- **um processo filho por exportação**, por *spawn*, como os jobs
  (``redator.api.executor``). É a única forma de encerrar uma exportação
  travada. No Windows o filho entra num Job Object, e o encerramento leva
  junto todo ``tesseract.exe`` dele (``redator.api.arvore``);
- **tempo limite** igual ao do job para o mesmo número de páginas
  (``Config.timeout_do_job``): a exportação tem um OCR inteiro (o da
  verificação), como o job. Estourado, o filho morre e a resposta é 504; o
  job continua vivo, para outra tentativa;
- **no máximo** ``Config.maximo_exportacoes`` **ao mesmo tempo**. A próxima
  espera a vez, até o mesmo tempo limite; depois disso, 503;
- **o OCR da verificação em paralelo**, com o mesmo N do job
  (``Config.ocr_paralelo_efetivo``): agora roda num processo próprio, e a
  Fase 17 já mostrou que o N não muda o que é lido;
- **a extração do original vem do job** (``extracao.json.gz``), e não de
  outro OCR: é o texto exato que a detecção viu.

A validação do pedido (decisões, tipos, anotações) continua no servidor,
antes do filho nascer: um 400 não custa processo nenhum.

Os temporários do OCR da verificação ficam na pasta ``tmp`` do próprio job,
e saem com ela mesmo se o filho for morto.

Nos testes, a exportação roda no próprio processo (``ISOLAR_PADRAO``), para
os ``monkeypatch`` dos testes de redação valerem; o caminho do filho tem
testes próprios.
"""

from __future__ import annotations

import contextlib
import logging
import multiprocessing
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from typing import Protocol

from ..perfil import EntidadeComAcao
from ..redacao import BBox, RelatorioRedacao, redigir_pdf
from .arvore import ArvoreDeProcessos
from .config import Config
from .executor import encerrar_a_forca
from .jobs import extracao_do_job, temporarios_em
from .storage import Armazenamento

__all__ = [
    "ISOLAR_PADRAO",
    "Exportador",
    "ExportadorEmProcessos",
    "FalhaNaExportacao",
    "FilaDeExportacaoCheia",
    "PedidoDeExportacao",
    "TempoLimiteDaExportacao",
    "exportar_no_processo",
]

_log = logging.getLogger(__name__)

#: Se a exportação roda num processo filho. ``True`` em produção; os testes
#: o desligam (``tests/conftest.py``) e testam o filho à parte.
ISOLAR_PADRAO = True

#: Quanto esperar o filho sair sozinho depois de mandar o resultado.
_ESPERA_SAIDA_SEGUNDOS = 5.0

#: De quanto em quanto tempo a espera confere se o filho ainda vive.
_INTERVALO_CONSULTA_SEGUNDOS = 0.5


class FalhaNaExportacao(RuntimeError):
    """A exportação não terminou. A mensagem é fixa: nada de caminho ou dado."""


class TempoLimiteDaExportacao(FalhaNaExportacao):
    """A exportação passou do tempo limite e foi encerrada."""


class FilaDeExportacaoCheia(FalhaNaExportacao):
    """Outra exportação ocupou a vaga durante todo o tempo de espera."""


@dataclass(frozen=True)
class PedidoDeExportacao:
    """O que a redação precisa, já validado pelo servidor. Picklable."""

    entidades_por_pagina: dict[int, list[EntidadeComAcao]]
    #: Tarjas manuais no espaço sem rotação, o da redação.
    manuais_sem_rotacao: dict[int, list[BBox]]
    #: As mesmas, como vieram da tela, para a verificação.
    manuais_na_tela: dict[int, list[BBox]]
    anotacoes_a_remover: dict[int, set[int]]


def exportar_no_processo(
    job_id: str, config: Config, pedido: PedidoDeExportacao
) -> RelatorioRedacao:
    """Redige o original do job em ``redigido.pdf`` e verifica o resultado.

    É o que o filho executa; os testes a chamam direto. Os offsets das
    entidades valem sobre a extração gravada pelo job, que vai inteira para
    a redação: nenhum OCR do original aqui.
    """
    armazenamento = Armazenamento(config.diretorio_base)
    paralelo = config.ocr_paralelo_efetivo
    with temporarios_em(armazenamento.caminho_temporario(job_id)):
        documento = extracao_do_job(armazenamento, job_id, paralelo=paralelo)
        return redigir_pdf(
            armazenamento.caminho_pdf(job_id),
            armazenamento.caminho_redigido(job_id),
            pedido.entidades_por_pagina,
            redacoes_manuais_por_pagina=pedido.manuais_sem_rotacao,
            tarjas_manuais_na_tela=pedido.manuais_na_tela,
            anotacoes_a_remover=pedido.anotacoes_a_remover,
            extraido=documento,
            paralelo=paralelo,
        )


def preparar_extracao_no_processo(job_id: str, config: Config) -> None:
    """Extrai o original do job e grava ``extracao.json.gz``.

    É o caminho de reserva, para um job sem a extração gravada (arquivo
    ausente ou ilegível): o OCR do original roda aqui, no processo da
    exportação, com a fila e o tempo limite dela, e não numa thread do
    servidor. Levanta ``OSError`` se a gravação falhar.
    """
    armazenamento = Armazenamento(config.diretorio_base)
    with temporarios_em(armazenamento.caminho_temporario(job_id)):
        documento = extracao_do_job(
            armazenamento, job_id, paralelo=config.ocr_paralelo_efetivo
        )
        armazenamento.escrever_extracao(job_id, documento)


def _no_filho(
    job_id: str,
    config: Config,
    pedido: PedidoDeExportacao | None,
    saida: Connection,
) -> None:
    """Corpo do processo filho: o relatório, ou só o tipo da exceção.

    Sem ``pedido``, só prepara a extração (:func:`preparar_extracao_no_processo`).
    """
    try:
        if pedido is None:
            preparar_extracao_no_processo(job_id, config)
            resultado: tuple[str, object] = ("ok", None)
        else:
            resultado = ("ok", exportar_no_processo(job_id, config, pedido))
    except BaseException as erro:  # noqa: BLE001 — tudo vira resposta ao pai
        resultado = ("erro", type(erro).__name__)
    try:
        saida.send(resultado)
    finally:
        saida.close()


class Exportador(Protocol):
    """O que a API precisa de quem exporta. Injetável para teste."""

    def exportar(
        self, job_id: str, pedido: PedidoDeExportacao, paginas: int
    ) -> RelatorioRedacao: ...

    def preparar_extracao(self, job_id: str, paginas: int) -> None: ...

    def encerrar(self) -> None: ...


#: O corpo do filho: recebe o pedido e responde pela ponta de ``saida``.
AlvoDoFilho = Callable[[str, Config, PedidoDeExportacao | None, Connection], None]


class ExportadorEmProcessos:
    """Uma exportação por processo filho, até ``config.maximo_exportacoes``.

    ``alvo`` existe para o teste trocar o corpo do filho (um que trava, um
    que morre); precisa ser importável pelo nome, por causa do *spawn*.
    """

    def __init__(
        self,
        config: Config,
        *,
        isolar: bool | None = None,
        alvo: AlvoDoFilho | None = None,
    ) -> None:
        self._config = config
        self._isolar = ISOLAR_PADRAO if isolar is None else isolar
        self._alvo: AlvoDoFilho = _no_filho if alvo is None else alvo
        self._contexto = multiprocessing.get_context("spawn")
        self._vagas = threading.BoundedSemaphore(max(1, config.maximo_exportacoes))
        self._em_andamento: dict[int, tuple[object, ArvoreDeProcessos]] = {}
        self._trava = threading.Lock()
        self._encerrando = threading.Event()

    def exportar(
        self, job_id: str, pedido: PedidoDeExportacao, paginas: int
    ) -> RelatorioRedacao:
        """Bloqueia até a exportação terminar. Levanta :class:`FalhaNaExportacao`."""
        resposta = self._na_vez(job_id, pedido, paginas)
        assert isinstance(resposta, RelatorioRedacao)
        return resposta

    def preparar_extracao(self, job_id: str, paginas: int) -> None:
        """Grava a extração de um job que ficou sem ela, com fila e tempo limite.

        Conta como uma exportação: ocupa uma vaga e tem o mesmo limite.
        """
        self._na_vez(job_id, None, paginas)

    def _na_vez(
        self, job_id: str, pedido: PedidoDeExportacao | None, paginas: int
    ) -> object:
        if self._encerrando.is_set():
            raise FalhaNaExportacao("servidor em desligamento")
        limite = self._config.timeout_do_job(paginas)
        if not self._vagas.acquire(timeout=limite):
            raise FilaDeExportacaoCheia(
                "outra exportacao ocupou o servidor por todo o tempo de espera"
            )
        try:
            if not self._isolar:
                if pedido is None:
                    try:
                        preparar_extracao_no_processo(job_id, self._config)
                    except OSError as erro:  # como o filho: só o tipo
                        raise FalhaNaExportacao(type(erro).__name__) from None
                    return None
                return exportar_no_processo(job_id, self._config, pedido)
            return self._no_filho(job_id, pedido, limite)
        finally:
            self._vagas.release()

    def encerrar(self) -> None:
        """Derruba toda exportação em andamento. Roda no desligamento."""
        self._encerrando.set()
        with self._trava:
            em_andamento = list(self._em_andamento.values())
        for processo, arvore in em_andamento:
            encerrar_a_forca(processo, arvore)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ #

    def _no_filho(
        self, job_id: str, pedido: PedidoDeExportacao | None, limite: int
    ) -> object:
        entrada, saida = self._contexto.Pipe(duplex=False)
        processo = self._contexto.Process(
            target=self._alvo,
            args=(job_id, self._config, pedido, saida),
            name=f"redator-exportacao-{job_id[:8]}",
            daemon=True,
        )
        with self._trava:
            if self._encerrando.is_set():
                raise FalhaNaExportacao("servidor em desligamento")
            processo.start()
            assert processo.pid is not None
            arvore = ArvoreDeProcessos.do_processo(processo.pid)
            chave = id(processo)
            self._em_andamento[chave] = (processo, arvore)
        saida.close()  # a ponta do filho; aqui só se lê
        try:
            resposta = self._esperar(entrada, processo, limite)
            if resposta is None:
                encerrar_a_forca(processo, arvore)
                if self._encerrando.is_set():
                    raise FalhaNaExportacao("exportacao interrompida pelo desligamento")
                _log.error(
                    "exportacao do job %s excedeu o tempo limite de %d s e foi"
                    " encerrada",
                    job_id,
                    limite,
                )
                raise TempoLimiteDaExportacao(
                    f"a exportacao passou do tempo limite de {limite} s e foi encerrada"
                )
            situacao, conteudo = resposta
            if situacao != "ok":
                _log.error("exportacao do job %s falhou no filho: %s", job_id, conteudo)
                raise FalhaNaExportacao("a exportacao falhou")
            return conteudo
        finally:
            entrada.close()
            with contextlib.suppress(ValueError):
                processo.join(_ESPERA_SAIDA_SEGUNDOS)
            encerrar_a_forca(processo, arvore)
            with self._trava:
                self._em_andamento.pop(chave, None)
            arvore.fechar()
            with contextlib.suppress(ValueError):
                processo.close()
            # Morto à força, o filho não apaga os temporários do OCR.
            with contextlib.suppress(ValueError):
                shutil.rmtree(
                    Armazenamento(self._config.diretorio_base).caminho_temporario(
                        job_id
                    ),
                    ignore_errors=True,
                )

    def _esperar(
        self, entrada: Connection, processo: BaseProcess, limite: int
    ) -> tuple[str, object] | None:
        """A resposta do filho, ou ``None`` se o tempo acabou antes.

        Consulta em intervalos curtos se o filho ainda vive, em vez de
        confiar só no fim do ``Pipe``. No Windows a ponta de escrita viaja
        para o filho como uma cópia que fica no PROCESSO PAI até o filho
        assumi-la, durante a subida: um filho morto antes disso (no
        desligamento, ou num crash da subida) nunca fecharia o ``Pipe``, e
        esta espera iria até o tempo limite.
        """
        prazo = time.monotonic() + limite
        while True:
            restante = prazo - time.monotonic()
            if restante <= 0:
                return None
            espera = min(restante, _INTERVALO_CONSULTA_SEGUNDOS)
            if self._ha_resposta(entrada, espera):
                return self._ler_resposta(entrada)
            if not processo.is_alive():
                # Mandou e saiu entre as duas consultas: a resposta está lá.
                if self._ha_resposta(entrada, 0):
                    return self._ler_resposta(entrada)
                if self._encerrando.is_set():
                    return None
                raise FalhaNaExportacao(
                    "o processo da exportacao terminou sem responder"
                )

    @staticmethod
    def _ha_resposta(entrada: Connection, espera: float) -> bool:
        """``poll`` que trata o ``Pipe`` quebrado (filho morto) como sem resposta."""
        try:
            return bool(entrada.poll(espera))
        except (EOFError, OSError):
            return False

    def _ler_resposta(self, entrada: Connection) -> tuple[str, object] | None:
        try:
            situacao, conteudo = entrada.recv()
        except (EOFError, OSError):
            if self._encerrando.is_set():
                return None
            raise FalhaNaExportacao(
                "o processo da exportacao terminou sem responder"
            ) from None
        return str(situacao), conteudo
