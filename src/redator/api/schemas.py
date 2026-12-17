"""Modelos de request/response da API.

São um espelho de ``redator.entities.Entity`` e de ``redator.pdf``, não um
modelo novo: os campos têm os mesmos nomes e o mesmo significado que lá. As
duas únicas coisas que nascem aqui são o ``id`` de entidade — que a interface
precisa para referenciar uma tarja e que ``Entity`` não tem — e as bboxes,
que em ``Entity`` não existem porque lá o offset é de texto, não de página.

``texto_original`` carrega o VALOR REAL do dado pessoal. É deliberado: a
revisão mostra o dado por baixo da tarja no hover, e sem ele não há revisão.
É também a razão de todo o resto da API ser fechada por default — veja
``redator.api.config``.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field

__all__ = [
    "TIPO_QR_CODE",
    "AcaoDecisao",
    "AnotacaoRemovida",
    "AnotacaoResponse",
    "DecisaoEntidade",
    "EntidadeResponse",
    "ExportarRequest",
    "JobResponse",
    "JobStatus",
    "PaginaResponse",
    "TipoAlternativo",
]

#: ``(x0, y0, x1, y1)`` em pontos da página, o mesmo espaço de
#: ``redator.pdf.bboxes_for_span`` — inclusive para páginas vindas de OCR,
#: que ``extract_pdf_scanned`` já converte de pixels para pontos.
BBox = tuple[float, float, float, float]

#: O ``type`` de uma :class:`EntidadeResponse` que é um QR code
#: (``redator.pdf.qr``). Não é um ``EntityType``: não tem texto nem span, só
#: área. Na exportação vira uma tarja de área, como a manual, mas com a
#: caixa que o SERVIDOR achou e gravou, nunca a que o cliente manda.
TIPO_QR_CODE = "QR_CODE"


class AcaoDecisao(str, Enum):
    """A decisão final do revisor para uma entidade. Espelha ``perfil.AcaoRedacao``."""

    TARJAR = "TARJAR"
    PUBLICAR = "PUBLICAR"


class TipoAlternativo(BaseModel):
    """Um tipo para o qual o revisor pode trocar a entidade, e a tarja dele.

    ``bboxes`` sai da mesma ``bboxes_for_entity`` da exportação, com o tipo
    trocado: é o que a prévia mostra se o revisor escolher este tipo.
    ``bbox_campo`` é o mesmo de :class:`EntidadeResponse` — a troca de tipo
    não muda o span.
    """

    type: str
    bboxes: list[BBox]
    bbox_campo: list[BBox] = Field(default_factory=list)


class EntidadeResponse(BaseModel):
    """Uma entidade detectada, com onde tarjar e o que está por baixo.

    ``tipos_alternativos`` lista as trocas de tipo permitidas
    (``redator.troca``). Tem padrão vazio para que um ``resultado.json``
    gravado antes do campo continue válido.

    ``acao_sugerida`` é o que o perfil (``redator.perfil.decidir_acao``)
    faria com a entidade: a interface parte dela — um CNPJ nasce "não
    tarjar". É só sugestão: quem decide é a ``DecisaoEntidade`` da
    exportação, como antes. O padrão ``TARJAR`` é o comportamento de antes do
    campo, para ``resultado.json`` antigo.

    ``bboxes`` é a geometria de REDAÇÃO (``bboxes_for_entity``, a mesma da
    exportação). ``bbox_campo`` é o span inteiro (``bboxes_for_span``), uma
    caixa por linha, e só serve à interface: é a área de clique de um CPF de
    tarja parcial, cujas ``bboxes`` são só os 5 dígitos das pontas. Para os
    demais casos os dois coincidem. O servidor nunca tarja por
    ``bbox_campo`` (Fase 15). Padrão vazio para ``resultado.json`` antigo.
    """

    id: str
    type: str
    confidence: float
    context: str | None
    requires_review: bool
    validated: bool
    bboxes: list[BBox]
    bbox_campo: list[BBox] = Field(default_factory=list)
    texto_original: str
    pagina: int
    tipos_alternativos: list[TipoAlternativo] = Field(default_factory=list)
    acao_sugerida: AcaoDecisao = AcaoDecisao.TARJAR


class PaginaResponse(BaseModel):
    """Uma página e o que foi achado nela.

    ``largura``/``altura`` vêm do retângulo da página no PDF, em pontos: sem
    elas a interface não tem como escalar as bboxes para a imagem que mostra.
    """

    numero: int
    largura: float
    altura: float
    entidades: list[EntidadeResponse]


class JobStatus(str, Enum):
    """Ciclo de vida de um job. ``ERRO`` é terminal, como ``PRONTO``."""

    RECEBIDO = "recebido"
    PROCESSANDO = "processando"
    PRONTO = "pronto"
    ERRO = "erro"


class JobResponse(BaseModel):
    """O estado de um job, e o resultado quando houver.

    ``paginas`` só vem preenchido em ``PRONTO``; nos demais estados é ``None``,
    que é diferente de lista vazia (documento processado sem nenhuma entidade).
    """

    id: str
    status: JobStatus
    progresso: float | None = Field(default=None, ge=0.0, le=1.0)
    erro: str | None = None
    paginas: list[PaginaResponse] | None = None
    expira_em: datetime
    #: O teto de ``expira_em`` (Fase 20): cada acesso a um job PRONTO
    #: renova o prazo, mas nunca além deste momento, fixado no upload.
    #: ``None`` num estado gravado antes da Fase 20: sem renovação.
    expira_no_maximo_em: datetime | None = None


class DecisaoEntidade(BaseModel):
    """A decisão do revisor sobre uma tarja, para ``POST .../exportar``.

    ``entidade_id`` é o mesmo ``EntidadeResponse.id`` do resultado original —
    exceto para uma tarja MANUAL, criada só na interface, sem detector nem
    ``id`` gerado pelo servidor por trás.

    ``bboxes`` só é usado (e é obrigatório) quando ``entidade_id`` não
    corresponde a nenhuma entidade do resultado original: é a única forma de
    o servidor saber onde está uma área que ele nunca viu, porque nasceu de
    um retângulo desenhado na tela. Para uma entidade que já veio do
    resultado, ``bboxes`` é ignorado — o servidor já sabe onde ela está.

    ``tipo`` é a correção de tipo feita pelo revisor (o nome de um
    ``EntityType``, como em ``EntidadeResponse.type``). Ausente, ou igual ao
    tipo detectado, não troca nada — é o que uma interface anterior a este
    campo manda. Só vale para entidade do resultado original e com
    ``TARJAR``, e só para um tipo de ``tipos_alternativos``; o servidor
    recalcula essa lista em vez de confiar nela.
    """

    entidade_id: str
    pagina: int
    acao: AcaoDecisao
    bboxes: list[BBox] | None = None
    tipo: str | None = None


class AnotacaoResponse(BaseModel):
    """Uma anotação que desenha na página (carimbo, destaque, tinta...).

    Espelho de ``redator.redacao.AnotacaoVisual`` (Fase 19). ``caixa`` está
    no espaço da página EXIBIDA, o mesmo das tarjas manuais desenhadas na
    tela: a interface compara as duas direto. ``indice`` é como o revisor
    pede a remoção, em ``ExportarRequest.anotacoes_removidas``.
    """

    pagina: int
    indice: int
    subtipo: str
    caixa: BBox


class AnotacaoRemovida(BaseModel):
    """Uma anotação que o revisor mandou remover na exportação (Fase 19)."""

    pagina: int
    indice: int


class ExportarRequest(BaseModel):
    """O corpo de ``POST /documentos/{job_id}/exportar``.

    Uma decisão por entidade do resultado original — sem exceção, sem
    default por omissão: ver o docstring do endpoint para o porquê.

    ``anotacoes_removidas`` (Fase 19) é a escolha EXPLÍCITA do revisor de
    tirar uma anotação visual, tipicamente um carimbo por cima de uma tarja
    manual. Vazio por padrão: sem pedido, nenhuma anotação visual sai.
    """

    decisoes: list[DecisaoEntidade]
    anotacoes_removidas: list[AnotacaoRemovida] = Field(default_factory=list)
