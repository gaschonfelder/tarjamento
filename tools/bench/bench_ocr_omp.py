"""Threads x OMP_THREAD_LIMIT=1, e amostra dos e-mails perdidos no OCR. Nao altera o projeto.

Uso: uv run python bench_ocr_omp.py <digitalizado.pdf> <digital.pdf> <saida.json> [paginas]
"""

from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf
from PIL import Image

from redator.detectors import TODOS_DETECTORES
from redator.ocr.tesseract_engine import TesseractEngine
from redator.pdf.extract import extract_pdf
from redator.pipeline import detect_all

pdf = Path(sys.argv[1])
gab_pdf = Path(sys.argv[2])
saida = Path(sys.argv[3])
limite = int(sys.argv[4]) if len(sys.argv) > 4 else 12
motor = TesseractEngine()
doc = pymupdf.open(str(pdf))
paginas = list(range(min(limite, doc.page_count)))
imgs = {}
for n in paginas:
    pix = doc[n].get_pixmap(dpi=300, colorspace=pymupdf.csRGB, alpha=False)
    imgs[n] = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
R: dict = {"paginas": len(paginas), "cpus": os.cpu_count()}


def assinatura(pe):
    return (
        pe.text,
        [c.bbox for c in pe.char_boxes],
        [(w.start, w.end) for w in pe.low_confidence_words],
    )


def rodar(k: int):
    t0 = time.perf_counter()
    if k == 1:
        res = {n: motor.extract_text(imgs[n]) for n in paginas}
    else:
        with ThreadPoolExecutor(max_workers=k) as ex:
            fut = {n: ex.submit(motor.extract_text, imgs[n]) for n in paginas}
            res = {n: f.result() for n, f in fut.items()}
    return time.perf_counter() - t0, res


os.environ.pop("OMP_THREAD_LIMIT", None)
t_ref, ref = rodar(1)
R["padrao_serial_por_pagina_s"] = round(t_ref / len(paginas), 3)
os.environ["OMP_THREAD_LIMIT"] = "1"
for k in (1, 2, 3, 4):
    t, res = rodar(k)
    R[f"omp1_threads_{k}_por_pagina_s"] = round(t / len(paginas), 3)
    R[f"omp1_threads_{k}_aceleracao_vs_padrao_serial"] = round(t_ref / t, 2)
    R[f"omp1_threads_{k}_saida_identica_ao_padrao"] = (
        f"{sum(assinatura(res[n]) == assinatura(ref[n]) for n in paginas)}/{len(paginas)}"
    )
os.environ.pop("OMP_THREAD_LIMIT", None)
t, res = rodar(2)
R["padrao_threads_2_por_pagina_s"] = round(t / len(paginas), 3)

# e-mails do gabarito que o OCR nao devolveu como EMAIL: como o OCR leu (dado sintetico)
nativo = extract_pdf(gab_pdf)
D = list(TODOS_DETECTORES)
perdidos = []
for n in paginas:
    esperados = [
        e.text for e in detect_all(nativo.pages[n].text, D) if e.type.name == "EMAIL"
    ]
    achados = {
        e.text
        for e in detect_all(ref[n].text, D, origem_ocr=True)
        if e.type.name == "EMAIL"
    }
    for em in esperados:
        if em not in achados:
            usuario = em.split("@")[0][:6]
            i = ref[n].text.find(usuario)
            perdidos.append(
                {
                    "pagina": n + 1,
                    "esperado": em,
                    "ocr_leu": ref[n].text[max(0, i - 5) : i + len(em) + 10]
                    if i >= 0
                    else None,
                }
            )
R["emails_perdidos_amostra"] = perdidos
saida.write_text(json.dumps(R, indent=1, ensure_ascii=False), encoding="utf-8")
print(json.dumps(R, indent=1, ensure_ascii=False))
