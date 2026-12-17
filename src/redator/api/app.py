"""A API que serve a interface de revisão — e, quando houver build, a própria interface.

**Esta API devolve o valor real dos dados pessoais que detecta.** É o que a
interface mostra no hover, por baixo da tarja, para quem revisa decidir se a
detecção está certa. Sem isso não há revisão — mas é um endpoint que serve
CPF, e-mail e RG em texto claro, e o resto do módulo é construído em torno
disso:

- **nenhum CORS.** Não há ``CORSMiddleware`` aqui, e não deve haver: qualquer
  origem liberada é uma página de terceiro capaz de ler o conteúdo de um
  documento em revisão. A interface é servida daqui mesmo, na mesma origem;
- **bind em loopback por default** (:data:`redator.api.config.HOST_PADRAO`).
  Fora de loopback, a senha é obrigatória (``redator.api.acesso``);
- **login HTTP Basic em tudo**, API e estáticos, quando há senha. Sem senha,
  só a própria máquina é atendida;
- **nenhuma resposta é cacheável.** ``Cache-Control: no-store`` em tudo, para
  que o dado não sobreviva ao TTL dentro de um cache de navegador ou proxy;
- **nada é retido.** Todo job morre no TTL ou no DELETE, o que vier primeiro,
  e o desligamento limpo do servidor apaga todos os que restarem (a subida
  apaga o que uma queda forçada tiver deixado).

A API responde sob ``/api``; o que não for ``/api`` é a interface
(``frontend/dist``), com fallback para ``index.html``.

Para subir, use ``redator-serve`` (``redator.api.servidor``).
"""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated

import pymupdf
from fastapi import (
    APIRouter,
    FastAPI,
    File,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..detectors import TODOS_DETECTORES
from ..entities import Entity, EntityType
from ..ocr.scanned import transformar
from ..pdf.pipeline import process_pdf
from ..perfil import AcaoRedacao, EntidadeComAcao
from ..redacao import BBox, anotacoes_visuais
from ..troca import tipos_permitidos
from ..verificacao import VazamentoDetectado
from .acesso import Acesso, autenticar, exigir_senha_fora_de_loopback, ler_basic
from .config import Config, eh_loopback
from .executor import Processador, ProcessadorEmProcessos
from .exportacao import (
    Exportador,
    ExportadorEmProcessos,
    FalhaNaExportacao,
    FilaDeExportacaoCheia,
    PedidoDeExportacao,
    TempoLimiteDaExportacao,
)
from .instancia import TravaDeInstancia
from .jobs import purgar_expirados, recuperar_interrompidos
from .schemas import (
    TIPO_QR_CODE,
    AcaoDecisao,
    AnotacaoRemovida,
    AnotacaoResponse,
    DecisaoEntidade,
    ExportarRequest,
    JobResponse,
    JobStatus,
    PaginaResponse,
)
from .storage import Armazenamento, ErroLimpeza, novo_job_id

__all__ = ["PREFIXO_API", "LimiteDeCorpo", "criar_app"]

_log = logging.getLogger(__name__)
_log_acesso = logging.getLogger("redator.acesso")

PREFIXO_API = "/api"

#: Assinatura de PDF. A checagem é de conteúdo, não de extensão nem de
#: ``content-type``: os dois vêm do cliente e não valem nada.
_MAGIC_PDF = b"%PDF-"

#: Folga do corpo multipart sobre o tamanho máximo do arquivo: cabeçalhos
#: das partes e o delimitador. O limite exato do ARQUIVO é conferido no
#: endpoint; este é só o teto do corpo, aplicado antes de ler.
_FOLGA_MULTIPART = 64 * 1024

_DESAFIO_BASIC = 'Basic realm="redator", charset="UTF-8"'


def _sem_cache(resposta: Response) -> Response:
    resposta.headers["Cache-Control"] = "no-store"
    resposta.headers["X-Content-Type-Options"] = "nosniff"
    return resposta


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


# ---------------------------------------------------------------------- #
# limite de corpo — antes de qualquer leitura
# ---------------------------------------------------------------------- #


class LimiteDeCorpo:
    """Recusa com 413 um corpo maior que ``maximo``, sem lê-lo inteiro.

    ASGI puro, e não ``BaseHTTPMiddleware``, porque precisa ver o corpo
    chegando. ``Content-Length`` acima do teto é recusado sem ler um byte;
    sem ``Content-Length`` (chunked), os bytes são contados conforme chegam e
    a leitura é interrompida no primeiro pedaço que passar do teto — o
    ``HTTPException`` sobe pelo parser do multipart e o FastAPI o devolve
    como está.
    """

    def __init__(self, app: ASGIApp, maximo: int) -> None:
        self._app = app
        self._maximo = maximo

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            await self._app(scope, receive, send)
            return

        declarado = dict(scope["headers"]).get(b"content-length")
        if (
            declarado is not None
            and declarado.isdigit()
            and int(declarado) > self._maximo
        ):
            resposta = JSONResponse(
                {"detail": f"corpo acima do maximo de {self._maximo} bytes"},
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            )
            await resposta(scope, receive, send)
            return

        recebido = 0

        async def contar() -> Message:
            nonlocal recebido
            mensagem = await receive()
            if mensagem["type"] == "http.request":
                recebido += len(mensagem.get("body", b""))
                if recebido > self._maximo:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=f"corpo acima do maximo de {self._maximo} bytes",
                    )
            return mensagem

        await self._app(scope, contar, send)


# ---------------------------------------------------------------------- #
# interface estática
# ---------------------------------------------------------------------- #


class _Interface(StaticFiles):
    """``frontend/dist``, com ``index.html`` para qualquer rota desconhecida.

    Nunca para ``/api``: uma rota de API inexistente continua 404, e não vira
    uma página HTML que esconderia o erro de quem chama.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as erro:
            relativo = path.replace("\\", "/")
            if (
                erro.status_code != 404
                or relativo == "api"
                or relativo.startswith("api/")
            ):
                raise
            return await super().get_response("index.html", scope)


# ---------------------------------------------------------------------- #
# exportação
# ---------------------------------------------------------------------- #


def _entidades_conhecidas(
    armazenamento: Armazenamento,
    exportador: Exportador,
    job_id: str,
    paginas: list[PaginaResponse],
) -> dict[str, tuple[int, Entity]]:
    """O ``Entity`` real por trás de cada id do resultado original.

    O servidor nunca persistiu um ``Entity`` — só o ``EntidadeResponse``
    convertido (Fase 3), sem ``start``/``end``. Para recuperar um span de
    texto que ``redigir_pdf`` consiga usar, este roda de novo os mesmos
    detectores (``TODOS_DETECTORES``) sobre a extração que o job gravou
    (Fase 20, :func:`extracao_do_job`): o mesmo texto produz,
    deterministicamente, a MESMA lista de entidades, na MESMA ordem, que
    gerou ``resultado.json``. Sem a extração gravada (ausente ou ilegível),
    o original é extraído de novo, com o mesmo roteamento do job (nativo ou
    OCR), no processo da exportação, com a fila e o tempo limite dela
    (``Exportador.preparar_extracao``), e nunca numa thread do servidor. Zipar essa
    lista fresca com os ``EntidadeResponse`` armazenados (mesma ordem de
    origem) devolve o ``Entity`` de cada id sem o servidor ter guardado um
    único.

    Uma divergência de tamanho ou de tipo entre as duas listas significa que
    esta premissa quebrou — o PDF do job mudou por fora, ou o reprocessamento
    não é mais determinístico — e é erro do servidor, não do cliente: nunca
    é seguro tarjar com base num mapeamento que pode estar errado.
    """
    caminho_pdf = armazenamento.caminho_pdf(job_id)
    documento = armazenamento.ler_extracao(job_id)
    if documento is None:
        exportador.preparar_extracao(job_id, len(paginas))
        documento = armazenamento.ler_extracao(job_id)
    if documento is None:
        raise FalhaNaExportacao("a extracao do original nao pode ser preparada")
    frescas = process_pdf(
        caminho_pdf, list(TODOS_DETECTORES), extrator=lambda _: documento
    )
    conhecidas: dict[str, tuple[int, Entity]] = {}
    for pagina in paginas:
        entidades_frescas = frescas.get(pagina.numero, [])
        # QR code não vem de detector de texto: fica de fora do casamento
        # (ver :func:`_qrcodes_conhecidos`).
        de_texto = [e for e in pagina.entidades if e.type != TIPO_QR_CODE]
        if len(entidades_frescas) != len(de_texto):
            raise RuntimeError(
                f"reprocessamento da pagina {pagina.numero} do job produziu "
                f"{len(entidades_frescas)} entidade(s), resultado original "
                f"tinha {len(de_texto)} — nao e seguro exportar"
            )
        for resposta, entidade in zip(de_texto, entidades_frescas, strict=True):
            if entidade.type.name != resposta.type:
                raise RuntimeError(
                    f"reprocessamento da pagina {pagina.numero} do job diverge "
                    f"do resultado original ({entidade.type.name} != "
                    f"{resposta.type}) — nao e seguro exportar"
                )
            conhecidas[resposta.id] = (pagina.numero, entidade)
    return conhecidas


def _qrcodes_conhecidos(
    paginas: list[PaginaResponse],
) -> dict[str, tuple[int, list[BBox]]]:
    """``{id: (pagina, caixas)}`` de cada QR code do resultado original.

    A caixa é a que o servidor achou e gravou no ``resultado.json``, no
    espaço da página exibida. A exportação nunca usa a que o cliente manda
    para um QR, como não usa para uma entidade de texto.
    """
    return {
        entidade.id: (pagina.numero, [tuple(c) for c in entidade.bboxes])  # type: ignore[misc]
        for pagina in paginas
        for entidade in pagina.entidades
        if entidade.type == TIPO_QR_CODE
    }


def _com_tipo_corrigido(
    decisao: DecisaoEntidade, entidade: Entity, acao: AcaoRedacao
) -> Entity:
    """A entidade com o tipo que o revisor escolheu, se a troca for permitida.

    ``tipos_permitidos`` é recalculado aqui, sobre a entidade reprocessada —
    a lista que a interface recebeu em ``tipos_alternativos`` não vale como
    prova de nada. A mensagem de erro nunca traz o valor do dado.
    """
    if acao is not AcaoRedacao.TARJAR:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"decisao para {decisao.entidade_id} troca o tipo mas nao tarja;"
                " troca de tipo so vale com TARJAR"
            ),
        )
    try:
        novo = EntityType[decisao.tipo or ""]
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"tipo desconhecido na decisao para {decisao.entidade_id}",
        ) from None
    if novo not in tipos_permitidos(entidade):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"entidade {decisao.entidade_id} ({entidade.type.name}) nao pode"
                f" ser trocada para {novo.name}"
            ),
        )
    return replace(entidade, type=novo)


def _montar_redacao(
    decisoes: list[DecisaoEntidade],
    conhecidas: dict[str, tuple[int, Entity]],
    paginas_validas: set[int],
    qrcodes: dict[str, tuple[int, list[BBox]]] | None = None,
) -> tuple[
    dict[int, list[EntidadeComAcao]],
    dict[int, list[BBox]],
    Counter[tuple[str, str]],
]:
    """Valida as decisões e monta o que ``redigir_pdf`` precisa.

    Toda entidade de ``conhecidas`` (o resultado original) precisa de uma
    decisão — a ausência não vira default nenhum, porque omissão pode
    significar "esqueceu de revisar", não "decidiu publicar" (ver docstring
    do endpoint). Uma decisão que referencia um id fora de ``conhecidas`` só
    pode ser uma tarja manual, e só é aceita com ``bboxes``: é a única
    informação que torna aquela área real para o servidor.

    Uma decisão com ``tipo`` diferente do detectado troca o tipo da entidade
    (:func:`_com_tipo_corrigido`) — é essa entidade corrigida que segue para
    a redação e para a verificação. O terceiro valor conta as trocas por
    ``(origem, destino)``, para o log.

    Um QR code (``qrcodes``) também exige decisão. Com ``TARJAR`` a caixa
    GRAVADA dele entra junto das tarjas manuais (mesma conversão de
    rotação, mesma verificação de área preta); ``bboxes`` e ``tipo`` do
    pedido são ignorados e recusados, respectivamente.
    """
    qrcodes = qrcodes or {}
    faltando_qr = set(qrcodes) - {d.entidade_id for d in decisoes}
    faltando = set(conhecidas) - {d.entidade_id for d in decisoes}
    if faltando or faltando_qr:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "mensagem": (
                    f"faltam decisoes para {len(faltando) + len(faltando_qr)}"
                    " entidade(s) do resultado original"
                ),
                "faltando": [
                    *(
                        {
                            "entidade_id": id_,
                            "pagina": conhecidas[id_][0],
                            "type": conhecidas[id_][1].type.name,
                        }
                        for id_ in sorted(faltando)
                    ),
                    *(
                        {
                            "entidade_id": id_,
                            "pagina": qrcodes[id_][0],
                            "type": TIPO_QR_CODE,
                        }
                        for id_ in sorted(faltando_qr)
                    ),
                ],
            },
        )

    entidades_por_pagina: dict[int, list[EntidadeComAcao]] = defaultdict(list)
    manuais_por_pagina: dict[int, list[BBox]] = defaultdict(list)
    trocas: Counter[tuple[str, str]] = Counter()

    for decisao in decisoes:
        acao = (
            AcaoRedacao.TARJAR
            if decisao.acao is AcaoDecisao.TARJAR
            else AcaoRedacao.PUBLICAR
        )
        conhecida = conhecidas.get(decisao.entidade_id)
        if conhecida is not None:
            pagina_real, entidade = conhecida
            if decisao.pagina != pagina_real:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"decisao para {decisao.entidade_id} informa pagina "
                        f"{decisao.pagina}, mas a entidade esta na pagina "
                        f"{pagina_real}"
                    ),
                )
            if decisao.tipo is not None and decisao.tipo != entidade.type.name:
                origem = entidade.type.name
                entidade = _com_tipo_corrigido(decisao, entidade, acao)
                trocas[(origem, entidade.type.name)] += 1
            entidades_por_pagina[pagina_real].append(
                EntidadeComAcao(entity=entidade, acao=acao)
            )
            continue

        qr = qrcodes.get(decisao.entidade_id)
        if qr is not None:
            pagina_qr, caixas_qr = qr
            if decisao.pagina != pagina_qr:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"decisao para {decisao.entidade_id} informa pagina "
                        f"{decisao.pagina}, mas o QR code esta na pagina "
                        f"{pagina_qr}"
                    ),
                )
            if decisao.tipo is not None and decisao.tipo != TIPO_QR_CODE:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"QR code {decisao.entidade_id} nao troca de tipo",
                )
            if acao is AcaoRedacao.TARJAR:
                manuais_por_pagina[pagina_qr].extend(caixas_qr)
            continue

        if decisao.tipo is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"tarja manual {decisao.entidade_id} nao tem tipo detectado;"
                    " troca de tipo so vale para entidade do resultado original"
                ),
            )
        if not decisao.bboxes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"entidade {decisao.entidade_id} nao esta no resultado "
                    "original e nao trouxe bboxes — sem area nao ha o que "
                    "redigir"
                ),
            )
        if decisao.pagina not in paginas_validas:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"pagina {decisao.pagina} nao existe neste documento",
            )
        if acao is AcaoRedacao.TARJAR:
            manuais_por_pagina[decisao.pagina].extend(decisao.bboxes)

    return dict(entidades_por_pagina), dict(manuais_por_pagina), trocas


def _manuais_sem_rotacao(
    caminho_pdf: Path, manuais_na_tela: dict[int, list[BBox]]
) -> dict[int, list[BBox]]:
    """Leva cada tarja manual do espaço da TELA ao espaço da redação.

    A interface desenha sobre a página como ela é exibida — girada, se tiver
    ``/Rotate`` —, enquanto ``redigir_pdf`` trabalha no espaço sem rotação, o
    mesmo de ``get_text``. É o caminho de volta do que ``jobs._converter``
    faz na ida (``rotation_matrix``), com a ``derotation_matrix`` da própria
    página. Sem isto, numa página girada a tarja caía em outro lugar e o dado
    ficava à vista (A02).

    A caixa sai normalizada e recortada à página; a que fica vazia no recorte
    (toda fora da página) é descartada, porque não há o que tarjar nela. Na
    página sem rotação a matriz é a identidade, e a caixa dentro da página
    passa sem mudança nenhuma.
    """
    if not manuais_na_tela:
        return {}
    convertidas: dict[int, list[BBox]] = {}
    with pymupdf.open(str(caminho_pdf)) as documento:
        for numero, caixas in manuais_na_tela.items():
            pagina = documento[numero]
            volta = pymupdf.Matrix(pagina.derotation_matrix)
            tela = pagina.rect
            px0, py0, px1, py1 = transformar(
                (tela.x0, tela.y0, tela.x1, tela.y1), volta
            )
            dentro: list[BBox] = []
            for caixa in caixas:
                x0, y0, x1, y1 = transformar(caixa, volta)
                recortada = (max(x0, px0), max(y0, py0), min(x1, px1), min(y1, py1))
                if recortada[0] < recortada[2] and recortada[1] < recortada[3]:
                    dentro.append(recortada)
            if dentro:
                convertidas[numero] = dentro
    return convertidas


def _vazamentos_para_tela(
    caminho_pdf: Path, vazamentos: list[VazamentoDetectado]
) -> list[dict[str, object]]:
    """O relatório da verificação como a tela precisa: o quê e onde.

    Nunca o valor: ``detalhe`` já sai sem ele, e ``caixas`` é só o lugar.
    As caixas vêm no espaço sem rotação da página (o de ``get_text``) e vão
    para o da tela com a ``rotation_matrix`` da página — a mesma ida de
    ``jobs._converter`` e a volta de :func:`_manuais_sem_rotacao`. O
    resultado tem as mesmas páginas, na mesma rotação, que o original.

    Um original que não abre mais não esconde o relatório: as caixas saem
    vazias e a página e o motivo continuam.
    """
    rotacoes: dict[int, pymupdf.Matrix] = {}
    try:
        with pymupdf.open(str(caminho_pdf)) as documento:
            rotacoes = {
                numero: pymupdf.Matrix(documento[numero].rotation_matrix)
                for numero in range(documento.page_count)
            }
    except Exception:  # noqa: BLE001 — o relatório vale mais que as caixas
        _log.exception("caixas dos vazamentos nao convertidas para a tela")
    saida: list[dict[str, object]] = []
    for v in vazamentos:
        rotacao = rotacoes.get(v.pagina) if v.pagina is not None else None
        saida.append(
            {
                "origem": v.origem,
                "pagina": v.pagina,
                "tipo": v.entity.type.name if v.entity else None,
                "detalhe": v.detalhe,
                "caixas": (
                    [list(transformar(caixa, rotacao)) for caixa in v.caixas]
                    if rotacao is not None
                    else []
                ),
            }
        )
    return saida


def _destruir_apos_exportar(armazenamento: Armazenamento, job_id: str) -> None:
    """Roda DEPOIS de o PDF exportado ser servido — fecha a não-retenção.

    Mesma lógica de ``descartar`` (o DELETE explícito), só que sem cliente
    HTTP esperando resposta: uma falha de limpeza vira log crítico, nunca
    some em silêncio. A reserva da exportação (A28) só sai depois: até o job
    sumir, uma segunda exportação recebe 409 e não regrava o arquivo que
    está sendo baixado.
    """
    try:
        armazenamento.remover(job_id)
    except ErroLimpeza:
        _log.critical(
            "falha ao remover job %s apos exportacao; dado pessoal pode ter"
            " ficado retido alem do TTL prometido",
            job_id,
            exc_info=True,
        )
    finally:
        armazenamento.liberar(job_id)


def _obter_renovando(
    armazenamento: Armazenamento, config: Config, job_id: str
) -> JobResponse | None:
    """``obter``, e o prazo do job empurrado para a frente (A08, Fase 20).

    Todo acesso da interface a um job conta como atividade de quem revisa.
    ``Armazenamento.renovar`` só mexe em job PRONTO, até o teto do upload.
    """
    estado = armazenamento.obter(job_id)
    if estado is None:
        return None
    renovado = armazenamento.renovar(job_id, config.ttl_segundos)
    if renovado is None:
        return estado
    return estado.model_copy(update={"expira_em": renovado.expira_em})


# ---------------------------------------------------------------------- #
# limpeza em segundo plano
# ---------------------------------------------------------------------- #


def _purgar_sem_derrubar(config: Config) -> None:
    """``purgar_expirados`` que nunca derruba o varredor.

    A falha de remoção de UM job já vira log crítico dentro da purga; aqui
    só se protege o varredor contra o imprevisto (pasta sumida, permissão),
    que também vai para o log.
    """
    try:
        purgar_expirados(config)
    except Exception:  # noqa: BLE001 — o varredor não pode morrer
        _log.exception("purga de jobs vencidos falhou")


def _varrer_periodicamente(config: Config, parar: threading.Event) -> None:
    while not parar.wait(config.purga_segundos):
        _purgar_sem_derrubar(config)


def _temporarios_do_servidor(config: Config, momento: str) -> Path | None:
    """Esvazia a pasta temporária do servidor e a devolve. Nunca levanta.

    O OCR da exportação roda neste processo, e o ``pytesseract`` grava a
    imagem de cada página e o texto reconhecido em ``tempfile.gettempdir()``.
    Numa queda do servidor no meio de uma exportação, esses arquivos ficariam
    no ``%TEMP%`` sem prazo (A04 da auditoria); aqui ficam no diretório base,
    e cada subida os apaga. Na subida a pasta é recriada vazia; no
    desligamento, só apagada. ``None`` se a pasta não pôde ser preparada: o
    servidor sobe assim mesmo, com os temporários onde o sistema os põe.
    """
    try:
        return Armazenamento(config.diretorio_base).limpar_pasta_temporaria_do_servidor(
            recriar=momento == "subida"
        )
    except Exception:  # noqa: BLE001 — subida e desligamento não param aqui
        _log.critical(
            "%s: a pasta temporaria do servidor nao pode ser esvaziada; pode"
            " haver resto de OCR de exportacao interrompida",
            momento,
        )
        return None


def _descartar_todos(config: Config, momento: str) -> None:
    """Apaga TODO job, vencido ou não. Nunca levanta.

    Roda no desligamento limpo, depois de o executor encerrar os filhos (para
    nenhum deles estar escrevendo no diretório que some), e de novo na
    subida, que apaga o que uma queda forçada (``taskkill /F``, falta de
    energia) deixou para trás. Nenhum documento em revisão sobrevive ao
    servidor. O job que não sai do disco vira ``CRITICAL`` só com os 8
    primeiros caracteres do id — sem traceback, que traria o caminho com o id
    inteiro — e a subida ou o desligamento segue.
    """
    try:
        removidos, falhas = Armazenamento(config.diretorio_base).remover_todos()
    except Exception:  # noqa: BLE001 — subida e desligamento não param aqui
        _log.exception("%s: descarte dos jobs falhou", momento)
        return
    if removidos:
        _log.info("%s: %d job(s) descartado(s)", momento, len(removidos))
    for job_id in falhas:
        _log.critical(
            "%s: falha ao apagar job %s do disco; dado pessoal ficou retido",
            momento,
            job_id[:8],
        )


# ---------------------------------------------------------------------- #
# a aplicação
# ---------------------------------------------------------------------- #


def criar_app(
    config: Config | None = None,
    processador: Processador | None = None,
    *,
    acesso: Acesso | None = None,
    trava: TravaDeInstancia | None = None,
    exportador: Exportador | None = None,
) -> FastAPI:
    """Monta a aplicação.

    ``config``, ``processador`` e ``acesso`` são injetáveis para o teste; em
    produção vêm do ambiente (``redator.api.servidor``). ``trava`` é a trava
    de instância já adquirida por quem sobe o servidor; sem ela, a própria
    aplicação a adquire na subida — e recusa subir se outra instância já
    usa a mesma pasta de jobs, ANTES de tocar em qualquer job.

    Recusa montar a aplicação aberta na rede sem senha
    (:class:`redator.api.acesso.ErroDeConfiguracao`).
    """
    configuracao = config if config is not None else Config.do_ambiente()
    credencial = acesso if acesso is not None else Acesso.do_ambiente()
    exigir_senha_fora_de_loopback(configuracao.exposto_na_rede, credencial)
    executor: Processador = (
        processador if processador is not None else ProcessadorEmProcessos(configuracao)
    )
    exportacoes: Exportador = (
        exportador if exportador is not None else ExportadorEmProcessos(configuracao)
    )

    @asynccontextmanager
    async def _ciclo(_: FastAPI) -> AsyncIterator[None]:
        propria = trava is None
        instancia = (
            trava
            if trava is not None
            else TravaDeInstancia(configuracao.diretorio_base)
        )
        if propria:
            instancia.adquirir()  # antes de qualquer job ser tocado
        parar = threading.Event()
        varredor: threading.Thread | None = None
        tempdir_anterior = tempfile.tempdir
        try:
            _descartar_todos(configuracao, "subida")
            # Só o que não pôde ser apagado ainda está aqui: que ao menos
            # apareça como erro, e não "recebido" para sempre.
            recuperar_interrompidos(configuracao)
            temporarios = _temporarios_do_servidor(configuracao, "subida")
            if temporarios is not None:
                # Vale para o processo inteiro: OCR da exportação e o
                # upload que passa de 1 MB, que o Starlette põe em disco.
                tempfile.tempdir = str(temporarios)
            executor.iniciar()
            varredor = threading.Thread(
                target=_varrer_periodicamente,
                args=(configuracao, parar),
                name="redator-purga",
                daemon=True,
            )
            varredor.start()
            yield
        finally:
            # Ordem: filhos encerrados, jobs apagados, e só então a trava —
            # outra instância não pode subir enquanto ainda há o que apagar.
            parar.set()
            if varredor is not None:
                varredor.join(timeout=5)
            try:
                exportacoes.encerrar()
                executor.encerrar()
            finally:
                _descartar_todos(configuracao, "desligamento")
                tempfile.tempdir = tempdir_anterior
                _temporarios_do_servidor(configuracao, "desligamento")
                if propria:
                    instancia.liberar()

    aplicacao = FastAPI(
        title="redator — API de revisão",
        description=(
            "Serve o resultado da detecção para a interface de revisão, "
            "incluindo o valor real de cada dado detectado. Uso interno."
        ),
        version="0.1.0",
        lifespan=_ciclo,
        docs_url=f"{PREFIXO_API}/docs",
        redoc_url=None,
        openapi_url=f"{PREFIXO_API}/openapi.json",
    )
    aplicacao.state.config = configuracao
    aplicacao.state.armazenamento = Armazenamento(configuracao.diretorio_base)
    aplicacao.state.processador = executor
    aplicacao.state.exportador = exportacoes

    # Ordem importa: o último middleware registrado é o mais externo. A
    # portaria (login + log de acesso) fica por fora de tudo, para registrar
    # inclusive a recusa por tamanho e nunca deixar um corpo de quem não
    # passou pelo login ser lido.
    aplicacao.add_middleware(
        LimiteDeCorpo, maximo=configuracao.tamanho_maximo_bytes + _FOLGA_MULTIPART
    )

    @aplicacao.middleware("http")
    async def _portaria(
        request: Request, proxima: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        inicio = time.perf_counter()
        ip = _ip(request)
        rota = request.url.path  # nunca a query string
        if credencial.ativo:
            par = ler_basic(request.headers.get("authorization"))
            usuario = autenticar(*par, credencial) if par is not None else None
            if usuario is None:
                # IP e rota, e nada do que foi tentado: nem usuário, nem
                # senha, nem o cabeçalho.
                _log_acesso.warning("login recusado: ip=%s rota=%s", ip, rota)
                resposta: Response = JSONResponse(
                    {"detail": "autenticacao necessaria"},
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    headers={"WWW-Authenticate": _DESAFIO_BASIC},
                )
            else:
                request.state.usuario = usuario
                resposta = await proxima(request)
        elif not eh_loopback(ip):
            resposta = JSONResponse(
                {"detail": "sem senha configurada: acesso so pela propria maquina"},
                status_code=status.HTTP_403_FORBIDDEN,
            )
        else:
            resposta = await proxima(request)
        _sem_cache(resposta)
        _log_acesso.info(
            "%s %s %s %d %.0fms",
            ip,
            request.method,
            rota,
            resposta.status_code,
            (time.perf_counter() - inicio) * 1000,
        )
        return resposta

    api = APIRouter(prefix=PREFIXO_API)

    @api.post(
        "/documentos",
        response_model=JobResponse,
        status_code=status.HTTP_202_ACCEPTED,
        summary="Recebe um PDF e põe a detecção na fila",
    )
    async def receber(
        request: Request, arquivo: Annotated[UploadFile, File()]
    ) -> JobResponse:
        """Devolve 202 com o job em RECEBIDO, sem esperar o processamento.

        O corpo já passou pelo teto de :class:`LimiteDeCorpo`; aqui se
        confere o tamanho exato do arquivo e a assinatura de PDF, e o arquivo
        é COPIADO em pedaços para o diretório do job — nunca carregado
        inteiro na memória. O temporário do multipart é fechado pelo
        Starlette ao fim da requisição.
        """
        configuracao_: Config = request.app.state.config
        armazenamento: Armazenamento = request.app.state.armazenamento
        processador_: Processador = request.app.state.processador

        tamanho = arquivo.size
        if tamanho is None:
            tamanho = await run_in_threadpool(_tamanho_do_arquivo, arquivo)
        if tamanho > configuracao_.tamanho_maximo_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=(
                    f"arquivo acima do maximo de {configuracao_.tamanho_maximo_bytes}"
                    " bytes"
                ),
            )
        cabeca = await arquivo.read(len(_MAGIC_PDF))
        if cabeca != _MAGIC_PDF:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="o arquivo nao e um PDF",
            )
        await arquivo.seek(0)

        job_id = novo_job_id()
        estado = await run_in_threadpool(
            armazenamento.criar,
            job_id,
            arquivo.file,
            configuracao_.ttl_segundos,
            configuracao_.ttl_maximo_segundos,
        )
        try:
            processador_.submeter(job_id)
        except Exception:  # noqa: BLE001 — sem processador não há job
            # Some com o PDF em vez de deixá-lo no disco esperando um
            # processamento que nunca virá. Se a própria limpeza falhar, o
            # critical fica registrado; quem chamou recebe 503 de qualquer jeito.
            try:
                await run_in_threadpool(armazenamento.remover, job_id)
            except ErroLimpeza:
                _log.critical(
                    "falha ao limpar job %s apos falha ao enfileirar",
                    job_id,
                    exc_info=True,
                )
            _log.exception("nao consegui enfileirar o job %s", job_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="processamento indisponivel",
            ) from None
        _log.info("documento recebido: job %s, %d bytes", job_id, tamanho)
        return estado

    @api.get(
        "/documentos/{job_id}",
        response_model=JobResponse,
        summary="Estado do job, com as páginas quando PRONTO",
    )
    def consultar(request: Request, job_id: str) -> JobResponse:
        """404 cobre os três casos: id inválido, nunca existiu e já expirou.

        Os três são indistinguíveis de propósito — quem pergunta por um job
        que não é seu não deve aprender daqui se ele existiu.
        """
        armazenamento: Armazenamento = request.app.state.armazenamento
        estado = _obter_renovando(armazenamento, request.app.state.config, job_id)
        if estado is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="job nao encontrado"
            )
        return estado

    @api.get(
        "/documentos/{job_id}/original",
        response_class=FileResponse,
        summary="O PDF original, byte a byte",
    )
    def original(request: Request, job_id: str) -> FileResponse:
        """O arquivo enviado, para a interface poder renderizá-lo.

        Existe porque o browser NÃO guarda o ``File`` do upload entre
        recarregamentos: sem esta rota, um refresh perde o documento mesmo com
        o job vivo no servidor, e a tela de revisão não teria o que desenhar.

        Serve dado pessoal em claro, como o resto da API, com as mesmas
        proteções, e a validação passa pelo mesmo ``obter``, que destrói o
        que venceu antes de responder.
        """
        armazenamento: Armazenamento = request.app.state.armazenamento
        if _obter_renovando(armazenamento, request.app.state.config, job_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="job nao encontrado"
            )
        return FileResponse(
            armazenamento.caminho_pdf(job_id), media_type="application/pdf"
        )

    @api.delete(
        "/documentos/{job_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        summary="Destrói o job e tudo que ele deixou em disco",
    )
    def descartar(request: Request, job_id: str) -> Response:
        """Antecipa o TTL: é o que a interface chama ao terminar a revisão.

        Diferente do GET (que só precisa que o job pareça morto), aqui quem
        chamou pediu a destruição explicitamente — se a limpeza física falhar
        depois das retentativas, não faz sentido devolver 204 como se tivesse
        funcionado. Vira 500, registrado como crítico, para o cliente saber
        que precisa tentar de novo (ou alguém precisa olhar o disco).
        """
        armazenamento: Armazenamento = request.app.state.armazenamento
        try:
            removido = armazenamento.remover(job_id)
        except ErroLimpeza:
            _log.critical(
                "falha ao remover job %s por pedido explicito (DELETE)",
                job_id,
                exc_info=True,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="falha ao remover o job do disco; tente novamente",
            ) from None
        if not removido:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="job nao encontrado"
            )
        _log.info("job %s descartado a pedido", job_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @api.get(
        "/documentos/{job_id}/anotacoes",
        response_model=list[AnotacaoResponse],
        summary="As anotações visuais do original, para a revisão (Fase 19)",
    )
    def anotacoes(request: Request, job_id: str) -> list[AnotacaoResponse]:
        """Carimbos, destaques e afins que a redação mantém.

        A interface cruza com as tarjas manuais: uma anotação por cima de
        uma tarja reprova a exportação, e o revisor pode pedir a remoção
        dela. Lida do original a cada chamada, sem guardar nada.
        """
        armazenamento: Armazenamento = request.app.state.armazenamento
        if _obter_renovando(armazenamento, request.app.state.config, job_id) is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="job nao encontrado"
            )
        return [
            AnotacaoResponse(
                pagina=a.pagina, indice=a.indice, subtipo=a.subtipo, caixa=a.caixa
            )
            for a in anotacoes_visuais(armazenamento.caminho_pdf(job_id))
        ]

    @api.post(
        "/documentos/{job_id}/exportar",
        response_class=FileResponse,
        summary="Redige de verdade (Fase 4) e devolve o PDF pronto para publicação",
    )
    def exportar(request: Request, job_id: str, corpo: ExportarRequest) -> FileResponse:
        """Fecha o ciclo: detecção → revisão humana → redação real → download.

        Exige uma decisão (``TARJAR``/``PUBLICAR``) para CADA entidade do
        resultado original — sem default por omissão. Uma entidade esquecida
        na revisão não vira "publicar" silenciosamente só porque ninguém
        mandou nada sobre ela: falta decisão é 400, com a lista de quais.
        Uma tarja MANUAL (sem origem em detector) entra pelo mesmo corpo, com
        ``bboxes`` próprio — é a única forma de o servidor saber onde ela
        está, já que nunca a viu antes desta chamada.

        A redação em si é ``redigir_pdf`` (Fase 4), sobre o ``original.pdf``
        do job — nenhuma lógica de redação é duplicada aqui. Antes de servir
        o arquivo, ``RelatorioRedacao.verificacao`` — o leitor independente
        que reabre o resultado do zero e não confia no que a redação afirma —
        precisa ter aprovado. Reprovado vira 500 com o vazamento: um
        documento com dado pessoal ainda detectável não pode ser servido como
        se estivesse pronto, mesmo que o arquivo exista em disco. O job
        continua vivo nesse caso, para permitir nova tentativa ou inspeção.

        Só pode ser chamado uma vez por job: depois de servir o download com
        sucesso, o job inteiro é destruído (original, redigido, estado,
        resultado) — consistente com a política de não-retenção. Uma segunda
        chamada encontra 404, como qualquer job que já não existe mais.

        Fase 20: a redação e a verificação rodam num processo filho
        (``redator.api.exportacao``), com tempo limite e no máximo
        ``maximo_exportacoes`` ao mesmo tempo, sobre a extração que o job
        gravou. Uma segunda exportação do mesmo job enquanto a primeira não
        terminou (outra aba) é 409. Passou do tempo limite: 504; a fila não
        andou a tempo: 503; o filho falhou: 500 com mensagem fixa. Nos três
        casos o job continua vivo, para outra tentativa.
        """
        armazenamento: Armazenamento = request.app.state.armazenamento
        configuracao_: Config = request.app.state.config
        exportador_: Exportador = request.app.state.exportador
        estado = _obter_renovando(armazenamento, configuracao_, job_id)
        if estado is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="job nao encontrado"
            )
        if estado.status is not JobStatus.PRONTO or estado.paginas is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"job ainda nao esta pronto (status={estado.status.value})",
            )
        if not armazenamento.reservar(job_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "este documento ja esta sendo exportado (outra aba ou outro"
                    " clique); aguarde o download"
                ),
            )
        try:
            caminho_saida = _exportar_reservado(
                armazenamento, exportador_, job_id, estado.paginas, corpo
            )
        except BaseException:
            armazenamento.liberar(job_id)
            raise
        # A reserva sai junto com o job, depois do download.
        return FileResponse(
            caminho_saida,
            media_type="application/pdf",
            background=BackgroundTask(_destruir_apos_exportar, armazenamento, job_id),
        )

    aplicacao.include_router(api)

    front = configuracao.diretorio_front
    if front is not None and (front / "index.html").is_file():
        aplicacao.mount("/", _Interface(directory=front, html=True), name="interface")
    elif front is not None:
        _log.warning(
            "interface nao encontrada em %s (rode npm run build em frontend/);"
            " servindo so a API",
            front,
        )

    return aplicacao


@contextmanager
def _falha_vira_resposta() -> Iterator[None]:
    """Cada desfecho da exportação isolada que não é um relatório, em HTTP."""
    try:
        yield
    except FilaDeExportacaoCheia:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "o servidor esta ocupado com outra exportacao; tente de novo em"
                " alguns minutos"
            ),
        ) from None
    except TempoLimiteDaExportacao as erro:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=(
                f"{erro}. O documento NAO foi exportado; tente de novo ou divida"
                " o PDF em partes menores"
            ),
        ) from None
    except FalhaNaExportacao:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "mensagem": (
                    "a exportacao falhou antes de terminar; o documento NAO foi"
                    " exportado. Tente de novo"
                ),
                "vazamentos": [],
            },
        ) from None


def _exportar_reservado(
    armazenamento: Armazenamento,
    exportador: Exportador,
    job_id: str,
    paginas: list[PaginaResponse],
    corpo: ExportarRequest,
) -> Path:
    """Valida o pedido, exporta e devolve o caminho do PDF aprovado.

    Roda com o job já reservado (A28). Tudo que é validação (decisões,
    tipos, anotações) acontece aqui, no servidor, antes de o processo da
    exportação nascer. Levanta ``HTTPException`` para cada desfecho que não
    é um PDF aprovado.
    """
    caminho_original = armazenamento.caminho_pdf(job_id)
    with _falha_vira_resposta():
        conhecidas = _entidades_conhecidas(armazenamento, exportador, job_id, paginas)
    paginas_validas = {p.numero for p in paginas}

    entidades_por_pagina, manuais_por_pagina, trocas = _montar_redacao(
        corpo.decisoes, conhecidas, paginas_validas, _qrcodes_conhecidos(paginas)
    )
    if trocas:
        # Só os pares de tipo e a contagem: nem valor, nem id de entidade,
        # e o job_id já encurtado aqui, sem depender do filtro do log.
        _log.info(
            "exportacao do job %s: tipo(s) corrigido(s) pelo revisor: %s",
            job_id[:8],
            ", ".join(
                f"{origem}->{destino} x{quantas}"
                for (origem, destino), quantas in sorted(trocas.items())
            ),
        )

    removidas = _anotacoes_a_remover(caminho_original, corpo.anotacoes_removidas)

    # As caixas manuais chegam no espaço da tela. A redação recebe a versão
    # convertida; a verificação recebe as da tela, como vieram, e faz a
    # conversão por conta própria — um erro aqui não se esconde lá.
    pedido = PedidoDeExportacao(
        entidades_por_pagina=entidades_por_pagina,
        manuais_sem_rotacao=_manuais_sem_rotacao(caminho_original, manuais_por_pagina),
        manuais_na_tela=manuais_por_pagina,
        anotacoes_a_remover=removidas,
    )
    inicio = time.perf_counter()
    with _falha_vira_resposta():
        relatorio = exportador.exportar(job_id, pedido, len(paginas))
    duracao = time.perf_counter() - inicio

    if not relatorio.verificacao.aprovado:
        vazamentos = relatorio.verificacao.vazamentos
        _log.error(
            "exportacao do job %s REPROVADA pela verificacao: %d vazamento(s),"
            " origens=%s",
            job_id,
            len(vazamentos),
            sorted({v.origem for v in vazamentos}),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "mensagem": (
                    "a verificacao pos-redacao reprovou este documento — "
                    "ele NAO deve ser considerado seguro para publicacao"
                ),
                "vazamentos": _vazamentos_para_tela(caminho_original, vazamentos),
            },
        )

    _log.info(
        "exportacao do job %s aprovada em %.1f s: %d tarjada(s), %d manual(is);"
        " anotacoes: %d removida(s), %d sem texto, %d pelo revisor;"
        " %d miniatura(s); marcadores removidos: %s",
        job_id,
        duracao,
        relatorio.total_entidades_tarjadas,
        relatorio.total_redacoes_manuais,
        relatorio.anotacoes_removidas,
        relatorio.anotacoes_esvaziadas,
        relatorio.anotacoes_removidas_pelo_revisor,
        relatorio.miniaturas_removidas,
        relatorio.marcadores_removidos,
    )
    return armazenamento.caminho_redigido(job_id)


def _anotacoes_a_remover(
    caminho_original: Path, pedidas: list[AnotacaoRemovida]
) -> dict[int, set[int]]:
    """As remoções pedidas pelo revisor, conferidas contra o original.

    Só vale o que ``anotacoes_visuais`` lista: qualquer outra coisa é 400,
    antes de tocar no documento. Não há remoção "aproximada".
    """
    if not pedidas:
        return {}
    existentes = {(a.pagina, a.indice) for a in anotacoes_visuais(caminho_original)}
    desconhecidas = sorted({(p.pagina, p.indice) for p in pedidas} - existentes)
    if desconhecidas:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "anotacao(oes) a remover que nao existem no original: "
                + ", ".join(f"pagina {p} indice {i}" for p, i in desconhecidas)
            ),
        )
    por_pagina: dict[int, set[int]] = {}
    for pedida in pedidas:
        por_pagina.setdefault(pedida.pagina, set()).add(pedida.indice)
    return por_pagina


def _tamanho_do_arquivo(arquivo: UploadFile) -> int:
    """Tamanho pelo próprio arquivo temporário, sem lê-lo."""
    arquivo.file.seek(0, 2)
    tamanho = arquivo.file.tell()
    arquivo.file.seek(0)
    return tamanho
