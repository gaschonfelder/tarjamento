"""Gera 3 PDFs SINTETICOS de 70 paginas para medir o redator.

Nenhum dado real: nomes inventados, numeros gerados aleatoriamente (semente
fixa) e conferidos pelos validadores do proprio projeto, dominio de e-mail
"exemplo.gov.br".

- digital_70.pdf      : so camada de texto (caminho extract_pdf).
- digitalizado_70.pdf : so imagem JPEG 200 dpi, sem texto (caminho OCR de pagina inteira).
- misto_70.pdf        : paginas pares nativas com brasao (imagem 2,6% da pagina),
                        impares digitalizadas com carimbo nativo no rodape
                        (caminho hibrido, como o 1Doc).
"""

from __future__ import annotations

import io
import random
import sys
import textwrap
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from redator.validators import (
    is_valid_cnpj,
    is_valid_cpf,
    is_valid_pis,
    is_valid_processo_cnj,
)

RNG = random.Random(20261210)
A4 = (595.0, 842.0)
MARGEM = 60.0
FONTE = 10.0
ENTRE = 13.0

NOMES = [
    "Aurelio",
    "Benedita",
    "Cassiano",
    "Dirce",
    "Eustaquio",
    "Filomena",
    "Gumercindo",
    "Hermengarda",
    "Ildefonso",
    "Jucelina",
    "Lindolfo",
    "Marcolina",
    "Nestor",
    "Odete",
]
SOBRENOMES = [
    "Ficticio",
    "Exemplar",
    "Modelo",
    "Simulado",
    "Amostra",
    "Teste",
    "Padrao",
    "Generico",
    "Inventado",
    "Hipotetico",
]


def _com_dv(n: int, valida) -> str:
    while True:
        base = "".join(str(RNG.randint(0, 9)) for _ in range(n - 2))
        for dv in range(100):
            cand = f"{base}{dv:02d}"
            if valida(cand):
                return cand


def cpf() -> str:
    d = _com_dv(11, is_valid_cpf)
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"


def cnpj() -> str:
    d = _com_dv(14, is_valid_cnpj)
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"


def pis() -> str:
    while True:
        base = "".join(str(RNG.randint(0, 9)) for _ in range(10))
        for dv in range(10):
            if is_valid_pis(base + str(dv)):
                d = base + str(dv)
                return f"{d[:3]}.{d[3:8]}.{d[8:10]}-{d[10]}"


def processo() -> str:
    while True:
        seq = "".join(str(RNG.randint(0, 9)) for _ in range(7))
        resto = (
            "2025"
            + "8"
            + "26"
            + "0"
            + "".join(str(RNG.randint(0, 9)) for _ in range(3))
        )
        for dv in range(100):
            d = f"{seq}{dv:02d}{resto}"
            if is_valid_processo_cnj(d):
                return f"{d[:7]}-{d[7:9]}.{d[9:13]}.{d[13]}.{d[14:16]}.{d[16:]}"


def nome() -> str:
    return f"{RNG.choice(NOMES)} {RNG.choice(SOBRENOMES)} {RNG.choice(SOBRENOMES)}"


def telefone() -> str:
    return f"(15) 9{RNG.randint(1000, 9999)}-{RNG.randint(1000, 9999)}"


def cep() -> str:
    return f"18{RNG.randint(0, 999):03d}-{RNG.randint(0, 999):03d}"


def rg() -> str:
    return f"{RNG.randint(10, 59)}.{RNG.randint(100, 999)}.{RNG.randint(100, 999)}-{RNG.randint(0, 9)}"


def valor() -> str:
    v = RNG.randint(10000, 999999)
    inteiro = f"{v // 100:,}".replace(",", ".")
    return f"{inteiro},{v % 100:02d}"


FILLER = (
    "Considerando o disposto na legislacao municipal vigente e nos autos do expediente em "
    "epigrafe, a comissao examinou a documentacao apresentada, verificou a regularidade "
    "fiscal e trabalhista e opinou pelo prosseguimento do feito, observados os prazos e as "
    "formalidades legais aplicaveis a especie, nos termos do parecer juridico anexo."
)


def paragrafos(n: int) -> list[str]:
    p = nome()
    blocos = [
        f"PREFEITURA MUNICIPAL DE EXEMPLOPOLIS - Processo Administrativo no 2026/{n + 1:05d}",
        "",
        (
            f"Requerente: {p}, portador do CPF {cpf()}, RG {rg()} SSP/SP, nascido em "
            f"{RNG.randint(1, 28):02d}/{RNG.randint(1, 12):02d}/{RNG.randint(1950, 2000)}, "
            f"residente na Rua das Acacias, no {RNG.randint(1, 999)}, Jardim Europa, "
            f"Exemplopolis/SP, CEP {cep()}, telefone {telefone()}, e-mail "
            f"{p.split()[0].lower()}.{p.split()[1].lower()}@exemplo.gov.br."
        ),
        "",
        FILLER + " " + FILLER,
        "",
        (
            f"A empresa contratada, inscrita no CNPJ {cnpj()}, indicou para recebimento a "
            f"agencia {RNG.randint(1000, 9999)}-{RNG.randint(0, 9)}, conta corrente "
            f"{RNG.randint(10000, 99999)}-{RNG.randint(0, 9)}, e o servidor responsavel, PIS "
            f"{pis()}, atestou a execucao. Autos judiciais relacionados: processo {processo()}."
        ),
        "",
        FILLER,
        "",
        (
            f"Codigo interno {RNG.randint(10**10, 10**11 - 1)}; lote {RNG.randint(100, 999)}; "
            f"protocolo {RNG.randint(1000, 9999)}/2026. Valor global de R$ {valor()}."
        ),
        "",
        FILLER + " " + FILLER,
    ]
    linhas: list[str] = []
    for b in blocos:
        linhas.extend(textwrap.wrap(b, 98) if b else [""])
    return linhas


def desenhar_pagina_nativa(
    doc: pymupdf.Document, n: int, *, brasao: bytes | None
) -> None:
    pg = doc.new_page(width=A4[0], height=A4[1])
    y = MARGEM + 20
    if brasao is not None:
        pg.insert_image(pymupdf.Rect(MARGEM, 20, MARGEM + 160, 100), stream=brasao)
        y = 120
    for linha in paragrafos(n):
        pg.insert_text((MARGEM, y), linha, fontname="helv", fontsize=FONTE)
        y += ENTRE
    if n % 3 == 0:  # tabela posicionada por coordenada (uma celula por insert_text)
        y += ENTRE
        cols = (MARGEM, MARGEM + 190, MARGEM + 300, MARGEM + 400)
        for c, t in zip(cols, ("Nome", "CPF", "Matricula", "Valor (R$)")):
            pg.insert_text((c, y), t, fontname="hebo", fontsize=FONTE)
        y += ENTRE
        for _ in range(12):
            for c, t in zip(
                cols, (nome(), cpf(), str(RNG.randint(10000, 99999)), valor())
            ):
                pg.insert_text((c, y), t, fontname="helv", fontsize=FONTE)
            y += ENTRE


def brasao_png() -> bytes:
    img = Image.new("RGB", (480, 240), "white")
    d = ImageDraw.Draw(img)
    d.ellipse((10, 10, 230, 230), outline="navy", width=8)
    fonte = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 34)
    d.text((250, 70), "PREFEITURA", fill="navy", font=fonte)
    d.text((250, 120), "EXEMPLOPOLIS", fill="navy", font=fonte)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def escanear(pagina_nativa: pymupdf.Page, dpi: int = 200) -> bytes:
    pix = pagina_nativa.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    img = img.rotate(0.4, fillcolor=255, resample=Image.BICUBIC).filter(
        ImageFilter.GaussianBlur(0.6)
    )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75)
    return buf.getvalue()


def main(destino: Path) -> None:
    destino.mkdir(parents=True, exist_ok=True)
    n_pag = 70

    digital = pymupdf.open()
    for n in range(n_pag):
        desenhar_pagina_nativa(digital, n, brasao=None)
    digital.save(str(destino / "digital_70.pdf"), garbage=3, deflate=True)

    scan = pymupdf.open()
    for n in range(n_pag):
        pg = scan.new_page(width=A4[0], height=A4[1])
        pg.insert_image(pg.rect, stream=escanear(digital[n]))
    scan.save(str(destino / "digitalizado_70.pdf"), garbage=3, deflate=True)

    brasao = brasao_png()
    misto = pymupdf.open()
    for n in range(n_pag):
        if n % 2 == 0:
            desenhar_pagina_nativa(misto, n, brasao=brasao)
        else:
            pg = misto.new_page(width=A4[0], height=A4[1])
            pg.insert_image(pg.rect, stream=escanear(digital[n]))
            pg.insert_text(
                (MARGEM, A4[1] - 15),
                f"Documento digitalizado - Protocolo {n}/2026 - pagina {n + 1}",
                fontname="helv",
                fontsize=7,
            )
    misto.save(str(destino / "misto_70.pdf"), garbage=3, deflate=True)
    digital.close()
    scan.close()
    misto.close()
    for f in sorted(destino.glob("*_70.pdf")):
        print(f.name, f.stat().st_size // 1024, "KiB")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
