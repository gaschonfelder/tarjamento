"""Fase 21 (A10): quantas regiões de imagem a mais vão para o OCR.

Não roda OCR nem mostra conteúdo: só conta, por PDF, as regiões que o limite
antigo (2% da página) e o novo (0,2% e 6 pt de altura) mandariam ao OCR.
Cada região a mais custa pelo menos ~0,5 s (AUDITORIA A22).

Uso: uv run python tools/fase21/regioes.py <arquivo.pdf ou pasta> [...]
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

from redator.ocr import hibrido


def contar(caminho: Path) -> tuple[int, int, int]:
    antes = depois = 0
    with pymupdf.open(caminho) as doc:
        if doc.needs_pass:
            return doc.page_count, -1, -1
        for pagina in doc:
            depois += len(hibrido._regioes_de_imagem(pagina))
            original = hibrido.AREA_MINIMA_IMAGEM, hibrido.ALTURA_MINIMA_IMAGEM
            hibrido.AREA_MINIMA_IMAGEM, hibrido.ALTURA_MINIMA_IMAGEM = 0.02, 0.0
            try:
                antes += len(hibrido._regioes_de_imagem(pagina))
            finally:
                hibrido.AREA_MINIMA_IMAGEM, hibrido.ALTURA_MINIMA_IMAGEM = original
        return doc.page_count, antes, depois


def main() -> None:
    arquivos: list[Path] = []
    for arg in sys.argv[1:]:
        p = Path(arg)
        arquivos += sorted(p.glob("*.pdf")) if p.is_dir() else [p]
    print(f"{'arquivo':<40} {'pags':>5} {'antes':>6} {'depois':>6} {'a mais':>7}")
    for f in arquivos:
        try:
            paginas, antes, depois = contar(f)
        except (RuntimeError, ValueError) as erro:  # PDF corrompido: segue
            print(f"{f.name[:40]:<40} nao abriu ({type(erro).__name__})")
            continue
        if antes < 0:
            print(f"{f.name[:40]:<40} {paginas:>5} protegido por senha, pulado")
            continue
        print(
            f"{f.name[:40]:<40} {paginas:>5} {antes:>6} {depois:>6} {depois - antes:>7}"
        )


if __name__ == "__main__":
    main()
