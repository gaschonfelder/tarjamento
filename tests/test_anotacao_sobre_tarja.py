"""Carimbo ou destaque por cima de uma tarja manual (Fase 19).

A Fase 18 passou a reprovar a exportação quando uma anotação visual fica
por cima de uma tarja manual. A redação continua sem apagá-la por conta
própria: a interface lista as anotações (``GET .../anotacoes``) e o revisor
pode pedir a remoção de uma delas (``anotacoes_removidas`` na exportação).
Aqui se prova:

- a lista traz só o que desenha e aparece, na caixa da tela, nas 4 rotações;
- sem pedido, nada muda: continua reprovando;
- com o pedido, só aquela anotação sai, e a exportação aprova;
- um pedido que não é de anotação visual é recusado, sem tocar no PDF.

Tudo sintético; fixtures próprias.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import processar_documento
from redator.redacao import anotacoes_visuais, redigir_pdf

ROTACOES = [0, 90, 180, 270]
Caixa = tuple[float, float, float, float]

#: Onde o carimbo é desenhado, no espaço sem rotação.
CARIMBO = pymupdf.Rect(100, 100, 300, 200)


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
    config = Config(diretorio_base=tmp_path / "jobs", ttl_segundos=1800)
    aplicacao = criar_app(config, ProcessadorSincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def _pdf(caminho: Path, rotacao: int = 0) -> tuple[Path, Caixa]:
    """Carimbo verde + nota de comentário + destaque longe; devolve a caixa
    do carimbo NA TELA, com folga, para servir de tarja manual."""
    documento = pymupdf.open()
    pagina = documento.new_page()
    pagina.insert_text((72, 500), "Texto de fora da tarja.", fontname="helv")
    retangulo = pagina.add_rect_annot(CARIMBO)  # 0 no /Annots
    retangulo.set_colors(stroke=(1, 0, 0), fill=(0, 1, 0))
    retangulo.update()
    pagina.add_text_annot((400, 400), "nota")  # 1, e o Popup dela, 2
    pagina.add_highlight_annot(pymupdf.Rect(72, 488, 200, 504))  # 3
    pagina.set_rotation(rotacao)
    na_tela = (CARIMBO + (-10, -10, 10, 10)) * pagina.rotation_matrix
    documento.save(caminho)
    documento.close()
    return caminho, (na_tela.x0, na_tela.y0, na_tela.x1, na_tela.y1)


def _subtipos(caminho: Path) -> list[str]:
    with pymupdf.open(caminho) as documento:
        return sorted(a.type[1] for a in documento[0].annots())


# --------------------------------------------------------------------------- #
# a lista
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rotacao", ROTACOES)
def test_lista_so_o_que_desenha_na_caixa_da_tela(tmp_path: Path, rotacao: int) -> None:
    caminho, _ = _pdf(tmp_path / "entrada.pdf", rotacao)

    anotacoes = anotacoes_visuais(caminho)

    assert [(a.subtipo, a.indice) for a in anotacoes] == [
        ("Square", 0),
        ("Highlight", 3),
    ]
    with pymupdf.open(caminho) as documento:
        pagina = documento[0]
        esperadas = [
            (a.rect * pagina.rotation_matrix).normalize()
            for a in pagina.annots()
            if a.type[1] in {"Square", "Highlight"}
        ]
    for anotacao, esperada in zip(anotacoes, esperadas, strict=True):
        assert anotacao.caixa == pytest.approx(tuple(esperada), abs=0.01)


def test_anotacao_oculta_nao_entra(tmp_path: Path) -> None:
    caminho = tmp_path / "oculta.pdf"
    documento = pymupdf.open()
    anotacao = documento.new_page().add_rect_annot(CARIMBO)
    anotacao.set_flags(pymupdf.PDF_ANNOT_IS_HIDDEN)
    anotacao.update()
    documento.save(caminho)
    documento.close()

    assert anotacoes_visuais(caminho) == []


# --------------------------------------------------------------------------- #
# a redação
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rotacao", ROTACOES)
def test_sem_pedido_continua_reprovando(tmp_path: Path, rotacao: int) -> None:
    caminho, tarja = _pdf(tmp_path / "entrada.pdf", rotacao)

    relatorio = _redigir(caminho, tmp_path / "saida.pdf", tarja, None)

    assert [v.origem for v in relatorio.verificacao.vazamentos] == ["tarja_manual"]
    assert relatorio.anotacoes_removidas_pelo_revisor == 0


@pytest.mark.parametrize("rotacao", ROTACOES)
def test_com_pedido_so_o_carimbo_sai_e_aprova(tmp_path: Path, rotacao: int) -> None:
    caminho, tarja = _pdf(tmp_path / "entrada.pdf", rotacao)
    saida = tmp_path / "saida.pdf"

    relatorio = _redigir(caminho, saida, tarja, {0: {0}})

    assert relatorio.verificacao.aprovado, relatorio.verificacao.vazamentos
    assert relatorio.anotacoes_removidas_pelo_revisor == 1
    # O destaque, que o revisor não pediu para tirar, continua.
    assert _subtipos(saida) == ["Highlight"]


@pytest.mark.parametrize("indice", [1, 2, 99])
def test_pedido_que_nao_e_anotacao_visual_e_recusado(
    tmp_path: Path, indice: int
) -> None:
    """A nota (1), o Popup dela (2) e um índice que não existe."""
    caminho, tarja = _pdf(tmp_path / "entrada.pdf")
    saida = tmp_path / "saida.pdf"

    with pytest.raises(ValueError, match="nao sao anotacoes visuais"):
        _redigir(caminho, saida, tarja, {0: {indice}})
    assert not saida.exists()


def _redigir(
    caminho: Path, saida: Path, tarja: Caixa, remover: dict[int, set[int]] | None
) -> Any:
    with pymupdf.open(caminho) as documento:
        sem_rotacao = pymupdf.Rect(tarja) * documento[0].derotation_matrix
    return redigir_pdf(
        caminho,
        saida,
        {},
        redacoes_manuais_por_pagina={0: [tuple(sem_rotacao.normalize())]},
        tarjas_manuais_na_tela={0: [tarja]},
        anotacoes_a_remover=remover,
    )


# --------------------------------------------------------------------------- #
# pela API
# --------------------------------------------------------------------------- #


def _enviar(cliente: TestClient, caminho: Path) -> str:
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": (caminho.name, caminho.read_bytes(), "application/pdf")},
    )
    assert resposta.status_code == 202
    return str(resposta.json()["id"])


def _exportar(
    cliente: TestClient, job_id: str, tarja: Caixa, removidas: list[dict[str, int]]
) -> Any:
    corpo = cliente.get(f"/api/documentos/{job_id}").json()
    decisoes = [
        {"entidade_id": e["id"], "pagina": p["numero"], "acao": "TARJAR"}
        for p in corpo["paginas"]
        for e in p["entidades"]
    ]
    decisoes.append(
        {"entidade_id": "manual-1", "pagina": 0, "acao": "TARJAR", "bboxes": [tarja]}
    )
    return cliente.post(
        f"/api/documentos/{job_id}/exportar",
        json={"decisoes": decisoes, "anotacoes_removidas": removidas},
    )


def test_api_lista_as_anotacoes(cliente: TestClient, tmp_path: Path) -> None:
    caminho, _ = _pdf(tmp_path / "entrada.pdf", 90)
    job_id = _enviar(cliente, caminho)

    resposta = cliente.get(f"/api/documentos/{job_id}/anotacoes")

    assert resposta.status_code == 200
    assert [(a["pagina"], a["indice"], a["subtipo"]) for a in resposta.json()] == [
        (0, 0, "Square"),
        (0, 3, "Highlight"),
    ]


def test_api_anotacoes_de_job_inexistente_e_404(cliente: TestClient) -> None:
    assert cliente.get("/api/documentos/" + "0" * 32 + "/anotacoes").status_code == 404


def test_api_sem_pedido_reprova_e_com_pedido_aprova(
    cliente: TestClient, tmp_path: Path
) -> None:
    caminho, tarja = _pdf(tmp_path / "entrada.pdf", 270)

    reprovada = _exportar(cliente, _enviar(cliente, caminho), tarja, [])
    assert reprovada.status_code == 500
    assert {v["origem"] for v in reprovada.json()["detail"]["vazamentos"]} == {
        "tarja_manual"
    }

    aprovada = _exportar(
        cliente, _enviar(cliente, caminho), tarja, [{"pagina": 0, "indice": 0}]
    )
    assert aprovada.status_code == 200
    saida = tmp_path / "baixado.pdf"
    saida.write_bytes(aprovada.content)
    assert _subtipos(saida) == ["Highlight"]


def test_api_pedido_desconhecido_e_400_e_o_job_continua(
    cliente: TestClient, tmp_path: Path
) -> None:
    caminho, tarja = _pdf(tmp_path / "entrada.pdf")
    job_id = _enviar(cliente, caminho)

    resposta = _exportar(cliente, job_id, tarja, [{"pagina": 0, "indice": 1}])

    assert resposta.status_code == 400
    assert cliente.get(f"/api/documentos/{job_id}").status_code == 200
