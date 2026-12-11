"""PDF misto: o anexo digitalizado com carimbo nativo precisa ser lido e tarjado.

Motor de OCR falso e só dados sintéticos: nada aqui depende do Tesseract. O
motor acha a palavra onde ela está de verdade — uma faixa vermelha na imagem —,
então a conversão de coordenadas é conferida pelo pixel que some, e não por uma
conta repetida no teste.
"""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

import redator.api.jobs
import redator.redacao
import redator.verificacao
from redator.api.jobs import montar_paginas
from redator.detectors import TODOS_DETECTORES
from redator.entities import Entity, EntityType
from redator.ocr import extract_pdf_hibrido, extrair_documento, montar_pagina_de_dados
from redator.pdf import (
    PageExtraction,
    bboxes_for_entity,
    bboxes_for_span,
    extract_pdf,
    process_pdf,
)
from redator.perfil import AcaoRedacao, EntidadeComAcao
from redator.pipeline import detect_all
from redator.redacao import redigir_pdf

DETECTORES = list(TODOS_DETECTORES)
CPF = "529.982.247-25"
CPF_NATIVO = "111.444.777-35"
CARIMBO = "1Doc: Protocolo 9/2026"


def _faixa_vermelha(imagem: Image.Image) -> tuple[int, int, int, int] | None:
    """A caixa dos pixels vermelhos: onde "está escrito" o CPF."""
    vermelho, verde, _ = imagem.convert("RGB").split()
    mascara = Image.merge(
        "RGB",
        (
            vermelho.point(lambda v: 255 if v > 200 else 0),
            verde.point(lambda v: 255 if v < 80 else 0),
            Image.new("L", imagem.size, 255),
        ),
    )
    r, g, _ = mascara.split()
    return Image.composite(r, Image.new("L", imagem.size, 0), g).getbbox()


class MotorFalso:
    """Lê ``palavra`` na faixa vermelha; sem faixa, não lê nada."""

    palavra = CPF
    confianca = 95.0

    def __init__(self) -> None:
        self.chamadas = 0

    def extract_text(self, imagem: Image.Image) -> PageExtraction:
        self.chamadas += 1
        caixa = _faixa_vermelha(imagem)
        if caixa is None:
            return PageExtraction(page=0, text="", char_boxes=[], origem_ocr=True)
        x0, y0, x1, y1 = caixa
        return montar_pagina_de_dados(
            {
                "text": [self.palavra],
                "conf": [self.confianca],
                "block_num": [1],
                "par_num": [1],
                "line_num": [1],
                "word_num": [1],
                "left": [x0],
                "top": [y0],
                "width": [x1 - x0],
                "height": [y1 - y0],
            }
        )


class MotorComVirgula(MotorFalso):
    palavra = "529,982.247-25"
    confianca = 30.0


def _png(cor: str = "white", faixa: bool = True) -> bytes:
    imagem = Image.new("RGB", (800, 400), cor)
    if faixa:
        imagem.paste((255, 0, 0), (100, 60, 300, 90))
    buffer = io.BytesIO()
    imagem.save(buffer, format="PNG")
    return buffer.getvalue()


def _pdf_misto(caminho: Path, *, rotacao: int = 0, nativo: str = CARIMBO) -> Path:
    """Página 0: imagem + texto nativo. Página 1: só texto."""
    documento = pymupdf.open()
    pagina = documento.new_page(width=600, height=800)
    pagina.insert_image(pymupdf.Rect(100, 300, 500, 500), stream=_png())
    pagina.insert_text((100, 780), nativo)
    pagina.set_rotation(rotacao)
    documento.new_page().insert_text((50, 50), "pagina so de texto")
    documento.save(caminho)
    documento.close()
    return caminho


@pytest.fixture
def motor(monkeypatch: pytest.MonkeyPatch) -> None:
    """O roteamento de produção, com o motor falso no lugar do Tesseract."""
    monkeypatch.setattr("redator.ocr.hibrido.TesseractEngine", MotorFalso)


# --------------------------------------------------------------------------- #
# extracao
# --------------------------------------------------------------------------- #


def test_imagem_em_pagina_com_carimbo_nativo_e_lida(tmp_path: Path) -> None:
    caminho = _pdf_misto(tmp_path / "misto.pdf")
    pagina = extract_pdf_hibrido(caminho, engine=MotorFalso()).pages[0]

    assert CARIMBO in pagina.text and CPF in pagina.text
    assert pagina.origem_ocr is True
    assert len(pagina.text) == len(pagina.char_boxes)
    assert pagina.text == "".join(caixa.char for caixa in pagina.char_boxes)
    inicio = pagina.text.index(CPF)
    (caixa,) = bboxes_for_span(pagina, inicio, inicio + len(CPF))
    # A faixa ocupa (100..300, 60..90) de 800x400 px em 400x200 pt, a partir
    # de (100, 300). Um pixel a 300 dpi são 0,24 pt.
    assert caixa == pytest.approx((150, 330, 250, 345), abs=0.5)


def test_pagina_so_de_texto_fica_identica_a_nativa(tmp_path: Path) -> None:
    caminho = _pdf_misto(tmp_path / "misto.pdf")
    motor = MotorFalso()
    hibrida = extract_pdf_hibrido(caminho, engine=motor).pages[1]

    assert hibrida == extract_pdf(caminho).pages[1]
    assert hibrida.origem_ocr is False
    assert motor.chamadas == 1, "so a imagem da pagina 0 vai para o OCR"


def test_imagem_pequena_demais_nao_vai_para_o_ocr(tmp_path: Path) -> None:
    """Abaixo de 0,2% da página (Fase 21, A10): ícone, marcador."""
    documento = pymupdf.open()
    pagina = documento.new_page(width=600, height=800)  # 0,2% = 960 pt²
    pagina.insert_image(pymupdf.Rect(10, 10, 40, 40), stream=_png())  # 900 pt²
    pagina.insert_text((100, 400), "texto")
    documento.save(tmp_path / "icone.pdf")
    documento.close()

    motor = MotorFalso()
    pagina_lida = extract_pdf_hibrido(tmp_path / "icone.pdf", engine=motor).pages[0]
    assert motor.chamadas == 0 and pagina_lida.text == "texto"


def test_imagem_baixa_demais_nao_vai_para_o_ocr(tmp_path: Path) -> None:
    """Fio ou borda: área suficiente, mas menos de 6 pt de altura."""
    documento = pymupdf.open()
    pagina = documento.new_page(width=600, height=800)
    pagina.insert_image(
        pymupdf.Rect(50, 100, 550, 105), stream=_png(), keep_proportion=False
    )
    pagina.insert_text((100, 400), "texto")
    documento.save(tmp_path / "fio.pdf")
    documento.close()

    motor = MotorFalso()
    extract_pdf_hibrido(tmp_path / "fio.pdf", engine=motor)
    assert motor.chamadas == 0


def test_imagem_entre_0_2_e_2_por_cento_vai_para_o_ocr(tmp_path: Path) -> None:
    """Fase 21 (A10): antes ficava de fora; carimbo e recorte com CPF passavam."""
    documento = pymupdf.open()
    pagina = documento.new_page(width=600, height=800)  # 2% = 9600 pt²
    pagina.insert_image(pymupdf.Rect(10, 10, 100, 100), stream=_png())  # 1,7%
    pagina.insert_text((100, 400), "texto")
    documento.save(tmp_path / "carimbo.pdf")
    documento.close()

    motor = MotorFalso()
    pagina_lida = extract_pdf_hibrido(tmp_path / "carimbo.pdf", engine=motor).pages[0]
    assert motor.chamadas == 1
    assert CPF in pagina_lida.text


def test_tiras_da_mesma_digitalizacao_viram_uma_regiao(tmp_path: Path) -> None:
    """Cada tira tem menos de 2%; a digitalização inteira, não."""
    documento = pymupdf.open()
    pagina = documento.new_page(width=600, height=800)
    for indice in range(20):
        topo = 100 + indice * 15
        # keep_proportion=False: a tira ocupa a faixa inteira
        pagina.insert_image(
            pymupdf.Rect(50, topo, 550, topo + 15),
            stream=_png(faixa=indice == 7),
            keep_proportion=False,
        )
    pagina.insert_text((100, 780), CARIMBO)
    documento.save(tmp_path / "tiras.pdf")
    documento.close()

    motor = MotorFalso()
    pagina_lida = extract_pdf_hibrido(tmp_path / "tiras.pdf", engine=motor).pages[0]
    assert motor.chamadas == 1 and CPF in pagina_lida.text


def test_virgula_no_cpf_do_ocr_vira_ponto_sem_mudar_offsets(tmp_path: Path) -> None:
    caminho = _pdf_misto(tmp_path / "misto.pdf")
    pagina = extract_pdf_hibrido(caminho, engine=MotorComVirgula()).pages[0]

    assert CPF in pagina.text and "529,982" not in pagina.text
    assert len(pagina.text) == len(pagina.char_boxes)
    (palavra,) = pagina.low_confidence_words
    assert pagina.text[palavra.start : palavra.end] == palavra.text == CPF


@pytest.mark.parametrize("valor", ["1.234,56", "111.444.777,35", "905.904.148,41"])
def test_virgula_fora_da_forma_de_cpf_fica(tmp_path: Path, valor: str) -> None:
    motor = MotorFalso()
    motor.palavra = valor
    caminho = _pdf_misto(tmp_path / "misto.pdf")
    assert valor in extract_pdf_hibrido(caminho, engine=motor).pages[0].text


def test_carimbo_nao_suprime_cpf_na_primeira_linha_do_anexo(tmp_path: Path) -> None:
    """ "Protocolo" é âncora negativa e alcança a linha de cima."""
    assert detect_all(f"{CARIMBO}\n{CPF}", DETECTORES) == [], "premissa do teste"
    caminho = _pdf_misto(tmp_path / "misto.pdf")
    achadas = process_pdf(
        caminho,
        DETECTORES,
        extrator=lambda c: extract_pdf_hibrido(c, engine=MotorFalso()),
    )
    assert [e.text for e in achadas[0]] == [CPF]


# --------------------------------------------------------------------------- #
# um roteamento so
# --------------------------------------------------------------------------- #


def test_deteccao_redacao_e_verificacao_usam_a_mesma_funcao() -> None:
    for modulo in (redator.api.jobs, redator.redacao, redator.verificacao):
        assert modulo.extrair_documento is extrair_documento, modulo.__name__
        assert not hasattr(modulo, "extract_pdf"), modulo.__name__


# --------------------------------------------------------------------------- #
# redacao de ponta a ponta
# --------------------------------------------------------------------------- #


def _tarjar(entidades: list[Entity]) -> list[EntidadeComAcao]:
    return [EntidadeComAcao(entity=e, acao=AcaoRedacao.TARJAR) for e in entidades]


def _tem_vermelho(caminho: Path) -> bool:
    with pymupdf.open(caminho) as documento:
        pix = documento[0].get_pixmap(dpi=150, alpha=False)
        imagem = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        return _faixa_vermelha(imagem) is not None


@pytest.mark.parametrize("rotacao", [0, 90, 180, 270])
def test_dado_da_imagem_some_em_qualquer_rotacao(
    tmp_path: Path, motor: None, rotacao: int
) -> None:
    """A redação marca no espaço sem rotação; a tela mostra a página girada."""
    caminho = _pdf_misto(tmp_path / "misto.pdf", rotacao=rotacao)
    assert _tem_vermelho(caminho), "premissa do teste"
    documento = extrair_documento(caminho)
    entidades = process_pdf(caminho, DETECTORES, extrator=lambda _: documento)

    (na_tela,) = montar_paginas(caminho, documento, entidades)[0].entidades
    with pymupdf.open(caminho) as aberto:
        pix = aberto[0].get_pixmap(dpi=72, alpha=False)
        visivel = _faixa_vermelha(
            Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        )
    assert na_tela.bboxes[0] == pytest.approx(visivel, abs=1.5)

    saida = tmp_path / "saida.pdf"
    relatorio = redigir_pdf(caminho, saida, {0: _tarjar(entidades[0])})
    assert relatorio.verificacao.aprovado is True
    assert not _tem_vermelho(saida)


@pytest.mark.parametrize("rotacao", [0, 90])
def test_documento_todo_digitalizado_e_redigido(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rotacao: int
) -> None:
    monkeypatch.setattr("redator.ocr.scanned.TesseractEngine", MotorFalso)
    caminho = tmp_path / "digitalizado.pdf"
    documento = pymupdf.open()
    pagina = documento.new_page(width=600, height=800)
    pagina.insert_image(pymupdf.Rect(100, 300, 500, 500), stream=_png())
    pagina.set_rotation(rotacao)
    documento.save(caminho)
    documento.close()

    entidades = process_pdf(caminho, DETECTORES, extrator=extrair_documento)
    saida = tmp_path / "saida.pdf"
    relatorio = redigir_pdf(caminho, saida, {0: _tarjar(entidades[0])})
    assert relatorio.total_entidades_tarjadas == 1
    assert relatorio.verificacao.aprovado is True
    assert not _tem_vermelho(saida)


def test_verificacao_reprova_dado_que_ficou_na_imagem(
    tmp_path: Path, motor: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tarja no lugar errado: só relendo a imagem a verificação percebe."""
    caminho = _pdf_misto(tmp_path / "misto.pdf")
    entidades = process_pdf(caminho, DETECTORES, extrator=extrair_documento)
    monkeypatch.setattr(
        redator.redacao, "bboxes_for_entity", lambda *_: [(0.0, 0.0, 5.0, 5.0)]
    )
    relatorio = redigir_pdf(caminho, tmp_path / "s.pdf", {0: _tarjar(entidades[0])})
    assert [v.origem for v in relatorio.verificacao.vazamentos] == ["texto"]


def test_pagina_mista_tarja_parcial_no_nativo_e_inteira_no_ocr(
    tmp_path: Path, motor: None
) -> None:
    caminho = _pdf_misto(tmp_path / "misto.pdf", nativo=f"CPF: {CPF_NATIVO}")
    documento = extrair_documento(caminho)
    pagina = documento.pages[0]
    entidades = process_pdf(caminho, DETECTORES, extrator=lambda _: documento)[0]
    caixas = {e.text: bboxes_for_entity(pagina, e) for e in entidades}

    assert pagina.origem_ocr is True
    assert len(caixas[CPF_NATIVO]) == 5
    assert len(caixas[CPF]) == 1

    saida = tmp_path / "saida.pdf"
    relatorio = redigir_pdf(caminho, saida, {0: _tarjar(entidades)})
    assert relatorio.verificacao.aprovado is True
    texto = extract_pdf(saida).pages[0].text
    assert ".444.777-" in texto and CPF_NATIVO not in texto
    assert not _tem_vermelho(saida)


# --------------------------------------------------------------------------- #
# CPF colado ao rotulo
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rotulo", ["CPF-", "CPE-", "cpe-", "C.P.F.-", "CPF/MF-"])
@pytest.mark.parametrize("numero", [CPF, "52998224725"])
def test_cpf_colado_ao_rotulo_por_hifen(rotulo: str, numero: str) -> None:
    (achado,) = detect_all(f"{rotulo}{numero}", DETECTORES)
    assert achado.type is EntityType.CPF and achado.text == numero


@pytest.mark.parametrize(
    "texto", ["A-52998224725", "XCPE-52998224725", "XCPF-52998224725", "PE-52998224725"]
)
def test_codigo_com_hifen_continua_recusado(texto: str) -> None:
    assert detect_all(texto, DETECTORES) == []
