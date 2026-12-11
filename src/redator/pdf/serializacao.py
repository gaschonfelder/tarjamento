"""A extração de um documento em bytes, e de volta, sem perder nada.

Existe para a exportação não refazer o OCR do original (A06 da auditoria,
Fase 20): o job grava a ``DocumentExtraction`` que a detecção viu, e a
exportação a relê em vez de extrair de novo. A redação tarja pelos offsets
das entidades sobre esse texto, então o que volta precisa ser **igual** ao
que foi gravado, campo a campo:

- os números saem pelo ``json`` do Python, que escreve cada ``float`` com o
  ``repr`` mais curto que volta ao mesmo valor; ``int`` continua ``int``;
- as caixas voltam a ser tuplas, como a extração as cria;
- o caractere de cada caixa é gravado à parte do texto da página, e não
  deduzido dele: a igualdade não depende de nenhuma premissa sobre os dois.

O formato tem versão. Uma versão desconhecida, ou um arquivo que não bate
com o PDF (``sha256`` do original), é recusado por quem lê
(``redator.api.storage``), e a exportação volta a extrair do original.

Gravar a extração foi decisão do Gabriel em 11/12/2026: ela fica na pasta do
job, ao lado do PDF de onde saiu, e morre com ele.
"""

from __future__ import annotations

import gzip
import json
from typing import Any

from .extract import CharBox, DocumentExtraction, LowConfidenceWord, PageExtraction

__all__ = ["VERSAO_FORMATO", "ExtracaoInvalida", "de_bytes", "para_bytes"]

#: Sobe a cada mudança no formato. Arquivo de outra versão não é lido.
VERSAO_FORMATO = 1

#: Compressão rápida: o texto de 70 páginas tem centenas de milhares de
#: caixas, e o nível padrão do gzip custa segundos a mais para ganhar pouco.
_NIVEL_GZIP = 1


class ExtracaoInvalida(ValueError):
    """O arquivo não é uma extração que este código saiba ler."""


def _caixa(valor: Any) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = valor
    return (x0, y0, x1, y1)


def _pagina_para_dict(pagina: PageExtraction) -> dict[str, Any]:
    return {
        "page": pagina.page,
        "text": pagina.text,
        "origem_ocr": pagina.origem_ocr,
        # Uma lista por caractere: [char, x0, y0, x1, y1, page, confidence].
        "chars": [[c.char, *c.bbox, c.page, c.confidence] for c in pagina.char_boxes],
        "low": [
            [w.text, *w.bbox, w.confidence, w.start, w.end, w.page]
            for w in pagina.low_confidence_words
        ],
    }


def _pagina_de_dict(bruto: dict[str, Any]) -> PageExtraction:
    return PageExtraction(
        page=bruto["page"],
        text=bruto["text"],
        char_boxes=[
            CharBox(char=c[0], bbox=_caixa(c[1:5]), page=c[5], confidence=c[6])
            for c in bruto["chars"]
        ],
        low_confidence_words=[
            LowConfidenceWord(
                text=w[0],
                bbox=_caixa(w[1:5]),
                confidence=w[5],
                start=w[6],
                end=w[7],
                page=w[8],
            )
            for w in bruto["low"]
        ],
        origem_ocr=bruto["origem_ocr"],
    )


def para_bytes(documento: DocumentExtraction, *, sha256_original: str) -> bytes:
    """A extração em JSON compactado, com a versão e o hash do PDF de origem."""
    corpo = {
        "versao": VERSAO_FORMATO,
        "sha256_original": sha256_original,
        "paginas": [_pagina_para_dict(p) for p in documento.pages],
    }
    texto = json.dumps(corpo, ensure_ascii=False, separators=(",", ":"))
    return gzip.compress(texto.encode("utf-8"), compresslevel=_NIVEL_GZIP, mtime=0)


def de_bytes(dados: bytes, *, sha256_original: str) -> DocumentExtraction:
    """O inverso de :func:`para_bytes`.

    Levanta :class:`ExtracaoInvalida` se o arquivo estiver corrompido, for
    de outra versão ou tiver saído de outro PDF.
    """
    try:
        corpo = json.loads(gzip.decompress(dados).decode("utf-8"))
    except (OSError, EOFError, UnicodeDecodeError, ValueError) as erro:
        raise ExtracaoInvalida("extracao gravada ilegivel") from erro
    if not isinstance(corpo, dict) or corpo.get("versao") != VERSAO_FORMATO:
        raise ExtracaoInvalida("extracao gravada em formato desconhecido")
    if corpo.get("sha256_original") != sha256_original:
        raise ExtracaoInvalida("extracao gravada nao corresponde ao PDF do job")
    try:
        return DocumentExtraction(pages=[_pagina_de_dict(p) for p in corpo["paginas"]])
    except (KeyError, IndexError, TypeError, ValueError) as erro:
        raise ExtracaoInvalida("extracao gravada incompleta") from erro
