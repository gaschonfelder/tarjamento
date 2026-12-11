"""Fase 2: vetores de vazamento de A02, A03 e A19 — o que sobra no PDF exportado.

Tudo sintético. O CPF de exemplo (529.982.247-25) é o clássico de
documentação; o "SEGREDO" é uma palavra sem dado pessoal, que só a tarja
manual cobre. Derivado de ``bench_vazamentos.py`` da auditoria, com:

- o caso F (tarja manual em página girada) pela API de verdade
  (``POST .../exportar``), nas rotações 0, 90, 180 e 270, em texto nativo e
  numa página só de imagem — é no ``exportar`` que a conversão acontece;
- nota, anotação visual, FreeText, marcador, miniatura e link, cada um
  conferido no PDF SALVO e reaberto, inclusive nos objetos e streams soltos;
- os erros de PDF quebrado (A19), sem imprimir a mensagem quando ela traz
  caminho ou job_id.

Uso (na raiz do repositório)::

    uv run python tools/bench/fase2_vazamentos.py <pasta> [--codigo DIR]

``--codigo DIR`` importa ``redator`` de ``DIR`` (uma cópia do código antigo),
para medir o "antes".
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import uuid
from pathlib import Path
from typing import Any

import pymupdf

CPF = "529.982.247-25"
CPF_DIGITOS = re.sub(r"\D", "", CPF)
SEGREDO = "SEGREDO-MANUAL-XYZ"
LOCAL = ("127.0.0.1", 50000)


# --------------------------------------------------------------------------- #
# o que sobra no arquivo
# --------------------------------------------------------------------------- #


def _texto_bruto(caminho: Path) -> str:
    """Todo texto alcançável: páginas sem recorte, anotações, marcadores,
    o fonte de todo objeto e todo stream decodificado."""
    with pymupdf.open(str(caminho)) as doc:
        partes: list[str] = []
        for pagina in doc:
            partes.append(
                pagina.get_text(
                    "text",
                    flags=pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_MEDIABOX_CLIP,
                )
            )
            for anotacao in pagina.annots():
                info = anotacao.info
                partes += [info.get(k, "") for k in ("content", "title", "subject")]
        partes += [item[1] for item in doc.get_toc()]
        for xref in range(1, doc.xref_length()):
            partes.append(doc.xref_object(xref))
            if doc.xref_is_stream(xref):
                try:
                    partes.append(doc.xref_stream(xref).decode("latin-1"))
                except Exception:  # noqa: BLE001, S112 — stream ilegível não conta
                    continue
        return "\n".join(partes)


def cpf_no_arquivo(caminho: Path) -> bool:
    bruto = _texto_bruto(caminho)
    utf16 = "".join(f"00{ord(c):02X}" for c in CPF)  # string hex UTF-16BE
    return CPF in bruto or CPF_DIGITOS in bruto or utf16 in bruto.upper()


# --------------------------------------------------------------------------- #
# pipelines
# --------------------------------------------------------------------------- #


def redigir_tudo(entrada: Path) -> dict[str, Any]:
    """Detecta e tarja TUDO, direto em ``redigir_pdf`` (A03 vive ali)."""
    from redator.detectors import TODOS_DETECTORES
    from redator.ocr import extrair_documento
    from redator.pdf import process_pdf
    from redator.perfil import AcaoRedacao, EntidadeComAcao
    from redator.redacao import redigir_pdf

    extraido = extrair_documento(entrada)
    entidades = process_pdf(
        entrada, list(TODOS_DETECTORES), extrator=lambda _: extraido
    )
    saida = entrada.with_name(entrada.stem + "_redigido.pdf")
    por_pagina = {
        pagina: [EntidadeComAcao(e, AcaoRedacao.TARJAR) for e in lista]
        for pagina, lista in entidades.items()
        if lista
    }
    relatorio = redigir_pdf(entrada, saida, por_pagina)
    return {
        "detectado_na_entrada": sum(len(v) for v in entidades.values()),
        "cpf_ainda_no_arquivo_redigido": cpf_no_arquivo(saida),
        "verificacao_aprovou": relatorio.verificacao.aprovado,
        "vazamentos": sorted({v.origem for v in relatorio.verificacao.vazamentos}),
        "_saida": saida,
    }


class _Sincrono:
    def __init__(self, config: Any) -> None:
        self._config = config

    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        from redator.api.jobs import processar_documento

        processar_documento(job_id, self._config)

    def encerrar(self) -> None:
        pass


def exportar_pela_api(
    pdf: Path, base: Path, manuais: list[tuple[int, tuple[float, float, float, float]]]
) -> tuple[int, Any]:
    """Upload, processamento e exportação pela API, tarjando tudo.

    ``manuais`` são tarjas manuais em coordenadas VISÍVEIS, como a tela de
    revisão as manda. Devolve ``(status, bytes do PDF ou corpo do erro)``.
    """
    from fastapi.testclient import TestClient

    from redator.api.acesso import Acesso
    from redator.api.app import criar_app
    from redator.api.config import Config

    config = Config(diretorio_base=base)
    app = criar_app(config, _Sincrono(config), acesso=Acesso())
    with TestClient(app, client=LOCAL) as cliente:
        with pdf.open("rb") as arquivo:
            resposta = cliente.post(
                "/api/documentos",
                files={"arquivo": ("documento.pdf", arquivo, "application/pdf")},
            )
        job_id = resposta.json()["id"]
        estado = cliente.get(f"/api/documentos/{job_id}").json()
        decisoes: list[dict[str, Any]] = [
            {"entidade_id": e["id"], "pagina": p["numero"], "acao": "TARJAR"}
            for p in estado.get("paginas") or []
            for e in p["entidades"]
        ]
        decisoes += [
            {
                "entidade_id": f"manual-{indice}",
                "pagina": pagina,
                "acao": "TARJAR",
                "bboxes": [list(caixa)],
            }
            for indice, (pagina, caixa) in enumerate(manuais)
        ]
        resposta = cliente.post(
            f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
        )
        if resposta.status_code == 200:
            return 200, resposta.content
        return resposta.status_code, resposta.json()


def _origens(corpo: Any) -> list[str]:
    detalhe = corpo.get("detail") if isinstance(corpo, dict) else None
    if isinstance(detalhe, dict):
        return sorted({v["origem"] for v in detalhe.get("vazamentos", [])})
    return []


# --------------------------------------------------------------------------- #
# casos
# --------------------------------------------------------------------------- #


def _doc_base(texto: str = "Despacho de rotina, sem dado pessoal no corpo."):
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_text((72, 100), texto, fontname="helv", fontsize=11)
    return doc, pagina


def caso_nota(d: Path) -> dict[str, Any]:
    doc, pagina = _doc_base()
    nota = pagina.add_text_annot((400, 300), f"Conferir CPF {CPF} do requerente")
    nota.set_info(title="Fulano Revisor Ficticio", subject="conferencia")
    nota.update()
    doc.save(str(d / "nota.pdf"))
    doc.close()
    r = redigir_tudo(d / "nota.pdf")
    with pymupdf.open(str(r.pop("_saida"))) as s:
        r["anotacoes_na_saida"] = [t for _, t, _ in s[0].annot_xrefs()]
    return r


def caso_anotacao_visual(d: Path) -> dict[str, Any]:
    doc, pagina = _doc_base("Texto do corpo marcado pelo revisor.")
    alvo = pagina.search_for("Texto do corpo")[0]
    marca = pagina.add_highlight_annot(alvo)
    marca.set_info(
        content=f"ver CPF {CPF}", title="Fulano Revisor Ficticio", subject="s"
    )
    marca.set_popup(pymupdf.Rect(400, 100, 550, 200))
    marca.update()
    carimbo = pagina.add_stamp_annot(pymupdf.Rect(300, 500, 500, 560), stamp=0)
    carimbo.set_info(content=f"aprovado CPF {CPF}", title="Fulano Revisor Ficticio")
    carimbo.update()
    doc.save(str(d / "visual.pdf"))
    doc.close()
    r = redigir_tudo(d / "visual.pdf")
    with pymupdf.open(str(r.pop("_saida"))) as s:
        r["anotacoes_na_saida"] = [t for _, t, _ in s[0].annot_xrefs()]
        r["textos_nas_anotacoes"] = [
            bool(a.info.get("content") or a.info.get("title") or a.info.get("subject"))
            for a in s[0].annots()
        ]
    return r


def caso_freetext(d: Path) -> dict[str, Any]:
    doc, pagina = _doc_base()
    livre = pagina.add_freetext_annot(
        pymupdf.Rect(72, 400, 400, 430), f"Obs.: CPF {CPF}", fontsize=10
    )
    livre.update()
    sem_dado = pagina.add_freetext_annot(
        pymupdf.Rect(72, 600, 400, 630), "Observacao sem dado pessoal", fontsize=10
    )
    sem_dado.set_info(title="Fulano Revisor Ficticio")
    sem_dado.update()
    doc.save(str(d / "freetext.pdf"))
    doc.close()
    r = redigir_tudo(d / "freetext.pdf")
    with pymupdf.open(str(r.pop("_saida"))) as s:
        r["freetext_na_saida"] = [
            (a.info.get("content"), bool(a.info.get("title")))
            for a in s[0].annots()
            if a.type[0] == pymupdf.PDF_ANNOT_FREE_TEXT
        ]
    return r


def caso_marcador(d: Path) -> dict[str, Any]:
    doc, _ = _doc_base()
    doc.set_toc([[1, f"Ficha do requerente CPF {CPF}", 1]])
    doc.save(str(d / "marcador.pdf"))
    doc.close()
    r = redigir_tudo(d / "marcador.pdf")
    with pymupdf.open(str(r.pop("_saida"))) as s:
        r["marcadores_na_saida"] = len(s.get_toc())
    return r


def caso_miniatura(d: Path) -> dict[str, Any]:
    doc, pagina = _doc_base(f"Requerente inscrito no CPF {CPF}.")
    pixmap = pagina.get_pixmap(dpi=40)
    xref_pagina = pagina.xref
    lixo = doc.new_page()
    xref_imagem = lixo.insert_image(lixo.rect, stream=pixmap.tobytes("png"))
    doc.xref_set_key(xref_pagina, "Thumb", f"{xref_imagem} 0 R")
    doc.delete_page(1)
    doc.save(str(d / "miniatura.pdf"))
    doc.close()
    r = redigir_tudo(d / "miniatura.pdf")
    with pymupdf.open(str(r.pop("_saida"))) as s:
        r["thumb_sobrevive"] = s.xref_get_key(s[0].xref, "Thumb")[0] != "null"
    return r


def caso_link(d: Path) -> dict[str, Any]:
    doc, pagina = _doc_base()
    pagina.insert_text((72, 512), "clique aqui", fontname="helv", fontsize=11)
    pagina.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(72, 500, 140, 515),
            "uri": f"mailto:fulano.ficticio@exemplo.gov.br?subject=CPF%20{CPF}",
        }
    )
    pagina.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(72, 530, 140, 545),
            "uri": f"https://exemplo.gov.br/consulta?cpf={CPF_DIGITOS}",
        }
    )
    doc.save(str(d / "link.pdf"))
    doc.close()
    r = redigir_tudo(d / "link.pdf")
    with pymupdf.open(str(r.pop("_saida"))) as s:
        uris = [link.get("uri", "") for link in s[0].get_links()]
        r["links_na_saida"] = len(uris)
        r["cpf_em_uri_na_saida"] = any(CPF in u or CPF_DIGITOS in u for u in uris)
        r["email_em_uri_na_saida"] = any("fulano.ficticio@" in u for u in uris)
    return r


def _pagina_com_segredo(d: Path, nome: str, rotacao: int, *, imagem: bool):
    """Página com SEGREDO; com ``imagem``, só a foto dela (página digitalizada).

    Devolve ``(caminho, caixa visível do SEGREDO)``.
    """
    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_text((72, 300), SEGREDO, fontname="helv", fontsize=14)
    pagina.insert_text((72, 500), "Outro paragrafo legivel.", fontname="helv")
    alvo = pagina.search_for(SEGREDO)[0]
    if imagem:
        foto = pagina.get_pixmap(dpi=150)
        doc.close()
        doc = pymupdf.open()
        pagina = doc.new_page()
        pagina.insert_image(pagina.rect, stream=foto.tobytes("png"))
    pagina.set_rotation(rotacao)
    visivel = alvo * pagina.rotation_matrix
    caminho = d / f"{nome}.pdf"
    doc.save(str(caminho))
    doc.close()
    return caminho, tuple(round(v, 3) for v in visivel)


def caso_tarja_manual(d: Path, rotacao: int, *, imagem: bool) -> dict[str, Any]:
    nome = f"f_{'imagem' if imagem else 'texto'}_{rotacao}"
    entrada, visivel = _pagina_com_segredo(d, nome, rotacao, imagem=imagem)
    status, corpo = exportar_pela_api(entrada, d / f"jobs_{nome}", [(0, visivel)])
    r: dict[str, Any] = {"status_exportacao": status}
    if status != 200:
        r["origens_da_reprovacao"] = _origens(corpo)
        return r
    saida = d / f"{nome}_exportado.pdf"
    saida.write_bytes(corpo)
    with pymupdf.open(str(saida)) as s:
        pagina = s[0]
        r["texto_alvo_ainda_no_arquivo"] = SEGREDO in pagina.get_text()
        dentro = pymupdf.Rect(visivel) + (1, 1, -1, -1)
        pix = pagina.get_pixmap(dpi=72, clip=dentro)
        r["regiao_visivel_toda_preta"] = max(pix.samples) <= 16
    return r


def caso_erros_de_pdf(d: Path) -> dict[str, Any]:
    """A19: o ``erro`` do job, sem imprimir caminho nem job_id."""
    from redator.api.config import Config
    from redator.api.jobs import processar_documento
    from redator.api.storage import Armazenamento

    doc, _ = _doc_base(f"CPF {CPF}")
    doc.save(
        str(d / "senha.pdf"),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="abc",
        owner_pw="xyz",
    )
    doc.close()
    doc, _ = _doc_base()
    doc.save(str(d / "inteiro.pdf"))
    doc.close()
    inteiro = (d / "inteiro.pdf").read_bytes()
    (d / "truncado.pdf").write_bytes(inteiro[: len(inteiro) // 3])
    (d / "vazio_eof.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    (d / "zero_paginas.pdf").write_bytes(
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
        b"trailer<</Root 1 0 R>>\n%%EOF\n"
    )
    base = d / "jobs_erros"
    resultado: dict[str, Any] = {}
    for nome in ("senha", "truncado", "vazio_eof", "zero_paginas"):
        job_id = uuid.uuid4().hex
        with (d / f"{nome}.pdf").open("rb") as arquivo:
            Armazenamento(base).criar(job_id, arquivo, 600)
        processar_documento(job_id, Config(diretorio_base=base))
        estado = Armazenamento(base).ler_estado(job_id)
        assert estado is not None
        erro = estado.erro or ""
        tem_caminho = bool(re.search(r"[A-Za-z]:\\|[\\/]", erro))
        tem_job_id = job_id in erro or job_id[:8] in erro
        resultado[nome] = {
            "status": estado.status.value,
            "erro_tem_caminho": tem_caminho,
            "erro_tem_job_id": tem_job_id,
            "mensagem": erro if not (tem_caminho or tem_job_id) else "<omitida>",
        }
    return resultado


def main() -> None:
    argumentos = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    argumentos.add_argument("pasta", type=Path)
    argumentos.add_argument("--codigo", type=Path, default=None)
    opcoes = argumentos.parse_args()
    if opcoes.codigo is not None:
        sys.path.insert(0, str(opcoes.codigo.resolve()))
    logging.getLogger().addHandler(logging.NullHandler())
    logging.getLogger().setLevel(logging.CRITICAL + 1)
    import redator

    d = opcoes.pasta
    d.mkdir(parents=True, exist_ok=True)
    resultado: dict[str, Any] = {"codigo": str(Path(redator.__file__).parent)}
    resultado["nota"] = caso_nota(d)
    resultado["anotacao_visual"] = caso_anotacao_visual(d)
    resultado["freetext"] = caso_freetext(d)
    resultado["marcador"] = caso_marcador(d)
    resultado["miniatura"] = caso_miniatura(d)
    resultado["link"] = caso_link(d)
    for imagem in (False, True):
        for rotacao in (0, 90, 180, 270):
            chave = f"tarja_manual_{'imagem' if imagem else 'texto'}_rot{rotacao}"
            resultado[chave] = caso_tarja_manual(d, rotacao, imagem=imagem)
    resultado["erros_de_pdf"] = caso_erros_de_pdf(d)
    (d / "resultado.json").write_text(
        json.dumps(resultado, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(resultado, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
