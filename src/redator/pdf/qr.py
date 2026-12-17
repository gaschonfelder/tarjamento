"""Onde há QR code numa página, sem ler o conteúdo dele.

O rodapé de assinatura eletrônica (1Doc/valida.ae e outros) traz um QR code
que leva ao documento ORIGINAL, sem tarja. Tarjar o "Link de validação" e
deixar o QR à mostra não adianta: o celular lê o código do mesmo jeito.
Pedido do Gabriel (17/12/2026).

Não há dependência nova: a busca é a dos três "olhos" do QR (os padrões de
localização nos cantos), em Python puro sobre a página renderizada em tons
de cinza. Cada olho, cortado por uma linha ou uma coluna que passa pelo
centro, dá a sequência escuro-claro-escuro-claro-escuro na proporção
1:1:3:1:1. Três olhos do mesmo tamanho em ângulo reto são um QR; a caixa
dele sai dos três centros. O conteúdo não é decodificado: qualquer QR é
tarjado por padrão, e o revisor libera o que quiser publicar.

Onde procurar. Renderizar toda página em alta resolução e varrer em Python
custaria segundos por página. O QR é sempre imagem ou desenho vetorial,
nunca texto, então só se varre:

- a caixa de cada imagem da página (num PDF digitalizado, a página inteira);
- cada grupo de desenhos vetoriais (``Page.cluster_drawings``).

As caixas saem no espaço da página EXIBIDA (com ``/Rotate`` aplicado), o
mesmo das tarjas manuais desenhadas na tela: a exportação as trata como uma
tarja manual (``redator.api.app``), com a mesma conversão e a mesma
verificação (área toda preta).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

__all__ = ["DPI_QR", "QrEncontrado", "qrcodes_da_pagina", "qrcodes_do_documento"]

#: Resolução da varredura. Um QR de rodapé tem uns 25 pt e até 33 módulos:
#: ~0,75 pt por módulo, uns 3 px a 300 dpi. Menos que isso e o olho some.
DPI_QR = 300

#: Lado mínimo, em pontos, de uma área que vale varrer (um QR legível no
#: papel tem mais de 1 cm; 12 pt é ~4 mm, folga para o menor dos rodapés).
_LADO_MINIMO_PT = 12.0

#: Teto de pixels por área varrida: uma imagem gigante é varrida a menos dpi.
_MAXIMO_PIXELS = 12_000_000

#: Folga em volta da caixa do QR, em módulos (a "zona de silêncio" é 4; 1
#: basta para cobrir o código e não comer texto vizinho).
_MARGEM_MODULOS = 1.0

_LIMIAR = 128
# 1 = escuro, 0 = claro, para a busca de corridas por regex (em C).
_BINARIO = bytes(1 if i < _LIMIAR else 0 for i in range(256))
_CORRIDAS = re.compile(rb"\x01+|\x00+")


@dataclass(frozen=True, slots=True)
class QrEncontrado:
    """Um QR numa página: a caixa (pontos, página exibida) e o módulo (pt)."""

    pagina: int
    caixa: tuple[float, float, float, float]
    modulo: float


@dataclass
class _Olho:
    x: float
    y: float
    modulo: float
    votos: int = 1


def _proporcao_de_olho(corridas: list[int]) -> float | None:
    """O módulo, se as 5 corridas (escuro primeiro) são 1:1:3:1:1."""
    total = sum(corridas)
    if total < 7:
        return None
    modulo = total / 7.0
    tolerancia = modulo / 2.0
    a, b, c, d, e = corridas
    if (
        abs(a - modulo) < tolerancia
        and abs(b - modulo) < tolerancia
        and abs(c - 3 * modulo) < 3 * tolerancia
        and abs(d - modulo) < tolerancia
        and abs(e - modulo) < tolerancia
    ):
        return modulo
    return None


def _cruzar(linha: bytes, centro: int, maximo: float) -> tuple[float, float] | None:
    """Confere 1:1:3:1:1 numa linha (ou coluna) a partir de ``centro``.

    ``linha`` já é binária. Devolve (centro refinado, módulo) ou ``None``.
    ``maximo`` limita o tamanho total, para não aceitar um olho de outra
    escala na direção cruzada.
    """
    n = len(linha)
    if not 0 <= centro < n or linha[centro] != 1:
        return None
    # Do centro para trás: escuro (meio), claro, escuro.
    i = centro
    contagens = [0, 0, 0, 0, 0]
    while i >= 0 and linha[i] == 1:
        contagens[2] += 1
        i -= 1
    while i >= 0 and linha[i] == 0 and contagens[1] <= maximo:
        contagens[1] += 1
        i -= 1
    while i >= 0 and linha[i] == 1 and contagens[0] <= maximo:
        contagens[0] += 1
        i -= 1
    j = centro + 1
    while j < n and linha[j] == 1:
        contagens[2] += 1
        j += 1
    while j < n and linha[j] == 0 and contagens[3] <= maximo:
        contagens[3] += 1
        j += 1
    while j < n and linha[j] == 1 and contagens[4] <= maximo:
        contagens[4] += 1
        j += 1
    if 0 in contagens or sum(contagens) > 7 * maximo:
        return None
    modulo = _proporcao_de_olho(contagens)
    if modulo is None:
        return None
    inicio_meio = i + 1 + contagens[0] + contagens[1]
    return inicio_meio + contagens[2] / 2.0, modulo


def _olhos(binario: bytes, largura: int, altura: int) -> list[_Olho]:
    """Os padrões de localização da imagem binária, agrupados."""
    achados: list[_Olho] = []
    for y in range(altura):
        linha = binario[y * largura : (y + 1) * largura]
        if 1 not in linha:
            continue
        corridas = [
            (m.start(), m.end() - m.start(), linha[m.start()])
            for m in _CORRIDAS.finditer(linha)
        ]
        for k in range(len(corridas) - 4):
            if corridas[k][2] != 1:
                continue
            janela = [corridas[k + t][1] for t in range(5)]
            modulo = _proporcao_de_olho(janela)
            if modulo is None:
                continue
            inicio_meio, tam_meio, _ = corridas[k + 2]
            cx = inicio_meio + tam_meio / 2.0
            coluna = binario[int(cx) :: largura]
            vertical = _cruzar(coluna, y, modulo * 1.6)
            if vertical is None:
                continue
            cy, modulo_v = vertical
            if not 0.6 < modulo_v / modulo < 1.6:
                continue
            # Volta à horizontal no centro refinado: tira o falso positivo
            # de letra ("O" grosso) que só passa numa direção.
            horizontal = _cruzar(
                binario[int(cy) * largura : (int(cy) + 1) * largura],
                int(cx),
                modulo * 1.6,
            )
            if horizontal is None:
                continue
            cx, modulo_h = horizontal
            m = (modulo + modulo_v + modulo_h) / 3.0
            for olho in achados:
                if abs(olho.x - cx) <= 2 * m and abs(olho.y - cy) <= 2 * m:
                    peso = olho.votos
                    olho.x = (olho.x * peso + cx) / (peso + 1)
                    olho.y = (olho.y * peso + cy) / (peso + 1)
                    olho.modulo = (olho.modulo * peso + m) / (peso + 1)
                    olho.votos += 1
                    break
            else:
                achados.append(_Olho(cx, cy, m))
    # O meio do olho tem 3 módulos de altura: várias linhas o cortam (uma
    # por pixel). Um falso olho de ruído passa em uma ou duas.
    return [o for o in achados if o.votos >= max(2.0, o.modulo)]


def _trincas(olhos: list[_Olho]) -> list[tuple[_Olho, _Olho, _Olho, float]]:
    """Três olhos em L: (canto, outro, outro, nota). Menor nota, melhor.

    Para cada canto, só os vizinhos a uma distância possível (lado de 21 a
    185 módulos) e de módulo parecido; os pares saem dos vizinhos ordenados
    por distância, sem varrer todas as trincas (uma foto ruidosa pode ter
    centenas de falsos olhos).
    """
    candidatas = []
    for canto in olhos:
        m0 = canto.modulo
        vizinhos = []
        for outro in olhos:
            if outro is canto or not 1 / 1.5 <= outro.modulo / m0 <= 1.5:
                continue
            d = math.dist((canto.x, canto.y), (outro.x, outro.y))
            if 10 * m0 <= d <= 180 * m0:
                vizinhos.append((d, outro))
        vizinhos.sort(key=lambda par: par[0])
        for i, (da, a) in enumerate(vizinhos):
            for db, b in vizinhos[i + 1 :]:
                if db - da > 0.15 * db:
                    break
                modulos = (m0, a.modulo, b.modulo)
                if max(modulos) / min(modulos) > 1.5:
                    continue
                m = sum(modulos) / 3.0
                dab = math.dist((a.x, a.y), (b.x, b.y))
                hipotenusa = math.hypot(da, db)
                if abs(dab - hipotenusa) > 0.12 * hipotenusa:
                    continue
                # Distância entre centros = (lado - 7) módulos.
                lado = (da + db) / 2.0 / m + 7
                if not 17 <= lado <= 185:
                    continue
                nota = (db - da) / db + abs(dab - hipotenusa) / hipotenusa
                candidatas.append((canto, a, b, nota))
    candidatas.sort(key=lambda c: c[3])
    return candidatas


#: Fração mínima dos módulos das duas linhas de sincronismo que precisa bater.
_ACERTO_SINCRONISMO = 0.8


def _sincronismo_confere(
    binario: bytes, largura: int, altura: int, canto: _Olho, a: _Olho, b: _Olho
) -> bool:
    """As duas linhas de sincronismo (timing) do QR alternam escuro e claro.

    Entre os olhos, na linha e na coluna 6 do código, os módulos alternam
    escuro/claro. Três "olhos" que o acaso formou (ruído, retícula de uma
    foto, letras grossas) quase nunca têm isso: cada módulo é cara ou coroa,
    e uns 80% de acerto numa fileira de 5+ módulos não sai do acaso.
    """
    da = math.dist((canto.x, canto.y), (a.x, a.y))
    db = math.dist((canto.x, canto.y), (b.x, b.y))
    m = (canto.modulo + a.modulo + b.modulo) / 3.0
    # Lado do código: 21, 25, 29... (21 + 4k); centros dos olhos a 3,5.
    estimado = (da + db) / 2.0 / m + 7
    lado = 21 + 4 * max(0, round((estimado - 21) / 4))
    passos = lado - 7
    ua = ((a.x - canto.x) / passos, (a.y - canto.y) / passos)
    ub = ((b.x - canto.x) / passos, (b.y - canto.y) / passos)
    acertos = total = 0
    for ida, lado_dentro in ((ua, ub), (ub, ua)):
        # Módulos 8 .. lado-9 da fileira 6; escuro nos pares.
        for k in range(8, lado - 8):
            u = k + 0.5 - 3.5
            x = canto.x + u * ida[0] + 3 * lado_dentro[0]
            y = canto.y + u * ida[1] + 3 * lado_dentro[1]
            xi, yi = int(x), int(y)
            if not (0 <= xi < largura and 0 <= yi < altura):
                return False
            total += 1
            if binario[yi * largura + xi] == (1 if k % 2 == 0 else 0):
                acertos += 1
    return total > 0 and acertos >= _ACERTO_SINCRONISMO * total


def _qrs_na_imagem(
    binario: bytes, largura: int, altura: int
) -> list[tuple[float, float, float, float, float]]:
    """Caixas ``(x0, y0, x1, y1, modulo)`` em pixels."""
    olhos = _olhos(binario, largura, altura)
    usados: set[int] = set()
    caixas = []
    for canto, a, b, _ in _trincas(olhos):
        if {id(canto), id(a), id(b)} & usados:
            continue
        if not _sincronismo_confere(binario, largura, altura, canto, a, b):
            continue
        usados |= {id(canto), id(a), id(b)}
        m = (canto.modulo + a.modulo + b.modulo) / 3.0
        quarto = (a.x + b.x - canto.x, a.y + b.y - canto.y)
        xs = [canto.x, a.x, b.x, quarto[0]]
        ys = [canto.y, a.y, b.y, quarto[1]]
        folga = (3.5 + _MARGEM_MODULOS) * m
        caixas.append(
            (min(xs) - folga, min(ys) - folga, max(xs) + folga, max(ys) + folga, m)
        )
    return caixas


def _areas_a_varrer(pagina: pymupdf.Page) -> list[pymupdf.Rect]:
    """Imagens e grupos de desenho, no espaço da página exibida, sem repetição."""
    rotacao = pagina.rotation_matrix
    tela = pagina.rect
    brutas: list[pymupdf.Rect] = []
    for info in pagina.get_image_info():
        brutas.append(pymupdf.Rect(info["bbox"]) * rotacao)
    try:
        # Os desenhos estão no espaço sem rotação; o clip padrão (page.rect)
        # é o da página exibida e, girada, cortaria tudo.
        sem_rotacao = pagina.rect * pagina.derotation_matrix
        grupos = pagina.cluster_drawings(clip=sem_rotacao)
    except Exception:  # noqa: BLE001 — desenho malformado não derruba o job
        grupos = []
    brutas.extend(pymupdf.Rect(r) * rotacao for r in grupos)
    areas: list[pymupdf.Rect] = []
    for r in brutas:
        r = (r & tela).normalize()
        if r.is_empty or r.width < _LADO_MINIMO_PT or r.height < _LADO_MINIMO_PT:
            continue
        # Uma área já contida em outra não precisa de segunda varredura.
        if any(r in outra for outra in areas):
            continue
        areas = [outra for outra in areas if outra not in r]
        areas.append(r)
    return areas


def qrcodes_da_pagina(
    pagina: pymupdf.Page, numero: int | None = None
) -> list[QrEncontrado]:
    """Os QR codes da página, com a caixa no espaço da página exibida."""
    achados: list[QrEncontrado] = []
    for area in _areas_a_varrer(pagina):
        dpi = DPI_QR
        pixels = area.width * area.height * (dpi / 72.0) ** 2
        if pixels > _MAXIMO_PIXELS:
            dpi = int(dpi * math.sqrt(_MAXIMO_PIXELS / pixels))
        # get_pixmap renderiza a página exibida; o clip está nesse espaço.
        pix = pagina.get_pixmap(
            dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False, clip=area
        )
        largura, altura = pix.width, pix.height
        amostras = pix.samples
        if pix.stride != largura:
            amostras = b"".join(
                amostras[y * pix.stride : y * pix.stride + largura]
                for y in range(altura)
            )
        binario = amostras.translate(_BINARIO)
        escala = 72.0 / dpi
        for x0, y0, x1, y1, m in _qrs_na_imagem(binario, largura, altura):
            caixa = (
                pymupdf.Rect(
                    area.x0 + x0 * escala,
                    area.y0 + y0 * escala,
                    area.x0 + x1 * escala,
                    area.y0 + y1 * escala,
                )
                & pagina.rect
            )
            if caixa.is_empty:
                continue
            if any(caixa.intersects(pymupdf.Rect(q.caixa)) for q in achados):
                continue
            achados.append(
                QrEncontrado(
                    pagina=pagina.number if numero is None else numero,
                    caixa=(caixa.x0, caixa.y0, caixa.x1, caixa.y1),
                    modulo=m * escala,
                )
            )
    return achados


def qrcodes_do_documento(caminho: str | Path) -> dict[int, list[QrEncontrado]]:
    """``{pagina: [QR...]}``; toda página aparece, mesmo sem QR."""
    with pymupdf.open(str(caminho)) as documento:
        return {
            numero: qrcodes_da_pagina(documento[numero], numero)
            for numero in range(documento.page_count)
        }
