"""Timeout do job: o filho é encerrado como o executor faz; tesseract.exe e temporários ficam?

Script da auditoria (A04), copiado para cá na Fase 18. Um processo filho por
spawn faz OCR de um PDF digitalizado; no meio, o pai o encerra como o
executor faria e confere: ``tesseract.exe`` vivo? ``tess_*`` novos no
``%TEMP%`` do sistema? ``tess_*`` na pasta temporária do "job"?

O encerramento e a pasta temporária seguem o código medido: com
``redator.api.arvore`` (Fase 18), a árvore inteira cai pelo Job Object e o
filho usa a pasta do job (``jobs._temporarios_em``); sem ele, como o
executor antigo, só ``terminate`` e o ``%TEMP%`` do sistema.

Só o PDF sintético de ``gerar_fixtures.py``. Imprime só contagens.

Uso::

    .venv\\Scripts\\python.exe tools\\bench\\orfao.py <pdf_digitalizado> [--codigo <src>]
"""

from __future__ import annotations

import argparse
import contextlib
import glob
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _tesseracts_vivos() -> int:
    saida = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq tesseract.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return sum(1 for linha in saida.splitlines() if "tesseract" in linha.lower())


def alvo(pdf: str, codigo: str | None, pasta_job: str) -> None:
    if codigo:
        sys.path.insert(0, codigo)
    from redator.api import jobs
    from redator.ocr.scanned import extract_pdf_scanned

    temporarios = getattr(jobs, "_temporarios_em", None)
    if temporarios is None:
        extract_pdf_scanned(pdf)
        return
    with temporarios(Path(pasta_job) / "tmp"):
        extract_pdf_scanned(pdf)


def main() -> None:
    argumentos = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    argumentos.add_argument("pdf", type=Path)
    argumentos.add_argument("--codigo", type=Path, default=None)
    opcoes = argumentos.parse_args()
    codigo = str(opcoes.codigo.resolve()) if opcoes.codigo else None
    if codigo:
        sys.path.insert(0, codigo)
    try:
        from redator.api.arvore import ArvoreDeProcessos
        from redator.api.executor import _encerrar_a_forca
    except ImportError:
        # Código antigo, sem o módulo: o encerramento é só ``terminate``.
        ArvoreDeProcessos = None

    tmp = tempfile.gettempdir()
    antes = set(glob.glob(os.path.join(tmp, "tess_*")))
    vivos_antes = _tesseracts_vivos()
    pasta_job = Path(tempfile.mkdtemp(prefix="redator_orfao_job_"))
    try:
        ctx = multiprocessing.get_context("spawn")
        p = ctx.Process(
            target=alvo, args=(str(opcoes.pdf), codigo, str(pasta_job)), daemon=True
        )
        p.start()
        arvore = ArvoreDeProcessos.do_processo(p.pid) if ArvoreDeProcessos else None
        time.sleep(8)  # dentro do OCR da 1a ou 2a página
        durante = set(glob.glob(os.path.join(tmp, "tess_*"))) - antes
        if arvore is not None:
            _encerrar_a_forca(p, arvore)
        else:
            p.terminate()
            p.join(5)
        time.sleep(1)
        depois = set(glob.glob(os.path.join(tmp, "tess_*"))) - antes
        print(
            {
                "encerramento": "arvore" if arvore is not None else "terminate",
                "filho_encerrado": not p.is_alive(),
                "exitcode": p.exitcode,
                "tess_no_temp_do_sistema_durante": len(durante),
                "tess_na_pasta_do_job_1s_depois": sum(
                    1 for _ in pasta_job.rglob("tess_*")
                ),
                "tesseract_exe_vivos_apos_encerrar": max(
                    0, _tesseracts_vivos() - vivos_antes
                ),
                "tess_no_temp_do_sistema_apos_encerrar": len(depois),
            }
        )
        if arvore is not None:
            arvore.fechar()
        time.sleep(15)
        finais = set(glob.glob(os.path.join(tmp, "tess_*"))) - antes
        print({"tess_no_temp_do_sistema_15s_depois": len(finais)})
    finally:
        # Limpeza do próprio experimento (dado sintético).
        for arquivo in set(glob.glob(os.path.join(tmp, "tess_*"))) - antes:
            with contextlib.suppress(OSError):
                os.remove(arquivo)
        shutil.rmtree(pasta_job, ignore_errors=True)


if __name__ == "__main__":
    main()
