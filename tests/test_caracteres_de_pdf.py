"""Caracteres que um PDF devolve no lugar do digitado (Fase 13).

Com fonte TrueType embutida, um glifo pode servir a mais de um código, e a
extração escolhe um deles: o "-" digitado volta como hífen suave (U+00AD) em
Arial e Times, e o ")" volta como parêntese ornamentado (U+FD3F) em Segoe UI.
Sem tratamento, um CPF perfeito e visível não era detectado. A normalização
troca esses caracteres um por um, sem mexer nos offsets.

Os testes em PDF usam fontes do sistema. Cada um confere primeiro que a
extração devolveu mesmo o caractere em teste; se a fonte desta máquina não
reproduz o caso, o teste é pulado, em vez de passar sem ter testado nada.
Números fictícios.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from redator.detectors import TODOS_DETECTORES
from redator.entities import EntityType
from redator.normalize import normalize
from redator.pdf import bboxes_for_entity, extract_pdf
from redator.pdf.pipeline import process_pdf
from redator.pipeline import detect_all

DETECTORES = list(TODOS_DETECTORES)
FONTES = [
    Path(r"C:\Windows\Fonts\arial.ttf"),
    Path(r"C:\Windows\Fonts\segoeui.ttf"),
    Path(r"C:\Windows\Fonts\times.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
]

TROCAS = {"\u00ad": "-", "\u2212": "-", "\ufd3e": "(", "\ufd3f": ")"}


@pytest.mark.parametrize(("original", "trocado"), sorted(TROCAS.items()))
def test_troca_um_por_um_preserva_offsets(original: str, trocado: str) -> None:
    texto = f"a{original}b"
    normalizado, mapa = normalize(texto)
    assert normalizado == f"a{trocado}b"
    assert mapa == list(range(len(texto) + 1))


@pytest.mark.parametrize("hifen", ["\u00ad", "\u2212"])
def test_cpf_com_hifen_do_pdf_e_detectado_no_texto(hifen: str) -> None:
    texto = f"CPF nº 529.982.247{hifen}25"
    (cpf,) = detect_all(texto, DETECTORES)
    assert cpf.type is EntityType.CPF
    assert cpf.text == f"529.982.247{hifen}25", "o texto continua o original"


def test_telefone_com_parenteses_ornamentados_e_detectado_no_texto() -> None:
    (tel,) = detect_all("Telefone: \ufd3e15\ufd3f 99842-7316", DETECTORES)
    assert tel.type is EntityType.TELEFONE


def _pdf(caminho: Path, texto: str, fonte: Path) -> Path:
    documento = pymupdf.open()
    documento.new_page().insert_text(
        (72, 100), texto, fontname="F1", fontfile=str(fonte), fontsize=11
    )
    documento.save(caminho)
    documento.close()
    return caminho


def _pdf_que_devolve(tmp_path: Path, digitado: str, esperado: str, montar: str) -> Path:
    """O PDF de ``montar`` cuja extração devolve ``esperado`` onde foi ``digitado``."""
    for indice, fonte in enumerate(f for f in FONTES if f.is_file()):
        caminho = _pdf(tmp_path / f"f{indice}.pdf", montar.format(digitado), fonte)
        if esperado in extract_pdf(caminho).pages[0].text:
            return caminho
    pytest.skip(f"nenhuma fonte desta maquina devolve U+{ord(esperado):04X}")


@pytest.mark.parametrize(
    ("digitado", "esperado"),
    [("-", "\u00ad"), ("\u00ad", "\u00ad"), ("\u2212", "\u2212")],
    ids=["hifen-ascii-vira-00AD", "00AD-direto", "2212-direto"],
)
def test_cpf_com_hifen_do_pdf_e_detectado_e_tarjado_parcial(
    tmp_path: Path, digitado: str, esperado: str
) -> None:
    pdf = _pdf_que_devolve(tmp_path, digitado, esperado, "CPF nº 529.982.247{}25")
    documento = extract_pdf(pdf)

    (cpf,) = process_pdf(pdf, DETECTORES, extrator=lambda _: documento)[0]

    assert cpf.type is EntityType.CPF
    assert len(bboxes_for_entity(documento.pages[0], cpf)) == 5


@pytest.mark.parametrize(
    ("digitado", "esperado"),
    [(")", "\ufd3f"), ("\ufd3f", "\ufd3f"), ("\ufd3e", "\ufd3e")],
    ids=["fecha-vira-FD3F", "FD3F-direto", "FD3E-direto"],
)
def test_telefone_com_parentese_do_pdf_e_detectado(
    tmp_path: Path, digitado: str, esperado: str
) -> None:
    montar = (
        "Telefone: (15{} 99842-7316"
        if esperado == "\ufd3f"
        else "Telefone: {}15) 99842-7316"
    )
    pdf = _pdf_que_devolve(tmp_path, digitado, esperado, montar)
    documento = extract_pdf(pdf)

    entidades = process_pdf(pdf, DETECTORES, extrator=lambda _: documento)[0]

    assert [e.type for e in entidades] == [EntityType.TELEFONE]
