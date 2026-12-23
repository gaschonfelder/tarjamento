"""Rodapé de assinatura eletrônica: link de validação, hash e QR code.

Pedido do Gabriel (17/12/2026): o rodapé do 1Doc/valida.ae traz o "Link de
validação", o hash do original e um QR code, e os três levam ao documento
ORIGINAL, sem tarja. Aqui se prova:

- os detectores de texto (``redator.detectors.validacao``) acham o link, o
  hash e os códigos do SEI, e deixam em paz URL e número comuns;
- ``redator.pdf.qr`` acha o QR como imagem, como desenho vetorial, numa
  página digitalizada e em página girada, e não inventa QR onde não há;
- pela API, o QR chega como tarja ``QR_CODE`` e o PDF baixado não tem mais
  link, hash, QR legível nem a anotação de link clicável.

Tudo sintético (``segno`` gera o QR).
"""

from __future__ import annotations

import io
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import segno
from fastapi.testclient import TestClient

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import processar_documento
from redator.api.schemas import TIPO_QR_CODE
from redator.detectors import TODOS_DETECTORES
from redator.detectors.validacao import detector_codigo_validacao
from redator.entities import EntityType
from redator.pdf.qr import qrcodes_da_pagina, qrcodes_do_documento
from redator.perfil import PERFIL_PADRAO, AcaoRedacao
from redator.pipeline import detect_all

URL = "https://valida.ae/f12ff39280ea8d2e2b88eb0b9db685e9613af8ba31ea80af2"
HASH = "af4099db762b6873ff5e2dec3487f4f4cfc73e3f12abfda7ef1e96b52f97f9d9"
CAIXA_QR = pymupdf.Rect(520, 788, 546, 814)


def _tipos(texto: str) -> list[tuple[str, str]]:
    return [(e.type.name, e.text) for e in detect_all(texto, TODOS_DETECTORES)]


# --------------------------------------------------------------------------- #
# texto
# --------------------------------------------------------------------------- #


def test_rodape_1doc_acha_link_e_hash() -> None:
    texto = (
        "Assinado com Assinatura Eletrônica (Lei 14.063/2020 | Regulamento "
        "910/2014/EC)\n"
        f"Hash SHA256 do original: {HASH}\n"
        f"Link de validação: {URL}\n"
    )
    achados = _tipos(texto)
    assert ("LINK_VALIDACAO", URL) in achados
    assert ("HASH_ORIGINAL", HASH) in achados
    # A lei e o regulamento não são URL.
    assert all("14.063" not in t for _, t in achados)


def test_dominio_de_validacao_vale_sem_rotulo() -> None:
    assert ("LINK_VALIDACAO", "valida.ae/abc123def") in _tipos(
        "ver valida.ae/abc123def."
    )


@pytest.mark.parametrize(
    "url", ["https://valida.ae?token=ab12cd34", "https://valida.ae#ab12cd34"]
)
def test_link_so_com_query_ou_fragmento_entra_inteiro(url: str) -> None:
    assert ("LINK_VALIDACAO", url) in _tipos(f"Link de validação: {url}")


def test_link_quebrado_de_linha_entra_inteiro() -> None:
    texto = f"Link de validação: {URL[:45]}\n{URL[45:]}\nPróxima linha"
    links = [t for tipo, t in _tipos(texto) if tipo == "LINK_VALIDACAO"]
    assert len(links) == 1
    assert links[0].replace("\n", "") == URL


def test_hash_quebrado_de_linha_entra_inteiro_mas_nao_a_palavra_seguinte() -> None:
    texto = f"Hash: {HASH[:40]}\n{HASH[40:]}\nde cafe"
    codigos = [t for tipo, t in _tipos(texto) if tipo == "HASH_ORIGINAL"]
    assert [c.replace("\n", "") for c in codigos] == [HASH]
    texto = f"Hash: {HASH}\ndecada"
    assert [t for tipo, t in _tipos(texto) if tipo == "HASH_ORIGINAL"] == [HASH]


def test_sei_codigo_verificador_crc_e_link() -> None:
    texto = (
        "A autenticidade deste documento pode ser conferida no site "
        "https://sei.sp.gov.br/sei/controlador_externo.php?acao=documento_conferir"
        "&id_orgao_acesso_externo=0, informando o código verificador 0123456 e o "
        "código CRC 1A2B3C4D."
    )
    achados = _tipos(texto)
    assert ("CODIGO_VALIDACAO", "0123456") in achados
    assert ("CODIGO_VALIDACAO", "1A2B3C4D") in achados
    links = [t for tipo, t in achados if tipo == "LINK_VALIDACAO"]
    assert links and links[0].endswith("id_orgao_acesso_externo=0")


@pytest.mark.parametrize(
    "texto",
    [
        "Acesse www.funserv.sp.gov.br para mais informações.",
        "Lei 14.063/2020, Decreto 1.234/2021.",
        "Visite sorocaba.sp.gov.br/servicos para agendar.",
        "conforme decisão de folhas e a cafe decada",
        "Protocolo 20261217000123 de 17/12/2026.",
    ],
)
def test_sem_contexto_de_validacao_nada_e_achado(texto: str) -> None:
    assert not [
        t
        for tipo, t in _tipos(texto)
        if tipo in ("LINK_VALIDACAO", "CODIGO_VALIDACAO", "HASH_ORIGINAL")
    ]


def test_perfil_tarja_link_e_codigo_e_so_sugere_o_hash() -> None:
    assert PERFIL_PADRAO[EntityType.LINK_VALIDACAO] is AcaoRedacao.TARJAR
    assert PERFIL_PADRAO[EntityType.CODIGO_VALIDACAO] is AcaoRedacao.TARJAR
    # Decisão do Gabriel (23/12/2026): o hash é só sugestão.
    assert PERFIL_PADRAO[EntityType.HASH_ORIGINAL] is AcaoRedacao.PUBLICAR


# --------------------------------------------------------------------------- #
# QR
# --------------------------------------------------------------------------- #


def _png(conteudo: str, escala: int = 4) -> bytes:
    saida = io.BytesIO()
    segno.make(conteudo, error="m").save(saida, kind="png", scale=escala, border=2)
    return saida.getvalue()


def _qr_vetorial(pagina: pymupdf.Page, caixa: pymupdf.Rect, conteudo: str) -> None:
    matriz = segno.make(conteudo, error="m").matrix
    lado = caixa.width / len(matriz)
    forma = pagina.new_shape()
    for i, linha in enumerate(matriz):
        for j, escuro in enumerate(linha):
            if escuro:
                forma.draw_rect(
                    pymupdf.Rect(
                        caixa.x0 + j * lado,
                        caixa.y0 + i * lado,
                        caixa.x0 + (j + 1) * lado,
                        caixa.y0 + (i + 1) * lado,
                    )
                )
    forma.finish(color=None, fill=(0, 0, 0))
    forma.commit()


def _pagina_com_rodape(documento: pymupdf.Document, modo: str) -> pymupdf.Page:
    pagina = documento.new_page()
    pagina.insert_text((60, 100), "OFÍCIO Nº 123/2026", fontsize=11)
    for k in range(40):
        pagina.insert_text(
            (60, 130 + k * 14),
            "Lorem ipsum OOO 0123 consectetur adipiscing",
            fontsize=10,
        )
    y = 800
    pagina.insert_text(
        (60, y), "Assinado com Assinatura Eletrônica (Lei 14.063/2020)", fontsize=7
    )
    pagina.insert_text((60, y + 10), f"Hash SHA256 do original: {HASH}", fontsize=7)
    pagina.insert_text((60, y + 20), f"Link de validação: {URL}", fontsize=7)
    if modo == "imagem":
        pagina.insert_image(CAIXA_QR, stream=_png(URL))
    else:
        _qr_vetorial(pagina, CAIXA_QR, URL)
    pagina.insert_link({"kind": pymupdf.LINK_URI, "from": CAIXA_QR, "uri": URL})
    return pagina


def _pdf_rodape(caminho: Path, modo: str = "imagem", rotacao: int = 0) -> Path:
    documento = pymupdf.open()
    pagina = _pagina_com_rodape(documento, modo)
    pagina.set_rotation(rotacao)
    documento.save(str(caminho))
    return caminho


def _escaneado(origem: Path, destino: Path, dpi: int = 200) -> Path:
    saida = pymupdf.open()
    for pagina in pymupdf.open(str(origem)):
        pix = pagina.get_pixmap(dpi=dpi)
        nova = saida.new_page(width=pagina.rect.width, height=pagina.rect.height)
        nova.insert_image(nova.rect, pixmap=pix)
    saida.save(str(destino))
    return destino


def _cobre(caixa: tuple[float, float, float, float], alvo: pymupdf.Rect) -> bool:
    """A caixa achada cobre o código (a imagem tem 2 módulos de borda)."""
    achada = pymupdf.Rect(caixa)
    miolo = pymupdf.Rect(alvo.x0 + 1.5, alvo.y0 + 1.5, alvo.x1 - 1.5, alvo.y1 - 1.5)
    return miolo in achada and achada.width < alvo.width + 6


@pytest.mark.parametrize("modo", ["imagem", "vetor"])
@pytest.mark.parametrize("rotacao", [0, 90, 180, 270])
def test_qr_achado_em_imagem_e_vetor_em_toda_rotacao(
    tmp_path: Path, modo: str, rotacao: int
) -> None:
    caminho = _pdf_rodape(tmp_path / "r.pdf", modo, rotacao)
    achados = qrcodes_do_documento(caminho)[0]
    assert len(achados) == 1
    with pymupdf.open(str(caminho)) as documento:
        pagina = documento[0]
        # A caixa está no espaço da tela; volta ao sem rotação para comparar.
        volta = pymupdf.Rect(achados[0].caixa) * pagina.derotation_matrix
    assert _cobre((volta.x0, volta.y0, volta.x1, volta.y1), CAIXA_QR)


@pytest.mark.parametrize("modo", ["imagem", "vetor"])
def test_qr_achado_em_pagina_digitalizada(tmp_path: Path, modo: str) -> None:
    caminho = _escaneado(_pdf_rodape(tmp_path / "r.pdf", modo), tmp_path / "e.pdf")
    achados = qrcodes_do_documento(caminho)[0]
    assert len(achados) == 1
    assert _cobre(achados[0].caixa, CAIXA_QR)


def test_qr_grande_no_meio_da_pagina(tmp_path: Path) -> None:
    documento = pymupdf.open()
    pagina = documento.new_page()
    caixa = pymupdf.Rect(200, 300, 380, 480)
    pagina.insert_image(caixa, stream=_png("PIX 00020126580014br.gov.bcb.pix", 8))
    achados = qrcodes_da_pagina(pagina)
    assert len(achados) == 1
    assert _cobre(achados[0].caixa, caixa) or pymupdf.Rect(achados[0].caixa).intersects(
        caixa
    )


def test_sem_qr_nada_e_achado(tmp_path: Path) -> None:
    documento = pymupdf.open()
    pagina = documento.new_page()
    for k in range(50):
        pagina.insert_text(
            (40, 40 + k * 15), "OOO ■■■ 0O0 ● ◼ Lorem 8888 ||| ▌▐", fontsize=12
        )
    # Imagem de ruído e um tabuleiro: nada de QR.
    aleatorio = random.Random(7)
    ruido = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 200, 200), False)
    ruido.set_rect(ruido.irect, (255,))
    for x in range(200):
        for y in range(200):
            if aleatorio.random() < 0.5:
                ruido.set_pixel(x, y, (0,))
    pagina.insert_image(pymupdf.Rect(50, 500, 250, 700), pixmap=ruido)
    forma = pagina.new_shape()
    for i in range(10):
        for j in range(10):
            if (i + j) % 2:
                forma.draw_rect(
                    pymupdf.Rect(300 + i * 10, 500 + j * 10, 310 + i * 10, 510 + j * 10)
                )
    forma.finish(color=None, fill=(0, 0, 0))
    forma.commit()
    assert qrcodes_da_pagina(pagina) == []


# --------------------------------------------------------------------------- #
# API, de ponta a ponta
# --------------------------------------------------------------------------- #


class ProcessadorSincrono:
    def __init__(self, config: Config) -> None:
        self._config = config

    def iniciar(self) -> None:
        pass

    def submeter(self, job_id: str) -> None:
        processar_documento(job_id, self._config)

    def encerrar(self) -> None:
        pass


@pytest.fixture
def cliente(tmp_path: Path) -> Iterator[TestClient]:
    config = Config(diretorio_base=tmp_path / "jobs")
    aplicacao = criar_app(config, ProcessadorSincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def _enviar(cliente: TestClient, caminho: Path) -> tuple[str, list[dict[str, Any]]]:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": (caminho.name, caminho.read_bytes(), "application/pdf")},
    )
    assert resposta.status_code == 202
    job_id = str(resposta.json()["id"])
    corpo = cliente.get(f"/api/documentos/{job_id}").json()
    assert corpo["status"] == "pronto"
    return job_id, corpo["paginas"]


def _decisoes(
    paginas: list[dict[str, Any]], acao_qr: str = "TARJAR"
) -> list[dict[str, Any]]:
    return [
        {
            "entidade_id": e["id"],
            "pagina": p["numero"],
            "acao": acao_qr if e["type"] == TIPO_QR_CODE else e["acao_sugerida"],
        }
        for p in paginas
        for e in p["entidades"]
    ]


@pytest.mark.parametrize("modo", ["imagem", "vetor"])
@pytest.mark.parametrize("rotacao", [0, 90])
def test_exportado_sem_link_qr_nem_anotacao_e_com_hash(
    cliente: TestClient, tmp_path: Path, modo: str, rotacao: int
) -> None:
    job_id, paginas = _enviar(cliente, _pdf_rodape(tmp_path / "r.pdf", modo, rotacao))
    tipos = {e["type"]: e for e in paginas[0]["entidades"]}
    assert {"LINK_VALIDACAO", "HASH_ORIGINAL", TIPO_QR_CODE} <= set(tipos)
    assert tipos["LINK_VALIDACAO"]["acao_sugerida"] == "TARJAR"
    assert tipos[TIPO_QR_CODE]["acao_sugerida"] == "TARJAR"
    # O hash chega como sugestão: visível se ninguém tarjar.
    assert tipos["HASH_ORIGINAL"]["acao_sugerida"] == "PUBLICAR"
    # O QR vem depois das entidades de texto (a exportação depende disso).
    assert paginas[0]["entidades"][-1]["type"] == TIPO_QR_CODE

    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": _decisoes(paginas)}
    )
    assert resposta.status_code == 200, resposta.text
    with pymupdf.open(stream=resposta.content, filetype="pdf") as saida:
        pagina = saida[0]
        texto = pagina.get_text()
        assert "valida.ae" not in texto
        assert HASH in texto
        assert "Link de validação" in texto  # o rótulo fica
        assert pagina.get_links() == []
        assert qrcodes_da_pagina(pagina) == []


def test_hash_tarjado_pelo_revisor_some(cliente: TestClient, tmp_path: Path) -> None:
    job_id, paginas = _enviar(cliente, _pdf_rodape(tmp_path / "r.pdf"))
    decisoes = _decisoes(paginas)
    for decisao, entidade in zip(decisoes, paginas[0]["entidades"], strict=True):
        if entidade["type"] == "HASH_ORIGINAL":
            decisao["acao"] = "TARJAR"
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )
    assert resposta.status_code == 200, resposta.text
    with pymupdf.open(stream=resposta.content, filetype="pdf") as saida:
        assert HASH[:20] not in saida[0].get_text()


def test_qr_publicado_continua_la(cliente: TestClient, tmp_path: Path) -> None:
    job_id, paginas = _enviar(cliente, _pdf_rodape(tmp_path / "r.pdf"))
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar",
        json={"decisoes": _decisoes(paginas, acao_qr="PUBLICAR")},
    )
    assert resposta.status_code == 200, resposta.text
    with pymupdf.open(stream=resposta.content, filetype="pdf") as saida:
        assert len(qrcodes_da_pagina(saida[0])) == 1


def test_qr_sem_decisao_e_400(cliente: TestClient, tmp_path: Path) -> None:
    job_id, paginas = _enviar(cliente, _pdf_rodape(tmp_path / "r.pdf"))
    decisoes = [
        d
        for d in _decisoes(paginas)
        if d["entidade_id"] != paginas[0]["entidades"][-1]["id"]
    ]
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )
    assert resposta.status_code == 400
    assert resposta.json()["detail"]["faltando"][0]["type"] == TIPO_QR_CODE


def test_qr_ignora_caixa_mandada_pelo_cliente(
    cliente: TestClient, tmp_path: Path
) -> None:
    """A caixa do QR é a gravada pelo servidor, não a que vem no pedido."""
    job_id, paginas = _enviar(cliente, _pdf_rodape(tmp_path / "r.pdf"))
    decisoes = _decisoes(paginas)
    decisoes[-1]["bboxes"] = [[0, 0, 1, 1]]
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )
    assert resposta.status_code == 200, resposta.text
    with pymupdf.open(stream=resposta.content, filetype="pdf") as saida:
        assert qrcodes_da_pagina(saida[0]) == []


_CODIGO_LINK = "0a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f6071829"
_HASH_DO_ORIGINAL = "9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c5b4a39281706f5e4d3c2b1a0"


@pytest.mark.parametrize(
    "texto",
    [
        f"Identificador: {_CODIGO_LINK}\nData/Hora em GMT -3:00",
        f"SO: Windows NT 10.0\nautentique.com.br {_CODIGO_LINK} pg. 9 de 9",
        f"https://valida.ae/{_CODIGO_LINK}\nReferencia {_CODIGO_LINK}",
    ],
)
def test_codigo_do_link_do_autentique_e_tarjado_e_o_hash_nao(texto: str) -> None:
    """O código solto remonta o link; o hash do original continua sugestão."""
    texto += f"\nHash SHA256 do original: {_HASH_DO_ORIGINAL}"
    achados = {(e.type.name, e.text) for e in detector_codigo_validacao.detect(texto)}
    assert achados == {
        ("CODIGO_VALIDACAO", _CODIGO_LINK),
        ("HASH_ORIGINAL", _HASH_DO_ORIGINAL),
    }
