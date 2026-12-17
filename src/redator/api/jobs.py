"""O trabalho de um job, e o que acontece com o estado dele.

:func:`processar_documento` é o que o processo filho de cada job executa
(``redator.api.executor``). Ela é de nível de módulo e recebe só ``job_id``
e ``Config`` — as duas coisas precisam ser picklable, porque no Windows o
filho nasce por *spawn* e reimporta este módulo do zero.

Expiração: não há mais agendamento por job. Vale a soma de duas vias, como
antes — ``Armazenamento.obter`` destrói o que venceu antes de responder, e
:func:`purgar_expirados` roda periodicamente dentro do próprio servidor. A
primeira garante que nada vencido seja servido; a segunda, que nada
abandonado fique no disco. Na subida e no desligamento limpo, todo job é
apagado, vencido ou não (``redator.api.app``).
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pymupdf

from ..detectors import TODOS_DETECTORES
from ..entities import Entity
from ..ocr import AoProgresso, TempoLimiteOcr, extrair_documento
from ..ocr.scanned import transformar
from ..pdf import (
    DocumentExtraction,
    PageExtraction,
    bboxes_for_entity,
    bboxes_for_span,
)
from ..pdf.extract import BBox
from ..pdf.pipeline import process_pdf
from ..pdf.qr import QrEncontrado, qrcodes_do_documento
from ..perfil import AcaoRedacao, decidir_acao
from ..troca import tipos_permitidos
from .config import Config
from .schemas import (
    TIPO_QR_CODE,
    AcaoDecisao,
    EntidadeResponse,
    JobStatus,
    PaginaResponse,
    TipoAlternativo,
)
from .storage import Armazenamento, job_id_valido

__all__ = [
    "MENSAGEM_FALHA_GENERICA",
    "MENSAGEM_PDF_COM_SENHA",
    "MENSAGEM_PDF_ILEGIVEL",
    "MENSAGEM_PDF_SEM_PAGINAS",
    "extracao_do_job",
    "extrair",
    "marcar_erro",
    "montar_paginas",
    "processar_documento",
    "purgar_expirados",
    "recuperar_interrompidos",
    "temporarios_em",
]

_log = logging.getLogger(__name__)

#: O ``erro`` de um job que falhou, mostrado na interface. Sempre uma destas
#: mensagens fixas (ou a do tempo limite do OCR, que só tem página e
#: segundos): a mensagem crua de uma biblioteca pode trazer o caminho do PDF
#: no servidor, com o usuário do Windows e o job_id (A19 da auditoria).
MENSAGEM_PDF_ILEGIVEL = "PDF corrompido ou ilegivel"
MENSAGEM_PDF_COM_SENHA = "PDF protegido por senha; remova a senha e envie de novo"
MENSAGEM_PDF_SEM_PAGINAS = "PDF sem paginas"
MENSAGEM_FALHA_GENERICA = "Falha ao processar o documento"

#: A barra de progresso, por página: a extração (com o OCR, 99% do tempo de
#: um documento digitalizado) vai de 5% a 95%, proporcional às páginas
#: concluídas. Detecção e gravação do resultado levam ~1 s e ficam nos 95%;
#: 100% só existe junto com ``PRONTO``.
_PROGRESSO_INICIO = 0.05
_PROGRESSO_FIM_DA_EXTRACAO = 0.95

#: No máximo uma gravação de progresso por segundo: o ``estado.json`` é
#: reescrito inteiro a cada vez, e o servidor o lê a cada consulta.
_INTERVALO_PROGRESSO_SEGUNDOS = 1.0

#: Estados de quem ainda não terminou — os únicos que :func:`marcar_erro`
#: sobrescreve. ``PRONTO`` e ``ERRO`` são terminais e nunca são reescritos.
_EM_ABERTO = frozenset({JobStatus.RECEBIDO, JobStatus.PROCESSANDO})


# ---------------------------------------------------------------------- #
# extração e conversão
# ---------------------------------------------------------------------- #


def extrair(
    caminho: Path,
    *,
    paralelo: int = 1,
    ao_progresso: AoProgresso | None = None,
) -> DocumentExtraction:
    """O roteamento único de ``redator.ocr.hibrido``, o mesmo da redação.

    Com texto nativo no documento, cada página soma a ele o OCR das suas
    imagens; sem texto nativo nenhum, OCR de página inteira. ``paralelo``
    (OCRs simultâneos) não muda o resultado, só o tempo.
    """
    return extrair_documento(caminho, paralelo=paralelo, ao_progresso=ao_progresso)


def extracao_do_job(
    armazenamento: Armazenamento, job_id: str, *, paralelo: int = 1
) -> DocumentExtraction:
    """A extração que o job gravou ou, sem ela, a do PDF original de novo.

    As duas são a mesma coisa: o job grava exatamente o que a detecção viu
    (Fase 20), e o arquivo só é aceito se veio do mesmo ``original.pdf``.
    Reextrair é o caminho de antes da Fase 20, e continua valendo para um
    arquivo ausente ou ilegível.
    """
    gravada = armazenamento.ler_extracao(job_id)
    if gravada is not None:
        return gravada
    return extrair(armazenamento.caminho_pdf(job_id), paralelo=paralelo)


class _PdfComSenha(Exception):
    """O PDF pede senha para abrir: nada nele pode ser lido."""


class _PdfSemPaginas(Exception):
    """O PDF abre, mas não tem página nenhuma para revisar."""


def _contar_paginas(caminho: Path) -> int:
    """Quantas páginas o PDF tem — e recusa o que não dá para processar.

    PDF que não abre levanta o ``FileDataError`` do PyMuPDF; com senha de
    abertura, :class:`_PdfComSenha`; sem página, :class:`_PdfSemPaginas`.
    Cada um vira uma mensagem fixa em :func:`_mensagem_de_erro`. Senha só de
    dono (restrições de impressão e cópia) não pede senha para abrir e segue.
    """
    with pymupdf.open(str(caminho)) as documento:
        if documento.needs_pass:
            raise _PdfComSenha
        total = int(documento.page_count)
    if total == 0:
        raise _PdfSemPaginas
    return total


def _mensagem_de_erro(erro: Exception) -> str:
    """A mensagem fixa que o usuário vê; nunca a mensagem crua da exceção."""
    if isinstance(erro, TempoLimiteOcr):
        # Só número de página e segundos (Fase 17); nenhum caminho.
        return str(erro)
    if isinstance(erro, _PdfComSenha):
        return MENSAGEM_PDF_COM_SENHA
    if isinstance(erro, _PdfSemPaginas):
        return MENSAGEM_PDF_SEM_PAGINAS
    if isinstance(erro, pymupdf.FileDataError):
        return MENSAGEM_PDF_ILEGIVEL
    return MENSAGEM_FALHA_GENERICA


@contextlib.contextmanager
def _temporarios_em(pasta: Path) -> Iterator[None]:
    """Os temporários do processo (``tempfile``) vão para ``pasta``.

    O ``pytesseract`` grava a imagem de cada página e o texto reconhecido em
    ``tempfile.gettempdir()`` e só os apaga ao fim de cada chamada. Num job
    encerrado à força, esses arquivos ficariam no ``%TEMP%``, longe do
    alcance do TTL, do DELETE e da limpeza (A04 da auditoria). Dentro do
    diretório do job, morrem com ele. As threads do OCR paralelo dividem a
    mesma pasta; os nomes são únicos.

    O valor anterior volta no fim: em produção o job roda num processo só
    dele, mas um teste pode rodá-lo no próprio processo.
    """
    pasta.mkdir(parents=True, exist_ok=True)
    anterior = tempfile.tempdir
    tempfile.tempdir = str(pasta)
    try:
        yield
    finally:
        tempfile.tempdir = anterior
        # O que sobrar (nada, num job que terminou) morre com o job.
        shutil.rmtree(pasta, ignore_errors=True)


#: Os mesmos temporários, para a exportação isolada (``redator.api.exportacao``).
temporarios_em = _temporarios_em


class _Progresso:
    """Converte "páginas concluídas" em gravações de progresso no estado.

    - nunca retrocede;
    - no máximo uma gravação por ``intervalo`` segundos, contado também da
      gravação de ``PROCESSANDO`` feita logo antes de criar este objeto;
    - nunca chega a 1,0: esse valor é exclusivo de ``PRONTO``.

    O progresso é só informativo. Se o ``estado.json`` estiver ocupado por um
    leitor mesmo depois das retentativas da gravação atômica (Windows), esta
    página fica sem gravação e a próxima tenta de novo — derrubar um OCR de
    minutos por isso seria pior. Qualquer outro erro (o job foi apagado, por
    exemplo) sobe e interrompe o job.
    """

    def __init__(
        self,
        gravar: Callable[[float], None],
        *,
        intervalo: float = _INTERVALO_PROGRESSO_SEGUNDOS,
        relogio: Callable[[], float] | None = None,
    ) -> None:
        self._gravar = gravar
        self._intervalo = intervalo
        self._relogio = relogio if relogio is not None else time.monotonic
        self._ultimo_valor = _PROGRESSO_INICIO
        self._ultima_gravacao = self._relogio()

    def __call__(self, concluidas: int, total: int) -> None:
        fracao = min(1.0, max(0.0, concluidas / total)) if total > 0 else 1.0
        valor = round(
            _PROGRESSO_INICIO
            + (_PROGRESSO_FIM_DA_EXTRACAO - _PROGRESSO_INICIO) * fracao,
            4,
        )
        if valor <= self._ultimo_valor:
            return
        agora = self._relogio()
        if agora - self._ultima_gravacao < self._intervalo:
            return
        self._ultima_gravacao = agora
        try:
            self._gravar(valor)
        except PermissionError:
            _log.warning("progresso nao gravado: estado.json ocupado; o job segue")
            return
        self._ultimo_valor = valor


def _dimensoes(caminho: Path) -> dict[int, tuple[float, float, pymupdf.Matrix]]:
    """``{numero: (largura, altura, rotacao)}`` em pontos, do próprio PDF.

    Vem daqui, e não da ``PageExtraction``, porque ela não carrega o tamanho
    da página — e este módulo não pode mexer em ``redator.pdf``. Serve para
    as duas origens: ``extract_pdf_scanned`` já devolve as caixas em pontos
    da página, no mesmo espaço.

    Largura e altura são as da página como é exibida; as caixas da extração
    estão no espaço sem rotação, o da redação. ``rotacao`` leva de um ao outro
    e é a identidade na página sem ``/Rotate``.
    """
    documento = pymupdf.open(str(caminho))
    try:
        return {
            numero: (
                documento[numero].rect.width,
                documento[numero].rect.height,
                pymupdf.Matrix(documento[numero].rotation_matrix),
            )
            for numero in range(documento.page_count)
        }
    finally:
        documento.close()


def _converter(
    entidade: Entity,
    pagina: PageExtraction,
    rotacao: pymupdf.Matrix | None = None,
) -> EntidadeResponse:
    def visiveis(caixas: list[BBox]) -> list[BBox]:
        # Só a tela vê a página girada; a redação usa as caixas como estão.
        if rotacao is None:
            return caixas
        return [transformar(caixa, rotacao) for caixa in caixas]

    # A tarja de cada troca permitida sai daqui, da MESMA bboxes_for_entity
    # que a exportação usa: a prévia de uma troca não tem como divergir dela.
    # O campo é só para a tela (área de clique); a redação nunca o lê.
    campo = visiveis(bboxes_for_span(pagina, entidade.start, entidade.end))
    alternativos = [
        TipoAlternativo(
            type=tipo.name,
            bboxes=visiveis(bboxes_for_entity(pagina, replace(entidade, type=tipo))),
            bbox_campo=campo,
        )
        for tipo in tipos_permitidos(entidade)
    ]
    return EntidadeResponse(
        # O id nasce aqui: ``Entity`` não tem um, e a interface precisa
        # referenciar uma tarja específica para ligar, desligar e revisar.
        id=uuid.uuid4().hex,
        type=entidade.type.name,
        confidence=entidade.confidence,
        context=entidade.context,
        requires_review=entidade.requires_review,
        validated=entidade.validated,
        bboxes=visiveis(bboxes_for_entity(pagina, entidade)),
        bbox_campo=campo,
        texto_original=entidade.text,
        pagina=pagina.page,
        tipos_alternativos=alternativos,
        acao_sugerida=(
            AcaoDecisao.PUBLICAR
            if decidir_acao(entidade) is AcaoRedacao.PUBLICAR
            else AcaoDecisao.TARJAR
        ),
    )


def _converter_qr(qr: QrEncontrado) -> EntidadeResponse:
    """Um QR code como tarja: área fixa, sem texto nem troca de tipo.

    A caixa já está no espaço da página exibida (``redator.pdf.qr``), o
    mesmo das tarjas manuais. Sai sempre como TARJAR: o QR do rodapé de
    assinatura leva ao original sem tarja, e o conteúdo não é lido para
    saber se é esse. O revisor libera o que quiser publicar.
    """
    return EntidadeResponse(
        id=uuid.uuid4().hex,
        type=TIPO_QR_CODE,
        confidence=1.0,
        context="QR code",
        requires_review=False,
        validated=False,
        bboxes=[qr.caixa],
        bbox_campo=[qr.caixa],
        texto_original="QR code",
        pagina=qr.pagina,
        acao_sugerida=AcaoDecisao.TARJAR,
    )


def montar_paginas(
    caminho: Path,
    documento: DocumentExtraction,
    entidades_por_pagina: dict[int, list[Entity]],
    qrcodes_por_pagina: dict[int, list[QrEncontrado]] | None = None,
) -> list[PaginaResponse]:
    """Junta extração, dimensões e entidades no formato que a interface lê.

    Toda página entra, mesmo sem entidade nenhuma: a interface precisa saber
    o tamanho de cada uma para renderizar, e uma página ausente seria
    ambígua entre "sem dado pessoal" e "não processada".

    Os QR codes entram DEPOIS das entidades de texto de cada página: a
    exportação casa as de texto, na ordem, com a detecção refeita, e pula os
    QR (``redator.api.app._entidades_conhecidas``).
    """
    qrcodes = qrcodes_por_pagina or {}
    dimensoes = _dimensoes(caminho)
    return [
        PaginaResponse(
            numero=pagina.page,
            largura=dimensoes[pagina.page][0],
            altura=dimensoes[pagina.page][1],
            entidades=[
                *(
                    _converter(entidade, pagina, dimensoes[pagina.page][2])
                    for entidade in entidades_por_pagina.get(pagina.page, [])
                ),
                *(_converter_qr(qr) for qr in qrcodes.get(pagina.page, [])),
            ],
        )
        for pagina in documento.pages
    ]


# ---------------------------------------------------------------------- #
# o job
# ---------------------------------------------------------------------- #


def processar_documento(job_id: str, config: Config) -> None:
    """Extrai, detecta e grava o resultado. Executada no processo filho.

    Nunca propaga exceção: qualquer falha vira ``status=ERRO`` com a mensagem
    no próprio job. O que esta função não consegue cobrir — o processo morto
    por timeout ou por um crash nativo, antes de escrever qualquer coisa — é
    coberto pelo executor, que marca o erro de fora (:func:`marcar_erro`).

    Antes de extrair, grava quantas páginas o PDF tem: é por elas que o
    executor dimensiona o tempo limite. Durante a extração, o progresso anda
    por página (:class:`_Progresso`). O OCR de cada página que falha ou
    estoura o tempo derruba o job inteiro: nenhuma página é pulada.

    Os temporários do OCR ficam dentro do diretório do job
    (:func:`_temporarios_em`), desde antes da primeira página. A falha vira
    uma mensagem fixa (:func:`_mensagem_de_erro`), e o log registra só o
    tipo da exceção: a mensagem crua pode trazer o caminho do servidor.
    """
    armazenamento = Armazenamento(config.diretorio_base)
    estado = armazenamento.ler_estado(job_id)
    if estado is None:
        # Cancelado ou expirado entre o enfileiramento e agora. Não é erro:
        # não há para quem reportar, e recriar o job seria ressuscitar o que
        # alguém mandou destruir.
        _log.info("job %s nao existe mais; nada a processar", job_id)
        return

    def gravar_progresso(valor: float) -> None:
        armazenamento.escrever_estado(
            estado.model_copy(
                update={"status": JobStatus.PROCESSANDO, "progresso": valor}
            )
        )

    gravar_progresso(_PROGRESSO_INICIO)
    try:
        with _temporarios_em(armazenamento.caminho_temporario(job_id)):
            caminho = armazenamento.caminho_pdf(job_id)
            armazenamento.escrever_total_paginas(job_id, _contar_paginas(caminho))
            documento = extrair(
                caminho,
                paralelo=config.ocr_paralelo_efetivo,
                ao_progresso=_Progresso(gravar_progresso),
            )
            entidades = process_pdf(
                caminho, list(TODOS_DETECTORES), extrator=lambda _: documento
            )
            paginas = montar_paginas(
                caminho, documento, entidades, qrcodes_do_documento(caminho)
            )
    except Exception as erro:  # noqa: BLE001 — a falha vira estado, não crash
        _log.error("job %s falhou: %s", job_id, type(erro).__name__)
        armazenamento.escrever_estado(
            estado.model_copy(
                update={
                    "status": JobStatus.ERRO,
                    "progresso": None,
                    "erro": _mensagem_de_erro(erro),
                }
            )
        )
        return

    # Antes do PRONTO: a exportação só começa depois dele, e encontra a
    # extração já gravada. Se a gravação falhar, o job segue; a exportação
    # extrai de novo do PDF, como antes da Fase 20.
    try:
        armazenamento.escrever_extracao(job_id, documento)
    except OSError as erro:
        _log.warning(
            "job %s: extracao nao gravada (%s); a exportacao vai extrair de novo",
            job_id,
            type(erro).__name__,
        )
    armazenamento.escrever_resultado(job_id, paginas)
    armazenamento.escrever_estado(
        estado.model_copy(update={"status": JobStatus.PRONTO, "progresso": 1.0})
    )


# ---------------------------------------------------------------------- #
# estado visto de fora do job
# ---------------------------------------------------------------------- #


def marcar_erro(config: Config, job_id: str, mensagem: str) -> bool:
    """Grava ``ERRO`` num job que ainda não terminou. ``True`` se gravou.

    É a via para o que :func:`processar_documento` não consegue reportar
    sozinha: o filho morto por timeout, o crash nativo, o reinício do
    servidor no meio do trabalho. Sem isto o job ficaria em ``RECEBIDO`` ou
    ``PROCESSANDO`` para sempre, sem erro em lugar nenhum. Um job que já
    terminou (``PRONTO``/``ERRO``) ou que não existe mais não é tocado.
    """
    armazenamento = Armazenamento(config.diretorio_base)
    estado = armazenamento.ler_estado(job_id)
    if estado is None or estado.status not in _EM_ABERTO:
        return False
    armazenamento.escrever_estado(
        estado.model_copy(
            update={"status": JobStatus.ERRO, "progresso": None, "erro": mensagem}
        )
    )
    return True


def recuperar_interrompidos(config: Config) -> list[str]:
    """Marca como ``ERRO`` todo job que ficou em aberto de uma vida anterior.

    Roda na subida, antes de o executor aceitar trabalho e depois de a
    subida apagar todos os jobs: só alcança o que não pôde ser apagado. A
    fila é em memória, então nada que estava nela sobrevive a um reinício.
    Reprocessar sozinho foi descartado de propósito — o PDF pode ter sido
    justamente o que derrubou o servidor. O usuário vê o erro e reenvia.
    """
    base = config.diretorio_base
    if not base.is_dir():
        return []
    marcados = [
        diretorio.name
        for diretorio in sorted(base.iterdir())
        if diretorio.is_dir()
        and job_id_valido(diretorio.name)
        and marcar_erro(
            config,
            diretorio.name,
            "processamento interrompido por reinicio do servidor; envie de novo",
        )
    ]
    if marcados:
        _log.warning("%d job(s) interrompido(s) marcado(s) como erro", len(marcados))
    return marcados


def purgar_expirados(config: Config) -> list[str]:
    """Varre o diretório base e remove todo job vencido.

    Chamada periodicamente pelo próprio servidor (``redator.api.app``), e é
    o que impede que um job nunca mais lido fique
    no disco. Uma falha de remoção vira log crítico em
    ``Armazenamento.purgar_expirados``, nunca é engolida.
    """
    removidos = Armazenamento(config.diretorio_base).purgar_expirados()
    if removidos:
        _log.info("purga: %d job(s) vencido(s) removido(s)", len(removidos))
    return removidos
