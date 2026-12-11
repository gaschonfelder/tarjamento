"""Tarja manual em página girada, e a verificação dela (A02, Fase 18).

A interface desenha a tarja manual sobre a página como é EXIBIDA. Numa
página com ``/Rotate``, esse espaço não é o da redação; antes da Fase 18 a
caixa ia sem conversão, caía em outro lugar e o dado ficava à vista, com a
verificação aprovando. Aqui se prova, sempre pelo PDF BAIXADO ou salvo:

- a palavra sob a tarja some nas 4 rotações, pela API;
- numa página que é só imagem, girada, a região fica preta;
- a verificação reprova uma tarja mal posicionada (o comportamento antigo);
- e não reprova o que está certo (caractere só raspado pela caixa).

Tudo sintético; fixtures próprias, sem importar de outro arquivo de teste.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import redator.api.app
from redator.api.acesso import Acesso
from redator.api.app import _manuais_sem_rotacao, criar_app
from redator.api.config import Config
from redator.api.jobs import processar_documento
from redator.redacao import redigir_pdf

ALVO = "SEGREDO-MANUAL-XYZ"
ROTACOES = [0, 90, 180, 270]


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
def config(tmp_path: Path) -> Config:
    return Config(diretorio_base=tmp_path / "jobs", ttl_segundos=1800)


@pytest.fixture
def cliente(config: Config) -> Iterator[TestClient]:
    aplicacao = criar_app(config, ProcessadorSincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


Caixa = tuple[float, float, float, float]


def _caixa(retangulo: pymupdf.Rect) -> Caixa:
    return (retangulo.x0, retangulo.y0, retangulo.x1, retangulo.y1)


def _pdf_com_alvo(caminho: Path, rotacao: int) -> tuple[Path, Caixa]:
    """Uma página com ``ALVO`` em texto nativo; devolve a caixa dele NA TELA."""
    documento = pymupdf.open()
    pagina = documento.new_page()
    pagina.insert_text((72, 300), ALVO, fontname="helv", fontsize=14)
    pagina.insert_text((72, 500), "Texto de fora da tarja.", fontname="helv")
    alvo = pagina.search_for(ALVO)[0]
    pagina.set_rotation(rotacao)
    na_tela = alvo * pagina.rotation_matrix  # o que a interface mostra e devolve
    documento.save(caminho)
    documento.close()
    return caminho, _caixa(na_tela)


def _pdf_so_imagem(caminho: Path, rotacao: int) -> Path:
    """Uma página que é só uma imagem cinza, sem texto, girada."""
    imagem = Image.new("L", (300, 400), 128)
    dados = io.BytesIO()
    imagem.save(dados, format="PNG")
    documento = pymupdf.open()
    pagina = documento.new_page()
    pagina.insert_image(pagina.rect, stream=dados.getvalue())
    pagina.set_rotation(rotacao)
    documento.save(caminho)
    documento.close()
    return caminho


def _exportar(cliente: TestClient, caminho: Path, caixas: list[Any]) -> Any:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": (caminho.name, caminho.read_bytes(), "application/pdf")},
    )
    assert resposta.status_code == 202
    job_id = resposta.json()["id"]
    corpo = cliente.get(f"/api/documentos/{job_id}").json()
    decisoes = [
        {"entidade_id": e["id"], "pagina": p["numero"], "acao": "TARJAR"}
        for p in corpo["paginas"]
        for e in p["entidades"]
    ]
    decisoes.append(
        {"entidade_id": "manual-1", "pagina": 0, "acao": "TARJAR", "bboxes": caixas}
    )
    return cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )


def _regiao_preta(caminho: Path, caixa_na_tela: Caixa) -> bool:
    with pymupdf.open(caminho) as documento:
        pagina = documento[0]
        miolo = pymupdf.Rect(caixa_na_tela) + (1, 1, -1, -1)
        imagem = pagina.get_pixmap(clip=miolo, dpi=72, colorspace=pymupdf.csGRAY)
        return max(imagem.samples) <= 16


def _texto(caminho: Path) -> str:
    with pymupdf.open(caminho) as documento:
        return documento[0].get_text()


# --------------------------------------------------------------------------- #
# pela API: a tarja cai onde foi desenhada, em qualquer rotação
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rotacao", ROTACOES)
def test_palavra_sob_a_tarja_manual_some_em_todas_as_rotacoes(
    cliente: TestClient, tmp_path: Path, rotacao: int
) -> None:
    entrada, na_tela = _pdf_com_alvo(tmp_path / f"r{rotacao}.pdf", rotacao)

    resposta = _exportar(cliente, entrada, [list(na_tela)])

    assert resposta.status_code == 200
    baixado = tmp_path / "baixado.pdf"
    baixado.write_bytes(resposta.content)
    texto = _texto(baixado)
    assert ALVO not in texto
    assert "Texto de fora da tarja." in texto, "a tarja nao pode cair em outro lugar"
    assert _regiao_preta(baixado, na_tela)


def test_caso_f_da_auditoria_texto_alvo_nao_fica_no_arquivo(
    cliente: TestClient, tmp_path: Path
) -> None:
    """O caso F de ``bench_vazamentos.py``: /Rotate 90 e a caixa da tela."""
    entrada, na_tela = _pdf_com_alvo(tmp_path / "f_girada.pdf", 90)

    resposta = _exportar(cliente, entrada, [list(na_tela)])

    assert resposta.status_code == 200
    baixado = tmp_path / "baixado.pdf"
    baixado.write_bytes(resposta.content)
    with pymupdf.open(baixado) as documento:
        texto_alvo_ainda_no_arquivo = ALVO in documento[0].get_text()
    assert texto_alvo_ainda_no_arquivo is False


@pytest.mark.parametrize("rotacao", [90, 180, 270])
def test_pagina_so_imagem_girada_fica_preta_sob_a_tarja(
    cliente: TestClient, tmp_path: Path, rotacao: int
) -> None:
    entrada = _pdf_so_imagem(tmp_path / f"img{rotacao}.pdf", rotacao)
    # Um canto da página exibida: fora do centro, para a rotação importar.
    na_tela = (40.0, 60.0, 200.0, 140.0)

    resposta = _exportar(cliente, entrada, [list(na_tela)])

    assert resposta.status_code == 200
    baixado = tmp_path / "baixado.pdf"
    baixado.write_bytes(resposta.content)
    assert _regiao_preta(baixado, na_tela)


# --------------------------------------------------------------------------- #
# a verificação reprova a tarja mal posicionada
# --------------------------------------------------------------------------- #


def test_tarja_sem_conversao_reprova_na_verificacao(tmp_path: Path) -> None:
    """O que o app.py fazia antes: a caixa da tela direto para a redação."""
    entrada, na_tela = _pdf_com_alvo(tmp_path / "girada.pdf", 90)

    relatorio = redigir_pdf(
        entrada,
        tmp_path / "saida.pdf",
        {},
        redacoes_manuais_por_pagina={0: [na_tela]},
        tarjas_manuais_na_tela={0: [na_tela]},
    )

    assert not relatorio.verificacao.aprovado
    vazamentos = relatorio.verificacao.vazamentos
    assert [v.origem for v in vazamentos] == ["tarja_manual"]
    assert vazamentos[0].pagina == 0
    assert "caractere(s) ainda sob ela" in vazamentos[0].detalhe
    assert "nao esta toda preta" in vazamentos[0].detalhe
    assert ALVO not in vazamentos[0].detalhe


def test_imagem_girada_com_tarja_sem_conversao_reprova(tmp_path: Path) -> None:
    entrada = _pdf_so_imagem(tmp_path / "img.pdf", 90)
    na_tela = (40.0, 60.0, 200.0, 140.0)

    relatorio = redigir_pdf(
        entrada,
        tmp_path / "saida.pdf",
        {},
        redacoes_manuais_por_pagina={0: [na_tela]},
        tarjas_manuais_na_tela={0: [na_tela]},
    )

    assert [v.origem for v in relatorio.verificacao.vazamentos] == ["tarja_manual"]
    assert "nao esta toda preta" in relatorio.verificacao.vazamentos[0].detalhe


def test_exportacao_com_conversao_quebrada_vira_500(
    cliente: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sabotagem: sem a conversão, a API não serve o PDF."""
    monkeypatch.setattr(
        redator.api.app, "_manuais_sem_rotacao", lambda _caminho, manuais: manuais
    )
    entrada, na_tela = _pdf_com_alvo(tmp_path / "girada.pdf", 270)

    resposta = _exportar(cliente, entrada, [list(na_tela)])

    assert resposta.status_code == 500
    origens = {v["origem"] for v in resposta.json()["detail"]["vazamentos"]}
    assert origens == {"tarja_manual"}


def test_anotacao_desenhada_por_cima_da_tarja_reprova(tmp_path: Path) -> None:
    """A redação não apaga um carimbo sob a área: ele fica por cima do preto."""
    caminho = tmp_path / "carimbo.pdf"
    documento = pymupdf.open()
    pagina = documento.new_page()
    retangulo = pagina.add_rect_annot(pymupdf.Rect(100, 100, 300, 200))
    retangulo.set_colors(stroke=(1, 0, 0), fill=(0, 1, 0))
    retangulo.update()
    documento.save(caminho)
    documento.close()

    relatorio = redigir_pdf(
        caminho,
        tmp_path / "saida.pdf",
        {},
        redacoes_manuais_por_pagina={0: [(90.0, 90.0, 310.0, 210.0)]},
    )

    assert [v.origem for v in relatorio.verificacao.vazamentos] == ["tarja_manual"]


# --------------------------------------------------------------------------- #
# e não reprova o que está certo
# --------------------------------------------------------------------------- #


def test_caractere_so_raspado_pela_caixa_nao_reprova(tmp_path: Path) -> None:
    """A redação mantém o que a caixa só toca (< 1 pt); a verificação também."""
    caminho = tmp_path / "raspado.pdf"
    documento = pymupdf.open()
    pagina = documento.new_page()
    pagina.insert_text((72, 300), "ABCDEF", fontname="helv", fontsize=14)
    primeira = pagina.search_for("A")[0]
    documento.save(caminho)
    documento.close()
    caixa = (20.0, 250.0, primeira.x0 + 0.5, 350.0)

    relatorio = redigir_pdf(
        caminho, tmp_path / "saida.pdf", {}, redacoes_manuais_por_pagina={0: [caixa]}
    )

    assert "ABCDEF" in _texto(tmp_path / "saida.pdf"), "premissa: nada foi removido"
    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos


def test_tarja_em_pagina_sem_rotacao_continua_aprovada(tmp_path: Path) -> None:
    entrada, na_tela = _pdf_com_alvo(tmp_path / "reta.pdf", 0)

    relatorio = redigir_pdf(
        entrada,
        tmp_path / "saida.pdf",
        {},
        redacoes_manuais_por_pagina={0: [na_tela]},
    )

    assert relatorio.verificacao.aprovado
    assert ALVO not in _texto(tmp_path / "saida.pdf")


# --------------------------------------------------------------------------- #
# a conversão em si
# --------------------------------------------------------------------------- #


def test_conversao_na_pagina_sem_rotacao_nao_muda_a_caixa(tmp_path: Path) -> None:
    entrada, na_tela = _pdf_com_alvo(tmp_path / "reta.pdf", 0)

    convertidas = _manuais_sem_rotacao(entrada, {0: [na_tela]})

    assert convertidas == {0: [na_tela]}


@pytest.mark.parametrize("rotacao", ROTACOES)
def test_conversao_e_o_inverso_da_ida(tmp_path: Path, rotacao: int) -> None:
    caminho = tmp_path / "pagina.pdf"
    documento = pymupdf.open()
    pagina = documento.new_page()
    pagina.insert_text((72, 300), ALVO, fontname="helv", fontsize=14)
    alvo = pagina.search_for(ALVO)[0]
    pagina.set_rotation(rotacao)
    na_tela = _caixa(alvo * pagina.rotation_matrix)
    documento.save(caminho)
    documento.close()

    (convertida,) = _manuais_sem_rotacao(caminho, {0: [na_tela]})[0]

    assert convertida == pytest.approx(_caixa(alvo), abs=1e-3)


def test_conversao_recorta_a_pagina_e_descarta_caixa_de_fora(tmp_path: Path) -> None:
    entrada, _ = _pdf_com_alvo(tmp_path / "girada.pdf", 90)
    with pymupdf.open(entrada) as documento:
        largura = documento[0].rect.width

    convertidas = _manuais_sem_rotacao(
        entrada,
        {
            0: [
                (-50.0, -50.0, 40.0, 30.0),  # passa da borda: é recortada
                (largura + 10, 0.0, largura + 90, 50.0),  # toda fora: sai
                (120.0, 90.0, 60.0, 10.0),  # invertida: é normalizada
            ]
        },
    )

    caixas = convertidas[0]
    assert len(caixas) == 2
    with pymupdf.open(entrada) as documento:
        pagina = pymupdf.Rect(documento[0].rect) * documento[0].derotation_matrix
    for x0, y0, x1, y1 in caixas:
        assert x0 < x1 and y0 < y1
        assert pagina.contains(pymupdf.Rect(x0, y0, x1, y1))
