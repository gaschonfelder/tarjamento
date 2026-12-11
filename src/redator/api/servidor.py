"""Ponto de entrada: ``uv run redator-serve`` (ou ``python -m redator.api``).

A ordem da subida é a garantia, e por isso mora num lugar só:

1. log em arquivo ligado primeiro, para toda recusa abaixo ficar registrada;
2. recusa se o bind sai de loopback sem senha;
3. recusa se outra instância já usa a mesma pasta de jobs — ANTES de a
   aplicação recuperar jobs pendentes ou purgar qualquer coisa;
4. uma linha de status (sem a senha) e o uvicorn, num processo só.

Os jobs rodam em processos filhos criados por *spawn*
(``redator.api.executor``). O filho reimporta só ``redator.api.jobs``; a
guarda ``if __name__ == "__main__"`` em ``__main__.py`` e o lançador do
``redator-serve`` impedem que ele suba um segundo servidor.
"""

from __future__ import annotations

import logging
import sys

from ..ocr import tempo_limite_do_ambiente
from .acesso import Acesso, ErroDeConfiguracao, exigir_senha_fora_de_loopback
from .app import criar_app
from .config import Config
from .instancia import InstanciaJaEmExecucao, TravaDeInstancia
from .registro import configurar_registro

__all__ = ["main"]

_log = logging.getLogger("redator.servidor")

#: Códigos de saída de uma subida recusada, para quem roda por script.
SAIDA_CONFIGURACAO_INSEGURA = 2
SAIDA_INSTANCIA_DUPLICADA = 3


def main() -> None:
    import uvicorn

    config = Config.do_ambiente()
    acesso = Acesso.do_ambiente()
    assert config.diretorio_log is not None  # do_ambiente sempre preenche
    arquivo_log = configurar_registro(config.diretorio_log)

    try:
        exigir_senha_fora_de_loopback(config.exposto_na_rede, acesso)
    except ErroDeConfiguracao as erro:
        _log.error("subida recusada: %s", erro)
        sys.exit(SAIDA_CONFIGURACAO_INSEGURA)

    trava = TravaDeInstancia(config.diretorio_base)
    try:
        trava.adquirir()
    except InstanciaJaEmExecucao as erro:
        _log.error("subida recusada: %s", erro)
        sys.exit(SAIDA_INSTANCIA_DUPLICADA)

    try:
        aplicacao = criar_app(config, acesso=acesso, trava=trava)
        front = config.diretorio_front
        timeout_job = (
            f"{config.timeout_job_segundos}s (fixo)"
            if config.timeout_job_segundos is not None
            else f"{config.timeout_job_base_segundos}s+"
            f"{config.timeout_job_por_pagina_segundos}s/pagina"
            f" (teto {config.timeout_job_teto_segundos}s)"
        )
        _log.info(
            "redator subindo: host=%s porta=%d jobs=%s logs=%s max_jobs=%d"
            " ocr_paralelo=%d ocr_timeout=%ds timeout_job=%s ttl=%ds"
            " max_upload=%d bytes interface=%s autenticacao=%s",
            config.host,
            config.porta,
            config.diretorio_base,
            arquivo_log.parent,
            config.maximo_jobs,
            config.ocr_paralelo_efetivo,
            tempo_limite_do_ambiente(),
            timeout_job,
            config.ttl_segundos,
            config.tamanho_maximo_bytes,
            front
            if front is not None and (front / "index.html").is_file()
            else "ausente",
            f"ativa (usuario={acesso.usuario})"
            if acesso.ativo
            else "desligada (so loopback)",
        )
        if config.exposto_na_rede:
            _log.warning(
                "bind em %s: a API expoe o valor real dos dados detectados a"
                " quem passar pelo login nesse endereco",
                config.host,
            )
        uvicorn.run(
            aplicacao,
            host=config.host,
            port=config.porta,
            access_log=False,  # o acesso é registrado pela portaria, mascarado
            log_config=None,  # mantém o log configurado acima
        )
    finally:
        trava.liberar()
