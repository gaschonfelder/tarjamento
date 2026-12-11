"""PDF digitalizado -> ``DocumentExtraction``, por renderização + OCR.

O resultado tem o MESMO formato que ``extract_pdf`` produz para PDF nativo.
É isso que permite a ``process_pdf`` e a ``gerar_pdf_debug`` trabalharem
sobre qualquer um dos dois sem saber a diferença — basta passar esta função
como ``extrator``.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from functools import partial
from pathlib import Path

import pymupdf
from PIL import Image

from ..pdf.extract import (
    BBox,
    CharBox,
    DocumentExtraction,
    LowConfidenceWord,
    PageExtraction,
)
from .base import OcrEngine
from .paralelo import AoProgresso, Recorte, reconhecer_em_ordem
from .tesseract_engine import TesseractEngine

__all__ = ["DPI_PADRAO", "extract_pdf_scanned", "para_pontos", "transformar"]

# 300 dpi e o padrao de digitalizacao de documento e a resolucao que o
# Tesseract recomenda. Menos degrada o reconhecimento; mais so custa tempo.
DPI_PADRAO = 300


def transformar(bbox: BBox, matriz: pymupdf.Matrix) -> BBox:
    """A caixa envolvente de ``bbox`` depois de ``matriz``.

    Em Python, e não com ``Rect * Matrix``, que passa por precisão simples.
    Serve a escala, translação e rotação de 90 em 90 graus.
    """
    cantos = [
        (
            x * matriz.a + y * matriz.c + matriz.e,
            x * matriz.b + y * matriz.d + matriz.f,
        )
        for x, y in ((bbox[0], bbox[1]), (bbox[2], bbox[3]))
    ]
    (xa, ya), (xb, yb) = cantos
    return (min(xa, xb), min(ya, yb), max(xa, xb), max(ya, yb))


def para_pontos(
    pagina: PageExtraction, numero: int, matriz: pymupdf.Matrix
) -> PageExtraction:
    """Renumera a página e leva as caixas de pixels da imagem a pontos do PDF.

    O motor só vê a imagem: devolve ``page=0`` e pixels. Aqui a página ganha
    o número real e as caixas passam para o espaço da página do PDF, o mesmo
    em que ``extract_pdf`` trabalha e em que a redação marca: o espaço SEM a
    rotação da página. ``matriz`` leva o pixel até ele, e por isso termina em
    ``derotation_matrix``.
    """
    caixas: list[CharBox] = [
        replace(caixa, page=numero, bbox=transformar(caixa.bbox, matriz))
        for caixa in pagina.char_boxes
    ]
    baixa: list[LowConfidenceWord] = [
        replace(palavra, page=numero, bbox=transformar(palavra.bbox, matriz))
        for palavra in pagina.low_confidence_words
    ]
    return PageExtraction(
        page=numero,
        text=pagina.text,
        char_boxes=caixas,
        low_confidence_words=baixa,
        origem_ocr=pagina.origem_ocr,
    )


def _preparar_pagina(
    pagina_pdf: pymupdf.Page, dpi: int
) -> tuple[pymupdf.Matrix, Image.Image]:
    """Renderiza a página inteira; devolve a matriz de volta a pontos e a imagem.

    A matriz sai daqui, e não depois do OCR, porque depende do tamanho do
    pixmap — que não existe mais quando o resultado volta.
    """
    pixmap = pagina_pdf.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    imagem = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    escala_x = pagina_pdf.rect.width / pixmap.width
    escala_y = pagina_pdf.rect.height / pixmap.height
    matriz = pymupdf.Matrix(escala_x, escala_y) * pagina_pdf.derotation_matrix
    return matriz, imagem


def extract_pdf_scanned(
    caminho: str | Path,
    engine: OcrEngine | None = None,
    dpi: int = DPI_PADRAO,
    *,
    paralelo: int = 1,
    ao_progresso: AoProgresso | None = None,
) -> DocumentExtraction:
    """Renderiza cada página como imagem, OCRa, e devolve no formato nativo.

    Não depende de o PDF ter camada de texto — toda página é renderizada com
    ``page.get_pixmap`` e passada ao motor, mesmo que houvesse texto. Para PDF
    com texto nativo, ``extract_pdf`` é melhor e mais barato; esta função é
    para o que veio do scanner.

    ``engine`` é qualquer ``OcrEngine``; o padrão é ``TesseractEngine()``.
    Uma página em branco nem chega ao motor (``TesseractEngine`` a atalha),
    então um PDF só de páginas vazias funciona mesmo sem Tesseract instalado.

    ``paralelo`` é quantas páginas são reconhecidas ao mesmo tempo
    (``redator.ocr.paralelo``); o resultado é o mesmo para qualquer valor.
    ``ao_progresso(concluidas, total)`` é chamada a cada página terminada, em
    ordem.

    Coordenadas: as caixas saem em PONTOS do PDF, convertidas da imagem pela
    razão exata entre o retângulo da página e o tamanho do pixmap — não pelo
    ``dpi`` nominal, que sofre arredondamento na renderização.
    """
    motor = engine if engine is not None else TesseractEngine()
    documento = pymupdf.open(str(caminho))
    try:
        total = documento.page_count
        recortes = (
            Recorte(numero, partial(_preparar_pagina, documento[numero], dpi))
            for numero in range(total)
        )
        paginas: list[PageExtraction] = []
        with closing(reconhecer_em_ordem(recortes, lambda: motor, paralelo)) as feitos:
            # Um resultado por página, na ordem das páginas.
            for numero, (matriz, bruta) in enumerate(feitos):
                paginas.append(para_pontos(bruta, numero, matriz))
                if ao_progresso is not None:
                    ao_progresso(numero + 1, total)
    finally:
        documento.close()
    return DocumentExtraction(pages=paginas)
