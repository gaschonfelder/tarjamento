"""Vetores de vazamento da auditoria: o que sobrevive a redigir_pdf e se a verificação acusa.

Script da auditoria (casos A a I de AUDITORIA.md), copiado para cá na Fase 18
para refazer o "antes × depois". Tudo sintético: o CPF de exemplo
(529.982.247-25) é o clássico de documentação. Grava os PDFs gerados e o
``resultado.json`` em ``<pasta>``; nenhum PDF fica no repositório.

Uso::

    .venv\\Scripts\\python.exe tools\\bench\\bench_vazamentos.py <pasta>
    .venv\\Scripts\\python.exe tools\\bench\\bench_vazamentos.py <pasta> --codigo <src de outra copia>

O caso F (tarja manual em página girada) passa as caixas pelo mesmo caminho
da exportação: com a conversão de ``redator.api.app`` (Fase 18), se ela
existir no código medido; sem ela, como o ``app.py`` antigo fazia, direto
para ``redigir_pdf``.
"""

from __future__ import annotations

import argparse
import inspect
import io
import json
import logging
import sys
import uuid
from pathlib import Path
from typing import Any

_argumentos = argparse.ArgumentParser(description=__doc__.splitlines()[0])
_argumentos.add_argument("pasta", type=Path)
_argumentos.add_argument(
    "--codigo", type=Path, help="pasta src de outra cópia do projeto (antes)"
)
ARGS = _argumentos.parse_args()
if ARGS.codigo:
    sys.path.insert(0, str(ARGS.codigo.resolve()))

import pymupdf
from PIL import Image, ImageDraw, ImageFont

from redator.api import app as modulo_app
from redator.api.config import Config
from redator.api.jobs import processar_documento
from redator.api.storage import Armazenamento
from redator.detectors import TODOS_DETECTORES
from redator.ocr import extrair_documento
from redator.pdf import process_pdf
from redator.perfil import AcaoRedacao, EntidadeComAcao
from redator.redacao import redigir_pdf

logging.getLogger().addHandler(logging.NullHandler())
CPF = "529.982.247-25"
D: Path = ARGS.pasta
D.mkdir(parents=True, exist_ok=True)
R: dict[str, Any] = {}


def pipeline(entrada: Path, manuais: dict | None = None) -> tuple[dict, Path, Any]:
    ext = extrair_documento(entrada)
    ents = process_pdf(entrada, list(TODOS_DETECTORES), extrator=lambda _: ext)
    saida = entrada.with_name(entrada.stem + "_redigido.pdf")
    por_pag = {
        p: [EntidadeComAcao(e, AcaoRedacao.TARJAR) for e in es]
        for p, es in ents.items()
        if es
    }
    rel = redigir_pdf(entrada, saida, por_pag, redacoes_manuais_por_pagina=manuais)
    return ents, saida, rel


def pipeline_da_exportacao(entrada: Path, na_tela: dict) -> tuple[Path, Any]:
    """Tarja manual como a exportação faz, no código que estiver sendo medido."""
    ext = extrair_documento(entrada)
    ents = process_pdf(entrada, list(TODOS_DETECTORES), extrator=lambda _: ext)
    saida = entrada.with_name(entrada.stem + "_redigido.pdf")
    por_pag = {
        p: [EntidadeComAcao(e, AcaoRedacao.TARJAR) for e in es]
        for p, es in ents.items()
        if es
    }
    converter = getattr(modulo_app, "_manuais_sem_rotacao", None)
    extras: dict[str, Any] = {}
    if "tarjas_manuais_na_tela" in inspect.signature(redigir_pdf).parameters:
        extras["tarjas_manuais_na_tela"] = na_tela
    manuais = converter(entrada, na_tela) if converter else na_tela
    rel = redigir_pdf(
        entrada, saida, por_pag, redacoes_manuais_por_pagina=manuais, **extras
    )
    return saida, rel


def base_doc(
    texto: str = "Despacho de rotina, sem dado pessoal no corpo.",
) -> tuple[pymupdf.Document, pymupdf.Page]:
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 100), texto, fontname="helv", fontsize=11)
    return doc, pg


def tudo_texto(caminho: Path) -> str:
    """Texto por todos os meios: corpo sem recorte, anotações, marcadores."""
    with pymupdf.open(str(caminho)) as doc:
        partes = []
        for pg in doc:
            partes.append(
                pg.get_text(
                    "text", flags=pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_MEDIABOX_CLIP
                )
            )
            partes += [a.info.get("content", "") for a in pg.annots()]
        partes += [t[1] for t in doc.get_toc()]
        return "\n".join(partes)


def caso(
    nome: str, entrada: Path, manuais: dict | None = None, extra: Any = None
) -> None:
    ents, saida, rel = pipeline(entrada, manuais)
    texto = tudo_texto(saida)
    r = {
        "detectado_na_entrada": sum(len(v) for v in ents.values()),
        "cpf_ainda_no_arquivo_redigido": CPF in texto
        or CPF.replace(".", "").replace("-", "") in texto,
        "verificacao_aprovou": rel.verificacao.aprovado,
        "vazamentos": [v.origem for v in rel.verificacao.vazamentos],
    }
    if extra:
        r.update(extra(saida))
    R[nome] = r


# A. anotação de comentário (nota) e FreeText com CPF, longe do corpo
doc, pg = base_doc()
pg.add_text_annot((400, 300), f"Conferir CPF {CPF} do requerente")
pg.add_freetext_annot(pymupdf.Rect(72, 400, 400, 430), f"Obs.: CPF {CPF}", fontsize=10)
doc.save(str(D / "a_anotacoes.pdf"))
doc.close()
caso("anotacao_comentario_e_freetext", D / "a_anotacoes.pdf")

# B. miniatura /Thumb da página com o conteúdo original
doc, pg = base_doc(f"Requerente inscrito no CPF {CPF}.")
pix = pg.get_pixmap(dpi=40)
xref_pg = pg.xref
lixo = doc.new_page()
xref_img = lixo.insert_image(lixo.rect, stream=pix.tobytes("png"))
doc.xref_set_key(xref_pg, "Thumb", f"{xref_img} 0 R")
doc.delete_page(1)
doc.save(str(D / "b_thumb.pdf"))
doc.close()


def _thumb(s: Path) -> dict:
    with pymupdf.open(str(s)) as d:
        return {"thumb_sobrevive": d.xref_get_key(d[0].xref, "Thumb")[0] != "null"}


with pymupdf.open(str(D / "b_thumb.pdf")) as _d:
    R["miniatura_thumb_entrada_tem_thumb"] = (
        _d.xref_get_key(_d[0].xref, "Thumb")[0] != "null"
    )
caso("miniatura_thumb", D / "b_thumb.pdf", extra=_thumb)

# C. texto fora da área visível (fora do MediaBox) e fora do CropBox
doc, pg = base_doc()
pg.insert_text((650, 200), f"CPF {CPF}", fontname="helv", fontsize=11)
doc.save(str(D / "c_fora_mediabox.pdf"))
doc.close()
caso("texto_fora_do_mediabox", D / "c_fora_mediabox.pdf")
doc, pg = base_doc()
pg.insert_text((72, 780), f"CPF {CPF}", fontname="helv", fontsize=11)
pg.set_cropbox(pymupdf.Rect(0, 0, 595, 600))
doc.save(str(D / "c_fora_cropbox.pdf"))
doc.close()
caso("texto_fora_do_cropbox", D / "c_fora_cropbox.pdf")

# D. marcador (outline) com CPF no título
doc, pg = base_doc()
doc.set_toc([[1, f"Ficha do requerente CPF {CPF}", 1]])
doc.save(str(D / "d_marcador.pdf"))
doc.close()
caso("marcador_outline", D / "d_marcador.pdf")

# E. texto invisível (render mode 3), como a camada de OCR de um PDF pesquisável
doc, pg = base_doc()
pg.insert_text((72, 200), f"CPF {CPF}", fontname="helv", fontsize=11, render_mode=3)
doc.save(str(D / "e_invisivel.pdf"))
doc.close()
caso("texto_invisivel_render3", D / "e_invisivel.pdf")

# F. página girada 90 graus + tarja MANUAL desenhada na tela (coordenadas visíveis)
doc = pymupdf.open()
pg = doc.new_page()
pg.insert_text((72, 300), "SEGREDO-MANUAL-XYZ", fontname="helv", fontsize=14)
alvo = pg.search_for("SEGREDO-MANUAL-XYZ")[0]
pg.set_rotation(90)
visivel = alvo * pg.rotation_matrix  # o que a interface mostra e devolve
doc.save(str(D / "f_girada.pdf"))
doc.close()
saida, rel = pipeline_da_exportacao(D / "f_girada.pdf", {0: [tuple(visivel)]})
with pymupdf.open(str(saida)) as s:
    sobrou = "SEGREDO-MANUAL-XYZ" in s[0].get_text()
R["tarja_manual_em_pagina_girada_90"] = {
    "texto_alvo_ainda_no_arquivo": sobrou,
    "verificacao_aprovou": rel.verificacao.aprovado,
}
doc = pymupdf.open()
pg = doc.new_page()
pg.insert_text((72, 300), "SEGREDO-MANUAL-XYZ", fontname="helv", fontsize=14)
alvo = pg.search_for("SEGREDO-MANUAL-XYZ")[0]
doc.save(str(D / "f_reta.pdf"))
doc.close()
saida, rel = pipeline_da_exportacao(D / "f_reta.pdf", {0: [tuple(alvo)]})
with pymupdf.open(str(saida)) as s:
    R["tarja_manual_em_pagina_sem_rotacao"] = {
        "texto_alvo_ainda_no_arquivo": "SEGREDO-MANUAL-XYZ" in s[0].get_text(),
        "verificacao_aprovou": rel.verificacao.aprovado,
    }

# G. imagem pequena (< 2% da página) com CPF: não vai ao OCR
img = Image.new("RGB", (900, 90), "white")
ImageDraw.Draw(img).text(
    (10, 15),
    f"CPF {CPF}",
    fill="black",
    font=ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 52),
)
buf = io.BytesIO()
img.save(buf, format="PNG")
doc, pg = base_doc("Corpo do despacho em texto nativo.")
# 240x24 pt = 1,15% da página
pg.insert_image(pymupdf.Rect(72, 300, 312, 324), stream=buf.getvalue())
doc.save(str(D / "g_imagem_pequena.pdf"))
doc.close()
ents, _, rel = pipeline(D / "g_imagem_pequena.pdf")
R["cpf_em_imagem_pequena_1_15pct"] = {
    "detectado": sum(len(v) for v in ents.values()),
    "verificacao_aprovou": rel.verificacao.aprovado,
}


# H. PDF com senha de abertura, e PDF só com senha de dono (restrições)
def job(caminho: Path) -> dict:
    base = D / "jobs"
    jid = uuid.uuid4().hex
    with caminho.open("rb") as f:
        Armazenamento(base).criar(jid, f, 600)
    processar_documento(jid, Config(diretorio_base=base))
    e = Armazenamento(base).ler_estado(jid)
    assert e is not None
    erro = e.erro or ""
    return {
        "status": e.status.value,
        "erro_tem_caminho_do_servidor": "\\" in erro or "/" in erro,
        "erro_tem_job_id": jid in erro,
        "erro": erro,
    }


doc, pg = base_doc(f"CPF {CPF}")
doc.save(
    str(D / "h_senha.pdf"),
    encryption=pymupdf.PDF_ENCRYPT_AES_256,
    user_pw="abc",
    owner_pw="xyz",
)
doc.close()
R["pdf_com_senha_de_abertura"] = job(D / "h_senha.pdf")
doc, pg = base_doc(f"CPF {CPF}")
doc.save(
    str(D / "h_dono.pdf"),
    encryption=pymupdf.PDF_ENCRYPT_AES_256,
    owner_pw="xyz",
    permissions=pymupdf.PDF_PERM_PRINT,
)
doc.close()
_, saida, rel = pipeline(D / "h_dono.pdf")
with pymupdf.open(str(saida)) as s:
    R["pdf_so_senha_de_dono"] = {
        "redigido_continua_criptografado": s.is_encrypted
        or bool(s.metadata.get("encryption")),
        "verificacao_aprovou": rel.verificacao.aprovado,
    }
R["pdf_so_senha_de_dono"]["job"] = job(D / "h_dono.pdf")

# I. arquivo truncado/corrompido e PDF sem páginas válidas
bruto = (D / "a_anotacoes.pdf").read_bytes()
(D / "i_truncado.pdf").write_bytes(bruto[: len(bruto) // 3])
R["pdf_truncado"] = job(D / "i_truncado.pdf")
(D / "i_vazio.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
R["pdf_sem_paginas"] = job(D / "i_vazio.pdf")

(D / "resultado.json").write_text(json.dumps(R, indent=1), encoding="utf-8")
print(json.dumps(R, indent=1))
