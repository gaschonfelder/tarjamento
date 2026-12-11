"""OCR de várias imagens ao mesmo tempo, com o resultado na ordem de entrada.

É o único laço de OCR do projeto: a página inteira digitalizada
(``redator.ocr.scanned``) e as imagens dentro de página nativa
(``redator.ocr.hibrido``) passam por aqui. Ver ``DECISOES.md``, Fase 17.

Por que threads bastam: quem reconhece é o ``tesseract.exe``, um processo à
parte que o ``pytesseract`` chama e espera. Enquanto ele trabalha, a thread
que o espera não segura o GIL. ``N`` threads são ``N`` tesseracts rodando.

As regras, e por que cada uma existe:

- **Renderização na thread de quem chama.** O PyMuPDF não é thread-safe:
  ``Recorte.preparar`` (que chama ``get_pixmap``) roda sempre aqui, nunca
  num worker. O worker só recebe a imagem pronta.
- **No máximo ``workers + 1`` imagens vivas.** Uma página A4 a 300 dpi em RGB
  tem ~26 MB. Só se prepara a próxima quando há no máximo ``workers`` OCRs em
  andamento: ``workers`` imagens no tesseract e uma pronta para o primeiro
  que vagar. O documento inteiro nunca fica na memória.
- **Resultado na ordem de entrada**, termine primeiro quem terminar.
- **Falha interrompe tudo.** Se um OCR falhar, o que não começou é
  cancelado, o que está rodando termina (cada tesseract tem o próprio tempo
  limite) e o erro original sobe. Nenhuma página é pulada em silêncio:
  publicar o que não foi lido seria vazamento. Não sobra thread nem
  tesseract quando o erro chega a quem chamou.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Generator, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass

from PIL import Image

from ..pdf.extract import PageExtraction
from .base import OcrEngine
from .tesseract_engine import TempoLimiteOcr

__all__ = ["PREFIXO_THREADS", "AoProgresso", "Recorte", "reconhecer_em_ordem"]

#: ``ao_progresso(paginas_concluidas, total_de_paginas)``, chamado na ordem
#: das páginas, uma vez por página terminada.
type AoProgresso = Callable[[int, int], None]

#: Prefixo do nome das threads de OCR — para achá-las em log e em teste.
PREFIXO_THREADS = "redator-ocr"


@dataclass(frozen=True, slots=True)
class Recorte[T]:
    """Uma imagem a reconhecer, ainda por renderizar.

    ``preparar`` renderiza e devolve ``(dados, imagem)``. Roda na thread de
    quem chama :func:`reconhecer_em_ordem`, só quando houver vaga — é o que
    limita as imagens em memória. ``dados`` é o que quem chamou precisa para
    usar o resultado depois (a matriz de volta para pontos, por exemplo) e
    volta junto com ele; não pode conter a imagem.

    ``pagina`` é o número (a partir de 0) da página no PDF, só para a
    mensagem de erro.
    """

    pagina: int
    preparar: Callable[[], tuple[T, Image.Image]]


def _reconhecer(motor: OcrEngine, caixa: list[Image.Image]) -> PageExtraction:
    """Roda no worker. ``caixa`` é esvaziada: só este quadro segura a imagem,
    e ela é liberada quando o OCR termina, antes de o resultado ser entregue."""
    imagem = caixa.pop()
    return motor.extract_text(imagem)


def _propagar(pagina: int, futuro: Future[PageExtraction]) -> None:
    erro = futuro.exception()
    assert erro is not None
    if isinstance(erro, TempoLimiteOcr) and erro.pagina is None:
        raise TempoLimiteOcr(erro.segundos, pagina=pagina) from erro
    raise erro


def reconhecer_em_ordem[T](
    recortes: Iterable[Recorte[T]],
    motor: Callable[[], OcrEngine],
    workers: int,
) -> Generator[tuple[T, PageExtraction]]:
    """OCR de cada recorte, ``workers`` por vez; ``(dados, extração)`` na ordem.

    ``motor`` é uma fábrica, chamada uma vez, na thread de quem chama, só
    quando aparecer a primeira imagem: documento sem imagem não constrói motor.

    É um gerador. Quem o abandona no meio deve fechá-lo
    (``contextlib.closing``): é o fechamento que cancela o que falta e espera
    os OCRs em andamento.
    """
    if workers < 1:
        raise ValueError(f"workers precisa ser >= 1, recebido {workers}")
    fonte = iter(recortes)
    # (pagina, dados, futuro), na ordem de entrada.
    fila: deque[tuple[int, T, Future[PageExtraction]]] = deque()
    em_andamento: set[Future[PageExtraction]] = set()
    construido: OcrEngine | None = None
    esgotada = False
    executor = ThreadPoolExecutor(
        max_workers=workers, thread_name_prefix=PREFIXO_THREADS
    )
    try:
        while True:
            # 1. Falha em qualquer recorte já terminado interrompe tudo, sem
            #    esperar a vez dele na ordem.
            for pagina, _, futuro in fila:
                if futuro.done() and futuro.exception() is not None:
                    _propagar(pagina, futuro)
            # 2. Entrega, na ordem, o que já terminou. A falha é conferida de
            #    novo: pode ter terminado depois do passo 1.
            while fila and fila[0][2].done():
                pagina, dados, futuro = fila.popleft()
                if futuro.exception() is not None:
                    _propagar(pagina, futuro)
                yield dados, futuro.result()
            if esgotada and not fila:
                return
            em_andamento = {futuro for futuro in em_andamento if not futuro.done()}
            # 3. Prepara mais um se houver vaga: com no máximo ``workers`` em
            #    andamento, a nova imagem é no máximo a ``workers + 1``-ésima.
            if not esgotada and len(em_andamento) <= workers:
                recorte = next(fonte, None)
                if recorte is None:
                    esgotada = True
                    continue
                dados, imagem = recorte.preparar()
                if construido is None:
                    construido = motor()
                futuro = executor.submit(_reconhecer, construido, [imagem])
                # Daqui em diante o worker é o único dono da imagem.
                del imagem
                em_andamento.add(futuro)
                fila.append((recorte.pagina, dados, futuro))
                continue
            # 4. Sem vaga, ou nada mais a preparar: espera um OCR terminar.
            assert em_andamento
            wait(em_andamento, return_when=FIRST_COMPLETED)
    finally:
        # Normalmente já não há nada; em erro ou abandono, cancela o que não
        # começou e espera o que está rodando.
        executor.shutdown(wait=True, cancel_futures=True)
