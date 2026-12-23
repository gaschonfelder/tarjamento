"""A caixa branca atrás do carimbo de assinatura não some com a tarja.

O Autentique carimba o rodapé sobre uma caixa branca de cantos arredondados,
que esconde o rodapé do papel timbrado. A tarja do link apagava a caixa
inteira, e os dois textos saíam misturados no PDF exportado.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from redator.pdf import DocumentExtraction, PageExtraction
from redator.pdf.fundo import remover_desenhos_sob_tarjas
from redator.redacao import redigir_pdf

CAIXA = pymupdf.Rect(10, 740, 585, 785)
TARJA = pymupdf.Rect(120, 768, 420, 778)
#: Dentro da caixa, longe da tarja e do carimbo, sobre o timbre escuro.
SOB_A_CAIXA = pymupdf.IRect(450, 745, 550, 780)


def _documento(*, rotacao: int = 0, raio: float | None = 0.2) -> pymupdf.Document:
    """O timbre (preto), a caixa branca por cima e o texto do carimbo."""
    documento = pymupdf.open()
    pagina = documento.new_page(width=595, height=842)
    timbre = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 20), False)
    timbre.set_rect(timbre.irect, (0, 0, 0))
    pagina.insert_image(pymupdf.Rect(100, 745, 560, 780), pixmap=timbre)
    pagina.draw_rect(
        CAIXA, color=(0.9, 0.9, 0.9), fill=(1, 1, 1), width=0.5, radius=raio
    )
    pagina.insert_text((40, 776), "Link de validacao:", fontsize=8)
    pagina.set_rotation(rotacao)
    return pymupdf.open(stream=documento.tobytes())


def _redigir(documento: pymupdf.Document, tmp_path: Path) -> pymupdf.Document:
    entrada, saida = tmp_path / "entrada.pdf", tmp_path / "saida.pdf"
    documento.save(entrada)
    relatorio = redigir_pdf(
        entrada,
        saida,
        {},
        redacoes_manuais_por_pagina={0: [tuple(TARJA)]},
        extraido=DocumentExtraction(
            pages=[PageExtraction(page=0, text="", char_boxes=[])]
        ),
    )
    assert relatorio.verificacao.aprovado
    return pymupdf.open(saida)


def _cores(pagina: pymupdf.Page, area: pymupdf.Rect) -> set[tuple[int, ...]]:
    imagem = pagina.get_pixmap(clip=pymupdf.Rect(area) * pagina.rotation_matrix)
    return {
        imagem.pixel(x, y) for x in range(imagem.width) for y in range(imagem.height)
    }


@pytest.mark.parametrize("rotacao", [0, 90, 180, 270])
@pytest.mark.parametrize("raio", [None, 0.2])
def test_caixa_do_carimbo_continua_escondendo_o_timbre(
    tmp_path: Path, rotacao: int, raio: float | None
) -> None:
    saida = _redigir(_documento(rotacao=rotacao, raio=raio), tmp_path)
    assert _cores(saida[0], SOB_A_CAIXA) == {(255, 255, 255)}
    assert _cores(saida[0], TARJA + (1, 1, -1, -1)) == {(0, 0, 0)}


def test_desenhos_sob_a_tarja_continuam_saindo_quando_ha_caixa(
    tmp_path: Path,
) -> None:
    """Poupar a caixa não poupa o resto: módulo, barra, linha e tarja antiga."""
    documento = _documento()
    pagina = documento[0]
    vermelho = {"color": (1, 0, 0), "fill": (1, 0, 0)}
    pagina.draw_rect(TARJA, **vermelho)  # as medidas do próprio dado
    pagina.draw_rect(pymupdf.Rect(200, 770, 202, 772), **vermelho)  # módulo de QR
    pagina.draw_rect(pymupdf.Rect(210, 742, 212, 784), **vermelho)  # barra
    pagina.draw_line((100, 773), (500, 773), color=(1, 0, 0))
    pagina.draw_rect(pymupdf.Rect(500, 745, 510, 755), **vermelho)  # longe: fica
    saida = _redigir(documento, tmp_path)
    vermelhos = [
        desenho["rect"]
        for desenho in saida[0].get_drawings()
        if (1.0, 0.0, 0.0) in (desenho.get("fill"), desenho.get("color"))
    ]
    assert [tuple(map(round, rect)) for rect in vermelhos] == [(500, 745, 510, 755)]


@pytest.mark.parametrize("com_caixa_igual", [False, True])
def test_forma_recortada_maior_que_a_tarja_nao_e_fundo(
    com_caixa_igual: bool,
) -> None:
    """Uma forma recortada carrega dado, mesmo sendo maior que a tarja.

    E sai também quando há uma caixa lisa com exatamente as mesmas medidas,
    que é o caso em que o filtro não distingue uma da outra.
    """
    documento = _documento()
    pagina = documento[0]
    if com_caixa_igual:
        area = pymupdf.Rect(110, 742, 430, 784)
        pagina.draw_rect(area, color=None, fill=(1, 1, 1))
    pente = [(110, 742), (430, 742)]
    for x in range(430, 110, -40):
        pente += [(x, 784), (x - 20, 784), (x - 20, 750), (x - 40, 750)]
    pagina.draw_polyline(pente, color=None, fill=(1, 0, 0), closePath=True)
    documento = pymupdf.open(stream=documento.tobytes())
    pagina = documento[0]
    assert remover_desenhos_sob_tarjas(pagina, [TARJA])
    assert [d for d in pagina.get_drawings() if d.get("fill") == (1.0, 0.0, 0.0)] == []


def test_sem_caixa_de_fundo_nada_e_tocado() -> None:
    documento = pymupdf.open()
    pagina = documento.new_page()
    pagina.draw_rect(TARJA, fill=(1, 0, 0))
    antes = pagina.read_contents()
    assert not remover_desenhos_sob_tarjas(pagina, [TARJA])
    assert pagina.read_contents() == antes


def _letra_u(forma: pymupdf.Shape) -> None:
    forma.draw_polyline([(110, 742), (110, 784), (430, 784), (430, 742)])


def _letra_o(forma: pymupdf.Shape) -> None:
    forma.draw_oval(pymupdf.Rect(110, 742, 430, 784))


@pytest.mark.parametrize("letra", [_letra_u, _letra_o])
def test_letra_vetorizada_maior_que_a_tarja_nao_e_fundo(
    letra: Callable[[pymupdf.Shape], None],
) -> None:
    """Pontas nas bordas da caixa não bastam: faltam os quatro lados retos."""
    documento = _documento()
    forma = documento[0].new_shape()
    letra(forma)
    forma.finish(color=(1, 0, 0), closePath=False)
    forma.commit()
    documento = pymupdf.open(stream=documento.tobytes())
    pagina = documento[0]
    assert remover_desenhos_sob_tarjas(pagina, [TARJA])
    assert [d for d in pagina.get_drawings() if d.get("color") == (1.0, 0.0, 0.0)] == []
