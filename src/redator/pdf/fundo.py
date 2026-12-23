"""Remoção dos desenhos sob a tarja, poupando a caixa de fundo atrás dela.

``apply_redactions`` com ``REMOVE_IF_TOUCHED`` apaga todo desenho vetorial que
encoste numa tarja. Isso inclui a caixa branca que o Autentique desenha por
baixo do carimbo de assinatura: ela some inteira por causa da tarja do link, e
o rodapé do papel timbrado, que a caixa escondia, aparece misturado com o
texto do carimbo (Gabriel, 23/12/2026).

Uma caixa maior que a tarja não carrega o dado que a tarja esconde: é só um
fundo ou uma moldura. O critério é estreito de propósito, e tudo o que não
passar nele continua sendo removido:

- a forma é UM retângulo, reto ou de cantos arredondados (:func:`_e_caixa`).
  Um QR code ou uma letra vetorizada num caminho só não é;
- ela é maior que cada tarja em que encosta, na largura E na altura. Uma barra
  de código de barras, um sublinhado, ou um retângulo com as medidas do
  próprio dado, não é.

O PyMuPDF não oferece essa escolha (o parâmetro ``graphics`` vale para a
página toda), então a remoção é feita aqui pelo filtro de conteúdo do próprio
MuPDF, o mesmo que ``apply_redactions`` usa por dentro, com o critério acima.
"""

from __future__ import annotations

from typing import Any

import pymupdf
from pymupdf import mupdf

__all__ = ["remover_desenhos_sob_tarjas"]

#: Folga, em pontos, para arredondamento de coordenada.
_FOLGA = 0.1
#: Quanto uma caixa tem de passar da tarja, em pontos, em cada dimensão.
_SOBRA_MINIMA = 1.0
#: Limite de esquadria padrão do PDF: o MuPDF alarga a caixa de um traço em
#: até a espessura vezes isto.
_ESQUADRIA = 10.0


def _e_caixa(desenho: dict[str, Any]) -> bool:
    """``True`` se ``desenho`` é um só retângulo, reto ou de cantos redondos."""
    itens = desenho["items"]
    if len(itens) == 1 and itens[0][0] == "re":
        return True
    if len(itens) == 1 and itens[0][0] == "qu":
        return bool(itens[0][1].is_rectangular)
    # Cantos redondos: contorno fechado com um lado reto em cada borda da
    # caixa, e só curvas ligando um lado ao outro. Uma letra (C, U, O...) ou um
    # rabisco não tem os quatro lados.
    caixa = desenho["rect"]
    lados: list[str] = []
    curvas = 0
    for indice, item in enumerate(itens):
        if item[0] not in ("l", "c"):
            return False
        inicio, fim = item[1], item[-1]
        if abs(inicio - itens[indice - 1][-1]) > _FOLGA:
            return False  # contorno aberto (o 1º compara com o último) ou outro
        if item[0] == "c":
            curvas += 1
            continue
        if abs(inicio - fim) <= _FOLGA:
            continue  # segmento nulo, que só fecha o caminho
        lado = next(
            (
                nome
                for nome, borda, a, b in (
                    ("esquerda", caixa.x0, inicio.x, fim.x),
                    ("direita", caixa.x1, inicio.x, fim.x),
                    ("cima", caixa.y0, inicio.y, fim.y),
                    ("baixo", caixa.y1, inicio.y, fim.y),
                )
                if abs(a - borda) <= _FOLGA and abs(b - borda) <= _FOLGA
            ),
            None,
        )
        if lado is None:
            return False
        lados.append(lado)
    return len(lados) == len(set(lados)) == 4 and curvas <= 4


def _encosta(a: pymupdf.Rect, b: pymupdf.Rect) -> bool:
    # Não é ``Rect.intersects``: uma linha tem caixa de altura zero.
    return a.x0 <= b.x1 and b.x0 <= a.x1 and a.y0 <= b.y1 and b.y0 <= a.y1


def _maior_que_as_tarjas(caixa: pymupdf.Rect, tarjas: list[pymupdf.Rect]) -> bool:
    """``True`` se ``caixa`` encosta em alguma tarja e é maior que todas elas."""
    tocadas = [tarja for tarja in tarjas if _encosta(caixa, tarja)]
    return bool(tocadas) and all(
        caixa.width >= tarja.width + _SOBRA_MINIMA
        and caixa.height >= tarja.height + _SOBRA_MINIMA
        for tarja in tocadas
    )


def _pode_ser(evento: pymupdf.Rect, desenho: pymupdf.Rect, espessura: float) -> bool:
    """``True`` se a caixa vista pelo filtro pode ser a deste desenho.

    A do filtro inclui a espessura do traço; a de ``get_drawings``, não.
    """
    margem = espessura * _ESQUADRIA + _FOLGA
    return all(
        -_FOLGA <= sobra <= margem
        for sobra in (
            desenho.x0 - evento.x0,
            desenho.y0 - evento.y0,
            evento.x1 - desenho.x1,
            evento.y1 - desenho.y1,
        )
    )


class _Filtro(mupdf.PdfSanitizeFilterOptions2):  # type: ignore[misc]
    """Tira todo caminho que encoste numa tarja, menos as caixas de fundo.

    Tudo em coordenadas do PDF (origem embaixo), que é o que o MuPDF passa.
    """

    def __init__(
        self,
        tarjas: list[pymupdf.Rect],
        desenhos: list[tuple[pymupdf.Rect, float, bool]],
    ) -> None:
        super().__init__()
        self.use_virtual_culler()
        self._tarjas = tarjas
        self._desenhos = desenhos
        self._caminhos = (
            mupdf.FZ_CULL_PATH_FILL,
            mupdf.FZ_CULL_PATH_STROKE,
            mupdf.FZ_CULL_PATH_FILL_STROKE,
        )

    def culler(self, _ctx: object, caixa: Any, tipo: int) -> int:
        if tipo not in self._caminhos:
            return 0  # texto, imagem e recorte ficam com ``apply_redactions``
        evento = pymupdf.Rect(caixa.x0, caixa.y0, caixa.x1, caixa.y1)
        if not any(_encosta(evento, tarja) for tarja in self._tarjas):
            return 0
        # O filtro só dá a caixa do caminho, não a forma. Se algum desenho que
        # NÃO é fundo tem essa mesma caixa, na dúvida sai.
        candidatos = [
            fundo
            for rect, espessura, fundo in self._desenhos
            if _pode_ser(evento, rect, espessura)
        ]
        return 0 if candidatos and all(candidatos) else 1


def remover_desenhos_sob_tarjas(
    pagina: pymupdf.Page, tarjas: list[pymupdf.Rect]
) -> bool:
    """Tira de ``pagina`` os desenhos sob ``tarjas``, poupando caixas de fundo.

    ``tarjas`` no espaço da página SEM rotação, o mesmo de
    ``add_redact_annot``. Chamar antes de ``apply_redactions``.

    ``True`` se a remoção foi feita aqui, e ``apply_redactions`` deve deixar
    os desenhos em paz. ``False`` se não há caixa de fundo a poupar: nada foi
    tocado, e a remoção fica toda com ``apply_redactions``, como sempre foi.
    """
    desenhos = pagina.get_drawings()
    fundos = [
        _e_caixa(desenho) and _maior_que_as_tarjas(desenho["rect"], tarjas)
        for desenho in desenhos
    ]
    if not any(fundos):
        return False
    para_pdf = ~pagina.transformation_matrix
    filtro = _Filtro(
        [(tarja * para_pdf).normalize() for tarja in tarjas],
        [
            (
                (desenho["rect"] * para_pdf).normalize(),
                float(desenho.get("width") or 0.0),
                fundo,
            )
            for desenho, fundo in zip(desenhos, fundos, strict=True)
        ],
    )
    opcoes = pymupdf._make_PdfFilterOptions(
        recurse=1, instance_forms=1, sanitize=1, sopts=filtro
    )
    pagina_pdf = pagina._pdf_page()
    mupdf.pdf_filter_page_contents(pagina_pdf.doc(), pagina_pdf, opcoes)
    return True
