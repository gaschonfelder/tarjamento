"""Nota, marcador, miniatura e o texto das anotações (A03, Fase 18).

Prova, sempre no PDF SALVO e reaberto, e não pela API do PyMuPDF sobre o
documento em memória:

- a nota de comentário, o marcador e a miniatura saem do arquivo, e o CPF
  deles não sobra em objeto nem em stream nenhum;
- as anotações que desenham ficam, com o mesmo desenho, sem texto;
- a verificação reprova se qualquer um deles sobreviver (sabotagem);
- um PDF sem nada disso sai idêntico ao de antes desta fase.

Tudo sintético. O CPF de exemplo é o clássico de documentação.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

import redator.redacao
from redator.detectors import TODOS_DETECTORES
from redator.pdf import process_pdf
from redator.perfil import AcaoRedacao, EntidadeComAcao
from redator.redacao import RelatorioRedacao, redigir_pdf
from redator.verificacao import verificar_redacao

CPF = "529.982.247-25"
DETECTORES = list(TODOS_DETECTORES)

_ANOTACAO_TEXT = 0
_ANOTACAO_POPUP = 16


def _base(caminho: Path, texto: str = "Despacho de rotina.") -> pymupdf.Document:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), texto, fontname="helv", fontsize=11)
    return documento


def _salvar(documento: pymupdf.Document, caminho: Path) -> Path:
    documento.save(caminho)
    documento.close()
    return caminho


def _redigir(entrada: Path, saida: Path) -> RelatorioRedacao:
    entidades = process_pdf(entrada, DETECTORES)
    por_pagina = {
        numero: [EntidadeComAcao(e, AcaoRedacao.TARJAR) for e in lista]
        for numero, lista in entidades.items()
        if lista
    }
    return redigir_pdf(entrada, saida, por_pagina)


def _cpf_em_algum_lugar(caminho: Path) -> bool:
    """O CPF em qualquer forma, em qualquer objeto ou stream do arquivo."""
    formas = [CPF, CPF.replace(".", "").replace("-", "")]
    utf16 = CPF.encode("utf-16-be")
    with pymupdf.open(caminho) as documento:
        for xref in range(1, documento.xref_length()):
            fonte = documento.xref_object(xref)
            if any(forma in fonte for forma in formas):
                return True
            if utf16.hex().upper() in fonte.upper():
                return True
            if documento.xref_is_stream(xref):
                dados = documento.xref_stream(xref) or b""
                if any(f.encode() in dados for f in formas) or utf16 in dados:
                    return True
    bruto = caminho.read_bytes()
    return any(forma.encode() in bruto for forma in formas)


def _tipos_de_anotacao(caminho: Path) -> list[int]:
    with pymupdf.open(caminho) as documento:
        return sorted(t for pagina in documento for _, t, _ in pagina.annot_xrefs())


def _origens(relatorio: RelatorioRedacao) -> list[str]:
    return [v.origem for v in relatorio.verificacao.vazamentos]


# --------------------------------------------------------------------------- #
# os três casos da auditoria
# --------------------------------------------------------------------------- #


def test_nota_com_cpf_sai_inteira_do_arquivo(tmp_path: Path) -> None:
    documento = _base(tmp_path / "nota.pdf")
    documento[0].add_text_annot((400, 300), f"Conferir CPF {CPF} do requerente")
    entrada = _salvar(documento, tmp_path / "nota.pdf")
    assert _cpf_em_algum_lugar(entrada), "premissa"

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert _tipos_de_anotacao(tmp_path / "saida.pdf") == []
    assert not _cpf_em_algum_lugar(tmp_path / "saida.pdf")
    assert relatorio.anotacoes_removidas >= 1
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def test_marcador_com_cpf_sai_do_arquivo(tmp_path: Path) -> None:
    documento = _base(tmp_path / "marcador.pdf")
    documento.set_toc([[1, f"Ficha do requerente CPF {CPF}", 1]])
    entrada = _salvar(documento, tmp_path / "marcador.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    with pymupdf.open(tmp_path / "saida.pdf") as saida:
        assert saida.get_toc() == []
        assert saida.xref_get_key(saida.pdf_catalog(), "Outlines")[0] == "null"
    assert not _cpf_em_algum_lugar(tmp_path / "saida.pdf")
    assert relatorio.marcadores_removidos
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def _pdf_com_miniatura(caminho: Path) -> Path:
    documento = _base(caminho, f"Requerente inscrito no CPF {CPF}.")
    pagina = documento[0]
    imagem = pagina.get_pixmap(dpi=40)
    xref_pagina = pagina.xref
    auxiliar = documento.new_page()
    xref_imagem = auxiliar.insert_image(auxiliar.rect, stream=imagem.tobytes("png"))
    documento.xref_set_key(xref_pagina, "Thumb", f"{xref_imagem} 0 R")
    documento.delete_page(1)
    return _salvar(documento, caminho)


def _imagens(caminho: Path) -> int:
    with pymupdf.open(caminho) as documento:
        return sum(
            1
            for xref in range(1, documento.xref_length())
            if documento.xref_get_key(xref, "Subtype")[1] == "/Image"
        )


def test_miniatura_sai_e_a_imagem_dela_tambem(tmp_path: Path) -> None:
    entrada = _pdf_com_miniatura(tmp_path / "miniatura.pdf")
    assert _imagens(entrada) == 1, "premissa: a unica imagem e a miniatura"

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    with pymupdf.open(tmp_path / "saida.pdf") as saida:
        assert saida.xref_get_key(saida[0].xref, "Thumb")[0] == "null"
    assert _imagens(tmp_path / "saida.pdf") == 0
    assert relatorio.miniaturas_removidas == 1
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


# --------------------------------------------------------------------------- #
# o que fica, e como fica
# --------------------------------------------------------------------------- #


def _pdf_com_anotacoes_visuais(caminho: Path) -> Path:
    documento = _base(caminho)
    pagina = documento[0]
    destaque = pagina.add_highlight_annot(pagina.search_for("Despacho")[0])
    destaque.set_info(content=f"CPF {CPF}", title="Revisora Sintetica", subject="Nota")
    destaque.set_popup(pymupdf.Rect(300, 300, 450, 400))
    destaque.update()
    carimbo = pagina.add_stamp_annot(pymupdf.Rect(300, 500, 500, 560), stamp=0)
    carimbo.set_info(content=f"Aprovado, CPF {CPF}")
    carimbo.update()
    tinta = pagina.add_ink_annot([[(100, 600), (150, 650), (200, 600)]])
    tinta.set_info(title="Assinante Sintetico")
    tinta.update()
    pagina.add_rect_annot(pymupdf.Rect(400, 650, 500, 700))  # sem texto nenhum
    return _salvar(documento, caminho)


def _render(caminho: Path) -> bytes:
    with pymupdf.open(caminho) as documento:
        return bytes(documento[0].get_pixmap(dpi=50).samples)


def test_anotacoes_que_desenham_ficam_sem_texto_e_sem_popup(tmp_path: Path) -> None:
    entrada = _pdf_com_anotacoes_visuais(tmp_path / "visuais.pdf")
    assert _ANOTACAO_POPUP in _tipos_de_anotacao(entrada), "premissa"

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    saida = tmp_path / "saida.pdf"
    assert _tipos_de_anotacao(saida) == sorted(
        [
            pymupdf.PDF_ANNOT_HIGHLIGHT,  # type: ignore[attr-defined]
            pymupdf.PDF_ANNOT_STAMP,  # type: ignore[attr-defined]
            pymupdf.PDF_ANNOT_INK,  # type: ignore[attr-defined]
            pymupdf.PDF_ANNOT_SQUARE,  # type: ignore[attr-defined]
        ]
    )
    with pymupdf.open(saida) as documento:
        for xref, _, _ in documento[0].annot_xrefs():
            for chave in ("Contents", "RC", "T", "Subj", "Popup"):
                assert documento.xref_get_key(xref, chave)[0] == "null", chave
    assert not _cpf_em_algum_lugar(saida)
    assert _render(saida) == _render(entrada), "o desenho nao pode mudar"
    assert relatorio.anotacoes_esvaziadas == 3  # o retangulo nao tinha texto
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def test_freetext_fica_com_o_texto_e_perde_o_autor(tmp_path: Path) -> None:
    documento = _base(tmp_path / "freetext.pdf")
    caixa = documento[0].add_freetext_annot(
        pymupdf.Rect(72, 400, 400, 430), "Observacao sem dado pessoal", fontsize=10
    )
    caixa.set_info(title="Autora Sintetica")
    caixa.update()
    entrada = _salvar(documento, tmp_path / "freetext.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    with pymupdf.open(tmp_path / "saida.pdf") as saida:
        ((xref, tipo, _),) = saida[0].annot_xrefs()
        assert tipo == pymupdf.PDF_ANNOT_FREE_TEXT  # type: ignore[attr-defined]
        assert "Observacao sem dado pessoal" in saida.xref_get_key(xref, "Contents")[1]
        assert saida.xref_get_key(xref, "T")[0] == "null"
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def test_anotacao_oculta_sai_mesmo_sendo_das_que_desenham(tmp_path: Path) -> None:
    documento = _base(tmp_path / "oculta.pdf")
    quadrado = documento[0].add_rect_annot(pymupdf.Rect(100, 100, 200, 200))
    quadrado.set_flags(pymupdf.PDF_ANNOT_IS_HIDDEN)  # type: ignore[attr-defined]
    quadrado.update()
    entrada = _salvar(documento, tmp_path / "oculta.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert _tipos_de_anotacao(tmp_path / "saida.pdf") == []
    assert relatorio.anotacoes_removidas == 1


def test_anotacao_inline_no_annots_sai(tmp_path: Path) -> None:
    """Invisível à API do PyMuPDF (``annot_xrefs`` dá xref 0), mas não ao leitor."""
    documento = _base(tmp_path / "inline.pdf")
    documento.xref_set_key(
        documento[0].xref,
        "Annots",
        f"[<</Type/Annot/Subtype/Text/Rect[10 10 30 30]/Contents(CPF {CPF})>>]",
    )
    entrada = _salvar(documento, tmp_path / "inline.pdf")
    assert _cpf_em_algum_lugar(entrada), "premissa"

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    with pymupdf.open(tmp_path / "saida.pdf") as saida:
        assert saida.xref_get_key(saida[0].xref, "Annots")[0] == "null"
    assert not _cpf_em_algum_lugar(tmp_path / "saida.pdf")
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def test_anexo_em_anotacao_sai_com_o_arquivo_embutido(tmp_path: Path) -> None:
    documento = _base(tmp_path / "anexo.pdf")
    documento[0].add_file_annot(
        pymupdf.Point(300, 300), f"CPF {CPF}".encode(), "ficha.txt"
    )
    entrada = _salvar(documento, tmp_path / "anexo.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert _tipos_de_anotacao(tmp_path / "saida.pdf") == []
    assert not _cpf_em_algum_lugar(tmp_path / "saida.pdf")
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def test_anotacao_com_outra_referencia_nao_sobrevive_ao_save(tmp_path: Path) -> None:
    """Como numa árvore de estrutura: a nota também é apontada de fora do /Annots."""
    documento = _base(tmp_path / "estrutura.pdf")
    nota = documento[0].add_text_annot((400, 300), f"CPF {CPF}")
    documento.xref_set_key(documento.pdf_catalog(), "Outra", f"{nota.xref} 0 R")
    entrada = _salvar(documento, tmp_path / "estrutura.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert not _cpf_em_algum_lugar(tmp_path / "saida.pdf")
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def test_link_continua_como_esta(tmp_path: Path) -> None:
    """O link não é tratado nesta fase (ver o relatório da Fase 18)."""
    documento = _base(tmp_path / "link.pdf")
    documento[0].insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(72, 700, 200, 720),
            "uri": "https://exemplo.invalid/consulta",
        }
    )
    entrada = _salvar(documento, tmp_path / "link.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    with pymupdf.open(tmp_path / "saida.pdf") as saida:
        assert [l["uri"] for l in saida[0].get_links()] == [
            "https://exemplo.invalid/consulta"
        ]
    assert relatorio.anotacoes_removidas == 0
    assert relatorio.verificacao.aprovado


# --------------------------------------------------------------------------- #
# regra de ouro: sem esses objetos, a saída é a mesma de antes
# --------------------------------------------------------------------------- #


def _sem_id(caminho: Path) -> tuple[bytes, dict[str, tuple[str, str]]]:
    """Tudo antes do ``trailer``, byte a byte, e as chaves do trailer sem ``/ID``.

    A segunda metade do ``/ID`` é sorteada a cada save (dois saves do código
    antigo também diferem nela) e, conforme os bytes sorteados, sai em hex ou
    como string literal — por isso o trailer é comparado pelas chaves.
    """
    bruto = caminho.read_bytes()
    with pymupdf.open(caminho) as documento:
        trailer = {
            chave: documento.xref_get_key(-1, chave)
            for chave in documento.xref_get_keys(-1)
            if chave != "ID"
        }
    return bruto[: bruto.rindex(b"trailer")], trailer


def _primeira_diferenca(a: bytes, b: bytes) -> str:
    indice = next(
        (i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y),
        min(len(a), len(b)),
    )
    return f"{len(a)}/{len(b)} bytes; em {indice}: {a[indice - 80 : indice + 40]!r} != {b[indice - 80 : indice + 40]!r}"


def _sem_a_limpeza_nova(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(redator.redacao, "_limpar_anotacoes", lambda _d: (0, 0))
    monkeypatch.setattr(redator.redacao, "_remover_miniaturas", lambda _d: 0)
    monkeypatch.setattr(redator.redacao, "_remover_marcadores", lambda _d: False)


def _pdf_so_com_o_que_fica(caminho: Path) -> Path:
    documento = _base(caminho, f"Requerente inscrito no CPF {CPF}.")
    pagina = documento[0]
    pagina.add_highlight_annot(pagina.search_for("Requerente")[0])
    pagina.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(72, 700, 200, 720),
            "uri": "https://exemplo.invalid/",
        }
    )
    return _salvar(documento, caminho)


@pytest.mark.parametrize("fixture", ["pdf_documentos", "so_com_o_que_fica"])
def test_pdf_sem_esses_objetos_sai_identico(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    fixture: str,
) -> None:
    entrada = (
        request.getfixturevalue("pdf_documentos")
        if fixture == "pdf_documentos"
        else _pdf_so_com_o_que_fica(tmp_path / "fica.pdf")
    )

    com_limpeza = _redigir(entrada, tmp_path / "com.pdf")
    with monkeypatch.context() as remendo:
        _sem_a_limpeza_nova(remendo)
        _redigir(entrada, tmp_path / "sem.pdf")

    (com, trailer_com), (sem, trailer_sem) = (
        _sem_id(tmp_path / "com.pdf"),
        _sem_id(tmp_path / "sem.pdf"),
    )
    assert com == sem, _primeira_diferenca(com, sem)
    assert trailer_com == trailer_sem
    assert com_limpeza.anotacoes_removidas == 0
    assert com_limpeza.anotacoes_esvaziadas == 0
    assert com_limpeza.miniaturas_removidas == 0
    assert not com_limpeza.marcadores_removidos


# --------------------------------------------------------------------------- #
# sabotagem: se sobreviver, a verificação reprova
# --------------------------------------------------------------------------- #


def test_sem_limpar_anotacoes_a_verificacao_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redator.redacao, "_limpar_anotacoes", lambda _d: (0, 0))
    documento = _base(tmp_path / "nota.pdf")
    documento[0].add_text_annot((400, 300), f"CPF {CPF}")
    entrada = _salvar(documento, tmp_path / "nota.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert not relatorio.verificacao.aprovado
    assert set(_origens(relatorio)) == {"anotacao"}
    detalhes = " ".join(v.detalhe for v in relatorio.verificacao.vazamentos)
    assert "Text" in detalhes and "Popup" in detalhes
    assert CPF not in detalhes


def test_sem_esvaziar_o_texto_a_verificacao_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redator.redacao, "_anular_chaves", lambda *_: False)
    entrada = _pdf_com_anotacoes_visuais(tmp_path / "visuais.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert set(_origens(relatorio)) == {"anotacao"}
    detalhes = [v.detalhe for v in relatorio.verificacao.vazamentos]
    assert any("com texto em" in d for d in detalhes)
    assert any("com /Popup" in d for d in detalhes)


def test_sem_remover_miniatura_a_verificacao_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redator.redacao, "_remover_miniaturas", lambda _d: 0)
    entrada = _pdf_com_miniatura(tmp_path / "miniatura.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert _origens(relatorio) == ["miniatura"]
    assert relatorio.verificacao.vazamentos[0].pagina == 0


def test_sem_remover_marcadores_a_verificacao_reprova(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redator.redacao, "_remover_marcadores", lambda _d: False)
    documento = _base(tmp_path / "marcador.pdf")
    documento.set_toc([[1, f"CPF {CPF}", 1]])
    entrada = _salvar(documento, tmp_path / "marcador.pdf")

    relatorio = _redigir(entrada, tmp_path / "saida.pdf")

    assert set(_origens(relatorio)) == {"marcador"}
    assert all(CPF not in v.detalhe for v in relatorio.verificacao.vazamentos)


def test_verificacao_acha_anotacao_fora_de_qualquer_annots(tmp_path: Path) -> None:
    """A varredura é de todo objeto do arquivo, não do /Annots da página."""
    documento = _base(tmp_path / "solta.pdf")
    xref = documento.get_new_xref()
    documento.update_object(
        xref, f"<</Type/Annot/Subtype/Text/Rect[0 0 10 10]/Contents(CPF {CPF})>>"
    )
    documento.xref_set_key(documento.pdf_catalog(), "Outra", f"{xref} 0 R")
    caminho = _salvar(documento, tmp_path / "solta.pdf")

    relatorio = verificar_redacao(caminho, DETECTORES, {})

    assert [v.origem for v in relatorio.vazamentos] == ["anotacao"]
    assert relatorio.vazamentos[0].pagina is None


def test_verificacao_acha_anotacao_inline(tmp_path: Path) -> None:
    documento = _base(tmp_path / "inline.pdf")
    documento.xref_set_key(
        documento[0].xref,
        "Annots",
        "[<</Type/Annot/Subtype/Square/Rect[10 10 30 30]>>]",
    )
    caminho = _salvar(documento, tmp_path / "inline.pdf")

    relatorio = verificar_redacao(caminho, DETECTORES, {})

    assert [v.origem for v in relatorio.vazamentos] == ["anotacao"]
    assert "inline" in relatorio.vazamentos[0].detalhe
