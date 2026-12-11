"""Testes da troca de tipo pelo revisor (Fase 12).

``redator.troca.tipos_permitidos`` decide o que pode virar o quê; a API
oferece as trocas em ``tipos_alternativos`` (com a tarja já calculada) e
aceita a escolhida em ``DecisaoEntidade.tipo``. A prova de que a troca
mudou a tarja é sempre o TEXTO do PDF baixado, como em ``test_exportar.py``.

Os números são fictícios, escolhidos pelo algoritmo do DV: ``657.956.308-70``
fecha o DV de CPF e o de PIS; ``747.639.674-36`` fecha só o de PIS.
Fixtures duplicadas de ``test_exportar.py`` de propósito: este arquivo fica
autossuficiente.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import _converter, processar_documento
from redator.api.schemas import EntidadeResponse
from redator.entities import Entity, EntityType
from redator.pdf import CharBox, PageExtraction, bboxes_for_entity, extract_pdf
from redator.perfil import PERFIL_PADRAO, AcaoRedacao
from redator.troca import TIPOS_TROCAVEIS, tipos_permitidos
from redator.validators import is_valid_cpf, is_valid_pis

AMBOS = "657.956.308-70"
SO_PIS = "747.639.674-36"


def _digitos(texto: str) -> str:
    return "".join(c for c in texto if c.isdigit())


def test_premissa_dos_numeros_ficticios() -> None:
    assert is_valid_cpf(_digitos(AMBOS)) and is_valid_pis(_digitos(AMBOS))
    assert not is_valid_cpf(_digitos(SO_PIS)) and is_valid_pis(_digitos(SO_PIS))


# --------------------------------------------------------------------------- #
# tipos_permitidos
# --------------------------------------------------------------------------- #


def _entidade(tipo: EntityType, texto: str) -> Entity:
    return Entity(
        type=tipo,
        start=0,
        end=len(texto),
        text=texto,
        confidence=0.99,
        detector="teste",
        validated=True,
    )


@pytest.mark.parametrize(
    ("tipo", "texto", "esperado"),
    [
        (EntityType.PIS, AMBOS, [EntityType.CPF, EntityType.RG]),
        (EntityType.CPF, AMBOS, [EntityType.PIS, EntityType.RG]),
        # caso 4b: CPF digitado errado que fecha só o PIS — CPF não aparece
        (EntityType.PIS, SO_PIS, [EntityType.RG]),
        (EntityType.CPF_MASCARADO, "***.956.308-**", []),
        (EntityType.CNPJ, "46.634.044/0001-74", []),
        (EntityType.EMAIL, "fulano@example.com", []),
        (EntityType.RG, "42.815.739-6", []),
    ],
)
def test_tipos_permitidos(
    tipo: EntityType, texto: str, esperado: list[EntityType]
) -> None:
    assert tipos_permitidos(_entidade(tipo, texto)) == esperado


def test_troca_nunca_leva_a_publicar_nem_a_cpf_mascarado() -> None:
    assert EntityType.CPF_MASCARADO not in TIPOS_TROCAVEIS
    for tipo in TIPOS_TROCAVEIS:
        assert PERFIL_PADRAO[tipo] is AcaoRedacao.TARJAR


def test_resultado_gravado_antes_do_campo_continua_valido() -> None:
    """``resultado.json`` sem ``tipos_alternativos`` lê como lista vazia."""
    antiga = EntidadeResponse.model_validate(
        {
            "id": "a" * 32,
            "type": "PIS",
            "confidence": 0.99,
            "context": "PIS",
            "requires_review": False,
            "validated": True,
            "bboxes": [[0, 0, 1, 1]],
            "texto_original": AMBOS,
            "pagina": 0,
        }
    )
    assert antiga.tipos_alternativos == []


def _pagina_sintetica(texto: str, *, origem_ocr: bool) -> PageExtraction:
    """Uma caixa por caractere, numa linha; em OCR, todas da mesma palavra."""
    caixas = [
        CharBox(char=c, bbox=(10.0 + 6 * i, 10.0, 16.0 + 6 * i, 20.0), page=0)
        for i, c in enumerate(texto)
    ]
    return PageExtraction(page=0, text=texto, char_boxes=caixas, origem_ocr=origem_ocr)


@pytest.mark.parametrize(("origem_ocr", "caixas_cpf"), [(False, 5), (True, 1)])
def test_alternativa_cpf_tem_a_tarja_de_bboxes_for_entity(
    origem_ocr: bool, caixas_cpf: int
) -> None:
    """Nativo: 5 caixas. OCR: span inteiro, como a exportação faria."""
    pagina = _pagina_sintetica(AMBOS, origem_ocr=origem_ocr)
    pis = _entidade(EntityType.PIS, AMBOS)

    resposta = _converter(pis, pagina)

    alternativas = {a.type: a.bboxes for a in resposta.tipos_alternativos}
    assert set(alternativas) == {"CPF", "RG"}
    assert alternativas["CPF"] == bboxes_for_entity(
        pagina, replace(pis, type=EntityType.CPF)
    )
    assert len(alternativas["CPF"]) == caixas_cpf
    assert alternativas["RG"] == resposta.bboxes


# --------------------------------------------------------------------------- #
# exportação com troca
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
    config = Config(diretorio_base=tmp_path / "jobs", tamanho_maximo_bytes=1024 * 1024)
    aplicacao = criar_app(config, ProcessadorSincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def _job(
    cliente: TestClient, gerador: ModuleType, tmp_path: Path, linha: str
) -> tuple[str, dict[str, Any]]:
    """Sobe um PDF de uma linha e devolve o job e a única entidade dele."""
    pdf = gerador.gerar_pdf(tmp_path / "doc.pdf", [linha])
    job_id = cliente.post(
        "/api/documentos",
        files={"arquivo": ("doc.pdf", pdf.read_bytes(), "application/pdf")},
    ).json()["id"]
    corpo = cliente.get(f"/api/documentos/{job_id}").json()
    (entidade,) = [e for p in corpo["paginas"] for e in p["entidades"]]
    return job_id, entidade


def _exportar(
    cliente: TestClient, job_id: str, entidade: dict[str, Any], **extra: Any
) -> Any:
    decisao = {"entidade_id": entidade["id"], "pagina": 0, "acao": "TARJAR", **extra}
    return cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": [decisao]}
    )


def _texto(conteudo: bytes, tmp_path: Path) -> str:
    caminho = tmp_path / "baixado.pdf"
    caminho.write_bytes(conteudo)
    return "\n".join(p.text for p in extract_pdf(caminho).pages)


def test_api_oferece_as_trocas_com_a_tarja_pronta(
    cliente: TestClient, gerador: ModuleType, tmp_path: Path
) -> None:
    _, entidade = _job(cliente, gerador, tmp_path, f"PIS: {AMBOS}")
    assert entidade["type"] == "PIS"
    alternativas = {a["type"]: a["bboxes"] for a in entidade["tipos_alternativos"]}
    assert set(alternativas) == {"CPF", "RG"}
    assert len(alternativas["CPF"]) == 5
    assert alternativas["RG"] == entidade["bboxes"]


def test_troca_pis_para_cpf_sai_com_tarja_parcial(
    cliente: TestClient, gerador: ModuleType, tmp_path: Path
) -> None:
    job_id, entidade = _job(cliente, gerador, tmp_path, f"PIS: {AMBOS}")

    resposta = _exportar(cliente, job_id, entidade, tipo="CPF")

    assert resposta.status_code == 200, resposta.text
    texto = _texto(resposta.content, tmp_path)
    assert ".956.308-" in texto
    assert "657" not in texto and "70" not in texto


def test_troca_cpf_para_pis_sai_com_tarja_inteira(
    cliente: TestClient, gerador: ModuleType, tmp_path: Path
) -> None:
    job_id, entidade = _job(cliente, gerador, tmp_path, f"CPF nº {AMBOS}")
    assert entidade["type"] == "CPF"

    resposta = _exportar(cliente, job_id, entidade, tipo="PIS")

    assert resposta.status_code == 200, resposta.text
    assert not any(c.isdigit() for c in _texto(resposta.content, tmp_path))


def test_tipo_igual_ao_detectado_nao_troca_nada(
    cliente: TestClient, gerador: ModuleType, tmp_path: Path
) -> None:
    job_id, entidade = _job(cliente, gerador, tmp_path, f"CPF nº {AMBOS}")
    resposta = _exportar(cliente, job_id, entidade, tipo="CPF")
    assert resposta.status_code == 200
    assert ".956.308-" in _texto(resposta.content, tmp_path)


@pytest.mark.parametrize(
    ("linha", "extra", "trecho"),
    [
        (f"PIS: {AMBOS}", {"tipo": "CPF", "acao": "PUBLICAR"}, "so vale com TARJAR"),
        (f"PIS: {AMBOS}", {"tipo": "CNPJ"}, "nao pode ser trocada para CNPJ"),
        (f"PIS: {AMBOS}", {"tipo": "CPF_MASCARADO"}, "para CPF_MASCARADO"),
        (f"PIS: {AMBOS}", {"tipo": "NAO_EXISTE"}, "tipo desconhecido"),
        # PIS que não fecha o DV de CPF: a troca para CPF não existe. Com
        # rótulo de PIS, porque desde a Fase 14 é só assim que ele sai.
        (f"PIS: {SO_PIS}", {"tipo": "CPF"}, "nao pode ser trocada para CPF"),
    ],
)
def test_troca_recusada_e_400_e_o_job_continua_vivo(
    cliente: TestClient,
    gerador: ModuleType,
    tmp_path: Path,
    linha: str,
    extra: dict[str, Any],
    trecho: str,
) -> None:
    job_id, entidade = _job(cliente, gerador, tmp_path, linha)

    resposta = _exportar(cliente, job_id, entidade, **extra)

    assert resposta.status_code == 400
    assert trecho in resposta.json()["detail"]
    assert _digitos(entidade["texto_original"]) not in resposta.text
    assert cliente.get(f"/api/documentos/{job_id}").status_code == 200


def test_tarja_manual_com_tipo_e_400(
    cliente: TestClient, gerador: ModuleType, tmp_path: Path
) -> None:
    job_id, entidade = _job(cliente, gerador, tmp_path, f"PIS: {AMBOS}")
    decisoes = [
        {"entidade_id": entidade["id"], "pagina": 0, "acao": "TARJAR"},
        {
            "entidade_id": "manual-1",
            "pagina": 0,
            "acao": "TARJAR",
            "bboxes": [[10, 10, 50, 30]],
            "tipo": "CPF",
        },
    ]
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )
    assert resposta.status_code == 400
    assert "tarja manual" in resposta.json()["detail"]


def test_log_registra_a_troca_sem_valor_nem_job_id(
    cliente: TestClient,
    gerador: ModuleType,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    job_id, entidade = _job(cliente, gerador, tmp_path, f"PIS: {AMBOS}")

    with caplog.at_level(logging.INFO, logger="redator.api.app"):
        assert _exportar(cliente, job_id, entidade, tipo="CPF").status_code == 200

    (linha,) = [r.getMessage() for r in caplog.records if "corrigido" in r.getMessage()]
    assert "PIS->CPF x1" in linha
    assert job_id[:8] in linha and job_id not in linha
    assert _digitos(AMBOS) not in _digitos(linha)
    assert AMBOS not in linha and entidade["id"] not in linha
