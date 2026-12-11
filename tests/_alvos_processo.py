"""Alvos de processo filho para os testes do executor.

Ficam num módulo próprio, e não dentro de ``test_servidor.py``, porque o
filho nasce por *spawn* e precisa IMPORTAR o alvo pelo nome. O pytest põe a
pasta ``tests/`` no ``sys.path``, e o *spawn* repassa o ``sys.path`` do pai ao
filho — então este módulo é importável dos dois lados. O nome começa com
``_`` para o pytest não o coletar.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from redator.api.config import Config
from redator.api.schemas import JobStatus
from redator.api.storage import Armazenamento


def dormir(job_id: str, config: Config) -> None:
    """Um job que trava: nunca termina dentro do timeout."""
    time.sleep(120)


def travar_processando(job_id: str, config: Config) -> None:
    """Um job que entra em PROCESSANDO e trava.

    Antes, grava o próprio pid em ``<pai da pasta de jobs>/pids/<job_id>``,
    FORA da pasta de jobs, para o teste conferir depois do desligamento que
    este processo morreu de fato.
    """
    pids = config.diretorio_base.parent / "pids"
    pids.mkdir(exist_ok=True)
    (pids / job_id).write_text(str(os.getpid()))
    armazenamento = Armazenamento(config.diretorio_base)
    estado = armazenamento.ler_estado(job_id)
    if estado is not None:
        armazenamento.escrever_estado(
            estado.model_copy(update={"status": JobStatus.PROCESSANDO})
        )
    time.sleep(120)


def contar_duas_paginas_e_travar(job_id: str, config: Config) -> None:
    """Grava que o PDF tem 2 páginas, como o job real faz, e trava.

    Com o tempo limite proporcional, a despachante passa da base para o
    limite de um documento de 2 páginas.
    """
    Armazenamento(config.diretorio_base).escrever_total_paginas(job_id, 2)
    time.sleep(120)


def morrer(job_id: str, config: Config) -> None:
    """Um crash que não passa por ``except`` nenhum, como um erro nativo."""
    os._exit(3)


def abrir_neto(caminho_pid: str) -> None:
    """Abre um neto que dura, como um ``tesseract.exe`` em leitura, e trava.

    Grava o pid do neto em ``caminho_pid`` (por troca atômica: quem lê nunca
    vê o arquivo pela metade). Só Windows: o neto é o ``ping`` do sistema.
    """
    neto = subprocess.Popen(
        ["ping", "-n", "120", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    destino = Path(caminho_pid)
    provisorio = destino.with_suffix(".tmp")
    provisorio.write_text(str(neto.pid))
    os.replace(provisorio, destino)
    time.sleep(120)


def abrir_neto_e_travar(job_id: str, config: Config) -> None:
    """Um job que deixa um temporário na pasta dele, abre um neto e trava.

    O pid do neto vai para ``<pai da pasta de jobs>/netos/<job_id>``.
    """
    temporarios = Armazenamento(config.diretorio_base).caminho_temporario(job_id)
    temporarios.mkdir(exist_ok=True)
    (temporarios / "tess_simulado.png").write_bytes(b"imagem de pagina")
    netos = config.diretorio_base.parent / "netos"
    netos.mkdir(exist_ok=True)
    abrir_neto(str(netos / job_id))


# --------------------------------------------------------------------------- #
# exportação isolada (Fase 20): mesma assinatura de ``exportacao._no_filho``
# --------------------------------------------------------------------------- #


def exportacao_que_trava(
    job_id: str, config: Config, pedido: object, saida: object
) -> None:
    """Uma exportação que nunca responde dentro do tempo limite."""
    time.sleep(120)


def exportacao_que_morre(
    job_id: str, config: Config, pedido: object, saida: object
) -> None:
    """Um crash nativo no meio da exportação: nenhuma resposta ao pai."""
    os._exit(3)
