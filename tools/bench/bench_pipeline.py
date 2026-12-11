"""Mede o caminho real do job, por etapa e por pagina, sem alterar o projeto.

Os cronometros entram por monkeypatch NESTE processo: as funcoes do redator
sao as mesmas, so embrulhadas. Uso:

    uv run python bench_pipeline.py <pdf> <saida.json> [--exportar] [--perfil <saida.prof>]
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import functools
import json
import sys
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

T: dict[str, float] = defaultdict(float)
N: Counter[str] = Counter()
POR_PAGINA: dict[str, dict[int, float]] = defaultdict(lambda: defaultdict(float))
PAG = {"atual": -1}


def pico_memoria_mb() -> float:
    class PMC(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.wintypes.DWORD),
            ("PageFaultCount", ctypes.wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE
    k32.K32GetProcessMemoryInfo.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.POINTER(PMC),
        ctypes.wintypes.DWORD,
    ]
    k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
    return pmc.PeakWorkingSetSize / 2**20


def cronometrar(nome: str, fn, *, por_pagina: bool = False, pagina_de=None):
    @functools.wraps(fn)
    def embrulho(*a, **k):
        if pagina_de is not None:
            PAG["atual"] = pagina_de(a, k)
        t0 = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            dt = time.perf_counter() - t0
            T[nome] += dt
            N[nome] += 1
            if por_pagina:
                POR_PAGINA[nome][PAG["atual"]] += dt

    return embrulho


def instrumentar() -> None:
    import pymupdf
    import pytesseract
    import pytesseract.pytesseract as ptm
    from PIL import Image

    import redator.ocr.hibrido as hib
    import redator.ocr.scanned as scn
    import redator.ocr.tesseract_engine as te
    import redator.pdf.extract as ext
    import redator.pdf.pipeline as ppl
    import redator.pipeline as pip
    from redator.api import jobs
    from redator.api.storage import Armazenamento
    from redator.detectors import DETECTORES_SO_OCR, TODOS_DETECTORES

    ext._extrair_pagina = cronometrar(
        "1a_extracao_nativa",
        ext._extrair_pagina,
        por_pagina=True,
        pagina_de=lambda a, k: a[1],
    )
    hib._regioes_de_imagem = cronometrar(
        "1b_regioes_de_imagem",
        hib._regioes_de_imagem,
        por_pagina=True,
        pagina_de=lambda a, k: a[0].number,
    )
    orig_pix = pymupdf.Page.get_pixmap

    def pix(self, *a, **k):
        PAG["atual"] = self.number
        t0 = time.perf_counter()
        r = orig_pix(self, *a, **k)
        dt = time.perf_counter() - t0
        T["2a_renderizar_pixmap"] += dt
        N["2a_renderizar_pixmap"] += 1
        POR_PAGINA["2a_renderizar_pixmap"][self.number] += dt
        return r

    pymupdf.Page.get_pixmap = pix
    Image.frombytes = cronometrar(
        "2b_pixmap_para_PIL", Image.frombytes, por_pagina=True
    )
    te._em_branco = cronometrar("2c_teste_em_branco", te._em_branco, por_pagina=True)
    orig_save = Image.Image.save

    def save(self, fp, format=None, **k):
        t0 = time.perf_counter()
        try:
            return orig_save(self, fp, format=format, **k)
        finally:
            dt = time.perf_counter() - t0
            T["2d_png_temp_pytesseract"] += dt
            N["2d_png_temp_pytesseract"] += 1
            POR_PAGINA["2d_png_temp_pytesseract"][PAG["atual"]] += dt

    Image.Image.save = save
    ptm.run_tesseract = cronometrar(
        "2e_tesseract_exe", ptm.run_tesseract, por_pagina=True
    )
    pytesseract.image_to_data = cronometrar(
        "2x_image_to_data_total", pytesseract.image_to_data, por_pagina=True
    )
    te.montar_pagina_de_dados = cronometrar(
        "2f_montar_pagina_de_dados", te.montar_pagina_de_dados, por_pagina=True
    )
    scn.para_pontos = cronometrar("2g_para_pontos", scn.para_pontos, por_pagina=True)
    hib.para_pontos = cronometrar("2g_para_pontos", hib.para_pontos, por_pagina=True)
    hib._corrigir_virgulas = cronometrar(
        "2h_corrigir_virgulas", hib._corrigir_virgulas, por_pagina=True
    )
    hib._juntar = cronometrar("2i_juntar", hib._juntar, por_pagina=True)

    contador = {"i": 0}
    orig_detect_all = ppl.detect_all

    def detect_all(texto, detectores, *, origem_ocr=False):
        PAG["atual"] = contador["i"]
        contador["i"] += 1
        t0 = time.perf_counter()
        r = orig_detect_all(texto, detectores, origem_ocr=origem_ocr)
        dt = time.perf_counter() - t0
        T["3_deteccao_total"] += dt
        N["3_deteccao_total"] += 1
        POR_PAGINA["3_deteccao_total"][PAG["atual"]] += dt
        return r

    ppl.detect_all = detect_all
    pip.normalize = cronometrar("3a_normalize", pip.normalize)
    pip.resolve_entities = cronometrar("3z_resolve_entities", pip.resolve_entities)
    for det in [*TODOS_DETECTORES, *DETECTORES_SO_OCR]:
        det.detect = cronometrar(f"3d_{det.name}", det.detect)

    jobs.extrair = cronometrar("ETAPA_1_2_extrair", jobs.extrair)
    jobs.process_pdf = cronometrar("ETAPA_3_process_pdf", jobs.process_pdf)
    jobs.montar_paginas = cronometrar("ETAPA_4_montar_paginas", jobs.montar_paginas)
    jobs._dimensoes = cronometrar("4a_dimensoes", jobs._dimensoes)
    Armazenamento.escrever_resultado = cronometrar(
        "ETAPA_5_gravar_resultado_json", Armazenamento.escrever_resultado
    )
    Armazenamento.escrever_estado = cronometrar(
        "5b_gravar_estado_json", Armazenamento.escrever_estado
    )


def medir_exportacao(base: Path, job_id: str, rel: dict) -> None:
    import redator.redacao as red
    import redator.verificacao as ver
    from redator.api.app import _entidades_conhecidas, _montar_redacao
    from redator.api.schemas import AcaoDecisao, DecisaoEntidade
    from redator.api.storage import Armazenamento

    arm = Armazenamento(base)
    t0 = time.perf_counter()
    estado = arm.obter(job_id)
    rel["get_pronto_s"] = time.perf_counter() - t0
    paginas = estado.paginas
    caminho = arm.caminho_pdf(job_id)

    red.extrair_documento = cronometrar(
        "X2_redigir_reextracao_entrada", red.extrair_documento
    )
    ver.extrair_documento = cronometrar(
        "X3_verificacao_reextracao_saida", ver.extrair_documento
    )
    red.verificar_redacao = cronometrar("X3_verificacao_total", red.verificar_redacao)

    t0 = time.perf_counter()
    conhecidas = _entidades_conhecidas(caminho, paginas)
    T["X1_reprocessar_original_entidades_conhecidas"] = time.perf_counter() - t0
    decisoes = [
        DecisaoEntidade(entidade_id=e.id, pagina=p.numero, acao=AcaoDecisao.TARJAR)
        for p in paginas
        for e in p.entidades
    ]
    decisoes.append(
        DecisaoEntidade(
            entidade_id="manual-1",
            pagina=0,
            acao=AcaoDecisao.TARJAR,
            bboxes=[(100.0, 700.0, 200.0, 720.0)],
        )
    )
    por_pag, manuais, _ = _montar_redacao(
        decisoes, conhecidas, {p.numero for p in paginas}
    )
    t0 = time.perf_counter()
    relatorio = red.redigir_pdf(
        caminho,
        arm.caminho_redigido(job_id),
        por_pag,
        redacoes_manuais_por_pagina=manuais,
    )
    T["X_redigir_pdf_total"] = time.perf_counter() - t0
    rel["exportacao_aprovada"] = relatorio.verificacao.aprovado
    rel["exportacao_vazamentos_n"] = len(relatorio.verificacao.vazamentos)
    rel["exportacao_vazamentos_paginas"] = sorted(
        {v.pagina for v in relatorio.verificacao.vazamentos if v.pagina is not None}
    )
    rel["exportacao_vazamentos_detalhes"] = sorted(
        Counter(
            v.detalhe.split(" na pagina")[0] for v in relatorio.verificacao.vazamentos
        ).items()
    )
    rel["exportacao_total_s"] = (
        T["X1_reprocessar_original_entidades_conhecidas"] + T["X_redigir_pdf_total"]
    )


def main() -> None:
    import logging

    logging.getLogger().addHandler(logging.NullHandler())
    pdf = Path(sys.argv[1])
    saida = Path(sys.argv[2])
    exportar = "--exportar" in sys.argv
    perfil = (
        sys.argv[sys.argv.index("--perfil") + 1] if "--perfil" in sys.argv else None
    )

    import shutil

    base = saida.parent / f"jobs_{pdf.stem}"
    shutil.rmtree(base, ignore_errors=True)
    from redator.api.config import Config
    from redator.api.storage import Armazenamento

    config = Config(diretorio_base=base)
    job_id = uuid.uuid4().hex
    with pdf.open("rb") as f:
        Armazenamento(base).criar(job_id, f, 3600)

    if perfil is None:
        instrumentar()
    from redator.api.jobs import processar_documento

    t0 = time.perf_counter()
    if perfil:
        import cProfile

        cProfile.runctx(
            "processar_documento(job_id, config)", globals(), locals(), perfil
        )
    else:
        processar_documento(job_id, config)
    total = time.perf_counter() - t0

    arm = Armazenamento(base)
    estado = arm.obter(job_id)
    resultado = base / job_id / "resultado.json"
    rel: dict = {
        "pdf": pdf.name,
        "status": estado.status.value,
        "erro": estado.erro,
        "total_job_s": total,
        "paginas": len(estado.paginas or []),
        "entidades_por_tipo": dict(
            Counter(e.type for p in (estado.paginas or []) for e in p.entidades)
        ),
        "entidades_total": sum(len(p.entidades) for p in (estado.paginas or [])),
        "resultado_json_bytes": resultado.stat().st_size
        if resultado.exists()
        else None,
    }
    if estado.paginas:
        from redator.api.storage import _Resultado

        t0 = time.perf_counter()
        bruto = _Resultado(paginas=estado.paginas).model_dump_json()
        rel["serializar_json_s"] = time.perf_counter() - t0
        t0 = time.perf_counter()
        _Resultado.model_validate_json(bruto)
        rel["desserializar_json_s"] = time.perf_counter() - t0
    rel["pico_memoria_job_mb"] = pico_memoria_mb()
    rel["tempos_s"] = dict(sorted(T.items()))
    rel["chamadas"] = dict(sorted(N.items()))
    rel["por_pagina_s"] = {
        k: {str(p): v for p, v in sorted(d.items())} for k, d in POR_PAGINA.items()
    }
    if exportar and not perfil:
        antes_t, antes_n = dict(T), Counter(N)
        T.clear()
        N.clear()
        medir_exportacao(base, job_id, rel)
        rel["exportacao_tempos_s"] = dict(sorted(T.items()))
        rel["exportacao_chamadas"] = dict(sorted(N.items()))
        T.clear()
        T.update(antes_t)
        N.clear()
        N.update(antes_n)
        rel["pico_memoria_com_exportacao_mb"] = pico_memoria_mb()
    saida.write_text(json.dumps(rel, indent=1, ensure_ascii=False), encoding="utf-8")
    shutil.rmtree(base, ignore_errors=True)
    print(
        json.dumps(
            {k: v for k, v in rel.items() if k not in ("por_pagina_s",)},
            indent=1,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
