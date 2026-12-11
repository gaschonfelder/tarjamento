"""Processamento de jobs dentro do próprio servidor, sem fila externa.

Substitui RQ + Redis (ver ``DECISOES.md``, Fase 8). Cada job roda num
**processo filho próprio**, criado por *spawn*, e não numa thread nem num
``ProcessPoolExecutor``: é a única forma de encerrar um job travado. Uma
thread não pode ser morta, e o pool só derruba todos os processos de uma vez.

O desenho:

- ``submeter`` só põe o ``job_id`` numa fila em memória e volta — o upload
  responde 202 sem esperar nada;
- ``maximo_jobs`` threads despachantes tiram da fila; cada uma cria o filho,
  espera e, se o tempo estourar, encerra o filho à força — e, no Windows,
  junto com toda a árvore dele, os ``tesseract.exe`` incluídos
  (:mod:`redator.api.arvore`); depois, ``terminate`` e, se preciso,
  ``kill``. O tempo limite é proporcional às páginas
  (``Config.timeout_do_job``): o filho grava quantas páginas o PDF tem
  assim que o abre, e a despachante, que consulta a cada segundo, passa da
  base para o limite do documento. A despachante nunca abre o PDF — o
  PyMuPDF não é thread-safe, e o servidor já o usa na exportação;
- tudo o que o filho não consegue reportar — timeout, crash nativo, código
  de saída diferente de zero — é gravado de fora com
  :func:`redator.api.jobs.marcar_erro`. Nenhum job fica em ``RECEBIDO`` ou
  ``PROCESSANDO`` para sempre sem explicação.

A fila é em memória e morre com o servidor. O que estava nela na hora de um
reinício é apagado na subida seguinte, com todos os outros jobs
(``redator.api.app``).

*Spawn* em todo sistema, não só no Windows (onde é o único modo): o filho
reimporta ``redator`` do zero e não herda nada do servidor — nem threads,
nem sockets, nem a senha de acesso. O alvo e seus argumentos precisam ser
picklable; ``processar_documento`` e ``Config`` são.
"""

from __future__ import annotations

import contextlib
import logging
import multiprocessing
import queue
import shutil
import threading
import time
from collections.abc import Callable
from multiprocessing.process import BaseProcess
from typing import Protocol

from .arvore import ArvoreDeProcessos
from .config import Config
from .jobs import marcar_erro, processar_documento
from .schemas import JobStatus
from .storage import Armazenamento

__all__ = ["Processador", "ProcessadorEmProcessos"]

_log = logging.getLogger(__name__)

#: Quanto esperar o filho sair depois de ``terminate`` antes do ``kill``.
_ESPERA_TERMINO_SEGUNDOS = 5.0

#: De quanto em quanto tempo a despachante confere se o filho já gravou o
#: número de páginas — e, com isso, o tempo limite do documento.
_INTERVALO_CONSULTA_SEGUNDOS = 1.0

Alvo = Callable[[str, Config], None]


class Processador(Protocol):
    """O que a API precisa de quem processa jobs. Injetável para teste."""

    def iniciar(self) -> None: ...

    def submeter(self, job_id: str) -> None: ...

    def encerrar(self) -> None: ...


class ProcessadorEmProcessos:
    """Um processo filho por job, no máximo ``config.maximo_jobs`` por vez."""

    def __init__(self, config: Config, alvo: Alvo = processar_documento) -> None:
        self._config = config
        self._alvo = alvo
        self._contexto = multiprocessing.get_context("spawn")
        self._fila: queue.Queue[str | None] = queue.Queue()
        self._despachantes: list[threading.Thread] = []
        self._em_andamento: dict[str, tuple[BaseProcess, ArvoreDeProcessos]] = {}
        self._trava = threading.Lock()
        self._encerrando = threading.Event()

    def iniciar(self) -> None:
        if self._despachantes:
            return
        for indice in range(self._config.maximo_jobs):
            despachante = threading.Thread(
                target=self._despachar,
                name=f"redator-despachante-{indice}",
                daemon=True,
            )
            despachante.start()
            self._despachantes.append(despachante)

    def submeter(self, job_id: str) -> None:
        if not self._despachantes or self._encerrando.is_set():
            raise RuntimeError("processador nao esta aceitando jobs")
        self._fila.put(job_id)

    def encerrar(self) -> None:
        """Para de aceitar, encerra os filhos em andamento e as despachantes.

        Um job interrompido aqui vira ``ERRO`` pela própria despachante, que
        vê o filho morrer com ``_encerrando`` ligado.
        """
        self._encerrando.set()
        for _ in self._despachantes:
            self._fila.put(None)
        with self._trava:
            em_andamento = list(self._em_andamento.values())
        for processo, arvore in em_andamento:
            _encerrar_a_forca(processo, arvore)
        for despachante in self._despachantes:
            despachante.join(timeout=_ESPERA_TERMINO_SEGUNDOS * 2)
        self._despachantes.clear()

    # ------------------------------------------------------------------ #

    def _despachar(self) -> None:
        while True:
            job_id = self._fila.get()
            if job_id is None or self._encerrando.is_set():
                return
            try:
                self._executar(job_id)
            except Exception:  # noqa: BLE001 — a despachante nunca pode morrer
                _log.exception("falha inesperada ao executar o job %s", job_id)
                marcar_erro(self._config, job_id, "falha interna ao iniciar o job")

    def _executar(self, job_id: str) -> None:
        processo = self._contexto.Process(
            target=self._alvo,
            args=(job_id, self._config),
            name=f"redator-job-{job_id[:8]}",
            daemon=True,
        )
        with self._trava:
            if self._encerrando.is_set():
                return
            processo.start()
            # Logo depois de nascer, antes de o filho terminar os imports e
            # abrir o primeiro tesseract.
            assert processo.pid is not None
            arvore = ArvoreDeProcessos.do_processo(processo.pid)
            self._em_andamento[job_id] = (processo, arvore)
        try:
            limite, paginas = self._esperar(job_id, processo)
            if processo.is_alive():
                _encerrar_a_forca(processo, arvore)
                _log.error(
                    "job %s excedeu o tempo limite de %d s (%s paginas) e foi"
                    " encerrado",
                    job_id,
                    limite,
                    paginas if paginas is not None else "?",
                )
                documento = f" para {paginas} pagina(s)" if paginas is not None else ""
                marcar_erro(
                    self._config,
                    job_id,
                    f"tempo limite de {limite} s excedido{documento}; o"
                    " processamento foi encerrado. Divida o PDF em partes menores"
                    " e envie cada uma separadamente",
                )
            elif self._encerrando.is_set() and processo.exitcode != 0:
                marcar_erro(
                    self._config,
                    job_id,
                    "processamento interrompido pelo encerramento do servidor",
                )
            elif processo.exitcode != 0:
                _log.error(
                    "job %s: o processo terminou inesperadamente (codigo %s)",
                    job_id,
                    processo.exitcode,
                )
                marcar_erro(
                    self._config,
                    job_id,
                    "o processamento terminou inesperadamente"
                    f" (codigo {processo.exitcode})",
                )
            else:
                self._registrar_fim(job_id)
        finally:
            with self._trava:
                self._em_andamento.pop(job_id, None)
            # Antes do ``close``: fechar o Job Object derruba o que tiver
            # sobrado da árvore, e o pid ainda não pode ter sido reaproveitado.
            arvore.fechar()
            processo.close()
            # O filho apaga os temporários dele ao sair; morto à força, não.
            # Com a árvore encerrada, nada mais os segura: saem já, sem
            # esperar o job inteiro ser apagado.
            with contextlib.suppress(ValueError):
                shutil.rmtree(
                    Armazenamento(self._config.diretorio_base).caminho_temporario(
                        job_id
                    ),
                    ignore_errors=True,
                )

    def _esperar(self, job_id: str, processo: BaseProcess) -> tuple[int, int | None]:
        """Espera o filho sair ou o tempo limite passar. ``(limite, páginas)``.

        O relógio conta da subida do filho. Até ele gravar o número de
        páginas, vale a base; depois, o limite do documento. Com
        ``timeout_job_segundos`` fixo, o número nem é consultado.
        """
        inicio = time.monotonic()
        paginas: int | None = None
        limite = self._config.timeout_do_job(None)
        proporcional = self._config.timeout_job_segundos is None
        armazenamento = Armazenamento(self._config.diretorio_base)
        while True:
            restante = inicio + limite - time.monotonic()
            if restante <= 0:
                return limite, paginas
            processo.join(min(restante, _INTERVALO_CONSULTA_SEGUNDOS))
            if not processo.is_alive():
                return limite, paginas
            if proporcional and paginas is None:
                paginas = armazenamento.ler_total_paginas(job_id)
                if paginas is not None:
                    limite = self._config.timeout_do_job(paginas)

    def _registrar_fim(self, job_id: str) -> None:
        """Uma linha de log com o desfecho — sem conteúdo, sem mensagem crua."""
        estado = Armazenamento(self._config.diretorio_base).ler_estado(job_id)
        if estado is None:
            _log.info("job %s terminou; ja havia sido descartado", job_id)
        elif estado.status is JobStatus.PRONTO:
            _log.info("job %s processado: pronto", job_id)
        else:
            # O ``erro`` já é uma das mensagens fixas de ``jobs`` (A19): nada
            # de caminho, nada de conteúdo.
            _log.warning(
                "job %s processado: %s (%s)",
                job_id,
                estado.status.value,
                estado.erro or "desconhecido",
            )


def _encerrar_a_forca(
    processo: BaseProcess, arvore: ArvoreDeProcessos | None = None
) -> None:
    """A árvore inteira (Windows), depois ``terminate``, e ``kill`` se não bastar.

    No Windows, ``arvore`` derruba o filho e todo descendente dele — os
    ``tesseract.exe`` em leitura — de uma vez (:mod:`redator.api.arvore`).
    Sem isso, o ``terminate`` mataria só o filho, e cada tesseract seguiria
    sozinho até o fim da página, com a imagem e o texto dela em arquivo.
    ``terminate`` e ``kill`` ficam como reserva, e são o caminho de sempre
    fora do Windows.

    ``encerrar`` e a despachante podem chegar ao mesmo processo ao mesmo
    tempo, e a despachante o fecha (``close``) ao terminar: ``ValueError``
    aqui significa "já fechado", ou seja, já acabou.
    """
    try:
        if not processo.is_alive():
            return
        if arvore is not None and arvore.encerrar():
            processo.join(_ESPERA_TERMINO_SEGUNDOS)
            if not processo.is_alive():
                return
        processo.terminate()
        processo.join(_ESPERA_TERMINO_SEGUNDOS)
        if processo.is_alive():
            processo.kill()
            processo.join(_ESPERA_TERMINO_SEGUNDOS)
    except ValueError:
        return


#: O mesmo encerramento, para a exportação isolada (``redator.api.exportacao``).
encerrar_a_forca = _encerrar_a_forca
