"""PIS só com rótulo (Fase 14, decisão do DPO).

O DV de PIS fecha para cerca de 1 em cada 11 números de 11 dígitos, e sem
rótulo o PIS era sobretudo falso positivo. Agora ele só é emitido quando um
rótulo de PIS (PIS, PASEP, PIS/PASEP, NIT, NIS) governa o número, pelo mesmo
mecanismo do CPF (``detectors._rotulo``). Com rótulo e DV inválido, sai PIS
não validado, para revisão. A tarja do PIS é sempre inteira.

Números fictícios: ``657.956.308-70`` fecha o DV de CPF e o de PIS;
``747.639.674-36`` só o de PIS; ``123.456.789-01`` nenhum dos dois.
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
from redator.detectors.contextual import CONFIANCA_DV_INVALIDO
from redator.detectors.documentos import CONFIANCA_ANCORADA
from redator.entities import Entity, EntityType
from redator.pdf import bboxes_for_entity, extract_pdf, process_pdf
from redator.perfil import aplicar_perfil
from redator.pipeline import detect_all
from redator.redacao import redigir_pdf
from redator.validators import is_valid_cpf, is_valid_pis

DETECTORES = list(TODOS_DETECTORES)
AMBOS = "657.956.308-70"
SO_PIS = "747.639.674-36"
NENHUM = "123.456.789-01"


def _d(numero: str) -> str:
    return "".join(c for c in numero if c.isdigit())


def test_premissa_dos_numeros() -> None:
    assert is_valid_cpf(_d(AMBOS)) and is_valid_pis(_d(AMBOS))
    assert not is_valid_cpf(_d(SO_PIS)) and is_valid_pis(_d(SO_PIS))
    assert not is_valid_cpf(_d(NENHUM)) and not is_valid_pis(_d(NENHUM))
    # O exemplo do pedido, 123.456.789-00, FECHA o DV de PIS (não o de CPF).
    assert not is_valid_cpf("12345678900") and is_valid_pis("12345678900")


def _unica(texto: str) -> Entity:
    (entidade,) = detect_all(texto, DETECTORES)
    return entidade


# --------------------------------------------------------------------------- #
# com rótulo de PIS
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        f"PIS: {AMBOS}",  # fecha os dois: o rótulo decide
        f"PIS/PASEP {SO_PIS}",
        f"NIT {SO_PIS}",
        f"NIS {SO_PIS}",
        f"PASEP nº {SO_PIS}",
        f"PIS/PASEP/NIT: {SO_PIS}",
        f"PIS-{SO_PIS}",
        f"NIS {AMBOS}",
        f"PIS:\n{SO_PIS}",
        "PIS: 123.456.789-00",  # o exemplo do pedido: fecha o DV de PIS
    ],
)
def test_rotulo_de_pis_e_dv_valido_sai_pis(texto: str) -> None:
    pis = _unica(texto)
    assert pis.type is EntityType.PIS
    assert pis.validated is True
    assert pis.confidence == CONFIANCA_ANCORADA
    assert pis.requires_review is False


@pytest.mark.parametrize(
    "texto", [f"PIS: {NENHUM}", f"NIT {NENHUM}", f"PIS/PASEP nº {NENHUM}"]
)
def test_rotulo_de_pis_e_dv_invalido_sai_pis_nao_validado(texto: str) -> None:
    pis = _unica(texto)
    assert pis.type is EntityType.PIS
    assert pis.validated is False
    assert pis.requires_review is True
    assert pis.confidence == CONFIANCA_DV_INVALIDO
    assert pis.detector == "pis_rotulado_dv_invalido"


def test_rotulo_de_pis_e_so_o_dv_de_cpf_continua_cpf() -> None:
    """Como antes (Fase 12): o CPF não exige rótulo, e sai para revisão."""
    cpf = _unica("PIS: 089.629.843-42")
    assert cpf.type is EntityType.CPF and cpf.requires_review is True


# --------------------------------------------------------------------------- #
# sem rótulo de PIS: os falsos positivos que a fase existe para cortar
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        f"matrícula {SO_PIS}",
        f"Assinado por Maria Ficticia {SO_PIS}",
        SO_PIS,
        _d(SO_PIS),
        f"Código do contrato {SO_PIS}",
        f"NIT informado no cadastro anterior do servidor: {SO_PIS}",  # > 40
    ],
)
def test_sem_rotulo_que_governa_nao_sai_pis(texto: str) -> None:
    assert [e for e in detect_all(texto, DETECTORES) if e.type is EntityType.PIS] == []


# --------------------------------------------------------------------------- #
# DV válido e rótulo "ao lado": a janela de âncora, com as duas travas
#
# Cada caso com o resultado medido antes de implementar. ``tipos`` é a lista
# de (tipo, primeiros 3 dígitos) do que sai, na ordem do texto.
# --------------------------------------------------------------------------- #

_OUTRO_PIS = "120.44567.89-1"  # fecha só o DV de PIS


def _tipos(texto: str) -> list[tuple[str, str]]:
    return [(e.type.name, e.text[:3]) for e in detect_all(texto, DETECTORES)]


@pytest.mark.parametrize(
    ("texto", "tipos"),
    [
        # recuperados: o rótulo está ao lado, com palavras no meio
        (f"PIS do servidor João: {SO_PIS}", [("PIS", "747")]),
        (f"PIS do servidor, ver folha:\n{SO_PIS}", [("PIS", "747")]),
        (f"PIS   Matrícula\n{_OUTRO_PIS}   {SO_PIS}", [("PIS", "120")]),
        # já saíam pelo rótulo que governa
        (f"Nome   CPF   PIS\n{SO_PIS}", [("PIS", "747")]),
        (f"PIS/PASEP: {SO_PIS}", [("PIS", "747")]),
        (f"CPF {AMBOS} PIS {SO_PIS}", [("CPF", "657"), ("PIS", "747")]),
    ],
)
def test_rotulo_ao_lado_recupera_o_pis(
    texto: str, tipos: list[tuple[str, str]]
) -> None:
    assert _tipos(texto) == tipos


@pytest.mark.parametrize(
    "texto",
    [
        # trava 1: outro número entre o rótulo e este
        f"PIS: {_OUTRO_PIS}, matrícula {SO_PIS}",
    ],
)
def test_trava_1_digito_entre_rotulo_e_numero_bloqueia(texto: str) -> None:
    assert _tipos(texto) == [("PIS", "120")], "só o primeiro número é PIS"


@pytest.mark.parametrize(
    "texto",
    [
        # trava 2: âncora negativa depois do rótulo
        f"Inscrição no PIS/PASEP e protocolo {SO_PIS}",
        f"NIS do responsável; Código {SO_PIS}",
    ],
)
def test_trava_2_ancora_negativa_depois_do_rotulo_bloqueia(texto: str) -> None:
    assert _tipos(texto) == []


@pytest.mark.parametrize(
    "texto",
    [
        f"Nome   CPF   PIS\nMaria Ficticia\n{SO_PIS}",  # a janela não alcança
        f"Matrícula {SO_PIS}, PIS 2º grau",  # rótulo depois do número
        f"matrícula {SO_PIS} (PIS)",
    ],
)
def test_rotulo_fora_da_janela_ou_depois_nao_vira_pis(texto: str) -> None:
    assert _tipos(texto) == []


@pytest.mark.parametrize(
    ("texto", "tipos"),
    [
        # Falsos positivos conhecidos e aceitos (erram para o lado seguro):
        (f"Programa PIS - matrícula {SO_PIS}", [("PIS", "747")]),
        # o cabeçalho "Matrícula PIS": o preço de manter "Nome CPF PIS"
        (f"Matrícula   PIS\n{SO_PIS}   {_OUTRO_PIS}", [("PIS", "747")]),
    ],
)
def test_falsos_positivos_aceitos_continuam(
    texto: str, tipos: list[tuple[str, str]]
) -> None:
    assert _tipos(texto) == tipos


# --------------------------------------------------------------------------- #
# o número que fecha os dois DVs não some quando o PIS não é aceito
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "texto",
    [
        f"PIS: {_OUTRO_PIS}, matrícula {AMBOS}",  # trava 1
        f"PIS (2 vias): {AMBOS}",  # trava 1, dígito solto no meio
    ],
)
def test_rotulo_de_pis_nao_aceito_deixa_o_numero_como_cpf(texto: str) -> None:
    """Defeito da primeira versão da Fase 14: o CPF cedia ao rótulo de PIS
    no desempate, o PIS não era emitido, e o número que fecha os dois DVs
    saía sem entidade nenhuma. Agora sai CPF, para revisão."""
    (cpf,) = [e for e in detect_all(texto, DETECTORES) if e.text == AMBOS]
    assert cpf.type is EntityType.CPF
    assert cpf.confidence == 0.6 and cpf.requires_review is True


def test_rotulo_de_pis_com_negativa_continua_suprimindo_o_cpf() -> None:
    """Sem rótulo de CPF, a âncora negativa vale para o CPF como sempre."""
    assert _tipos(f"Programa PIS/PASEP e protocolo {AMBOS}") == []


@pytest.mark.parametrize(
    "texto", [f"matrícula {SO_PIS}", f"Assinado por Maria Ficticia {SO_PIS}"]
)
def test_so_o_dv_de_pis_sem_rotulo_nao_gera_entidade_nenhuma(texto: str) -> None:
    assert detect_all(texto, DETECTORES) == []


def test_os_dois_dvs_sem_rotulo_continuam_cpf() -> None:
    """Igual a antes: CPF, com a revisão da Fase 12 (o número fecha os dois)."""
    cpf = _unica(f"Assinado por {AMBOS}")
    assert cpf.type is EntityType.CPF
    assert cpf.validated is True and cpf.requires_review is True


def test_so_o_dv_de_pis_sob_rotulo_de_cpf_segue_o_cpf_nao_validado() -> None:
    cpf = _unica(f"CPF nº {SO_PIS}")
    assert cpf.type is EntityType.CPF
    assert cpf.validated is False and cpf.requires_review is True


# --------------------------------------------------------------------------- #
# tarja inteira e verificação
# --------------------------------------------------------------------------- #


def _pdf(caminho: Path, texto: str) -> Path:
    documento = pymupdf.open()
    documento.new_page().insert_text((72, 100), texto, fontname="helv", fontsize=11)
    documento.save(caminho)
    documento.close()
    return caminho


@pytest.mark.parametrize("numero", [SO_PIS, NENHUM, AMBOS])
def test_pis_tem_tarja_inteira(tmp_path: Path, numero: str) -> None:
    pdf = _pdf(tmp_path / "doc.pdf", f"PIS: {numero}")
    documento = extract_pdf(pdf)
    (pis,) = process_pdf(pdf, DETECTORES, extrator=lambda _: documento)[0]
    assert pis.type is EntityType.PIS
    assert len(bboxes_for_entity(documento.pages[0], pis)) == 1


def test_pis_nao_validado_sai_inteiro_e_a_verificacao_aprova(tmp_path: Path) -> None:
    entrada = _pdf(tmp_path / "entrada.pdf", f"PIS: {NENHUM}")
    esperadas = {
        p: aplicar_perfil(e) for p, e in process_pdf(entrada, DETECTORES).items()
    }
    saida = tmp_path / "saida.pdf"

    relatorio = redigir_pdf(entrada, saida, esperadas)

    assert relatorio.verificacao.aprovado is True, relatorio.verificacao.vazamentos
    assert not any(c.isdigit() for c in extract_pdf(saida).pages[0].text)


def test_verificacao_acha_o_pis_que_a_deteccao_nao_acha_mais(tmp_path: Path) -> None:
    """A verificação é independente da regra de rótulo: um PIS esperado que
    volta ao resultado SEM o rótulo — a re-detecção não o emite mais — ainda
    reprova, pelo meio de 11 dígitos (Fase 12, regra 2)."""
    entrada = _pdf(tmp_path / "entrada.pdf", f"PIS: {SO_PIS}")
    esperadas = {
        p: aplicar_perfil(e) for p, e in process_pdf(entrada, DETECTORES).items()
    }
    adulterado = _pdf(tmp_path / "adulterado.pdf", f"Outro campo {SO_PIS}")

    from redator.verificacao import verificar_redacao

    relatorio = verificar_redacao(adulterado, DETECTORES, esperadas)

    assert relatorio.aprovado is False


# --------------------------------------------------------------------------- #
# pela API
# --------------------------------------------------------------------------- #


class _Sincrono:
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
    aplicacao = criar_app(config, _Sincrono(config), acesso=Acesso())
    with TestClient(aplicacao, client=("127.0.0.1", 50000)) as cliente:
        yield cliente


def test_api_so_mostra_o_pis_com_rotulo(cliente: TestClient, tmp_path: Path) -> None:
    documento = pymupdf.open()
    pagina = documento.new_page()
    for i, linha in enumerate([f"PIS: {SO_PIS}", f"Matrícula {SO_PIS}"]):
        pagina.insert_text((72, 100 + 18 * i), linha, fontname="helv", fontsize=11)
    pdf = tmp_path / "doc.pdf"
    documento.save(pdf)
    documento.close()

    job = cliente.post(
        "/api/documentos",
        files={"arquivo": ("doc.pdf", pdf.read_bytes(), "application/pdf")},
    ).json()["id"]
    corpo = cliente.get(f"/api/documentos/{job}").json()

    tipos = [e["type"] for p in corpo["paginas"] for e in p["entidades"]]
    assert tipos == ["PIS"]
