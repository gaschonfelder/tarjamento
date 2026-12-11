"""Uma instância só por pasta de jobs.

Com a fila em memória (``redator.api.executor``), duas instâncias sobre a
mesma pasta se atrapalhariam de verdade: a subida de uma marcaria como
erro os jobs em andamento da outra (``recuperar_interrompidos``), e a purga
das duas disputaria os mesmos diretórios. A trava é um arquivo na própria
pasta de jobs, travado de forma exclusiva pelo sistema operacional — some
sozinha se o processo morrer, sem lock órfão para limpar à mão.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import IO

__all__ = ["InstanciaJaEmExecucao", "TravaDeInstancia"]

_NOME = ".instancia.lock"


class InstanciaJaEmExecucao(RuntimeError):
    """Outra instância já está usando esta pasta de jobs."""


class TravaDeInstancia:
    """Trava exclusiva de ``<diretorio>/.instancia.lock``.

    ``msvcrt.locking`` no Windows, ``fcntl.flock`` nos demais. Nos dois, uma
    segunda abertura — de outro processo ou do mesmo — não consegue travar
    enquanto a primeira estiver de pé.
    """

    def __init__(self, diretorio: Path) -> None:
        self._caminho = Path(diretorio) / _NOME
        self._arquivo: IO[bytes] | None = None

    @property
    def caminho(self) -> Path:
        return self._caminho

    @property
    def adquirida(self) -> bool:
        return self._arquivo is not None

    def adquirir(self) -> None:
        if self._arquivo is not None:
            return
        self._caminho.parent.mkdir(parents=True, exist_ok=True)
        arquivo = self._caminho.open("a+b")
        try:
            _travar(arquivo)
        except OSError as erro:
            arquivo.close()
            raise InstanciaJaEmExecucao(
                f"ja existe uma instancia do redator usando {self._caminho.parent};"
                " encerre-a antes de subir outra (ou use outro REDATOR_API_DIR)"
            ) from erro
        self._arquivo = arquivo

    def liberar(self) -> None:
        arquivo, self._arquivo = self._arquivo, None
        if arquivo is None:
            return
        try:
            _destravar(arquivo)
        finally:
            arquivo.close()


if sys.platform == "win32":
    import msvcrt

    def _travar(arquivo: IO[bytes]) -> None:
        arquivo.seek(0)
        msvcrt.locking(arquivo.fileno(), msvcrt.LK_NBLCK, 1)

    def _destravar(arquivo: IO[bytes]) -> None:
        arquivo.seek(0)
        msvcrt.locking(arquivo.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _travar(arquivo: IO[bytes]) -> None:
        fcntl.flock(arquivo.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _destravar(arquivo: IO[bytes]) -> None:
        fcntl.flock(arquivo.fileno(), fcntl.LOCK_UN)
