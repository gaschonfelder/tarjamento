"""Log em arquivo com rotação — e o que nunca pode entrar nele.

O que entra: acesso (data/hora, IP, método, rota, status), login recusado,
upload, exportação, falha de verificação, limpeza e todo ``CRITICAL`` — este
último é o sinal de dado pessoal retido em disco além do prometido.

O que nunca entra: conteúdo de documento, nome de arquivo enviado, valor
detectado, senha, cabeçalho ``Authorization`` e o ``job_id`` completo. O
``job_id`` é a credencial de acesso a um documento em revisão; o filtro
:class:`MascaraJobId` encurta qualquer sequência com cara de ``job_id`` em
TODA linha, inclusive tracebacks e mensagens de bibliotecas — não depende de
cada chamada lembrar de fazê-lo.
"""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

__all__ = ["ARQUIVO_LOG", "MascaraJobId", "configurar_registro", "mascarar"]

ARQUIVO_LOG = "redator.log"

_TAMANHO_MAXIMO = 5 * 1024 * 1024
_ARQUIVOS_GUARDADOS = 10
_FORMATO = "%(asctime)s %(levelname)s %(name)s: %(message)s"

#: 32 hexadecimais isolados: a forma de ``uuid4().hex``, que é o ``job_id``.
_JOB_ID = re.compile(r"(?<![0-9a-fA-F])([0-9a-f]{8})[0-9a-f]{24}(?![0-9a-fA-F])")

#: Marca que este processo já configurou o log (os handlers são nossos).
_MARCA = "_redator_registro"


def mascarar(texto: str) -> str:
    """Troca cada ``job_id`` pelos seus 8 primeiros caracteres e ``…``."""
    return _JOB_ID.sub(r"\1…", texto)


class MascaraJobId(logging.Filter):
    """Aplica :func:`mascarar` à mensagem final e ao traceback, se houver."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mascarar(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = mascarar(record.exc_text)
        if record.stack_info:
            record.stack_info = mascarar(record.stack_info)
        return True


def configurar_registro(diretorio: Path, nivel: int = logging.INFO) -> Path:
    """Liga o log em ``diretorio/redator.log`` (e no console). Idempotente.

    Devolve o caminho do arquivo. A pasta é criada se não existir.
    """
    diretorio.mkdir(parents=True, exist_ok=True)
    arquivo = diretorio / ARQUIVO_LOG
    raiz = logging.getLogger()
    for handler in list(raiz.handlers):
        if getattr(handler, _MARCA, False):
            raiz.removeHandler(handler)
            handler.close()

    formato = logging.Formatter(_FORMATO)
    em_arquivo = RotatingFileHandler(
        arquivo,
        maxBytes=_TAMANHO_MAXIMO,
        backupCount=_ARQUIVOS_GUARDADOS,
        encoding="utf-8",
    )
    no_console = logging.StreamHandler(sys.stderr)
    for handler in (em_arquivo, no_console):
        handler.setFormatter(formato)
        handler.addFilter(MascaraJobId())
        setattr(handler, _MARCA, True)
        raiz.addHandler(handler)
    raiz.setLevel(nivel)
    return arquivo
