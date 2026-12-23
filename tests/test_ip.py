"""Endereço de IP do registro de assinatura (Autentique e parecidos).

O PDF sintético imita o bloco do Autentique: três colunas, rótulo numa fonte
e valor em outra. Os endereços são das faixas reservadas para documentação.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from redator.api.acesso import Acesso
from redator.api.app import criar_app
from redator.api.config import Config
from redator.api.jobs import processar_documento
from redator.detectors import TODOS_DETECTORES
from redator.pipeline import detect_all

IP = "203.0.113.62"
IPV6 = "2001:db8:14c:7f28:9d5e:1a2b:3c4d:5e6f"
COORDENADAS = "-23.5015, -47.4526"

COLUNAS = [
    [("Endereço de IP:", IP), ("Porta:", "45290"), ("SO:", "iOS 27.2")],
    [
        ("Navegador:", "Mobile Safari/27.2"),
        ("Arquitetura:", "ARM64"),
        ("Render engine:", "Gecko"),
    ],
    [
        ("Tipo de geolocalização:", "IP"),
        ("Precisão:", "5km+"),
        ("Latitude e longitude:", COORDENADAS),
    ],
]


def _achados(texto: str) -> list[str]:
    return [
        e.text
        for e in detect_all(texto, TODOS_DETECTORES)
        if e.type.name == "ENDERECO_IP"
    ]


def test_bloco_do_autentique_por_linha() -> None:
    texto = "\n".join(
        " ".join(f"{r} {v}" for r, v in linha) for linha in zip(*COLUNAS, strict=True)
    )
    assert _achados(texto) == [IP]


def test_bloco_do_autentique_com_valor_na_linha_de_baixo() -> None:
    texto = "\n".join(f"{r}\n{v}" for coluna in COLUNAS for r, v in coluna)
    assert _achados(texto) == [IP]


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        (f"IP: {IPV6}", IPV6),
        (
            f"Endereço de IP: {IPV6[:27]}\n{IPV6[27:]}\nPorta: 443",
            f"{IPV6[:27]}\n{IPV6[27:]}",
        ),
        ("Endereço IP: 8.8.4.4", "8.8.4.4"),
        ("Endereço de IP: 203. 0.113,62", "203. 0.113,62"),
        (f"IP: {IP}:45290", IP),
        ("IP: ::ffff:8.8.8.8 Porta: 443", "::ffff:8.8.8.8"),
        (f"IP: ::ffff:{IP}", f"::ffff:{IP}"),
        (f"Endereço de IP{IP} Navegador", IP),
        (f"Endereço de IP{IPV6} Navegador", IPV6),
        (f"Assinou - IP: {IP} (exemplo.com.br porta: 5123)", IP),
    ],
)
def test_outras_formas(texto: str, esperado: str) -> None:
    assert _achados(texto) == [esperado]


def test_ip_sem_rotulo_sai_para_revisao() -> None:
    (ip,) = detect_all("acesso por 198.51.100.7 em 10/12/2026", TODOS_DETECTORES)
    assert ip.type.name == "ENDERECO_IP"
    assert ip.requires_review


@pytest.mark.parametrize(
    "texto",
    [
        "Natureza de despesa 3.3.90.39, fonte 01.110.0000",
        "Conforme a cláusula 1.2.3.4 do contrato",
        "Sala 12, porta: 3, bloco B",
        "Reunião às 12:30:45 de 10/12/2026",
        "Tipo de geolocalização: IP Precisão: 5km+",
        "R$ 1.234,56 e R$ 7.890,12",
        "Mobile Safari/604.1 Chrome/143.0.0.0",
        "Dotação 10.302.0001.2001 - 3.3.90.30",
        "IP nº 123/2026 (inquérito policial)",
        "a :: b, face:cafe",
        "IP do equipamento: 192.168.10.247",
        "IP: 10.0.0.5",
        "IP: fe80::1a2b:3c4d",
        "IP: ::ffff:192.168.10.247",
    ],
)
def test_o_que_nao_e_registro_de_acesso(texto: str) -> None:
    assert _achados(texto) == []


def _pdf(caminho: Path) -> Path:
    documento = pymupdf.open()
    pagina = documento.new_page()
    for x, coluna in zip((40, 200, 370), COLUNAS, strict=True):
        for k, (rotulo, valor) in enumerate(coluna):
            y = 200 + k * 12
            pagina.insert_text((x, y), rotulo, fontsize=8)
            largura = pymupdf.get_text_length(rotulo, fontsize=8)
            pagina.insert_text((x + largura + 3, y), valor, fontsize=7, fontname="cour")
    documento.save(str(caminho))
    return caminho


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


def test_pdf_exportado(cliente: TestClient, tmp_path: Path) -> None:
    """Sai só o IP; porta, coordenadas e o resto do bloco ficam."""
    caminho = _pdf(tmp_path / "a.pdf")
    resposta = cliente.post(
        "/api/documentos",
        files={"arquivo": ("a.pdf", caminho.read_bytes(), "application/pdf")},
    )
    job_id = resposta.json()["id"]
    paginas = cliente.get(f"/api/documentos/{job_id}").json()["paginas"]
    entidades = paginas[0]["entidades"]
    assert [(e["type"], e["acao_sugerida"]) for e in entidades] == [
        ("ENDERECO_IP", "TARJAR")
    ]

    decisoes = [
        {
            "entidade_id": e["id"],
            "pagina": paginas[0]["numero"],
            "acao": "TARJAR",
        }
        for e in entidades
    ]
    resposta = cliente.post(
        f"/api/documentos/{job_id}/exportar", json={"decisoes": decisoes}
    )
    assert resposta.status_code == 200, resposta.text
    with pymupdf.open(stream=resposta.content, filetype="pdf") as saida:
        texto = saida[0].get_text()
    assert IP not in texto
    for visivel in ("Endereço de IP", "45290", COORDENADAS, "Safari/27.2", "5km+"):
        assert visivel in texto
