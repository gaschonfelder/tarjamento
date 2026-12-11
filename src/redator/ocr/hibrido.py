"""PDF misto: camada de texto nativa mais OCR do que está dentro de imagem.

Processo do 1Doc mistura páginas nativas com anexos digitalizados, e o anexo
vem com um carimbo de rodapé em texto nativo. Por isso "a página tem texto"
não significa "o conteúdo da página foi lido": ele pode estar todo na imagem.
Aqui a decisão é por página e por região de imagem.

:func:`extrair_documento` é o ÚNICO roteamento de extração do projeto. A
detecção (``redator.api.jobs``), a redação (``redator.redacao``) e a
verificação (``redator.verificacao``) usam esta função: os offsets de uma
entidade só valem sobre o texto em que ela foi detectada.
"""

from __future__ import annotations

import re
from contextlib import closing
from dataclasses import replace
from functools import partial
from pathlib import Path

import pymupdf
from PIL import Image

from ..pdf.extract import CharBox, DocumentExtraction, PageExtraction, extract_pdf
from .base import OcrEngine
from .paralelo import AoProgresso, Recorte, reconhecer_em_ordem
from .scanned import DPI_PADRAO, extract_pdf_scanned, para_pontos
from .tesseract_engine import TesseractEngine

__all__ = [
    "ALTURA_MINIMA_IMAGEM",
    "AREA_MINIMA_IMAGEM",
    "extract_pdf_hibrido",
    "extrair_documento",
]

#: Fração da página a partir da qual uma imagem vai para o OCR. Baixa de
#: propósito: um print colado no meio do despacho pode ocupar pouco.
#: Fase 21 (A10): era 2%, e um CPF numa imagem de 240×24 pt (1,15% da
#: página: carimbo, recorte, bloco de assinatura) passava sem OCR e sem
#: sinalização. Agora 0,2%, com altura mínima de :data:`ALTURA_MINIMA_IMAGEM`.
AREA_MINIMA_IMAGEM = 0.002

#: Abaixo desta altura, em pontos, nenhuma linha de texto legível cabe na
#: imagem (é fio, borda, sublinhado). Fica fora mesmo com área suficiente.
ALTURA_MINIMA_IMAGEM = 6.0

#: Imagens a menos de 1 ponto uma da outra são tiras da mesma digitalização.
_FOLGA_UNIAO = (-1, -1, 1, 1)

#: O OCR troca ponto por vírgula. Com o hífen e os 2 dígitos no fim a forma é
#: de CPF, e não de valor em reais; o dígito verificador ainda decide. O CPF
#: com vírgula ANTES dos 2 últimos (``111.444.777,35``, Fase 16) não casa aqui.
_CPF_COM_VIRGULA = re.compile(r"(?<!\d)\d{3}[.,]\d{3}[.,]\d{3}-\d{2}(?!\d)")

#: Entre o texto nativo e o de cada imagem vai uma linha EM BRANCO, e não só
#: uma quebra: a janela de âncora alcança a linha de cima, e um carimbo
#: "Protocolo 9/2026" suprimiria um CPF na primeira linha do anexo.
_SEPARADOR = "\n\n"


def _regioes_de_imagem(pagina: pymupdf.Page) -> list[pymupdf.Rect]:
    """Áreas cobertas por imagem, sobrepostas reunidas, no espaço VISÍVEL.

    ``get_image_info`` responde no espaço sem rotação; ``rotation_matrix``
    leva ao da página como ela é exibida, que é o do ``clip`` de
    ``get_pixmap`` — e o que faz o OCR ver o texto em pé.
    """
    regioes: list[pymupdf.Rect] = []
    for info in pagina.get_image_info():
        rect = pymupdf.Rect(info["bbox"]) * pagina.rotation_matrix
        rect &= pagina.rect
        if rect.is_empty:
            continue
        indice = 0
        while indice < len(regioes):
            if rect.intersects(regioes[indice] + _FOLGA_UNIAO):
                # A união cresceu: pode alcançar uma região já descartada.
                rect |= regioes.pop(indice)
                indice = 0
            else:
                indice += 1
        regioes.append(rect)
    minima = abs(pagina.rect) * AREA_MINIMA_IMAGEM
    return sorted(
        (
            regiao
            for regiao in regioes
            if abs(regiao) >= minima and regiao.height >= ALTURA_MINIMA_IMAGEM
        ),
        key=lambda regiao: (regiao.y0, regiao.x0),
    )


def _corrigir_virgulas(pagina: PageExtraction) -> PageExtraction:
    """Vírgula vira ponto só dentro da forma de CPF, um caractere por um."""
    caixas = list(pagina.char_boxes)
    for achado in _CPF_COM_VIRGULA.finditer(pagina.text):
        for indice in range(achado.start(), achado.end()):
            if caixas[indice].char == ",":
                caixas[indice] = replace(caixas[indice], char=".")
    texto = "".join(caixa.char for caixa in caixas)
    return replace(
        pagina,
        text=texto,
        char_boxes=caixas,
        low_confidence_words=[
            replace(palavra, text=texto[palavra.start : palavra.end])
            for palavra in pagina.low_confidence_words
        ],
    )


def _preparar_regiao(
    pagina: pymupdf.Page, regiao: pymupdf.Rect, dpi: int
) -> tuple[pymupdf.Matrix, Image.Image]:
    """Renderiza um recorte; devolve a matriz de volta a pontos da página e a imagem."""
    pixmap = pagina.get_pixmap(
        dpi=dpi, clip=regiao, colorspace=pymupdf.csRGB, alpha=False
    )
    imagem = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    # A origem do recorte é a do pixmap, que arredonda o clip para pixel
    # inteiro, e não a da região pedida.
    ponto = 72.0 / dpi
    matriz = pymupdf.Matrix(ponto, 0, 0, ponto, pixmap.x * ponto, pixmap.y * ponto)
    return matriz * pagina.derotation_matrix, imagem


def _juntar(base: PageExtraction, extra: PageExtraction) -> PageExtraction:
    """Anexa o texto de OCR ``extra`` ao fim de ``base``, texto e caixas juntos."""
    if not extra.text:
        return base
    caixas: list[CharBox] = list(base.char_boxes)
    if caixas:
        _, y0, x1, y1 = caixas[-1].bbox
        caixas.extend(
            CharBox(char=char, bbox=(x1, y0, x1, y1), page=base.page)
            for char in _SEPARADOR
        )
    deslocamento = len(caixas)
    caixas.extend(extra.char_boxes)
    return PageExtraction(
        page=base.page,
        text="".join(caixa.char for caixa in caixas),
        char_boxes=caixas,
        low_confidence_words=[
            *base.low_confidence_words,
            *(
                replace(
                    palavra,
                    start=palavra.start + deslocamento,
                    end=palavra.end + deslocamento,
                )
                for palavra in extra.low_confidence_words
            ),
        ],
        origem_ocr=True,
    )


def extract_pdf_hibrido(
    caminho: str | Path,
    engine: OcrEngine | None = None,
    dpi: int = DPI_PADRAO,
    *,
    nativo: DocumentExtraction | None = None,
    paralelo: int = 1,
    ao_progresso: AoProgresso | None = None,
) -> DocumentExtraction:
    """Texto nativo de cada página, somado ao OCR das imagens que ela tiver.

    Página sem imagem relevante sai idêntica à de ``extract_pdf``. O motor só
    é construído se houver imagem a ler — mas, havendo, a falta do Tesseract é
    erro: seguir sem ler a imagem publicaria o que está nela.

    ``nativo`` é o resultado de ``extract_pdf`` para o mesmo arquivo, para
    quem já o tem não extrair de novo. ``paralelo`` e ``ao_progresso`` como
    em ``extract_pdf_scanned``: o resultado é o mesmo para qualquer
    ``paralelo``, e a página conta como concluída quando todas as suas
    imagens foram lidas.
    """
    if nativo is None:
        nativo = extract_pdf(caminho)
    documento = pymupdf.open(str(caminho))
    try:
        # As regiões de todas as páginas antes do OCR: são só retângulos, e
        # saber quantas cada página tem é o que junta o resultado na ordem.
        regioes = [
            _regioes_de_imagem(documento[pagina.page]) for pagina in nativo.pages
        ]
        recortes = (
            Recorte(
                pagina.page,
                partial(_preparar_regiao, documento[pagina.page], regiao, dpi),
            )
            for pagina, da_pagina in zip(nativo.pages, regioes, strict=True)
            for regiao in da_pagina
        )

        def motor() -> OcrEngine:
            return engine if engine is not None else TesseractEngine()

        total = len(nativo.pages)
        paginas: list[PageExtraction] = []
        with closing(reconhecer_em_ordem(recortes, motor, paralelo)) as feitos:
            for pagina, da_pagina in zip(nativo.pages, regioes, strict=True):
                # Um resultado por região, na ordem das regiões da página.
                for _ in da_pagina:
                    matriz, bruta = next(feitos)
                    pagina = _juntar(
                        pagina,
                        para_pontos(_corrigir_virgulas(bruta), pagina.page, matriz),
                    )
                paginas.append(pagina)
                if ao_progresso is not None:
                    ao_progresso(len(paginas), total)
    finally:
        documento.close()
    return DocumentExtraction(pages=paginas)


def extrair_documento(
    caminho: str | Path,
    *,
    paralelo: int = 1,
    ao_progresso: AoProgresso | None = None,
) -> DocumentExtraction:
    """Híbrido se o documento tiver texto nativo; OCR de página inteira se não.

    ``paralelo`` é quantos OCRs rodam ao mesmo tempo; não muda o resultado.
    O padrão 1 é o da redação e da verificação. O job passa o da ``Config``.
    """
    nativo = extract_pdf(caminho)
    if any(pagina.text.strip() for pagina in nativo.pages):
        return extract_pdf_hibrido(
            caminho, nativo=nativo, paralelo=paralelo, ao_progresso=ao_progresso
        )
    return extract_pdf_scanned(caminho, paralelo=paralelo, ao_progresso=ao_progresso)
