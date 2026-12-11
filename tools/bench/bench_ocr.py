"""Experimentos de OCR sobre o PDF digitalizado sintetico. Nao altera o projeto.

O digitalizado foi rasterizado do digital, entao o digital e o GABARITO: as
entidades detectadas no texto nativo da pagina n sao as que o OCR da pagina n
deveria achar.

Compara, contra a linha de base (exatamente o que o redator faz hoje):
- paralelismo com threads (o trabalho pesado e o tesseract.exe, processo a parte);
- imagem em tons de cinza em vez de RGB;
- formato do arquivo temporario (PNG x BMP);
- custo fixo por chamada do tesseract.exe; OMP_THREAD_LIMIT=1;
- 200 x 300 dpi (so informativo: muda o resultado).

Uso: uv run python bench_ocr.py <digitalizado.pdf> <digital.pdf> <saida.json> [paginas]
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf
import pytesseract
from PIL import Image, ImageDraw, ImageFont

from redator.detectors import TODOS_DETECTORES
from redator.ocr.scanned import DPI_PADRAO
from redator.ocr.tesseract_engine import TesseractEngine
from redator.pdf.extract import extract_pdf
from redator.pipeline import detect_all

pdf = Path(sys.argv[1])
gabarito_pdf = Path(sys.argv[2])
saida = Path(sys.argv[3])
limite = int(sys.argv[4]) if len(sys.argv) > 4 else 20
motor = TesseractEngine()
doc = pymupdf.open(str(pdf))
paginas = list(range(min(limite, doc.page_count)))
R: dict = {"paginas": len(paginas)}
D = list(TODOS_DETECTORES)


def chave(e):
    return (e.type.name, re.sub(r"\W", "", e.text).lower())


nativo = extract_pdf(gabarito_pdf)
gab = {
    n: Counter(chave(e) for e in detect_all(nativo.pages[n].text, D)) for n in paginas
}
R["gabarito_entidades"] = sum(sum(c.values()) for c in gab.values())


def recall(resultados) -> dict:
    por_tipo_total: Counter[str] = Counter()
    por_tipo_achado: Counter[str] = Counter()
    extras: Counter[str] = Counter()
    for n in paginas:
        achou = Counter(
            chave(e) for e in detect_all(resultados[n].text, D, origem_ocr=True)
        )
        for k, q in gab[n].items():
            por_tipo_total[k[0]] += q
            por_tipo_achado[k[0]] += min(q, achou.get(k, 0))
        for k, q in achou.items():
            extras[k[0]] += max(0, q - gab[n].get(k, 0))
    return {
        "recall_por_tipo": {
            t: f"{por_tipo_achado[t]}/{por_tipo_total[t]}"
            for t in sorted(por_tipo_total)
        },
        "recall_total": round(
            sum(por_tipo_achado.values()) / max(1, sum(por_tipo_total.values())), 4
        ),
        "deteccoes_sem_correspondencia_no_gabarito": dict(extras),
    }


def render(n: int, dpi: int = DPI_PADRAO, cinza: bool = False) -> Image.Image:
    pix = doc[n].get_pixmap(
        dpi=dpi, colorspace=pymupdf.csGRAY if cinza else pymupdf.csRGB, alpha=False
    )
    return Image.frombytes(
        "L" if cinza else "RGB", (pix.width, pix.height), pix.samples
    )


def assinatura(pe):
    return (
        pe.text,
        [c.bbox for c in pe.char_boxes],
        [(w.start, w.end) for w in pe.low_confidence_words],
    )


# 1. linha de base serial (o que o redator faz hoje)
t0 = time.perf_counter()
base = {n: motor.extract_text(render(n)) for n in paginas}
R["serial_s"] = time.perf_counter() - t0
R["serial_por_pagina_s"] = R["serial_s"] / len(paginas)
R["base_300dpi_rgb"] = recall(base)

# 2. threads: render em serie na thread principal (PyMuPDF nao e thread-safe), OCR em paralelo
for k in (2, 3, 4):
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=k) as ex:
        futuros = {n: ex.submit(motor.extract_text, render(n)) for n in paginas}
        res = {n: f.result() for n, f in futuros.items()}
    R[f"threads_{k}_s"] = time.perf_counter() - t0
    R[f"threads_{k}_aceleracao"] = round(R["serial_s"] / R[f"threads_{k}_s"], 2)
    R[f"threads_{k}_saida_identica"] = all(
        assinatura(res[n]) == assinatura(base[n]) for n in paginas
    )

# 3. tons de cinza (o digitalizado e cinza: o pixmap ja nasce L)
t0 = time.perf_counter()
cinza = {n: motor.extract_text(render(n, cinza=True)) for n in paginas}
R["cinza_s"] = time.perf_counter() - t0
R["cinza_saida_identica_paginas"] = (
    f"{sum(assinatura(cinza[n]) == assinatura(base[n]) for n in paginas)}/{len(paginas)}"
)
R["cinza"] = recall(cinza)

# 4. formato do temporario: BMP (sem compressao) x PNG; pixels identicos
amostra = paginas[:8]
for fmt in ("PNG", "BMP"):
    t_save = 0.0
    t_total = 0.0
    iguais = 0
    for n in amostra:
        img = render(n)
        a = time.perf_counter()
        buf = io.BytesIO()
        img.save(buf, format=fmt)
        t_save += time.perf_counter() - a
        if fmt != "PNG":
            img.format = fmt
        a = time.perf_counter()
        r = motor.extract_text(img)
        t_total += time.perf_counter() - a
        iguais += assinatura(r) == assinatura(base[n])
    R[f"formato_{fmt}_gravar_por_pagina_s"] = round(t_save / len(amostra), 3)
    R[f"formato_{fmt}_ocr_por_pagina_s"] = round(t_total / len(amostra), 3)
    R[f"formato_{fmt}_saida_identica"] = f"{iguais}/{len(amostra)}"

# 5. custo fixo do tesseract.exe (carregar o modelo por): imagem minima
mini = Image.new("RGB", (300, 80), "white")
ImageDraw.Draw(mini).text(
    (10, 10),
    "Teste 123",
    fill="black",
    font=ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 40),
)
vezes = []
for _ in range(5):
    a = time.perf_counter()
    pytesseract.image_to_data(mini, lang="por", config="--psm 3")
    vezes.append(time.perf_counter() - a)
R["tesseract_custo_fixo_por_chamada_s"] = round(sorted(vezes)[2], 3)

# 6. OMP_THREAD_LIMIT=1: se o tesseract usa OpenMP, uma pagina fica mais lenta com 1 thread
amostra3 = paginas[:3]
imgs = {n: render(n) for n in amostra3}
for rotulo, valor in (("padrao", None), ("omp1", "1")):
    if valor is None:
        os.environ.pop("OMP_THREAD_LIMIT", None)
    else:
        os.environ["OMP_THREAD_LIMIT"] = valor
    a = time.perf_counter()
    for n in amostra3:
        motor.extract_text(imgs[n])
    R[f"omp_{rotulo}_por_pagina_s"] = round(
        (time.perf_counter() - a) / len(amostra3), 3
    )
os.environ.pop("OMP_THREAD_LIMIT", None)

# 7. 200 dpi (informativo; muda texto e caixas)
t0 = time.perf_counter()
d200 = {n: motor.extract_text(render(n, dpi=200)) for n in paginas}
R["dpi200_por_pagina_s"] = round((time.perf_counter() - t0) / len(paginas), 3)
R["dpi200"] = recall(d200)

saida.write_text(json.dumps(R, indent=1), encoding="utf-8")
print(json.dumps(R, indent=1))
