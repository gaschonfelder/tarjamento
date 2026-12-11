"""Fase 1: mede um job inteiro e grava a ASSINATURA da saída, para provar equivalência.

Roda ``processar_documento`` neste processo, como o processo filho do
servidor faz, e grava num JSON:

- tempo do job, segundos por página e quanto disso foi extração;
- pico de memória: este processo sozinho e a árvore inteira (este processo
  mais os ``tesseract.exe`` filhos, amostrados a cada 0,1 s);
- as gravações de progresso no ``estado.json`` (valores e intervalos);
- a assinatura da saída: por página, o hash de ``text``, de ``char_boxes`` e
  de ``low_confidence_words``; e o hash da lista de entidades da página
  (tipo, start, end, texto, demais campos e as bboxes de
  ``bboxes_for_entity``).

O JSON NÃO contém texto do documento: só hashes, contagens e tempos. Serve
para PDF sintético e para PDF real, desde que rodado localmente.

Uso (na raiz do repositório):

    uv run python tools/bench/fase1_job.py <pdf> <saida.json> [--workers N] [--codigo DIR]

``--workers N``  fixa o número de OCRs simultâneos (só no código novo).
                 Sem ele, vale o padrão da ``Config``.
``--codigo DIR`` importa ``redator`` de ``DIR`` em vez de ``src/`` — por
                 exemplo uma cópia congelada do código anterior à Fase 1,
                 para gerar a referência.

Comparar duas saídas: ``tools/bench/fase1_comparar.py``.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import dataclasses
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from itertools import pairwise
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# memória da árvore de processos (Windows, só ctypes)
# --------------------------------------------------------------------------- #

_TH32CS_SNAPPROCESS = 0x2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_VM_READ = 0x0010


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_k32 = (
    ctypes.WinDLL("kernel32", use_last_error=True) if sys.platform == "win32" else None
)
if _k32 is not None:
    _k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    _k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    _k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    _k32.OpenProcess.restype = wt.HANDLE
    _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.K32GetProcessMemoryInfo.argtypes = [
        wt.HANDLE,
        ctypes.POINTER(_MemoryCounters),
        wt.DWORD,
    ]


def _processos() -> list[tuple[int, int, str]]:
    """``(pid, pid_do_pai, executável)`` de todo processo da máquina."""
    assert _k32 is not None
    instantaneo = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    entrada = _ProcessEntry32W()
    entrada.dwSize = ctypes.sizeof(_ProcessEntry32W)
    lista: list[tuple[int, int, str]] = []
    try:
        ok = _k32.Process32FirstW(instantaneo, ctypes.byref(entrada))
        while ok:
            lista.append(
                (entrada.th32ProcessID, entrada.th32ParentProcessID, entrada.szExeFile)
            )
            ok = _k32.Process32NextW(instantaneo, ctypes.byref(entrada))
    finally:
        _k32.CloseHandle(instantaneo)
    return lista


def _memoria(pid: int) -> tuple[int, int]:
    """``(working set, pico do working set)`` de ``pid``, em bytes."""
    assert _k32 is not None
    handle = _k32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_VM_READ, False, pid
    )
    if not handle:
        return 0, 0
    try:
        contadores = _MemoryCounters()
        contadores.cb = ctypes.sizeof(_MemoryCounters)
        if not _k32.K32GetProcessMemoryInfo(
            handle, ctypes.byref(contadores), contadores.cb
        ):
            return 0, 0
        return contadores.WorkingSetSize, contadores.PeakWorkingSetSize
    finally:
        _k32.CloseHandle(handle)


class AmostradorDeMemoria(threading.Thread):
    """Soma o working set deste processo e de todos os descendentes."""

    def __init__(self, intervalo: float = 0.1) -> None:
        super().__init__(daemon=True)
        self.intervalo = intervalo
        self.pico_arvore = 0
        self.pico_tesseracts = 0
        self.max_tesseracts_simultaneos = 0
        self.amostras = 0
        self._parar = threading.Event()

    def run(self) -> None:
        eu = os.getpid()
        while not self._parar.is_set():
            filhos: dict[int, list[tuple[int, str]]] = {}
            for pid, pai, exe in _processos():
                filhos.setdefault(pai, []).append((pid, exe))
            arvore: list[tuple[int, str]] = []
            fila = [eu]
            while fila:
                atual = fila.pop()
                for pid, exe in filhos.get(atual, []):
                    if pid != atual:
                        arvore.append((pid, exe))
                        fila.append(pid)
            total = _memoria(eu)[0]
            tesseracts = 0
            n_tess = 0
            for pid, exe in arvore:
                ws = _memoria(pid)[0]
                total += ws
                if exe.lower().startswith("tesseract"):
                    tesseracts += ws
                    n_tess += 1
            self.pico_arvore = max(self.pico_arvore, total)
            self.pico_tesseracts = max(self.pico_tesseracts, tesseracts)
            self.max_tesseracts_simultaneos = max(
                self.max_tesseracts_simultaneos, n_tess
            )
            self.amostras += 1
            self._parar.wait(self.intervalo)

    def parar(self) -> None:
        self._parar.set()
        self.join()


# --------------------------------------------------------------------------- #
# assinatura da saída — só hashes
# --------------------------------------------------------------------------- #


def _hash(valor: Any) -> str:
    # json usa repr() para float: a ida e volta é exata, sem arredondamento.
    bruto = json.dumps(valor, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(bruto.encode("utf-8")).hexdigest()


def assinatura(documento: Any, entidades: dict[int, list[Any]]) -> dict[str, Any]:
    from redator.pdf import bboxes_for_entity

    paginas: list[dict[str, Any]] = []
    for pagina in documento.pages:
        lista = entidades.get(pagina.page, [])
        paginas.append(
            {
                "pagina": pagina.page,
                "texto": _hash(pagina.text),
                "char_boxes": _hash(
                    [dataclasses.astuple(c) for c in pagina.char_boxes]
                ),
                "low_confidence_words": _hash(
                    [dataclasses.astuple(p) for p in pagina.low_confidence_words]
                ),
                "origem_ocr": bool(pagina.origem_ocr),
                "entidades": _hash(
                    [
                        [
                            e.type.name,
                            e.start,
                            e.end,
                            e.text,
                            e.confidence,
                            e.detector,
                            e.validated,
                            e.context,
                            e.requires_review,
                            [list(b) for b in bboxes_for_entity(pagina, e)],
                        ]
                        for e in lista
                    ]
                ),
                "n_caracteres": len(pagina.text),
                "n_char_boxes": len(pagina.char_boxes),
                "n_low_confidence_words": len(pagina.low_confidence_words),
                "n_entidades": len(lista),
            }
        )
    return {
        "total": _hash([[p[k] for k in sorted(p)] for p in paginas]),
        "paginas": paginas,
    }


# --------------------------------------------------------------------------- #


def main() -> None:
    argumentos = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    argumentos.add_argument("pdf", type=Path)
    argumentos.add_argument("saida", type=Path)
    argumentos.add_argument("--workers", type=int, default=None)
    argumentos.add_argument("--codigo", type=Path, default=None)
    opcoes = argumentos.parse_args()

    if opcoes.codigo is not None:
        sys.path.insert(0, str(opcoes.codigo.resolve()))
    logging.getLogger().addHandler(logging.NullHandler())

    import redator
    from redator.api import jobs
    from redator.api.config import Config
    from redator.api.storage import Armazenamento

    omp_inicial = os.environ.get("OMP_THREAD_LIMIT")
    campos = {campo.name for campo in dataclasses.fields(Config)}
    base = Path(tempfile.mkdtemp(prefix="redator_fase1_"))
    try:
        extras: dict[str, Any] = {}
        if opcoes.workers is not None:
            if "ocr_paralelo" not in campos:
                raise SystemExit(
                    "--workers so existe no codigo novo (Config.ocr_paralelo)"
                )
            extras["ocr_paralelo"] = opcoes.workers
        config = Config(diretorio_base=base, **extras)
        efetivo = getattr(config, "ocr_paralelo_efetivo", None)

        capturado: dict[str, Any] = {}
        tempos: dict[str, float] = {}
        extrair_original = jobs.extrair
        process_pdf_original = jobs.process_pdf

        def extrair(*a: Any, **k: Any) -> Any:
            inicio = time.perf_counter()
            capturado["documento"] = extrair_original(*a, **k)
            tempos["extrair_s"] = time.perf_counter() - inicio
            return capturado["documento"]

        def process_pdf(*a: Any, **k: Any) -> Any:
            capturado["entidades"] = process_pdf_original(*a, **k)
            return capturado["entidades"]

        jobs.extrair = extrair  # type: ignore[assignment]
        jobs.process_pdf = process_pdf  # type: ignore[assignment]

        gravacoes: list[tuple[float, str, float | None]] = []
        escrever_original = Armazenamento.escrever_estado

        def escrever_estado(self: Armazenamento, estado: Any) -> None:
            gravacoes.append(
                (time.perf_counter(), estado.status.value, estado.progresso)
            )
            escrever_original(self, estado)

        Armazenamento.escrever_estado = escrever_estado  # type: ignore[method-assign]

        armazenamento = Armazenamento(base)
        job_id = uuid.uuid4().hex
        with opcoes.pdf.open("rb") as arquivo:
            armazenamento.criar(job_id, arquivo, 24 * 3600)

        amostrador = AmostradorDeMemoria()
        amostrador.start()
        inicio = time.perf_counter()
        jobs.processar_documento(job_id, config)
        total = time.perf_counter() - inicio
        amostrador.parar()

        estado = armazenamento.ler_estado(job_id)
        assert estado is not None
        documento = capturado.get("documento")
        paginas = len(documento.pages) if documento is not None else 0
        progresso = [
            (round(t - inicio, 3), status, valor) for t, status, valor in gravacoes
        ]
        intervalos = [
            b[0] - a[0] for a, b in pairwise(progresso) if a[1] == b[1] == "processando"
        ]
        valores = [v for _, _, v in progresso if v is not None]
        relatorio: dict[str, Any] = {
            "pdf": opcoes.pdf.name,
            "pdf_sha256": hashlib.sha256(opcoes.pdf.read_bytes()).hexdigest(),
            "codigo": str(Path(redator.__file__).parent),
            "cpus": os.cpu_count(),
            "workers_pedido": opcoes.workers,
            "workers_efetivo": efetivo
            if efetivo is not None
            else "serial (codigo antigo)",
            "omp_thread_limit_inicial": omp_inicial,
            "omp_thread_limit_final": os.environ.get("OMP_THREAD_LIMIT"),
            "status": estado.status.value,
            "erro_tipo": (estado.erro or "").split(":", 1)[0] or None,
            "paginas": paginas,
            "tempo_job_s": round(total, 3),
            "s_por_pagina": round(total / paginas, 3) if paginas else None,
            "tempo_extrair_s": round(tempos.get("extrair_s", 0.0), 3),
            "memoria_mb": {
                "pico_arvore": round(amostrador.pico_arvore / 2**20, 1),
                "pico_tesseracts_somados": round(amostrador.pico_tesseracts / 2**20, 1),
                "pico_este_processo": round(_memoria(os.getpid())[1] / 2**20, 1),
                "max_tesseracts_simultaneos": amostrador.max_tesseracts_simultaneos,
                "amostras": amostrador.amostras,
            },
            "progresso": {
                "gravacoes": len(progresso),
                "valores_processando": [
                    v for _, s, v in progresso if s == "processando"
                ],
                "monotonico": all(a <= b for a, b in pairwise(valores)),
                "menor_intervalo_s": round(min(intervalos), 3) if intervalos else None,
                "ultimo": progresso[-1] if progresso else None,
            },
        }
        if documento is not None and "entidades" in capturado:
            entidades = capturado["entidades"]
            relatorio["entidades_total"] = sum(len(v) for v in entidades.values())
            relatorio["entidades_por_tipo"] = dict(
                sorted(
                    Counter(e.type.name for v in entidades.values() for e in v).items()
                )
            )
            relatorio["assinatura"] = assinatura(documento, entidades)
        opcoes.saida.parent.mkdir(parents=True, exist_ok=True)
        opcoes.saida.write_text(
            json.dumps(relatorio, indent=1, ensure_ascii=False), encoding="utf-8"
        )
        resumo = {k: v for k, v in relatorio.items() if k != "assinatura"}
        resumo["progresso"] = {
            k: v
            for k, v in relatorio["progresso"].items()
            if k != "valores_processando"
        }
        print(json.dumps(resumo, indent=1, ensure_ascii=False))
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    main()
