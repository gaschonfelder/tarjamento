"""Compara a assinatura de saída gravada por ``fase1_job.py``: referência x novos.

Uso (na raiz do repositório):

    uv run python tools/bench/fase1_comparar.py <referencia.json> <novo.json> [<novo.json> ...]

Para cada ``novo``, confere que o PDF é o mesmo (SHA-256) e conta, campo a
campo, as páginas cujo hash bate com a referência: ``text``, ``char_boxes``,
``low_confidence_words``, a origem (nativo/OCR) e a lista de entidades.
Imprime só contagens e números de página — nada do conteúdo.

Código de saída 0 se tudo bateu em todos; 1 se algo divergiu.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

CAMPOS = ("texto", "char_boxes", "low_confidence_words", "origem_ocr", "entidades")


def comparar(referencia: dict[str, Any], novo: dict[str, Any]) -> tuple[bool, str]:
    if referencia["pdf_sha256"] != novo["pdf_sha256"]:
        return False, "PDF diferente da referencia (SHA-256 nao bate)"
    if "assinatura" not in novo or "assinatura" not in referencia:
        return False, f"sem assinatura (status {novo.get('status')})"
    paginas_ref = referencia["assinatura"]["paginas"]
    paginas_novo = novo["assinatura"]["paginas"]
    if len(paginas_ref) != len(paginas_novo):
        return False, f"paginas: {len(paginas_novo)} contra {len(paginas_ref)}"
    partes = []
    divergentes: dict[str, list[int]] = {}
    for campo in CAMPOS:
        diferentes = [
            r["pagina"] + 1
            for r, n in zip(paginas_ref, paginas_novo, strict=True)
            if r[campo] != n[campo]
        ]
        partes.append(
            f"{campo} {len(paginas_ref) - len(diferentes)}/{len(paginas_ref)}"
        )
        if diferentes:
            divergentes[campo] = diferentes
    entidades = f"entidades {novo['entidades_total']} x {referencia['entidades_total']}"
    total_bate = referencia["assinatura"]["total"] == novo["assinatura"]["total"]
    ok = total_bate and not divergentes
    linha = " | ".join([*partes, entidades])
    if divergentes:
        linha += " | paginas divergentes: " + "; ".join(
            f"{campo}: {paginas}" for campo, paginas in divergentes.items()
        )
    return ok, linha


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    referencia = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    tudo_ok = True
    for caminho in sys.argv[2:]:
        novo = json.loads(Path(caminho).read_text(encoding="utf-8"))
        ok, linha = comparar(referencia, novo)
        tudo_ok &= ok
        print(
            f"{'IDENTICO ' if ok else 'DIVERGE  '} {novo['pdf']}"
            f" N={novo['workers_efetivo']}: {linha}"
        )
    sys.exit(0 if tudo_ok else 1)


if __name__ == "__main__":
    main()
