"""Fase 2 (A04): o job morto por tempo limite deixa tesseract ou temporários?

Derivado de ``orfao.py`` da auditoria, mas pelo caminho de produção: um job
de verdade (``processar_documento``) num filho do ``ProcessadorEmProcessos``,
com ``timeout_job_segundos`` curto para a despachante encerrá-lo à força
(``_encerrar_a_forca``) no meio do OCR. Depois confere:

- ``tesseract.exe`` que surgiu durante o teste e continua vivo;
- arquivos ``tess_*`` novos no ``%TEMP%`` do sistema (fora do job);
- arquivos ``tess_*`` dentro do diretório do job, que somem com ele.

Só o PDF sintético de ``gerar_fixtures.py``. Imprime só contagens.

Uso (na raiz do repositório)::

    uv run python tools/bench/fase2_orfao.py <pdf_digitalizado> [--codigo DIR]
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import glob
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

#: Tempo limite do job: passa da subida do filho e cai no meio do OCR.
_LIMITE_SEGUNDOS = 10


def _tesseracts() -> set[int]:
    saida = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq tesseract.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return {
        int(linha[1])
        for linha in csv.reader(io.StringIO(saida))
        if len(linha) > 1 and linha[0].lower() == "tesseract.exe"
    }


def _tess_no_temp(pasta: str) -> set[str]:
    return set(glob.glob(os.path.join(pasta, "tess_*")))


def main() -> None:
    argumentos = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    argumentos.add_argument("pdf", type=Path)
    argumentos.add_argument("--codigo", type=Path, default=None)
    opcoes = argumentos.parse_args()
    if opcoes.codigo is not None:
        sys.path.insert(0, str(opcoes.codigo.resolve()))

    import redator
    from redator.api.config import Config
    from redator.api.executor import ProcessadorEmProcessos
    from redator.api.schemas import JobStatus
    from redator.api.storage import Armazenamento

    temp_sistema = tempfile.gettempdir()
    tess_antes = _tess_no_temp(temp_sistema)
    tesseracts_antes = _tesseracts()
    base = Path(tempfile.mkdtemp(prefix="redator_fase2_orfao_"))
    resultado: dict[str, object] = {"codigo": str(Path(redator.__file__).parent)}
    try:
        config = Config(
            diretorio_base=base, maximo_jobs=1, timeout_job_segundos=_LIMITE_SEGUNDOS
        )
        armazenamento = Armazenamento(base)
        job_id = uuid.uuid4().hex
        with opcoes.pdf.open("rb") as arquivo:
            armazenamento.criar(job_id, arquivo, 3600)
        processador = ProcessadorEmProcessos(config)
        processador.iniciar()
        vistos: set[int] = set()
        processador.submeter(job_id)
        inicio = time.monotonic()
        while time.monotonic() - inicio < _LIMITE_SEGUNDOS + 30:
            vistos |= _tesseracts() - tesseracts_antes
            estado = armazenamento.ler_estado(job_id)
            if estado is not None and estado.status is JobStatus.ERRO:
                break
            time.sleep(0.2)
        estado = armazenamento.ler_estado(job_id)
        diretorio_job = base / job_id
        resultado["job"] = estado.status.value if estado else None
        resultado["erro_e_tempo_limite"] = bool(
            estado and "tempo limite" in (estado.erro or "")
        )
        resultado["tesseracts_vistos_durante_o_job"] = len(vistos)

        def medir(rotulo: str) -> None:
            resultado[f"tesseract_vivos_{rotulo}"] = len(
                (_tesseracts() - tesseracts_antes) & vistos
            )
            resultado[f"tess_no_temp_do_sistema_{rotulo}"] = len(
                _tess_no_temp(temp_sistema) - tess_antes
            )
            resultado[f"tess_no_diretorio_do_job_{rotulo}"] = sum(
                1 for _ in diretorio_job.rglob("tess_*")
            )

        time.sleep(1)
        medir("1s_depois")
        time.sleep(15)
        medir("16s_depois")
        processador.encerrar()
        armazenamento.remover(job_id)
        resultado["diretorio_do_job_apagado"] = not diretorio_job.exists()
    finally:
        # Limpeza do próprio experimento (dado sintético).
        for pid in _tesseracts() - tesseracts_antes:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False
            )
        for arquivo in _tess_no_temp(temp_sistema) - tess_antes:
            with contextlib.suppress(OSError):
                os.remove(arquivo)
        shutil.rmtree(base, ignore_errors=True)
    print(json.dumps(resultado, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
