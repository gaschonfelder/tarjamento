"""Fase 21: qualidade da detecção (AUDITORIA A09, A12, A13, A14).

Todos os valores são sintéticos. CPFs com DV válido: 529.982.247-25 e
301.402.503-87.
"""

from __future__ import annotations

import random
from pathlib import Path

import pymupdf
import pytest

from redator.detectors import TODOS_DETECTORES
from redator.ocr import tesseract_disponivel
from redator.pdf import process_pdf
from redator.perfil import AcaoRedacao, EntidadeComAcao, aplicar_perfil
from redator.pipeline import detect_all
from redator.redacao import redigir_pdf

D = list(TODOS_DETECTORES)


def _tipos(texto: str, *, ocr: bool = False) -> list[tuple[str, str]]:
    return [(e.type.name, e.text) for e in detect_all(texto, D, origem_ocr=ocr)]


# --------------------------------------------------------------------------- #
# A12: CPF e RG com ruído de leitura, sob rótulo
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("CPF: 529.982.247 - 25", "529.982.247 - 25"),
        ("CPF: 529. 982.247-25", "529. 982.247-25"),
        ("CPF nº 529.982 .247-25", "529.982 .247-25"),
        ("CPF: 3O1.4O2.5O3-87", "3O1.4O2.5O3-87"),
        ("CPF:\n529.982.247 -25, matrícula 1234", "529.982.247 -25"),
    ],
)
def test_cpf_com_ruido_e_rotulo_sai_para_revisao_com_tarja_inteira(
    texto: str, esperado: str
) -> None:
    achadas = [e for e in detect_all(texto, D) if e.type.name == "CPF"]
    assert [e.text for e in achadas] == [esperado]
    assert achadas[0].requires_review is True
    assert achadas[0].validated is False  # tarja inteira


@pytest.mark.parametrize(
    "texto",
    [
        "529. 982.247-25",  # sem rótulo
        "CPF: 529. 982.247-26",  # DV não fecha
        "Código 529. 982.247-25",  # rótulo de outra coisa
        "CPF de João, matrícula 529. 982.247-25",  # rótulo não governa
    ],
)
def test_cpf_com_ruido_sem_rotulo_ou_sem_dv_nao_sai(texto: str) -> None:
    assert [t for t, _ in _tipos(texto) if t == "CPF"] == []


def test_cpf_limpo_continua_com_o_detector_de_sempre() -> None:
    achadas = detect_all("CPF: 529.982.247-25", D)
    assert len(achadas) == 1
    assert achadas[0].validated is True
    assert achadas[0].detector != "cpf_rotulado_ruido"


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("RG MG-12.345.678", "12.345.678"),
        ("RG 1.234.567 SSP/SP", "1.234.567"),
        ("portador do RG nº 12.345.678 SSP/SP", "12.345.678"),
        ("RG 31 .153.406-4 SSP/SP", "31 .153.406-4"),
        ("RG 37.1 67.933-5", "37.1 67.933-5"),
        ("RG 35.501.201 -9", "35.501.201 -9"),
    ],
)
def test_rg_com_uf_sem_dv_ou_com_ruido(texto: str, esperado: str) -> None:
    assert [v for t, v in _tipos(texto) if t == "RG"] == [esperado]


def test_rg_continua_exigindo_rotulo() -> None:
    assert _tipos("MG-12.345.678") == []
    assert _tipos("valor 12.345.678") == []


# --------------------------------------------------------------------------- #
# A12: data de nascimento, CEP antigo, CID10, telefone
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("nascido em 3 de março de 1980", "3 de março de 1980"),
        ("data de nascimento: 03/03/80", "03/03/80"),
        ("DN: 03/03/1980", "03/03/1980"),
        ("D.N. 03/03/1980", "03/03/1980"),
    ],
)
def test_data_de_nascimento_novas_formas(texto: str, esperado: str) -> None:
    assert ("DATA_NASCIMENTO", esperado) in _tipos(texto)


def test_data_sem_rotulo_de_nascimento_continua_fora() -> None:
    assert _tipos("Sorocaba, 3 de março de 2026") == []
    assert _tipos("emitido em 03/03/26") == []


def test_cep_antigo_com_rotulo() -> None:
    assert _tipos("CEP 18.045-310") == [("CEP", "18.045-310")]


def test_cid10_colado() -> None:
    assert _tipos("diagnóstico CID10 F32.1") == [("CID", "F32.1")]


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("telefone (015) 99876-5432", "(015) 99876-5432"),
        ("telefone 3222-1234", "3222-1234"),
        ("celular: 99876-5432", "99876-5432"),
    ],
)
def test_telefone_ddd_com_zero_e_sem_ddd(texto: str, esperado: str) -> None:
    assert _tipos(texto) == [("TELEFONE", esperado)]


def test_telefone_sem_ddd_exige_rotulo_e_nao_duplica_o_com_ddd() -> None:
    assert _tipos("protocolo 3222-1234") == []
    assert _tipos("valor 3222-1234") == []
    assert _tipos("telefone (15) 3222-1234") == [("TELEFONE", "(15) 3222-1234")]


# --------------------------------------------------------------------------- #
# A09: e-mail de OCR com o "@" mal lido
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        "fulano.ficticioQexemplo.gov.br",
        "fulano.ficticioQ&exemplo.gov.br",
        "fulano.ficticio&Qexemplo.gov.br",
        "fulano.ficticio©exemplo.gov.br",
        "fulano.ficticio(@exemplo.gov.br",
        "fulano.ficticio&exemplo.gov.br",
    ],
)
def test_email_ocr_trocas_conhecidas_sem_rotulo(texto: str) -> None:
    achadas = detect_all(f"enviar para {texto} hoje", D, origem_ocr=True)
    assert [(e.type.name, e.text) for e in achadas] == [("EMAIL", texto)]
    assert achadas[0].requires_review is True


@pytest.mark.parametrize(
    "texto",
    [
        "e-mail odete.inventadoDexemplo.gov.br.",
        "e-mail\nlindolfo.hipoteticoDexemplo.gov.br",
        "e-mail aurelio .ficticioDexemplo.gov.br",
        "E-mail: odete.padrao(Dexemplo.gov.br",
    ],
)
def test_email_ocr_com_rotulo_aceita_qualquer_troca(texto: str) -> None:
    tipos = [t for t, _ in _tipos(texto, ocr=True)]
    assert tipos == ["EMAIL"]


@pytest.mark.parametrize(
    "texto",
    [
        "e-mail www.exemplo.gov.br",
        "site exemplo.gov.br",
        "Quantidade.total",
    ],
)
def test_email_ocr_nao_pega_site(texto: str) -> None:
    assert _tipos(texto, ocr=True) == []


def test_email_ocr_so_no_ocr() -> None:
    assert _tipos("e-mail odete.inventadoDexemplo.gov.br") == []
    assert _tipos("fulano.ficticioQexemplo.gov.br") == []


# --------------------------------------------------------------------------- #
# A13: menos falsos positivos
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        "Matricula 12345678",
        "referente a 20260045 e 20260046",
        "Nota fiscal 11987654321",
        "Na conta 2025",
        "levando em conta 2024",
    ],
)
def test_falsos_positivos_da_auditoria_somem(texto: str) -> None:
    assert _tipos(texto) == []


def test_telefone_corrido_com_rotulo_continua() -> None:
    assert _tipos("telefone 15998427316") == [("TELEFONE", "15998427316")]


def test_agencia_conta_com_ano_e_rotulo_de_verdade_continua() -> None:
    assert _tipos("conta corrente 2025") == [("AGENCIA_CONTA", "2025")]


def _nfe(rng: random.Random) -> str:
    d = "".join(str(rng.randint(0, 9)) for _ in range(44))
    return " ".join(d[i : i + 4] for i in range(0, 44, 4))


def _boleto(rng: random.Random) -> str:
    d = "".join(str(rng.randint(0, 9)) for _ in range(47))
    return f"{d[:5]}.{d[5:10]} {d[10:15]}.{d[15:21]} {d[21:26]}.{d[26:32]} {d[32]} {d[33:]}"


@pytest.mark.parametrize("gerar", [_nfe, _boleto], ids=["nfe", "boleto"])
def test_nada_sai_de_dentro_de_chave_de_nfe_ou_linha_de_boleto(gerar) -> None:
    rng = random.Random(21)
    for _ in range(300):
        assert _tipos(f"Chave de acesso {gerar(rng)}") == []


def test_cpf_ao_lado_de_chave_de_nfe_continua() -> None:
    chave = _nfe(random.Random(1))
    tipos = _tipos(f"Chave {chave}\nCPF 529.982.247-25")
    assert ("CPF", "529.982.247-25") in tipos


# --------------------------------------------------------------------------- #
# A14: endereço
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        (
            "residente na Rua das Acacias, nº 184, apto 32",
            "Rua das Acacias, nº 184, apto 32",
        ),
        ("domiciliado na Av. Brasil, 1500, Centro", "Av. Brasil, 1500"),
        ("Travessa Sete, 12", "Travessa Sete, 12"),
        (
            "Rua Professor Antônio Silva, nº 72, bloco B",
            "Rua Professor Antônio Silva, nº 72, bloco B",
        ),
        ("Estrada do Campo, s/n", "Estrada do Campo, s/n"),
        ("RUA DAS FLORES, 100", "RUA DAS FLORES, 100"),
        ("AV. BRASIL, Nº 1500", "AV. BRASIL, Nº 1500"),
    ],
)
def test_endereco_sai_para_revisao(texto: str, esperado: str) -> None:
    achadas = [e for e in detect_all(texto, D) if e.type.name == "ENDERECO"]
    assert [e.text for e in achadas] == [esperado]
    assert achadas[0].requires_review is True


@pytest.mark.parametrize(
    "texto",
    [
        "a rua estava fechada em 2025",
        "Avenida principal da cidade",
        "conforme a Rua das Flores",
    ],
)
def test_endereco_exige_numero(texto: str) -> None:
    assert [t for t, _ in _tipos(texto) if t == "ENDERECO"] == []


# --------------------------------------------------------------------------- #
# ponta a ponta: o que passou a ser detectado é tarjado e a verificação aprova
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "linha",
    [
        "CPF: 529. 982.247-25",
        "RG MG-12.345.678",
        "DN: 03/03/80",
    ],
)
def test_novas_deteccoes_sao_tarjadas_e_aprovadas(linha: str, tmp_path: Path) -> None:
    caminho = tmp_path / "entrada.pdf"
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), linha, fontname="helv", fontsize=11)
    documento.save(caminho)
    documento.close()

    entidades = {
        pagina: aplicar_perfil(lista)
        for pagina, lista in process_pdf(caminho, D).items()
    }
    assert any(entidades.values())
    relatorio = redigir_pdf(caminho, tmp_path / "saida.pdf", entidades)
    assert relatorio.verificacao.aprovado is True

    saida = pymupdf.open(tmp_path / "saida.pdf")
    texto = saida[0].get_text()
    saida.close()
    for entidade in (e for lista in entidades.values() for e in lista):
        assert entidade.entity.text not in texto


# --------------------------------------------------------------------------- #
# A10: CPF numa imagem pequena (1,15% da página), com o Tesseract de verdade
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not tesseract_disponivel(), reason="Tesseract não encontrado")
def test_cpf_em_imagem_pequena_e_lido_tarjado_e_aprovado(tmp_path: Path) -> None:
    import io

    from PIL import Image, ImageDraw, ImageFont

    # 240×24 pt a 300 dpi
    imagem = Image.new("RGB", (1000, 100), "white")
    fonte = ImageFont.load_default(size=56)
    ImageDraw.Draw(imagem).text(
        (20, 18), "CPF 529.982.247-25", fill="black", font=fonte
    )
    buffer = io.BytesIO()
    imagem.save(buffer, format="PNG")

    caminho = tmp_path / "carimbo.pdf"
    documento = pymupdf.open()
    pagina = documento.new_page()  # A4: 240×24 pt = 1,15%
    pagina.insert_image(pymupdf.Rect(72, 600, 312, 624), stream=buffer.getvalue())
    pagina.insert_text((72, 100), "Despacho sem dado pessoal.", fontname="helv")
    documento.save(caminho)
    documento.close()

    from redator.ocr.hibrido import extrair_documento

    documento_lido = extrair_documento(caminho)
    entidades = {
        pagina: aplicar_perfil(lista)
        for pagina, lista in process_pdf(
            caminho, D, extrator=lambda _: documento_lido
        ).items()
    }
    tipos = [e.entity.type.name for lista in entidades.values() for e in lista]
    assert "CPF" in tipos
    relatorio = redigir_pdf(caminho, tmp_path / "saida.pdf", entidades)
    assert relatorio.verificacao.aprovado is True


def test_endereco_e_sugestao_e_tarja_so_se_o_revisor_pedir(tmp_path: Path) -> None:
    """Decisão do Gabriel (Fase 21): endereço chega PUBLICAR; tarjado, some."""
    linha = "residente na Rua das Acacias, nº 184, apto 32"
    caminho = tmp_path / "entrada.pdf"
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), linha, fontname="helv", fontsize=11)
    documento.save(caminho)
    documento.close()

    (endereco,) = process_pdf(caminho, D)[0]
    (sugerida,) = aplicar_perfil([endereco])
    assert sugerida.acao is AcaoRedacao.PUBLICAR

    relatorio = redigir_pdf(
        caminho,
        tmp_path / "saida.pdf",
        {0: [EntidadeComAcao(entity=endereco, acao=AcaoRedacao.TARJAR)]},
    )
    assert relatorio.verificacao.aprovado is True
    with pymupdf.open(tmp_path / "saida.pdf") as saida:
        assert "Acacias" not in saida[0].get_text()


# --------------------------------------------------------------------------- #
# CPF partido em duas linhas (o que escapou no teste.pdf real)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        "Servidor Fulano Ficticio 529.982.247-\n25, matricula 1234",
        "Servidor Fulano Ficticio 529.982.\n247-25",
        "Servidor Fulano Ficticio 529.\n982.247-25",
        "Servidor Fulano Ficticio 529.982.247-\n25 1234",  # outro campo depois
    ],
)
def test_cpf_quebrado_depois_de_separador_sai_sem_rotulo(texto: str) -> None:
    achadas = [e for e in detect_all(texto, D) if e.type.name == "CPF"]
    assert len(achadas) == 1
    assert "\n" in achadas[0].text
    assert achadas[0].requires_review is True
    assert achadas[0].validated is False


@pytest.mark.parametrize(
    "texto",
    [
        "Servidor 529.982.247-\n26",  # DV não fecha
        "codigo 52998224\n725",  # sem pontuação e sem rótulo
        "Servidor 529.982.247-\n\n25",  # linha em branco no meio
    ],
)
def test_cpf_quebrado_sem_forma_ou_sem_dv_nao_sai(texto: str) -> None:
    assert [t for t, _ in _tipos(texto) if t == "CPF"] == []


def test_cpf_quebrado_em_duas_linhas_e_tarjado_e_aprovado(tmp_path: Path) -> None:
    caminho = tmp_path / "entrada.pdf"
    documento = pymupdf.open()
    pagina = documento.new_page()
    pagina.insert_text(
        (72, 100), "Servidor Fulano Ficticio 529.982.247-", fontname="helv"
    )
    pagina.insert_text((72, 114), "25, matricula 1234.", fontname="helv")
    documento.save(caminho)
    documento.close()

    entidades = {
        p: aplicar_perfil(lista) for p, lista in process_pdf(caminho, D).items()
    }
    assert [e.entity.type.name for e in entidades[0]] == ["CPF"]
    relatorio = redigir_pdf(caminho, tmp_path / "saida.pdf", entidades)
    assert relatorio.verificacao.aprovado is True
    with pymupdf.open(tmp_path / "saida.pdf") as saida:
        texto = saida[0].get_text()
    # Política da FUNSERV, como em qualquer CPF nativo com DV: só o meio fica.
    assert ".982.247-" in texto
    assert "529" not in texto and "25," not in texto
