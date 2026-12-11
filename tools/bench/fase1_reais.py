"""Equivalência da Fase 17 em PDFs REAIS, sem mostrar nada do conteúdo.

Para cada PDF indicado, extrai e detecta mais de uma vez, neste computador:

1. com uma cópia fiel do laço de OCR ANTERIOR à Fase 17 (abaixo, em
   ``extrair_como_antes``): uma página por vez, com o OpenMP do tesseract
   como estava no ambiente antes (sem ``OMP_THREAD_LIMIT=1``). O motor é o
   ``TesseractEngine`` atual, que só ganhou o tempo limite por página: uma
   página que passe de ``REDATOR_OCR_TIMEOUT`` falha aqui também;
2. com o código atual (``extrair_documento``), uma vez para cada ``N`` de
   ``--workers`` — por padrão, só o ``N`` padrão da configuração.

E compara, por página, os hashes de ``text``, ``char_boxes`` e
``low_confidence_words`` e a lista final de entidades (tipo, start, end,
texto, bboxes e demais campos), como ``fase1_job.py`` faz com os sintéticos.

O que é impresso: só contagens, tempos e "BATEU"/"NAO BATEU". Os documentos
são numerados na ordem em que foram passados — nem o nome do arquivo sai,
porque nome de arquivo também pode ter dado pessoal. Nada é gravado em
disco e o PDF não é copiado para lugar nenhum. (O ``pytesseract`` grava a
imagem de cada página no ``%TEMP%`` enquanto a lê e apaga em seguida, como
no uso normal — ver o achado A04 da auditoria.)

Uso (na raiz do repositório):

    uv run python tools/bench/fase1_reais.py <pdf> [<pdf> ...] [--workers 1,2]

Código de saída 0 se todos bateram; 1 se algum divergiu ou falhou.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

import pymupdf
from fase1_job import assinatura
from PIL import Image

from redator.api.config import Config
from redator.detectors import TODOS_DETECTORES
from redator.ocr import TesseractEngine, extrair_documento
from redator.ocr.base import OcrEngine
from redator.ocr.hibrido import _corrigir_virgulas, _juntar, _regioes_de_imagem
from redator.ocr.scanned import DPI_PADRAO, para_pontos
from redator.pdf import DocumentExtraction, PageExtraction, extract_pdf
from redator.pdf.pipeline import process_pdf

CAMPOS = ("texto", "char_boxes", "low_confidence_words", "origem_ocr", "entidades")

# --------------------------------------------------------------------------- #
# o laço de OCR como era antes da Fase 17 (cópia fiel, serial)
# --------------------------------------------------------------------------- #


def _antigo_scanned(caminho: Path, motor: OcrEngine) -> DocumentExtraction:
    documento = pymupdf.open(str(caminho))
    try:
        paginas: list[PageExtraction] = []
        for numero in range(documento.page_count):
            pagina_pdf = documento[numero]
            pixmap = pagina_pdf.get_pixmap(
                dpi=DPI_PADRAO, colorspace=pymupdf.csRGB, alpha=False
            )
            imagem = Image.frombytes(
                "RGB", (pixmap.width, pixmap.height), pixmap.samples
            )
            bruta = motor.extract_text(imagem)
            escala_x = pagina_pdf.rect.width / pixmap.width
            escala_y = pagina_pdf.rect.height / pixmap.height
            matriz = pymupdf.Matrix(escala_x, escala_y) * pagina_pdf.derotation_matrix
            paginas.append(para_pontos(bruta, numero, matriz))
    finally:
        documento.close()
    return DocumentExtraction(pages=paginas)


def _antigo_ocr_da_regiao(
    pagina: pymupdf.Page, numero: int, regiao: pymupdf.Rect, motor: OcrEngine
) -> PageExtraction:
    pixmap = pagina.get_pixmap(
        dpi=DPI_PADRAO, clip=regiao, colorspace=pymupdf.csRGB, alpha=False
    )
    imagem = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    bruta = _corrigir_virgulas(motor.extract_text(imagem))
    ponto = 72.0 / DPI_PADRAO
    matriz = pymupdf.Matrix(ponto, 0, 0, ponto, pixmap.x * ponto, pixmap.y * ponto)
    return para_pontos(bruta, numero, matriz * pagina.derotation_matrix)


def _antigo_hibrido(
    caminho: Path, motor: OcrEngine, nativo: DocumentExtraction
) -> DocumentExtraction:
    documento = pymupdf.open(str(caminho))
    try:
        paginas: list[PageExtraction] = []
        for pagina in nativo.pages:
            pagina_pdf = documento[pagina.page]
            for regiao in _regioes_de_imagem(pagina_pdf):
                pagina = _juntar(
                    pagina,
                    _antigo_ocr_da_regiao(pagina_pdf, pagina.page, regiao, motor),
                )
            paginas.append(pagina)
    finally:
        documento.close()
    return DocumentExtraction(pages=paginas)


def extrair_como_antes(caminho: Path, omp_original: str | None) -> DocumentExtraction:
    motor = TesseractEngine()
    # O motor novo põe OMP_THREAD_LIMIT=1 se ninguém tiver posto. Antes da
    # Fase 17 isso não existia: volta o ambiente como estava. O pytesseract
    # lê ``os.environ`` a cada chamada.
    _restaurar_omp(omp_original)
    nativo = extract_pdf(caminho)
    if any(pagina.text.strip() for pagina in nativo.pages):
        return _antigo_hibrido(caminho, motor, nativo)
    return _antigo_scanned(caminho, motor)


def _restaurar_omp(valor: str | None) -> None:
    if valor is None:
        os.environ.pop("OMP_THREAD_LIMIT", None)
    else:
        os.environ["OMP_THREAD_LIMIT"] = valor


# --------------------------------------------------------------------------- #


def _assinar(caminho: Path, documento: DocumentExtraction) -> dict[str, Any]:
    entidades = process_pdf(
        caminho, list(TODOS_DETECTORES), extrator=lambda _: documento
    )
    return assinatura(documento, entidades)


def _comparar(antes: dict[str, Any], depois: dict[str, Any]) -> tuple[bool, str]:
    paginas_antes, paginas_depois = antes["paginas"], depois["paginas"]
    if len(paginas_antes) != len(paginas_depois):
        return False, f"paginas {len(paginas_depois)} x {len(paginas_antes)}"
    partes = []
    for campo in CAMPOS:
        iguais = sum(
            a[campo] == d[campo]
            for a, d in zip(paginas_antes, paginas_depois, strict=True)
        )
        partes.append(f"{campo} {iguais}/{len(paginas_antes)}")
    entidades_antes = sum(p["n_entidades"] for p in paginas_antes)
    entidades_depois = sum(p["n_entidades"] for p in paginas_depois)
    partes.append(f"entidades {entidades_depois} x {entidades_antes}")
    return antes["total"] == depois["total"], " | ".join(partes)


def main() -> None:
    argumentos = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    argumentos.add_argument("pdfs", nargs="+", type=Path)
    argumentos.add_argument(
        "--workers",
        default=None,
        help="valores de N separados por virgula (padrao: o N da configuracao)",
    )
    opcoes = argumentos.parse_args()
    logging.getLogger().addHandler(logging.NullHandler())

    omp_original = os.environ.get("OMP_THREAD_LIMIT")
    padrao = Config.do_ambiente().ocr_paralelo_efetivo
    valores = (
        [int(v) for v in opcoes.workers.split(",")] if opcoes.workers else [padrao]
    )
    print(
        f"{len(opcoes.pdfs)} documento(s); nucleos={os.cpu_count()};"
        f" N testados={valores} (padrao desta maquina: {padrao})"
    )

    tudo_ok = True
    for numero, caminho in enumerate(opcoes.pdfs, start=1):
        rotulo = f"documento {numero}"
        try:
            inicio = time.perf_counter()
            antes = _assinar(caminho, extrair_como_antes(caminho, omp_original))
            tempo_antes = time.perf_counter() - inicio
            print(
                f"{rotulo}: {len(antes['paginas'])} paginas;"
                f" como antes (serial): {tempo_antes:.1f} s"
            )
            for workers in valores:
                _restaurar_omp(omp_original)  # o motor novo decide, como no servidor
                inicio = time.perf_counter()
                documento = extrair_documento(caminho, paralelo=workers)
                tempo = time.perf_counter() - inicio
                ok, linha = _comparar(antes, _assinar(caminho, documento))
                tudo_ok &= ok
                print(
                    f"  N={workers}: {tempo:.1f} s ({tempo_antes / tempo:.2f}x)"
                    f" | {linha} | {'BATEU' if ok else 'NAO BATEU'}"
                )
        except Exception as erro:  # noqa: BLE001 — só o tipo: a mensagem pode ter caminho
            tudo_ok = False
            print(f"{rotulo}: FALHOU ({type(erro).__name__})")
    print(
        "RESULTADO:", "tudo bateu" if tudo_ok else "algum documento nao bateu ou falhou"
    )
    sys.exit(0 if tudo_ok else 1)


if __name__ == "__main__":
    main()
