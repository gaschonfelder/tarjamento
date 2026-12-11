"""Verificação pós-redação: reabre o resultado do zero e procura o que sobrou.

É o teste de regressão permanente da Fase 4. ``redigir_pdf`` afirma o que
fez (``RelatorioRedacao``); este módulo não acredita. Ele abre o arquivo de
saída como qualquer leitor abriria, reconstrói a verdade por conta própria e
compara com o que DEVERIA ter sumido.

**Independência do módulo de redação é o ponto, não um detalhe.** Nada aqui
importa de ``redator.redacao`` — só os tipos compartilhados (``Entity``,
``EntidadeComAcao``, ``AcaoRedacao``). Se a verificação reaproveitasse uma
função interna da redação, um bug nessa função mascararia exatamente o bug
que a verificação existe para pegar. Por isso também as técnicas de detecção
aqui são deliberadamente DIFERENTES das de remoção lá, e mais amplas:

- **JavaScript.** ``redacao`` procura objetos cujo ``/S`` é ``/JavaScript``
  no nível do xref. Uma ação inline — aninhada dentro de outro dicionário,
  como o ``/AA`` de uma página — não é xref próprio e escapa dessa varredura
  (verificado: sobrevive a ``redigir_pdf`` com o conteúdo intacto). Aqui se
  lê o fonte de todo objeto e procura ``/JS`` com conteúdo não vazio, onde
  quer que esteja.
- **Anexos.** ``redacao`` remove os anexos do name tree
  (``embfile_names``). Uma anotação ``FileAttachment`` na página é outro
  mecanismo, que ``embfile_count()`` nem conta (verificado: sobrevive, e o
  contador dá zero). Aqui se checam os dois.
- **Metadados.** Além do ``/Info`` do trailer (o que ``doc.metadata`` lê),
  confere-se um ``/Info`` dentro do CATÁLOGO — lugar fora do padrão, mas em
  que o próprio MuPDF grava ``/Producer`` em todo documento que cria, e que
  ``doc.metadata`` não enxerga. ``/Producer`` sozinho ali é tolerado: é a
  assinatura da biblioteca, presente em toda fixture gerada pelo PyMuPDF, não
  dado do documento de entrada. Qualquer outra chave ali é vazamento.

- **Anotações, miniaturas e marcadores (Fase 18).** ``redacao`` percorre o
  ``/Annots`` de cada página. Aqui se varre TODO objeto do arquivo: uma
  anotação que sobrevivesse por outra referência (árvore de estrutura,
  ``/Popup`` de uma mantida) apareceria mesmo fora de qualquer ``/Annots``.
  O mesmo para ``/Thumb`` e para item de marcador solto.
- **Tarjas manuais (Fase 18).** Recebe as caixas como foram desenhadas na
  tela e faz a conversão para o espaço sem rotação por conta própria, com
  ``Rect * derotation_matrix`` do PyMuPDF — não a função que a API usa.

**Os canais são independentes**: texto (re-detecção, restos de CPF, meio de
tarja inteira), metadados, AcroForm, anexos, JavaScript, camadas, anotações,
miniaturas, marcadores e tarjas manuais. Um vazamento num canal não
interrompe os outros: o relatório lista tudo que sobrou, para quem investiga
ver o quadro inteiro de uma vez.

**CPF tarjado parcialmente (Fase 9).** A política deixa visíveis os 6
dígitos do meio de um CPF (``***.982.247-**``). O que sobra não fecha CPF
nenhum, então a re-detecção sozinha nunca acusaria um dígito das pontas que
tivesse escapado da tarja. Por isso há uma conferência própria
(:func:`_restos_de_cpf`): ela procura o trecho do meio no texto do resultado
e reprova se houver um dígito colado antes dele ou depois do hífen. A regra
de quais dígitos ficam visíveis é escrita aqui de novo, sem importar
``redator.masking``.

**Tipo corrigido pelo revisor (Fase 12).** O tipo esperado pode não ser o
que a re-detecção encontra: um CPF trocado para PIS continua sendo achado
como CPF se vazar. Por isso a correspondência é só pelo texto normalizado,
sem o tipo. E como o meio de 11 dígitos só é legítimo para CPF cujo DV
fecha, um esperado TARJAR de 11 dígitos de outro tipo, ou um CPF de DV
inválido (Fase 13), que saem com tarja inteira, reprova se o meio dele
sobrar (:func:`_meios_de_tarja_inteira`).

**Limites conhecidos do canal de texto.** Fora o meio de 11 dígitos, só se
detecta o que um detector reconhece: uma redação que cortasse METADE de um
RG deixaria um fragmento que nenhum detector casa, e ele não seria acusado.
E só contam como vazamento as entidades cujo texto normalizado é o de uma
esperada TARJAR: uma entidade de tipo tarjável que aparecesse na saída sem
ter existido na entrada não é acusada aqui.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import pymupdf

from .detectors import Detector
from .entities import Entity, EntityType
from .ocr import extrair_documento
from .pdf import (
    DocumentExtraction,
    PageExtraction,
    bboxes_for_span,
    process_pdf,
)
from .perfil import AcaoRedacao, EntidadeComAcao
from .validators import is_valid_cpf

__all__ = ["RelatorioVerificacao", "VazamentoDetectado", "verificar_redacao"]

ORIGEM_TEXTO = "texto"
ORIGEM_METADADOS = "metadados"
ORIGEM_ACROFORM = "acroform"
ORIGEM_ANEXO = "anexo"
ORIGEM_JAVASCRIPT = "javascript"
ORIGEM_OPTIONAL_CONTENT = "optional_content"
ORIGEM_ANOTACAO = "anotacao"
ORIGEM_MINIATURA = "miniatura"
ORIGEM_MARCADOR = "marcador"
ORIGEM_TARJA_MANUAL = "tarja_manual"

#: ``(x0, y0, x1, y1)`` em pontos. Definido aqui, sem importar o ``BBox`` da
#: redação.
_Caixa = tuple[float, float, float, float]

#: Todo subtipo de anotação do padrão PDF. Um objeto com um destes e
#: ``/Rect`` é uma anotação, esteja ou não num ``/Annots``.
_SUBTIPOS_DE_ANOTACAO = frozenset(
    {
        "/Text",
        "/Link",
        "/FreeText",
        "/Line",
        "/Square",
        "/Circle",
        "/Polygon",
        "/PolyLine",
        "/Highlight",
        "/Underline",
        "/Squiggly",
        "/StrikeOut",
        "/Stamp",
        "/Caret",
        "/Ink",
        "/Popup",
        "/FileAttachment",
        "/Sound",
        "/Movie",
        "/Widget",
        "/Screen",
        "/PrinterMark",
        "/TrapNet",
        "/Watermark",
        "/3D",
        "/Redact",
        "/Projection",
        "/RichMedia",
    }
)
#: Fora deste canal: o link não é tratado (relatado na Fase 18) e o widget é
#: do canal de AcroForm.
_ANOTACOES_DE_OUTRO_CANAL = frozenset({"/Link", "/Widget"})
#: As que podem ficar, sem texto: as que desenham, e ``FreeText``. Escrito
#: aqui de novo, sem importar a lista da redação.
_ANOTACOES_QUE_DESENHAM = frozenset(
    {
        "/Highlight",
        "/Underline",
        "/StrikeOut",
        "/Squiggly",
        "/Ink",
        "/Stamp",
        "/Square",
        "/Circle",
        "/Line",
        "/Polygon",
        "/PolyLine",
        "/Caret",
        "/Watermark",
        "/FreeText",
    }
)
#: O texto de uma ``FreeText`` é o que ela desenha: passa pelo canal de texto.
_CHAVES_COM_TEXTO = ("Contents", "RC", "T", "Subj")
_CHAVES_COM_TEXTO_FREETEXT = ("T", "Subj")
#: ``/F`` com Hidden (2) ou NoView (32): existe, mas ninguém vê.
_FLAGS_OCULTA = 2 | 32

#: Cinza máximo aceito dentro de uma tarja manual renderizada (0 é preto).
_LIMIAR_PRETO = 16
#: Quanto a área renderizada encolhe de cada lado, em pontos: a borda da
#: caixa cai no meio de um pixel e sai cinza pelo antisserrilhado.
_MARGEM_RENDER = 1.0

#: Chaves de ``Document.metadata`` que não são campos do ``/Info``: derivadas
#: da versão e da criptografia do arquivo, sempre preenchidas. Mantida aqui
#: por conta própria, sem importar a constante equivalente de ``redacao``.
_CHAVES_DERIVADAS = frozenset({"format", "encryption"})

#: ``/JS`` seguido de string literal não vazia, string hex não vazia, ou
#: referência a objeto (stream com o código). ``/JS()`` e ``/JS<>`` — o que a
#: redação deixa ao neutralizar — não casam.
_JS_LITERAL = re.compile(r"/JS\s*\((?!\))")
_JS_HEX = re.compile(r"/JS\s*<(?!>)")
_JS_REFERENCIA = re.compile(r"/JS\s+(\d+)\s+\d+\s+R")

#: O que o MuPDF grava sozinho no ``/Info`` do catálogo de todo PDF que cria.
_CHAVE_TOLERADA_INFO_CATALOGO = "Producer"

#: Os dígitos de um CPF que a política deixa visíveis: do 4º ao 9º (índices
#: 3 a 8 dos 11). Escrito aqui por conta própria, sem importar
#: ``redator.masking``: a verificação confere a regra, não a reaproveita.
_CPF_PRIMEIRO_VISIVEL = 3
_CPF_ULTIMO_VISIVEL = 8

#: Até onde, a partir do trecho do meio, um dígito vizinho na mesma linha
#: ainda pode ser um dos que deviam ter sumido. Medido do centro da ponta do
#: trecho (o hífen, ou o primeiro ponto) ao centro do vizinho, em "passos de
#: dígito" (a distância entre centros de dois dígitos do próprio meio). A
#: redação não reflui o texto: um dígito que escapou fica onde estava.
#:
#: O alcance é o número de caracteres que o CPF ESPERADO tinha daquele lado
#: do meio, mais esta folga. No formato canônico: 2 depois do hífen (2,5
#: passos; o 1º DV fica a ~0,8 e o 2º a ~1,8; o próximo valor da linha,
#: depois de um espaço, a ~3,3 ou mais) e 3 antes do primeiro ponto (3,5
#: passos; o 1º dígito a ~2,8; o valor anterior a ~4,3 ou mais). Um CPF
#: escrito com espaço no meio (``5 2 9.982.247-25``) ganha alcance maior,
#: na mesma medida: espaço é mais estreito que dígito, então sobra folga.
_CPF_FOLGA_DE_ALCANCE = 0.5

#: Fração da altura do caractere que o vizinho pode estar fora do eixo do
#: trecho do meio e ainda contar como "na mesma linha".
_CPF_DESVIO_DA_LINHA = 0.5

#: O que pode separar um dígito que escapou do trecho do meio na mesma linha
#: (o extrator insere espaço sintético onde há vão). Quebra de linha não entra:
#: um número no começo da linha seguinte não é resto do CPF.
_ESPACOS_NA_LINHA = " \t"


@dataclass(frozen=True, slots=True)
class VazamentoDetectado:
    """Uma coisa que sobreviveu à redação e não deveria.

    ``entity`` só existe para ``origem == "texto"``, e ``pagina`` para texto,
    tarja manual e miniatura: metadado, AcroForm, anexo, JavaScript, camada,
    anotação e marcador são acusados pelo objeto, não por uma página nem por
    uma entidade detectada — ``None`` nesses casos, em vez de uma ``Entity``
    inventada que fingiria uma detecção que não houve. No canal de
    texto, ``entity`` é a re-detectada no resultado — ou, para um dígito de
    CPF que escapou da tarja parcial (que nenhum detector reconhece), o CPF
    esperado a que ele pertence. ``detalhe`` diz, em texto, o que foi achado
    e onde, sem o valor.

    ``caixas`` diz ONDE, para a tela apontar o lugar ao revisor: as caixas
    do trecho achado, no espaço sem rotação da página do resultado (o de
    ``get_text`` e da redação). Vazio quando não há lugar na página
    (metadado, anexo, marcador) ou a extração não deu geometria.
    """

    pagina: int | None
    entity: Entity | None
    origem: str
    detalhe: str
    caixas: tuple[_Caixa, ...] = ()


@dataclass(frozen=True, slots=True)
class RelatorioVerificacao:
    aprovado: bool
    vazamentos: list[VazamentoDetectado]
    paginas_verificadas: int


def _chave_texto(texto: str) -> str:
    """O texto sem separador nem caixa.

    "Igual ou muito próximo": a redação pode deslocar posição e o extrator
    pode reagrupar espaço e pontuação, mas o dado em si — os dígitos de um
    CPF, as letras de um e-mail — é o mesmo. A posição não entra na chave, e
    o tipo também não: o revisor pode ter corrigido o tipo esperado, e a
    re-detecção acharia o valor vazado com o tipo que o detector dá
    (Fase 12). Sem o tipo, a chave acusa tudo o que a chave com tipo
    acusaria, e mais.
    """
    return re.sub(r"\W", "", texto).casefold()


def _verificar_texto(
    caminho: Path,
    detectores: list[Detector],
    esperadas: dict[int, list[EntidadeComAcao]],
    paralelo: int = 1,
) -> list[VazamentoDetectado]:
    """Re-detecta do zero e acusa o que casar com uma entidade esperada TARJAR.

    A correspondência não exige a mesma página: o mesmo dado pessoal que
    devia ter saído, encontrado em qualquer página do resultado, é vazamento
    — e é reportado na página em que foi ENCONTRADO. PUBLICAR nunca entra no
    conjunto de busca, então re-encontrar um CNPJ publicado não acusa nada.

    ``CPF_MASCARADO`` também nunca entra, mesmo com ``acao == TARJAR``:
    ``redator.redacao`` garante, por contrato, que nunca desenha nada sobre
    ele (ver docstring daquele módulo) — cobrar a ausência de algo que a
    redação nunca promete remover reprovaria todo documento com um CPF já
    mascarado, mesmo funcionando exatamente como projetado. Um CPF comum
    (tipo ``CPF``) continua exigido normalmente: o valor completo
    re-detectado é vazamento, e os dígitos das pontas são conferidos à parte
    por :func:`_restos_de_cpf`, já que a tarja parcial deixa o meio visível.
    """
    proibidas = {
        _chave_texto(item.entity.text)
        for itens in esperadas.values()
        for item in itens
        if item.acao is AcaoRedacao.TARJAR
        and item.entity.type is not EntityType.CPF_MASCARADO
    }
    if not proibidas:
        return []  # sem TARJAR não há CPF esperado, nem resto a conferir
    # Relê também o que está dentro de imagem: só com o texto nativo, um anexo
    # digitalizado passaria na verificação com o dado visível.
    documento = extrair_documento(caminho, paralelo=paralelo)
    vazamentos: list[VazamentoDetectado] = []
    # Trechos já acusados por re-detecção, por página: o resto de CPF não
    # acusa de novo o mesmo valor que já voltou inteiro.
    acusados: dict[int, list[tuple[int, int]]] = {}
    detectadas = process_pdf(caminho, detectores, extrator=lambda _: documento)
    paginas = {pagina.page: pagina for pagina in documento.pages}
    for numero, entidades in sorted(detectadas.items()):
        for entidade in entidades:
            if _chave_texto(entidade.text) in proibidas:
                acusados.setdefault(numero, []).append((entidade.start, entidade.end))
                vazamentos.append(
                    VazamentoDetectado(
                        pagina=numero,
                        entity=entidade,
                        origem=ORIGEM_TEXTO,
                        detalhe=(
                            f"{entidade.type.name} marcado TARJAR ainda legivel"
                            f" na pagina {numero}"
                        ),
                        caixas=_caixas_do_trecho(
                            paginas.get(numero), entidade.start, entidade.end
                        ),
                    )
                )
    return (
        vazamentos
        + _restos_de_cpf(documento, esperadas, acusados)
        + _meios_de_tarja_inteira(documento, esperadas, acusados)
    )


def _meio_visivel(cpf: str) -> str | None:
    """O trecho de ``cpf`` que a tarja parcial deixa no texto.

    Do 4º ao 9º dígito, com a pontuação em volta: ``529.982.247-25`` vira
    ``.982.247-``, e ``52998224725`` vira ``982247``. ``None`` se ``cpf`` não
    tiver 11 dígitos.
    """
    posicoes = [indice for indice, char in enumerate(cpf) if char.isdigit()]
    if len(posicoes) != 11:
        return None
    inicio = posicoes[_CPF_PRIMEIRO_VISIVEL - 1] + 1
    fim = posicoes[_CPF_ULTIMO_VISIVEL + 1]
    return cpf[inicio:fim]


def _restos_de_cpf(
    documento: DocumentExtraction,
    esperadas: dict[int, list[EntidadeComAcao]],
    acusados: dict[int, list[tuple[int, int]]],
) -> list[VazamentoDetectado]:
    """Acusa dígito das pontas de um CPF que escapou da tarja parcial.

    Para cada CPF esperado TARJAR, procura o trecho do meio
    (:func:`_meio_visivel`) em todas as páginas do resultado. Um dígito colado
    a ele — antes do trecho ou depois do hífen, na mesma linha, com espaço no
    meio ou não — é um dos 5 que deviam ter sumido. O trecho do meio ausente
    é aceito: o CPF foi tarjado inteiro, como no caminho OCR.

    Um trecho dentro de um valor que a re-detecção já acusou
    (``acusados``, offsets da mesma extração) não é acusado de novo: o CPF
    que voltou inteiro já está no relatório.

    "Colado" é medido na página, não no texto (Fase 19, achado A01 da
    auditoria): o dígito vizinho só conta se estiver na mesma linha e dentro
    da área que os dígitos ocultos ocupavam (:func:`_vizinho_no_lugar_do_oculto`).
    Antes, bastava o próximo caractere não branco da linha ser dígito, e a
    coluna seguinte de uma tabela (matrícula, valor) ou um "7 dias" reprovava
    o documento inteiro.

    Erra para o lado seguro: sem geometria utilizável (caixas degeneradas),
    o dígito vizinho na mesma linha do texto continua reprovando, como antes.
    """
    vazamentos: list[VazamentoDetectado] = []
    vistos: set[tuple[int, int]] = set()
    for itens in esperadas.values():
        for item in itens:
            if item.acao is not AcaoRedacao.TARJAR:
                continue
            if item.entity.type is not EntityType.CPF:
                continue
            meio = _meio_visivel(item.entity.text)
            if not meio:
                continue
            # Quantos caracteres o CPF esperado tinha antes e depois do meio:
            # é a extensão, em passos, da área que a tarja cobriu.
            antes_do_meio = item.entity.text.find(meio)
            alcance_antes = antes_do_meio + _CPF_FOLGA_DE_ALCANCE
            alcance_depois = (
                len(item.entity.text)
                - antes_do_meio
                - len(meio)
                + _CPF_FOLGA_DE_ALCANCE
            )
            for pagina in documento.pages:
                texto = pagina.text
                inicio = texto.find(meio)
                while inicio != -1:
                    fim = inicio + len(meio)
                    i_antes = len(texto[:inicio].rstrip(_ESPACOS_NA_LINHA)) - 1
                    i_depois = len(texto) - len(texto[fim:].lstrip(_ESPACOS_NA_LINHA))
                    vazou_antes = (
                        i_antes >= 0
                        and texto[i_antes].isdigit()
                        and _vizinho_no_lugar_do_oculto(
                            pagina, inicio, fim, i_antes, alcance_antes
                        )
                    )
                    vazou_depois = (
                        i_depois < len(texto)
                        and texto[i_depois].isdigit()
                        and _vizinho_no_lugar_do_oculto(
                            pagina, inicio, fim, i_depois, alcance_depois
                        )
                    )
                    vazou = vazou_antes or vazou_depois
                    ja_acusado = any(
                        a <= inicio and fim <= b
                        for a, b in acusados.get(pagina.page, [])
                    )
                    if vazou and not ja_acusado and (pagina.page, inicio) not in vistos:
                        vistos.add((pagina.page, inicio))
                        vazamentos.append(
                            VazamentoDetectado(
                                pagina=pagina.page,
                                entity=item.entity,
                                origem=ORIGEM_TEXTO,
                                detalhe=(
                                    "CPF com digito que devia estar oculto ainda"
                                    f" legivel na pagina {pagina.page}"
                                ),
                                caixas=_caixas_do_trecho(
                                    pagina,
                                    i_antes if vazou_antes else inicio,
                                    i_depois + 1 if vazou_depois else fim,
                                ),
                            )
                        )
                    inicio = texto.find(meio, inicio + 1)
    return vazamentos


def _centro(caixa: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((caixa[0] + caixa[2]) / 2, (caixa[1] + caixa[3]) / 2)


def _vizinho_no_lugar_do_oculto(
    pagina: PageExtraction, inicio: int, fim: int, vizinho: int, alcance: float
) -> bool:
    """Se o caractere ``vizinho`` está onde um dígito oculto do CPF estaria.

    ``[inicio, fim)`` é o trecho do meio no texto da página. O eixo da linha
    vem dos próprios dígitos do meio (do centro do primeiro ao do último), o
    que vale também para texto girado. O "passo" é a distância média, nesse
    eixo, entre centros de dígitos vizinhos do meio. O vizinho conta se o
    centro dele estiver a menos de ``alcance`` passos da ponta do trecho, do
    lado de fora, e a menos de meia altura do eixo.

    Sem geometria utilizável (menos de dois dígitos com caixa, passo nulo),
    devolve ``True``: o dígito vizinho na mesma linha do texto reprova, como
    antes da Fase 19.
    """
    caixas = pagina.char_boxes
    digitos = [i for i in range(inicio, fim) if pagina.text[i].isdigit()]
    if len(digitos) < 2:
        return True
    primeiro = _centro(caixas[digitos[0]].bbox)
    ultimo = _centro(caixas[digitos[-1]].bbox)
    dx, dy = ultimo[0] - primeiro[0], ultimo[1] - primeiro[1]
    comprimento = (dx * dx + dy * dy) ** 0.5
    if comprimento <= 0:
        return True
    ux, uy = dx / comprimento, dy / comprimento

    def ao_longo(ponto: tuple[float, float]) -> float:
        return ponto[0] * ux + ponto[1] * uy

    def fora_do_eixo(ponto: tuple[float, float]) -> float:
        return abs((ponto[0] - primeiro[0]) * uy - (ponto[1] - primeiro[1]) * ux)

    passos = [
        ao_longo(_centro(caixas[b].bbox)) - ao_longo(_centro(caixas[a].bbox))
        for a, b in pairwise(digitos)
        if b == a + 1
    ]
    if not passos or sum(passos) <= 0:
        return True
    passo = sum(passos) / len(passos)

    caixa_vizinho = caixas[vizinho].bbox
    centro_vizinho = _centro(caixa_vizinho)
    if vizinho >= fim:
        ponta = _centro(caixas[fim - 1].bbox)
        distancia = ao_longo(centro_vizinho) - ao_longo(ponta)
    else:
        ponta = _centro(caixas[inicio].bbox)
        distancia = ao_longo(ponta) - ao_longo(centro_vizinho)
    x0, y0, x1, y1 = caixas[digitos[0]].bbox
    # A altura do caractere é a extensão da caixa perpendicular ao eixo: em
    # texto girado de 90°, é a largura da caixa.
    altura = max(abs(y1 - y0) if abs(ux) >= abs(uy) else abs(x1 - x0), 1.0)
    if fora_do_eixo(centro_vizinho) > altura * _CPF_DESVIO_DA_LINHA:
        return False
    return distancia < alcance * passo


def _meios_de_tarja_inteira(
    documento: DocumentExtraction,
    esperadas: dict[int, list[EntidadeComAcao]],
    acusados: dict[int, list[tuple[int, int]]],
) -> list[VazamentoDetectado]:
    """Acusa o meio de um esperado de 11 dígitos que devia sair inteiro.

    Só o CPF cujo DV fecha, escrito sem vírgula, tem tarja parcial. Um
    esperado TARJAR de 11 dígitos de outro tipo — um PIS, ou um CPF que o
    revisor trocou para PIS —, um CPF de DV inválido, detectado só pelo
    rótulo (Fase 13), ou um CPF com vírgula (``111.444.777,35``, Fase 16) sai
    com tarja inteira, e o trecho do meio (:func:`_meio_visivel`) dele no
    resultado só pode ser a geometria do CPF aplicada onde não devia: os 6
    dígitos que nenhum detector reconhece. Qualquer ocorrência reprova, em
    qualquer página; a que está dentro de um valor que a re-detecção já
    acusou não é acusada de novo. O DV é conferido aqui mesmo, com
    ``redator.validators``, sem perguntar à redação.

    Erra para o lado seguro: o mesmo número esperado como CPF em outro lugar
    deixa um meio legítimo que esta conferência não distingue, e reprova.
    """
    vazamentos: list[VazamentoDetectado] = []
    vistos: set[tuple[int, int]] = set()
    for itens in esperadas.values():
        for item in itens:
            if item.acao is not AcaoRedacao.TARJAR:
                continue
            if item.entity.type is EntityType.CPF_MASCARADO:
                continue
            if (
                item.entity.type is EntityType.CPF
                and "," not in item.entity.text
                and is_valid_cpf(re.sub(r"\D", "", item.entity.text))
            ):
                continue
            meio = _meio_visivel(item.entity.text)
            if not meio:
                continue
            for pagina in documento.pages:
                inicio = pagina.text.find(meio)
                while inicio != -1:
                    fim = inicio + len(meio)
                    ja_acusado = any(
                        a <= inicio and fim <= b
                        for a, b in acusados.get(pagina.page, [])
                    )
                    if not ja_acusado and (pagina.page, inicio) not in vistos:
                        vistos.add((pagina.page, inicio))
                        vazamentos.append(
                            VazamentoDetectado(
                                pagina=pagina.page,
                                entity=item.entity,
                                origem=ORIGEM_TEXTO,
                                detalhe=(
                                    f"{item.entity.type.name} com tarja inteira"
                                    " esperada tem digitos ainda legiveis na"
                                    f" pagina {pagina.page}"
                                ),
                                caixas=_caixas_do_trecho(pagina, inicio, fim),
                            )
                        )
                    inicio = pagina.text.find(meio, inicio + 1)
    return vazamentos


def _caixas_do_trecho(
    pagina: PageExtraction | None, inicio: int, fim: int
) -> tuple[_Caixa, ...]:
    """As caixas de ``[inicio, fim)`` na página, para a tela mostrar onde.

    Só informa: nenhuma decisão da verificação depende delas. Uma extração
    sem geometria para o trecho dá vazio, e o vazamento continua acusado
    pela página.
    """
    if pagina is None:
        return ()
    return tuple(bboxes_for_span(pagina, inicio, fim))


def _vazamento_documento(origem: str, detalhe: str) -> VazamentoDetectado:
    return VazamentoDetectado(pagina=None, entity=None, origem=origem, detalhe=detalhe)


def _verificar_metadados(documento: pymupdf.Document) -> list[VazamentoDetectado]:
    vazamentos: list[VazamentoDetectado] = []
    preenchidos = sorted(
        chave
        for chave, valor in documento.metadata.items()
        if chave not in _CHAVES_DERIVADAS and valor
    )
    if preenchidos:
        vazamentos.append(
            _vazamento_documento(
                ORIGEM_METADADOS,
                f"/Info do trailer com campos preenchidos: {preenchidos}",
            )
        )

    extras = [
        chave
        for chave in _chaves_do_dicionario(documento, documento.pdf_catalog(), "Info")
        if chave != _CHAVE_TOLERADA_INFO_CATALOGO
    ]
    if extras:
        vazamentos.append(
            _vazamento_documento(
                ORIGEM_METADADOS, f"/Info dentro do catalogo com campos: {extras}"
            )
        )

    xmp_do_catalogo = documento.xref_xml_metadata()
    if documento.get_xml_metadata():
        vazamentos.append(
            _vazamento_documento(ORIGEM_METADADOS, "XMP referenciado pelo catalogo")
        )
    # A varredura procura XMP SOLTO: o stream que o catálogo referencia já foi
    # acusado acima, e contá-lo de novo duplicaria o mesmo vazamento.
    for xref in range(1, documento.xref_length()):
        if xref == xmp_do_catalogo:
            continue
        if documento.xref_get_key(xref, "Type")[1] != "/Metadata":
            continue
        if documento.xref_is_stream(xref) and documento.xref_stream(xref).strip():
            vazamentos.append(
                _vazamento_documento(
                    ORIGEM_METADADOS, f"stream /Type /Metadata nao vazio no xref {xref}"
                )
            )
    return vazamentos


def _chaves_do_dicionario(
    documento: pymupdf.Document, xref: int, chave: str
) -> list[str]:
    """As chaves de primeiro nível de ``xref[chave]``, inline ou referência.

    Para dicionário inline, o PyMuPDF devolve só o fonte em texto, e tirar
    chaves dali por regex erraria com ``/`` dentro de string ou dicionário
    aninhado. Em vez disso o fonte vira um objeto temporário, de onde
    ``xref_get_keys`` lê as chaves exatas. O documento nunca é salvo por esta
    verificação, então o objeto temporário não chega a disco nenhum.
    """
    tipo, valor = documento.xref_get_key(xref, chave)
    if tipo == "xref":
        return list(documento.xref_get_keys(int(valor.split()[0])))
    if tipo == "dict":
        temporario = documento.get_new_xref()
        documento.update_object(temporario, valor)
        return list(documento.xref_get_keys(temporario))
    return []


def _verificar_acroform(documento: pymupdf.Document) -> list[VazamentoDetectado]:
    vazamentos: list[VazamentoDetectado] = []
    if documento.is_form_pdf:
        vazamentos.append(
            _vazamento_documento(
                ORIGEM_ACROFORM, f"AcroForm com {documento.is_form_pdf} campo(s)"
            )
        )
    for numero in range(documento.page_count):
        widgets = list(documento[numero].widgets())
        if widgets:
            vazamentos.append(
                _vazamento_documento(
                    ORIGEM_ACROFORM, f"{len(widgets)} widget(s) na pagina {numero}"
                )
            )
    return vazamentos


def _verificar_anexos(documento: pymupdf.Document) -> list[VazamentoDetectado]:
    vazamentos: list[VazamentoDetectado] = []
    if documento.embfile_count():
        vazamentos.append(
            _vazamento_documento(
                ORIGEM_ANEXO,
                f"{documento.embfile_count()} anexo(s) embutido(s): "
                f"{documento.embfile_names()}",
            )
        )
    for numero in range(documento.page_count):
        for anotacao in documento[numero].annots():
            if anotacao.type[0] == pymupdf.PDF_ANNOT_FILE_ATTACHMENT:  # type: ignore[attr-defined]
                vazamentos.append(
                    _vazamento_documento(
                        ORIGEM_ANEXO,
                        f"anotacao FileAttachment na pagina {numero}",
                    )
                )
    return vazamentos


def _verificar_javascript(documento: pymupdf.Document) -> list[VazamentoDetectado]:
    """Procura ``/JS`` não vazio no fonte de TODO objeto, inline incluso."""
    vazamentos: list[VazamentoDetectado] = []
    for xref in range(1, documento.xref_length()):
        fonte = documento.xref_object(xref)
        if not fonte or "/JS" not in fonte:
            continue
        com_codigo = bool(_JS_LITERAL.search(fonte) or _JS_HEX.search(fonte))
        for referencia in _JS_REFERENCIA.findall(fonte):
            alvo = int(referencia)
            if documento.xref_is_stream(alvo) and documento.xref_stream(alvo).strip():
                com_codigo = True
        if com_codigo:
            vazamentos.append(
                _vazamento_documento(
                    ORIGEM_JAVASCRIPT, f"JavaScript com codigo no xref {xref}"
                )
            )
    return vazamentos


def _verificar_optional_content(
    documento: pymupdf.Document,
) -> list[VazamentoDetectado]:
    """Qualquer camada é vazamento EM POTENCIAL — não há como ver dentro dela.

    Conteúdo numa camada desligada por padrão é invisível a ``extract_pdf``,
    logo invisível a esta mesma verificação de texto. Não dá para afirmar que
    há dado pessoal ali; dá para afirmar que ninguém conferiu. Exige revisão
    manual — é o risco já documentado no DECISOES.md (Fase 4, item 3).
    """
    camadas = documento.get_ocgs()
    if not camadas:
        return []
    nomes = sorted(str(info.get("name")) for info in camadas.values())
    return [
        _vazamento_documento(
            ORIGEM_OPTIONAL_CONTENT,
            f"{len(camadas)} camada(s) opcional(is) {nomes}: conteudo em camada"
            " desligada nao e visto pela extracao de texto — revisao manual"
            " obrigatoria",
        )
    ]


def _tem_texto(documento: pymupdf.Document, xref: int, chave: str) -> bool:
    """``True`` se ``xref[chave]`` existe e não é string vazia."""
    tipo, valor = documento.xref_get_key(xref, chave)
    return tipo != "null" and not (tipo == "string" and not valor)


def _verificar_anotacoes(documento: pymupdf.Document) -> list[VazamentoDetectado]:
    """Varre todo objeto do arquivo atrás de anotação com texto ou de comentário.

    Acusa: anotação de subtipo que não desenha (``Text``, ``Popup``,
    ``FileAttachment`` etc.); anotação com texto em ``Contents``/``RC``/
    ``T``/``Subj`` (da ``FreeText``, só ``T``/``Subj``); com ``/Popup``; e
    oculta. Fora daqui: ``Link`` e widget. Também acusa dicionário inline
    dentro de um ``/Annots``, que a varredura de objetos não alcança.
    """
    vazamentos: list[VazamentoDetectado] = []
    for xref in range(1, documento.xref_length()):
        subtipo = documento.xref_get_key(xref, "Subtype")[1]
        if subtipo not in _SUBTIPOS_DE_ANOTACAO:
            continue
        if documento.xref_get_key(xref, "Rect")[0] == "null":
            continue
        if subtipo in _ANOTACOES_DE_OUTRO_CANAL:
            continue
        problemas: list[str] = []
        if subtipo not in _ANOTACOES_QUE_DESENHAM:
            problemas.append("de comentario")
        chaves = (
            _CHAVES_COM_TEXTO_FREETEXT if subtipo == "/FreeText" else _CHAVES_COM_TEXTO
        )
        com_texto = [chave for chave in chaves if _tem_texto(documento, xref, chave)]
        if com_texto:
            problemas.append(f"com texto em {com_texto}")
        if documento.xref_get_key(xref, "Popup")[0] != "null":
            problemas.append("com /Popup")
        tipo_flags, flags = documento.xref_get_key(xref, "F")
        if tipo_flags == "int" and int(flags) & _FLAGS_OCULTA:
            problemas.append("oculta")
        if problemas:
            vazamentos.append(
                _vazamento_documento(
                    ORIGEM_ANOTACAO,
                    f"anotacao {subtipo[1:]} no xref {xref}: {', '.join(problemas)}",
                )
            )
    for numero in range(documento.page_count):
        tipo, fonte = documento.xref_get_key(documento.page_xref(numero), "Annots")
        if tipo == "xref":
            fonte = documento.xref_object(int(fonte.split()[0]))
        if tipo in {"array", "xref"} and "<<" in fonte:
            vazamentos.append(
                _vazamento_documento(
                    ORIGEM_ANOTACAO,
                    f"anotacao inline no /Annots da pagina {numero}",
                )
            )
    return vazamentos


def _verificar_miniaturas(documento: pymupdf.Document) -> list[VazamentoDetectado]:
    """Qualquer ``/Thumb``: é uma imagem da página de antes da redação."""
    vazamentos: list[VazamentoDetectado] = []
    xrefs_de_pagina = {
        documento.page_xref(numero): numero for numero in range(documento.page_count)
    }
    for xref in range(1, documento.xref_length()):
        if documento.xref_get_key(xref, "Thumb")[0] == "null":
            continue
        numero = xrefs_de_pagina.get(xref)
        vazamentos.append(
            VazamentoDetectado(
                pagina=numero,
                entity=None,
                origem=ORIGEM_MINIATURA,
                detalhe=(
                    f"miniatura (/Thumb) na pagina {numero}"
                    if numero is not None
                    else f"miniatura (/Thumb) no xref {xref}"
                ),
            )
        )
    return vazamentos


def _verificar_marcadores(documento: pymupdf.Document) -> list[VazamentoDetectado]:
    """Qualquer marcador: o título é texto livre que nenhum detector lê."""
    vazamentos: list[VazamentoDetectado] = []
    if documento.xref_get_key(documento.pdf_catalog(), "Outlines")[0] != "null":
        vazamentos.append(
            _vazamento_documento(ORIGEM_MARCADOR, "/Outlines no catalogo")
        )
    if documento.get_toc(simple=True):
        vazamentos.append(
            _vazamento_documento(ORIGEM_MARCADOR, "sumario (get_toc) nao vazio")
        )
    for xref in range(1, documento.xref_length()):
        if documento.xref_get_key(xref, "Type")[1] == "/Outlines":
            vazamentos.append(
                _vazamento_documento(
                    ORIGEM_MARCADOR, f"objeto /Type /Outlines no xref {xref}"
                )
            )
        elif (
            documento.xref_get_key(xref, "Title")[0] != "null"
            and documento.xref_get_key(xref, "Parent")[0] != "null"
        ):
            vazamentos.append(
                _vazamento_documento(
                    ORIGEM_MARCADOR, f"item de marcador no xref {xref}"
                )
            )
    return vazamentos


def _centros_dos_caracteres(pagina: pymupdf.Page) -> list[pymupdf.Point]:
    """O centro de cada caractere (fora espaço), no espaço sem rotação.

    A tarja é conferida pelo centro, e não por qualquer sobreposição: a
    redação mantém um caractere que a caixa só raspa (menos de 1 pt), e
    ``get_text`` com ``clip`` o devolveria — seria reprovar o que está
    certo. Um caractere com o centro dentro da caixa a redação sempre remove
    (verificado na Fase 18: ela remove a partir de 20% de sobreposição).
    """
    centros: list[pymupdf.Point] = []
    for bloco in pagina.get_text("rawdict")["blocks"]:
        for linha in bloco.get("lines", []):
            for trecho in linha["spans"]:
                for char in trecho["chars"]:
                    if char["c"].isspace():
                        continue
                    x0, y0, x1, y1 = char["bbox"]
                    centros.append(pymupdf.Point((x0 + x1) / 2, (y0 + y1) / 2))
    return centros


def _verificar_tarjas_manuais(
    documento: pymupdf.Document, tarjas_na_tela: dict[int, list[_Caixa]]
) -> list[VazamentoDetectado]:
    """Sob cada tarja manual: nenhum texto, e a área renderizada toda preta.

    As caixas chegam como foram desenhadas, no espaço da página exibida.
    Para o texto, que ``get_text`` dá no espaço sem rotação, a caixa é
    levada para lá com a ``derotation_matrix``. A renderização (com as
    anotações, como o leitor vê) usa a caixa da tela direto: é o espaço do
    ``clip`` de ``get_pixmap``. Pega o que o texto não pega: página
    digitalizada, cuja imagem não tem texto, e anotação desenhada por cima.
    """
    vazamentos: list[VazamentoDetectado] = []
    for numero, caixas in sorted(tarjas_na_tela.items()):
        if not caixas:
            continue
        if not 0 <= numero < documento.page_count:
            vazamentos.append(
                VazamentoDetectado(
                    pagina=numero,
                    entity=None,
                    origem=ORIGEM_TARJA_MANUAL,
                    detalhe=f"tarja manual na pagina {numero}, que nao existe",
                )
            )
            continue
        pagina = documento[numero]
        centros = _centros_dos_caracteres(pagina)
        for indice, caixa in enumerate(caixas):
            na_tela = pymupdf.Rect(caixa).normalize() & pagina.rect
            if na_tela.is_empty:
                continue
            problemas: list[str] = []
            sem_rotacao = na_tela * pagina.derotation_matrix
            restos = sum(1 for centro in centros if sem_rotacao.contains(centro))
            if restos:
                problemas.append(f"{restos} caractere(s) ainda sob ela")
            miolo = pymupdf.Rect(
                na_tela.x0 + _MARGEM_RENDER,
                na_tela.y0 + _MARGEM_RENDER,
                na_tela.x1 - _MARGEM_RENDER,
                na_tela.y1 - _MARGEM_RENDER,
            )
            if miolo.width >= 1 and miolo.height >= 1:
                imagem = pagina.get_pixmap(
                    clip=miolo, dpi=72, colorspace=pymupdf.csGRAY, alpha=False
                )
                if imagem.samples and max(imagem.samples) > _LIMIAR_PRETO:
                    problemas.append("area renderizada nao esta toda preta")
            if problemas:
                vazamentos.append(
                    VazamentoDetectado(
                        pagina=numero,
                        entity=None,
                        origem=ORIGEM_TARJA_MANUAL,
                        detalhe=(
                            f"tarja manual {indice} da pagina {numero}: "
                            + "; ".join(problemas)
                        ),
                        caixas=(
                            (
                                sem_rotacao.x0,
                                sem_rotacao.y0,
                                sem_rotacao.x1,
                                sem_rotacao.y1,
                            ),
                        ),
                    )
                )
    return vazamentos


def verificar_redacao(
    caminho_resultado: str | Path,
    detectores: list[Detector],
    entidades_esperadas_tarjadas: dict[int, list[EntidadeComAcao]],
    *,
    tarjas_manuais_na_tela: dict[int, list[_Caixa]] | None = None,
    paralelo: int = 1,
) -> RelatorioVerificacao:
    """Reabre ``caminho_resultado`` e procura, canal a canal, o que sobrou.

    ``entidades_esperadas_tarjadas`` é o mesmo dicionário dado a
    ``redigir_pdf`` — com TARJAR e PUBLICAR misturados; só as TARJAR são
    procuradas. ``tarjas_manuais_na_tela`` são as tarjas desenhadas à mão,
    no espaço da página exibida (ver :func:`_verificar_tarjas_manuais`).
    ``aprovado`` é ``True`` só se nenhum canal achar nada.

    ``paralelo`` é quantos OCRs do resultado rodam ao mesmo tempo. Não muda
    o que é lido (Fase 17), só o tempo; a exportação isolada num processo
    próprio passa o da ``Config`` (Fase 20).
    """
    caminho = Path(caminho_resultado)
    vazamentos = _verificar_texto(
        caminho, detectores, entidades_esperadas_tarjadas, paralelo
    )

    documento = pymupdf.open(str(caminho))
    try:
        paginas = documento.page_count
        vazamentos += _verificar_metadados(documento)
        vazamentos += _verificar_acroform(documento)
        vazamentos += _verificar_anexos(documento)
        vazamentos += _verificar_javascript(documento)
        vazamentos += _verificar_optional_content(documento)
        vazamentos += _verificar_anotacoes(documento)
        vazamentos += _verificar_miniaturas(documento)
        vazamentos += _verificar_marcadores(documento)
        vazamentos += _verificar_tarjas_manuais(documento, tarjas_manuais_na_tela or {})
    finally:
        documento.close()

    return RelatorioVerificacao(
        aprovado=not vazamentos,
        vazamentos=vazamentos,
        paginas_verificadas=paginas,
    )
