"""OCR paralelo, tempo limite e progresso por página (Fase 17).

Todos os motores daqui são falsos: nenhum teste precisa do Tesseract. Cada
motor devolve, como texto, o tamanho da imagem que recebeu — e cada página
ou recorte dos PDFs de teste tem um tamanho próprio. Assim dá para saber de
onde veio cada resultado e conferir a ordem.

O que se prova:

- a saída paralela é igual à serial, na ordem, mesmo com páginas que
  terminam fora de ordem;
- nunca há mais que ``workers + 1`` imagens vivas;
- uma falha cancela o que não começou, espera o que está rodando e sobe o
  erro original, sem deixar thread;
- tempo limite do OCR derruba o job com o número da página — nenhuma página
  é pulada;
- ``REDATOR_OCR_PARALELO`` e ``REDATOR_OCR_TIMEOUT`` inválidos são erro;
- o progresso nunca volta, grava no máximo uma vez por segundo e só chega a
  1,0 com ``PRONTO``.
"""

from __future__ import annotations

import io
import os
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import closing
from itertools import pairwise
from pathlib import Path
from typing import Any

import pymupdf
import pytesseract
import pytest
from PIL import Image

from redator.api.config import Config
from redator.api.jobs import _Progresso, processar_documento
from redator.api.schemas import JobStatus
from redator.api.storage import Armazenamento, novo_job_id
from redator.ocr import (
    TempoLimiteOcr,
    TesseractEngine,
    extract_pdf_hibrido,
    extract_pdf_scanned,
    montar_pagina_de_dados,
    tempo_limite_do_ambiente,
)
from redator.ocr.paralelo import PREFIXO_THREADS, Recorte, reconhecer_em_ordem
from redator.pdf import DocumentExtraction, PageExtraction, extract_pdf

# --------------------------------------------------------------------------- #
# motor falso e PDFs de teste
# --------------------------------------------------------------------------- #


def _pagina_do_tamanho(largura: int, altura: int) -> PageExtraction:
    """Duas palavras; a segunda, de baixa confiança, diz o tamanho da imagem."""
    return montar_pagina_de_dados(
        {
            "text": ["Imagem", f"{largura}x{altura}"],
            "conf": [95.0, 40.0],
            "block_num": [1, 1],
            "par_num": [1, 1],
            "line_num": [1, 1],
            "word_num": [1, 2],
            "left": [1, 30],
            "top": [2, 2],
            "width": [25, max(1, largura - 31)],
            "height": [8, 8],
        }
    )


class _MotorPorTamanho:
    """Motor falso: o texto é o tamanho da imagem. Conta concorrência e chamadas.

    ``atraso(largura)`` decide quanto cada imagem demora; ``falhas`` mapeia
    largura -> exceção a levantar.
    """

    def __init__(
        self,
        atraso: Callable[[int], float] = lambda _: 0.0,
        falhas: dict[int, BaseException] | None = None,
    ) -> None:
        self._atraso = atraso
        self._falhas = falhas or {}
        self._trava = threading.Lock()
        self.em_andamento = 0
        self.pico_em_andamento = 0
        self.chamadas = 0
        self.ordem_de_termino: list[int] = []

    def extract_text(self, imagem: Image.Image) -> PageExtraction:
        largura, altura = imagem.size
        with self._trava:
            self.em_andamento += 1
            self.chamadas += 1
            self.pico_em_andamento = max(self.pico_em_andamento, self.em_andamento)
        try:
            time.sleep(self._atraso(largura))
            if largura in self._falhas:
                raise self._falhas[largura]
            return _pagina_do_tamanho(largura, altura)
        finally:
            with self._trava:
                self.em_andamento -= 1
                self.ordem_de_termino.append(largura)


def _threads_de_ocr() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith(PREFIXO_THREADS)]


def _pdf_sem_texto(destino: Path, paginas: int) -> Path:
    """Páginas em branco de larguras diferentes: o caminho de OCR de página inteira."""
    documento = pymupdf.open()
    for indice in range(paginas):
        documento.new_page(width=100 + 10 * indice, height=100)
    documento.save(destino)
    documento.close()
    return destino


def _largura_renderizada(caminho: Path, numero: int) -> int:
    """A largura em pixels com que a página ``numero`` chega ao motor."""
    with pymupdf.open(str(caminho)) as documento:
        return int(
            documento[numero]
            .get_pixmap(dpi=300, colorspace=pymupdf.csRGB, alpha=False)
            .width
        )


def _png(largura: int, altura: int) -> bytes:
    imagem = Image.new("RGB", (largura, altura), (200, 30, 30))
    memoria = io.BytesIO()
    imagem.save(memoria, format="PNG")
    return memoria.getvalue()


def _pdf_misto(destino: Path) -> Path:
    """Texto nativo em toda página; imagens de tamanhos diferentes em algumas.

    Página 0: duas imagens; 1: nenhuma; 2: uma; 3: nenhuma; 4: três.
    """
    imagens_por_pagina = [
        [(60, 300, 260, 400), (300, 300, 560, 420)],
        [],
        [(80, 500, 330, 620)],
        [],
        [(40, 100, 240, 180), (60, 250, 300, 380), (320, 600, 560, 760)],
    ]
    documento = pymupdf.open()
    for numero, retangulos in enumerate(imagens_por_pagina):
        pagina = documento.new_page(width=600, height=800)
        pagina.insert_text((50, 60), f"Pagina nativa {numero}", fontsize=11)
        for indice, (x0, y0, x1, y1) in enumerate(retangulos):
            pagina.insert_image(
                pymupdf.Rect(x0, y0, x1, y1), stream=_png(40 + numero, 20 + indice)
            )
    documento.save(destino)
    documento.close()
    return destino


def _recortes(quantidade: int) -> Iterator[Recorte[int]]:
    """Recortes sintéticos: o de índice ``i`` é uma imagem de largura ``10 + i``."""
    for indice in range(quantidade):
        yield Recorte(indice, lambda i=indice: (i, Image.new("L", (10 + i, 10), 0)))


# --------------------------------------------------------------------------- #
# o helper: ordem, memória, falha
# --------------------------------------------------------------------------- #


def test_resultado_sai_na_ordem_mesmo_terminando_fora_de_ordem() -> None:
    # Os múltiplos de 4 demoram: os vizinhos terminam antes deles.
    motor = _MotorPorTamanho(atraso=lambda largura: 0.03 if largura % 4 == 2 else 0.0)
    resultados = list(reconhecer_em_ordem(_recortes(24), lambda: motor, workers=4))

    assert [dados for dados, _ in resultados] == list(range(24))
    assert [r.text for _, r in resultados] == [f"Imagem {10 + i}x10" for i in range(24)]
    terminados = [largura - 10 for largura in motor.ordem_de_termino]
    assert terminados != sorted(terminados), "nenhuma página terminou fora de ordem"


@pytest.mark.parametrize("workers", [1, 2, 4])
def test_no_maximo_workers_mais_uma_imagem_viva(workers: int) -> None:
    trava = threading.Lock()
    vivas = 0
    pico_vivas = 0

    def morreu() -> None:
        nonlocal vivas
        with trava:
            vivas -= 1

    def preparar(indice: int) -> tuple[int, Image.Image]:
        nonlocal vivas, pico_vivas
        imagem = Image.new("L", (10 + indice, 10), 0)
        weakref.finalize(imagem, morreu)
        with trava:
            vivas += 1
            pico_vivas = max(pico_vivas, vivas)
        return indice, imagem

    motor = _MotorPorTamanho(atraso=lambda _: 0.02)
    recortes = (Recorte(i, lambda i=i: preparar(i)) for i in range(5 * workers))
    resultados = list(reconhecer_em_ordem(recortes, lambda: motor, workers))

    assert [dados for dados, _ in resultados] == list(range(5 * workers))
    assert pico_vivas <= workers + 1
    assert motor.pico_em_andamento == workers  # o paralelismo de fato aconteceu
    assert vivas == 0


def test_falha_cancela_o_resto_espera_os_em_andamento_e_sobe_o_erro_original() -> None:
    erro = ValueError("falha sintetica no OCR")
    # Largura 12 (o recorte 2) falha logo; os outros demoram mais que ele.
    motor = _MotorPorTamanho(
        atraso=lambda largura: 0.005 if largura == 12 else 0.05,
        falhas={12: erro},
    )

    with pytest.raises(ValueError) as capturado:
        list(reconhecer_em_ordem(_recortes(40), lambda: motor, workers=3))

    assert capturado.value is erro
    # Os que estavam rodando terminaram antes de o erro chegar aqui...
    assert motor.em_andamento == 0
    # ...o resto não chegou a começar...
    assert motor.chamadas < 40
    # ...e nenhuma thread de OCR sobrou.
    assert _threads_de_ocr() == []


def test_abandonar_no_meio_espera_os_em_andamento_e_nao_deixa_thread() -> None:
    motor = _MotorPorTamanho(atraso=lambda _: 0.02)
    with closing(
        reconhecer_em_ordem(_recortes(30), lambda: motor, workers=3)
    ) as feitos:
        primeiros = [next(feitos)[0], next(feitos)[0]]

    assert primeiros == [0, 1]
    assert motor.em_andamento == 0
    assert motor.chamadas < 30
    assert _threads_de_ocr() == []


def test_motor_so_e_construido_se_houver_imagem() -> None:
    construcoes: list[int] = []

    def fabrica() -> _MotorPorTamanho:
        construcoes.append(1)
        return _MotorPorTamanho()

    assert list(reconhecer_em_ordem(_recortes(0), fabrica, workers=2)) == []
    assert construcoes == []
    assert len(list(reconhecer_em_ordem(_recortes(5), fabrica, workers=2))) == 5
    assert construcoes == [1]


def test_workers_menor_que_um_e_recusado() -> None:
    with pytest.raises(ValueError, match="workers"):
        list(reconhecer_em_ordem(_recortes(1), _MotorPorTamanho, workers=0))


# --------------------------------------------------------------------------- #
# os dois caminhos de extração: paralelo == serial
# --------------------------------------------------------------------------- #


def test_digitalizado_paralelo_igual_ao_serial_e_progresso_em_ordem(
    tmp_path: Path,
) -> None:
    caminho = _pdf_sem_texto(tmp_path / "digitalizado.pdf", 7)
    # A primeira página demora: as outras terminam antes dela.
    lenta = _largura_renderizada(caminho, 0)

    def extrair(paralelo: int) -> tuple[DocumentExtraction, list[tuple[int, int]]]:
        progresso: list[tuple[int, int]] = []
        motor = _MotorPorTamanho(atraso=lambda largura: 0.05 if largura == lenta else 0)
        documento = extract_pdf_scanned(
            caminho,
            engine=motor,
            paralelo=paralelo,
            ao_progresso=lambda feitas, total: progresso.append((feitas, total)),
        )
        return documento, progresso

    serial, progresso_serial = extrair(1)
    paralelo, progresso_paralelo = extrair(3)

    assert paralelo == serial
    assert [p.page for p in paralelo.pages] == list(range(7))
    assert len({p.text for p in paralelo.pages}) == 7  # cada página o seu texto
    assert all(p.low_confidence_words for p in paralelo.pages)
    assert progresso_serial == progresso_paralelo == [(k, 7) for k in range(1, 8)]


def test_hibrido_paralelo_igual_ao_serial_e_progresso_por_pagina(
    tmp_path: Path,
) -> None:
    caminho = _pdf_misto(tmp_path / "misto.pdf")

    def extrair(paralelo: int) -> tuple[DocumentExtraction, list[tuple[int, int]], int]:
        progresso: list[tuple[int, int]] = []
        motor = _MotorPorTamanho(atraso=lambda largura: 0.03 if largura % 2 else 0.0)
        documento = extract_pdf_hibrido(
            caminho,
            engine=motor,
            paralelo=paralelo,
            ao_progresso=lambda feitas, total: progresso.append((feitas, total)),
        )
        return documento, progresso, motor.chamadas

    serial, progresso_serial, chamadas_serial = extrair(1)
    paralelo, progresso_paralelo, chamadas_paralelo = extrair(4)

    assert paralelo == serial
    assert chamadas_serial == chamadas_paralelo == 6  # 2 + 0 + 1 + 0 + 3 imagens
    assert progresso_serial == progresso_paralelo == [(k, 5) for k in range(1, 6)]
    # Página sem imagem sai idêntica à nativa; com imagem, ganha o OCR no fim.
    nativo = extract_pdf(caminho)
    assert paralelo.pages[1] == nativo.pages[1]
    assert paralelo.pages[3] == nativo.pages[3]
    assert paralelo.pages[4].text.count("Imagem") == 3


# --------------------------------------------------------------------------- #
# tempo limite: falha do job, nunca página pulada
# --------------------------------------------------------------------------- #


def test_tempo_limite_de_uma_pagina_derruba_a_extracao_com_o_numero_dela(
    tmp_path: Path,
) -> None:
    caminho = _pdf_sem_texto(tmp_path / "digitalizado.pdf", 6)
    motor = _MotorPorTamanho(
        falhas={_largura_renderizada(caminho, 3): TempoLimiteOcr(7)}
    )

    with pytest.raises(TempoLimiteOcr) as capturado:
        extract_pdf_scanned(caminho, engine=motor, paralelo=2)

    assert capturado.value.pagina == 3
    assert str(capturado.value) == "OCR da pagina 4 excedeu o tempo limite de 7 s"
    assert isinstance(capturado.value.__cause__, TempoLimiteOcr)
    assert _threads_de_ocr() == []


def test_tempo_limite_vira_erro_do_job_sem_resultado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caminho = _pdf_sem_texto(tmp_path / "digitalizado.pdf", 6)
    motor = _MotorPorTamanho(
        falhas={_largura_renderizada(caminho, 3): TempoLimiteOcr(7)}
    )

    def com_motor_falso(pdf: Path, **opcoes: Any) -> DocumentExtraction:
        return extract_pdf_scanned(pdf, engine=motor, **opcoes)

    monkeypatch.setattr("redator.ocr.hibrido.extract_pdf_scanned", com_motor_falso)
    config = Config(diretorio_base=tmp_path / "jobs", ocr_paralelo=3)
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = novo_job_id()
    armazenamento.criar(job_id, caminho.read_bytes(), 600)

    processar_documento(job_id, config)

    estado = armazenamento.ler_estado(job_id)
    assert estado is not None
    assert estado.status is JobStatus.ERRO
    assert estado.progresso is None
    # A mensagem fixa do próprio projeto, sem o nome da classe (A19).
    assert estado.erro == "OCR da pagina 4 excedeu o tempo limite de 7 s"
    assert not (config.diretorio_base / job_id / "resultado.json").exists()
    assert armazenamento.ler_total_paginas(job_id) == 6


def _imagem_com_conteudo() -> Image.Image:
    imagem = Image.new("RGB", (40, 20), (255, 255, 255))
    imagem.putpixel((5, 5), (0, 0, 0))  # não é "em branco": chega ao binário
    return imagem


def test_motor_passa_o_tempo_limite_e_converte_o_timeout_do_pytesseract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recebido: dict[str, Any] = {}

    def estoura(*_: Any, **opcoes: Any) -> Any:
        recebido.update(opcoes)
        raise RuntimeError("Tesseract process timeout")

    monkeypatch.setattr(pytesseract, "image_to_data", estoura)
    motor = TesseractEngine(tempo_limite_segundos=7)

    with pytest.raises(TempoLimiteOcr) as capturado:
        motor.extract_text(_imagem_com_conteudo())

    assert recebido["timeout"] == 7
    assert capturado.value.segundos == 7
    assert capturado.value.pagina is None


def test_outro_erro_do_pytesseract_sobe_como_veio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    erro = pytesseract.TesseractError(1, "falha sintetica")

    def falha(*_: Any, **__: Any) -> Any:
        raise erro

    monkeypatch.setattr(pytesseract, "image_to_data", falha)
    with pytest.raises(pytesseract.TesseractError) as capturado:
        TesseractEngine().extract_text(_imagem_com_conteudo())
    assert capturado.value is erro


def test_tempo_limite_do_ambiente(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REDATOR_OCR_TIMEOUT", raising=False)
    assert tempo_limite_do_ambiente() == 120
    assert TesseractEngine().tempo_limite_segundos == 120
    monkeypatch.setenv("REDATOR_OCR_TIMEOUT", "45")
    assert tempo_limite_do_ambiente() == 45
    assert TesseractEngine().tempo_limite_segundos == 45


@pytest.mark.parametrize("valor", ["abc", "0", "-5", "2.5"])
def test_tempo_limite_invalido_e_erro_na_subida(
    monkeypatch: pytest.MonkeyPatch, valor: str
) -> None:
    monkeypatch.setenv("REDATOR_OCR_TIMEOUT", valor)
    with pytest.raises(ValueError, match="REDATOR_OCR_TIMEOUT"):
        Config.do_ambiente()


def test_omp_thread_limit_1_sem_passar_por_cima_do_ambiente(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # setenv antes de delenv: o monkeypatch restaura o valor original no fim.
    monkeypatch.setenv("OMP_THREAD_LIMIT", "x")
    monkeypatch.delenv("OMP_THREAD_LIMIT")
    TesseractEngine()
    assert os.environ["OMP_THREAD_LIMIT"] == "1"

    monkeypatch.setenv("OMP_THREAD_LIMIT", "3")
    TesseractEngine()
    assert os.environ["OMP_THREAD_LIMIT"] == "3"


# --------------------------------------------------------------------------- #
# configuração: REDATOR_OCR_PARALELO e o tempo limite do job
# --------------------------------------------------------------------------- #


def test_ocr_paralelo_do_ambiente(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REDATOR_OCR_PARALELO", "3")
    config = Config.do_ambiente()
    assert config.ocr_paralelo == 3
    assert config.ocr_paralelo_efetivo == 3


@pytest.mark.parametrize("valor", ["0", "-1", "abc", "2.5"])
def test_ocr_paralelo_invalido_e_erro_na_subida(
    monkeypatch: pytest.MonkeyPatch, valor: str
) -> None:
    monkeypatch.setenv("REDATOR_OCR_PARALELO", valor)
    with pytest.raises(ValueError, match="REDATOR_OCR_PARALELO"):
        Config.do_ambiente()


@pytest.mark.parametrize(
    ("nucleos", "maximo_jobs", "esperado"),
    [(4, 2, 2), (8, 2, 4), (4, 1, 4), (4, 3, 1), (1, 2, 1), (None, 2, 1)],
)
def test_ocr_paralelo_padrao_divide_os_nucleos_entre_os_jobs(
    monkeypatch: pytest.MonkeyPatch,
    nucleos: int | None,
    maximo_jobs: int,
    esperado: int,
) -> None:
    monkeypatch.delenv("REDATOR_OCR_PARALELO", raising=False)
    monkeypatch.setattr("redator.api.config.os.cpu_count", lambda: nucleos)
    config = Config(diretorio_base=Path("."), maximo_jobs=maximo_jobs)
    assert config.ocr_paralelo is None
    assert config.ocr_paralelo_efetivo == esperado


def test_timeout_do_job_proporcional_com_teto_e_valor_fixo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proporcional = Config(diretorio_base=Path("."))
    assert proporcional.timeout_do_job(None) == 60
    assert proporcional.timeout_do_job(0) == 60
    assert proporcional.timeout_do_job(70) == 60 + 20 * 70
    assert proporcional.timeout_do_job(1000) == 3600

    fixo = Config(diretorio_base=Path("."), timeout_job_segundos=45)
    assert fixo.timeout_do_job(None) == fixo.timeout_do_job(1000) == 45

    monkeypatch.delenv("REDATOR_TIMEOUT_JOB", raising=False)
    assert Config.do_ambiente().timeout_job_segundos is None
    monkeypatch.setenv("REDATOR_TIMEOUT_JOB", "900")
    assert Config.do_ambiente().timeout_job_segundos == 900


# --------------------------------------------------------------------------- #
# progresso
# --------------------------------------------------------------------------- #


class _Relogio:
    """Relógio controlado pelo teste, no lugar de ``time`` em ``redator.api.jobs``."""

    def __init__(self) -> None:
        self.agora = 0.0

    def monotonic(self) -> float:
        return self.agora


def test_progresso_nunca_volta_e_grava_no_maximo_uma_vez_por_segundo() -> None:
    relogio = _Relogio()
    gravados: list[tuple[float, float]] = []
    progresso = _Progresso(
        lambda valor: gravados.append((relogio.agora, valor)), relogio=relogio.monotonic
    )

    for instante, feitas in [
        (0.5, 1),  # cedo demais: a gravação de PROCESSANDO foi há 0,5 s
        (1.0, 2),  # grava
        (1.5, 3),  # cedo demais
        (2.6, 4),  # grava
        (3.7, 4),  # mesmo valor: não grava
        (5.0, 3),  # menor: nunca volta
        (6.0, 10),  # grava, o máximo da extração
        (8.0, 10),  # mesmo valor
    ]:
        relogio.agora = instante
        progresso(feitas, 10)

    assert gravados == [(1.0, 0.23), (2.6, 0.41), (6.0, 0.95)]


def test_progresso_ocupado_nao_derruba_o_job() -> None:
    relogio = _Relogio()
    tentativas: list[float] = []

    def gravar(valor: float) -> None:
        tentativas.append(valor)
        if len(tentativas) == 1:
            raise PermissionError("estado.json ocupado por um leitor")

    progresso = _Progresso(gravar, relogio=relogio.monotonic)
    relogio.agora = 1.0
    progresso(5, 10)  # falha: segue sem gravar
    relogio.agora = 2.0
    progresso(5, 10)  # o mesmo valor é tentado de novo

    assert tentativas == [0.5, 0.5]


def test_progresso_do_job_monotonico_espacado_e_1_so_com_pronto(
    tmp_path: Path,
    pdf_documentos: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = Config(diretorio_base=tmp_path / "jobs", ocr_paralelo=3)
    armazenamento = Armazenamento(config.diretorio_base)
    job_id = novo_job_id()
    armazenamento.criar(job_id, pdf_documentos.read_bytes(), 600)

    relogio = _Relogio()
    monkeypatch.setattr("redator.api.jobs.time", relogio)
    recebido: dict[str, Any] = {}

    def extrair_falso(
        caminho: Path, *, paralelo: int, ao_progresso: Callable[[int, int], None]
    ) -> DocumentExtraction:
        recebido["paralelo"] = paralelo
        for feitas in range(1, 21):
            relogio.agora += 0.3
            ao_progresso(feitas, 20)
        return extract_pdf(caminho)

    monkeypatch.setattr("redator.api.jobs.extrair", extrair_falso)
    gravacoes: list[tuple[float, JobStatus, float | None]] = []
    original = Armazenamento.escrever_estado

    def espiao(self: Armazenamento, estado: Any) -> None:
        gravacoes.append((relogio.agora, estado.status, estado.progresso))
        original(self, estado)

    monkeypatch.setattr(Armazenamento, "escrever_estado", espiao)

    processar_documento(job_id, config)

    assert recebido["paralelo"] == 3
    assert armazenamento.ler_total_paginas(job_id) == 1
    processando = [(t, p) for t, s, p in gravacoes if s is JobStatus.PROCESSANDO]
    assert processando[0] == (0.0, 0.05)
    valores = [p for _, p in processando]
    assert valores == sorted(set(valores))  # estritamente crescente
    assert all(p is not None and p <= 0.95 for p in valores)
    instantes = [t for t, _ in processando]
    assert all(b - a >= 1.0 for a, b in pairwise(instantes))
    # 6 s de extração simulada: no máximo uma gravação por segundo.
    assert 2 <= len(processando) <= 7
    assert gravacoes[-1][1:] == (JobStatus.PRONTO, 1.0)
    assert [p for _, s, p in gravacoes if p == 1.0] == [1.0]
