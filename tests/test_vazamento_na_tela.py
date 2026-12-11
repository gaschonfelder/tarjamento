"""Onde a verificação reprovou: as caixas de cada vazamento chegam à tela.

Antes, a exportação reprovada dizia só "a verificação reprovou". O revisor
não sabia o que nem onde corrigir. Agora cada vazamento com lugar na página
leva as caixas do trecho achado, e a API as devolve no espaço da TELA (o da
página como é exibida, girada se tiver ``/Rotate``), o mesmo das tarjas.

Os vazamentos aqui são provocados adulterando o PDF de saída ou
desligando a conversão da tarja manual, como em ``test_verificacao`` e
``test_tarja_manual``. Tudo sintético; o valor nunca sai na resposta.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

import redator.api.app
from redator.api.acesso import Acesso
from redator.api.app import _vazamentos_para_tela, criar_app
from redator.api.config import Config
from redator.api.jobs import processar_documento
from redator.detectors import TODOS_DETECTORES
from redator.pdf import process_pdf
from redator.perfil import aplicar_perfil
from redator.redacao import redigir_pdf
from redator.verificacao import VazamentoDetectado, verificar_redacao

DETECTORES = list(TODOS_DETECTORES)
ALVO = "SEGREDO-MANUAL-XYZ"
Caixa = tuple[float, float, float, float]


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


def _perto(a: Any, b: Any, tolerancia: float = 1.5) -> bool:
    return all(abs(x - y) <= tolerancia for x, y in zip(a, b, strict=True))


def _uniao(caixas: Any) -> Caixa:
    return (
        min(c[0] for c in caixas),
        min(c[1] for c in caixas),
        max(c[2] for c in caixas),
        max(c[3] for c in caixas),
    )


# --------------------------------------------------------------------------- #
# o verificador diz onde achou
# --------------------------------------------------------------------------- #


def test_cpf_que_voltou_traz_as_caixas_de_onde_esta(
    gerador: ModuleType, tmp_path: Path
) -> None:
    entrada = gerador.gerar_pdf_paginas(
        tmp_path / "duas.pdf",
        [["CPF nº 529.982.247-25"], ["CPF nº 111.444.777-35"]],
    )
    entidades = {
        pagina: aplicar_perfil(lista)
        for pagina, lista in process_pdf(entrada, DETECTORES).items()
    }
    saida = tmp_path / "redigido.pdf"
    assert redigir_pdf(entrada, saida, entidades).verificacao.aprovado is True

    adulterado = tmp_path / "adulterado.pdf"
    with pymupdf.open(saida) as documento:
        documento[1].insert_text(
            (72, 500), "CPF nº 111.444.777-35", fontname="helv", fontsize=11
        )
        onde = documento[1].search_for("111.444.777-35")[0]
        documento.save(adulterado)

    (vazamento,) = verificar_redacao(adulterado, DETECTORES, entidades).vazamentos

    assert vazamento.pagina == 1
    assert vazamento.caixas
    assert _perto(_uniao(vazamento.caixas), tuple(onde), tolerancia=3.0)


def test_vazamento_sem_lugar_na_pagina_vem_sem_caixas(tmp_path: Path) -> None:
    caminho = tmp_path / "meta.pdf"
    with pymupdf.open() as documento:
        documento.new_page().insert_text((72, 100), "Sem dado.", fontname="helv")
        documento.set_metadata({"author": "Fulano de Tal"})
        documento.save(caminho)

    relatorio = verificar_redacao(caminho, DETECTORES, {})

    assert relatorio.vazamentos
    assert all(v.caixas == () for v in relatorio.vazamentos)


# --------------------------------------------------------------------------- #
# a API leva as caixas para o espaço da tela
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rotacao", [0, 90, 180, 270])
def test_caixas_vao_para_o_espaco_da_tela(tmp_path: Path, rotacao: int) -> None:
    caminho = tmp_path / "girada.pdf"
    with pymupdf.open() as documento:
        pagina = documento.new_page()
        pagina.insert_text((72, 300), ALVO, fontname="helv", fontsize=14)
        sem_rotacao = pagina.search_for(ALVO)[0]
        pagina.set_rotation(rotacao)
        na_tela = sem_rotacao * pagina.rotation_matrix
        documento.save(caminho)

    vazamento = VazamentoDetectado(
        pagina=0,
        entity=None,
        origem="texto",
        detalhe="x",
        caixas=(tuple(sem_rotacao),),  # type: ignore[arg-type]
    )
    (saida,) = _vazamentos_para_tela(caminho, [vazamento])

    assert saida["pagina"] == 0
    (caixa,) = saida["caixas"]
    assert _perto(caixa, tuple(na_tela))


def test_original_ilegivel_nao_esconde_o_relatorio(tmp_path: Path) -> None:
    vazamento = VazamentoDetectado(
        pagina=0, entity=None, origem="texto", detalhe="motivo", caixas=((1, 2, 3, 4),)
    )

    (saida,) = _vazamentos_para_tela(tmp_path / "nao-existe.pdf", [vazamento])

    assert saida == {
        "origem": "texto",
        "pagina": 0,
        "tipo": None,
        "detalhe": "motivo",
        "caixas": [],
    }


def test_resposta_500_aponta_a_tarja_manual_que_falhou(
    cliente: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem a conversão da tarja (sabotagem), a resposta diz onde ela está."""
    monkeypatch.setattr(
        redator.api.app, "_manuais_sem_rotacao", lambda _caminho, manuais: manuais
    )
    caminho = tmp_path / "girada.pdf"
    with pymupdf.open() as documento:
        pagina = documento.new_page()
        pagina.insert_text((72, 300), ALVO, fontname="helv", fontsize=14)
        alvo = pagina.search_for(ALVO)[0]
        pagina.set_rotation(90)
        na_tela = alvo * pagina.rotation_matrix
        documento.save(caminho)

    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": ("girada.pdf", caminho.read_bytes(), "application/pdf")},
    )
    job_id = resposta.json()["id"]
    decisoes = [
        {
            "entidade_id": "manual-1",
            "pagina": 0,
            "acao": "TARJAR",
            "bboxes": [list(na_tela)],
        }
    ]
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )

    assert resposta.status_code == 500
    (vazamento,) = resposta.json()["detail"]["vazamentos"]
    assert vazamento["origem"] == "tarja_manual"
    assert vazamento["pagina"] == 0
    (caixa,) = vazamento["caixas"]
    assert _perto(caixa, tuple(na_tela))
    assert ALVO not in resposta.text
