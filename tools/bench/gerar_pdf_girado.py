"""Gera um PDF sintético para testar, na interface, a Fase 18.

Cinco páginas:

1. sem rotação;
2. ``/Rotate 90``;
3. ``/Rotate 180``;
4. ``/Rotate 270``;
5. só imagem (como um digitalizado), ``/Rotate 90``.

Cada página de texto tem a palavra ``SEGREDO-MANUAL-XYZ``, que nenhum
detector pega (para ser tarjada à mão), e um CPF de exemplo. A página 1 tem
também uma nota de comentário com o CPF, e o documento tem um marcador com o
CPF no título: os dois têm de sumir no PDF exportado.

Uso::

    .venv\\Scripts\\python.exe tools\\bench\\gerar_pdf_girado.py C:\\algum\\lugar\\teste_girado.pdf
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw

CPF = "529.982.247-25"
ALVO = "SEGREDO-MANUAL-XYZ"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    destino = Path(sys.argv[1])
    documento = pymupdf.open()
    for rotacao in (0, 90, 180, 270):
        pagina = documento.new_page()
        pagina.insert_text(
            (72, 120), f"Pagina com /Rotate {rotacao}", fontname="helv", fontsize=16
        )
        pagina.insert_text((72, 300), ALVO, fontname="helv", fontsize=14)
        pagina.insert_text(
            (72, 400), f"Requerente inscrito no CPF {CPF}.", fontname="helv"
        )
        pagina.set_rotation(rotacao)
    imagem = Image.new("L", (1240, 1754), 255)
    desenho = ImageDraw.Draw(imagem)
    desenho.rectangle((150, 600, 1090, 900), fill=90)
    desenho.text((160, 610), "AREA PARA TARJA MANUAL", fill=0)
    dados = io.BytesIO()
    imagem.save(dados, format="PNG")
    pagina = documento.new_page()
    pagina.insert_image(pagina.rect, stream=dados.getvalue())
    pagina.set_rotation(90)

    documento[0].add_text_annot((450, 150), f"Conferir CPF {CPF}")
    documento.set_toc([[1, f"Ficha do CPF {CPF}", 1]])
    documento.save(destino)
    documento.close()
    print(destino)


if __name__ == "__main__":
    main()
