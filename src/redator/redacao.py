"""Redação real de PDF: remoção de conteúdo, não desenho por cima.

Este módulo é o que substitui, para produção, o que ``gerar_pdf_debug``
(``redator.pdf.pipeline``) fazia: aquele marca a área de uma entidade com um
retângulo translúcido, para inspeção — o conteúdo original continua ali,
só coberto. Serve para revisão, mas seria inaceitável para publicação: quem
recebesse o PDF final ainda teria o dado pessoal em mãos, bastando copiar o
texto ou remover a marca no visualizador. ``gerar_pdf_debug`` continua
existindo, para depuração; este módulo é o caminho de verdade.

Aqui, cada entidade a tarjar é marcada com ``page.add_redact_annot`` e a
página passa por ``page.apply_redactions()``: o texto e os desenhos sob a
caixa são de fato removidos do PDF, não apenas cobertos. Entidades a
publicar não são tocadas — a decisão já foi tomada em ``redator.perfil``, e
este módulo só a executa.

**CPF: tarja parcial em PDF nativo, total em OCR.** Um CPF (não
``CPF_MASCARADO``) sai como ``***.456.789-**``: uma caixa por DÍGITO das
pontas (os 3 primeiros e os 2 últimos), com os 6 do meio e a pontuação
preservados como texto extraível. É a política da Fase 9 do ``DECISOES.md``
(Manual de Pseudonimização da FUNSERV, jun/2026, item 2.5), que reverteu a
tarja total da Fase 7. Os dígitos ocultos são REMOVIDOS do conteúdo e
cobertos de preto; nenhum asterisco é escrito.

Isso só é possível quando o CPF veio do texto nativo do PDF, com uma
``CharBox`` por caractere — mesmo numa página que também tem OCR de imagem
(``redator.ocr.hibrido``). Em origem OCR a
granularidade é por PALAVRA, e o CPF recebe a tarja do span inteiro: na
dúvida, tarja-se tudo. A geometria vem de
:func:`redator.pdf.pipeline.bboxes_for_entity`, a mesma função que monta a
prévia que a interface de revisão mostra: o que o revisor vê é exatamente o
que sai no arquivo final.

**``CPF_MASCARADO`` nunca recebe redação automática.** Um CPF que já chegou
mascarado no documento original (``529.XXX.XXX-25``, ``***.982.247-**``)
tem seu detector marcando ``requires_review=True`` em toda ocorrência (ver
``redator.detectors.contato._DetectorCpfMascarado``) — mas mesmo com
``acao == TARJAR``, este módulo não desenha nada sobre ele: o valor já
chegou com parte oculta no original, e a informação de origem já não está
toda visível para decidir o que é dígito e o que já é máscara. Fica
contado à parte (``RelatorioRedacao.total_cpf_mascarado_sinalizados``), nunca
como tarjado nem como publicado — quem revisa decide se aceita como está ou
desenha uma tarja MANUAL por cima (mecanismo já existente, ver
``redacoes_manuais_por_pagina`` abaixo). Por depender deste contrato,
``redator.verificacao`` exclui ``CPF_MASCARADO`` do que considera "deveria
ter sumido": cobrar a ausência de algo que este módulo garante nunca remover
seria a verificação reprovar todo documento com um CPF mascarado, mesmo
funcionando exatamente como projetado.

**Os três parâmetros de ``apply_redactions``, e por que não são o default.**

- ``images=PDF_REDACT_IMAGE_PIXELS`` (é o default do PyMuPDF, mas fica
  explícito de propósito): apaga só os PIXELS da imagem sob a área marcada,
  não a imagem inteira. Importa para o caso comum de um bloco de texto
  pequeno — um carimbo, um campo preenchido — sobre uma imagem de fundo
  grande, como uma página inteira digitalizada: com
  ``PDF_REDACT_IMAGE_REMOVE`` a página inteira sumiria porque uma entidade
  colidiu com ela. Verificado empiricamente: uma imagem de 400×400 com
  redação de 50×20 num canto sai com o resto dos pixels intactos.
- ``graphics=PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED``, e **não** o default
  (``REMOVE_IF_COVERED``): o default só remove uma forma vetorial (retângulo,
  linha) se ela estiver inteiramente contida na área de redação, e — achado
  ao investigar este ponto — um retângulo cujas bordas coincidem exatamente
  com as da área marcada não conta como "coberto" o suficiente e sobrevive
  intocado. É exatamente o caso de uma tarja gráfica pré-existente ou um
  elemento decorativo desenhado nas mesmas coordenadas do texto detectado —
  cenário plausível, não hipotético. ``REMOVE_IF_TOUCHED`` remove qualquer
  forma que toque a área, o que é mais agressivo, mas para uma ferramenta cuja
  função é garantir que nada de dado pessoal sobreviva, o erro seguro é
  remover um elemento gráfico de mais, não deixar um de menos. A exceção é
  a caixa de fundo maior que a tarja (a do carimbo do Autentique): sem ela, o
  que estava escondido atrás aparece. Quando a página tem uma, os desenhos
  são removidos antes, por ``redator.pdf.fundo``, e ``graphics`` vai como
  ``NONE``.
- ``text=PDF_REDACT_TEXT_REMOVE`` — é o comportamento central: sem ele não
  haveria redação nenhuma. Fica explícito só para os três parâmetros
  aparecerem juntos, como uma decisão só.

**O que também é removido, sem parâmetro nenhum.** Um link (``/Annots`` tipo
``Link``) cuja área colide com a marcada some junto, por um mecanismo do
PyMuPDF independente do ``graphics``: não é "line art" do conteúdo da
página, e ``apply_redactions`` o descarta sempre que a área dele intersecta
uma redação. Relevante para o caso de um link de verificação (ex.: QR code)
cuja área caia sob uma entidade tarjada — o link para de existir, ainda que
o tratamento completo de QR (ler o conteúdo da imagem, decidir se o próprio
código precisa ser coberto) seja tarefa futura. Só o link: carimbo,
destaque e retângulo sob a área continuam lá, desenhados por cima da tarja
(verificado na Fase 18). É a verificação da tarja manual que acusa esse
caso.

**Limpeza de metadados — incondicional, não uma opção.** Depois das
redações de conteúdo e antes de salvar, todo documento passa por:

- ``/Info`` (autor, criador, produtor, datas, título — inclusive campos
  CUSTOMIZADOS fora do conjunto padrão): ``set_metadata({})`` não edita
  campo por campo, ele zera a referência ``/Info`` inteira no trailer
  (vira ``null``). Verificado empiricamente: um campo customizado gravado à
  mão no dicionário ``/Info`` (fora dos campos que ``set_metadata`` sequer
  sabe nomear) desaparece do arquivo bruto depois do save com
  ``garbage=4`` — é o garbage collector do PyMuPDF que descarta o objeto
  órfão, não uma edição seletiva. Por isso é suficiente sozinho, sem
  varredura adicional de xref.
- XMP (``/Root/Metadata``, que pode duplicar ou divergir do ``/Info``):
  ``del_xml_metadata()`` remove a referência no catálogo, e uma varredura
  de todos os xrefs zera qualquer objeto ``/Type /Metadata`` encontrado
  solto (não só o referenciado pelo catálogo) — mesma técnica que
  ``Document.scrub()`` usa internamente, adaptada aqui porque ``scrub()``
  faz outras coisas fora de escopo (mexe em link, thumbnail, texto oculto).
- ``AcroForm`` e todo widget (inclusive um de assinatura): removidos por
  completo, não redigidos. Um certificado de assinatura carrega nome e CPF
  do signatário em DER binário dentro do widget — invisível a qualquer
  extração de texto, e ``apply_redactions`` não o atinge porque não é
  conteúdo de página. Cada widget é apagado de cada página
  (``page.delete_widget``) e a chave ``/AcroForm`` do catálogo é anulada;
  o objeto inteiro (campos, valores, assinatura) vira lixo coletável no
  save seguinte.
- Anexos embutidos (``embfile_names``/``embfile_del``): todos, sem exceção.
- JavaScript: qualquer objeto ``/S /JavaScript`` em qualquer xref do
  documento (ação de abertura, campo de nome, ação de widget) tem seu
  ``/JS`` esvaziado — mesma técnica de ``scrub()``.

- Anotações (Fase 18): as de comentário (``Text``, ``Popup``,
  ``FileAttachment``, ``Sound``, ``Movie``, ``Redact`` não aplicada e
  qualquer outra que não desenhe nada, inclusive a marcada como oculta) saem
  inteiras. As que desenham (destaque, sublinhado, tachado, carimbo, tinta,
  formas, ``Caret``, ``Watermark``) ficam, com ``Contents``/``RC``/``T``/
  ``Subj`` esvaziados e sem a ``Popup`` — apagar um carimbo ou uma
  assinatura à mão mudaria o que o leitor vê. ``FreeText`` fica com o texto
  que desenha (ele já passa pela detecção como texto da página) e perde só
  autor e assunto. ``Link`` e widget não são tocados aqui. O ``/Annots`` é
  lido cru, porque uma anotação inline no array é invisível à API do
  PyMuPDF; o objeto removido é esvaziado, além de sair do array, para não
  sobreviver ao save por outra referência (ex.: árvore de estrutura).
- Miniaturas (``/Thumb`` de cada página): removidas. A imagem é uma cópia
  reduzida da página ANTES da redação.
- Marcadores (``/Outlines``): todos, com ``set_toc([])``. O título de um
  marcador é texto livre que nenhum detector lê.

Nenhum desses passos é opcional nem parametrizado: não há cenário, neste
projeto, em que manter metadado original é aceitável num documento que
passou por redação para publicação.

**Optional Content (OCG/camadas) — investigado, não tratado.** Uma camada
desligada por padrão (``add_ocg(..., on=False)``) faz ``page.get_text()`` —
e portanto ``extract_pdf``, e portanto todo detector — devolver `''` para o
texto daquela camada: verificado empiricamente, o texto simplesmente não é
visto. Isso significa que uma entidade escondida numa camada assim **nunca
chega a ser detectada**, e portanto nunca é marcada para redação — o dado
permanece no arquivo, alcançável por qualquer leitor que ligue a camada ou
por um extrator de texto que ignore o estado padrão de OCG (muitos ignoram).
Não é tratado aqui porque nenhum PDF deste projeto (gerados pelo gerador de
teste, ou os PDFs reais de ata/ofício usados nos testes) usa OCG — não há
caso de uso real que o justifique agora. Fica como risco documentado, não
como lacuna silenciosa: se um documento com camadas aparecer em produção,
este módulo não é a defesa contra dado escondido nelas.

**Verificação pós-redação, automática.** Depois de salvar, ``redigir_pdf``
entrega o próprio resultado a ``redator.verificacao.verificar_redacao``, que
reabre o arquivo do zero e procura o que sobrou — sem confiar em nada que
este módulo afirma ter feito. O resultado vai em
``RelatorioRedacao.verificacao``. Reprovado não apaga o arquivo (descartar é
decisão de quem chama), mas vira log CRÍTICO com cada vazamento.

Este módulo também não decide política: recebe a decisão já pronta, em
``EntidadeComAcao``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from .detectors import TODOS_DETECTORES
from .entities import EntityType
from .ocr import extrair_documento
from .pdf import DocumentExtraction, bboxes_for_entity
from .pdf.fundo import remover_desenhos_sob_tarjas
from .perfil import AcaoRedacao, EntidadeComAcao
from .verificacao import RelatorioVerificacao, verificar_redacao

__all__ = ["RelatorioRedacao", "redigir_pdf"]

_log = logging.getLogger(__name__)

#: ``(x0, y0, x1, y1)`` em pontos da página. Mesmo espaço de
#: ``bboxes_for_span`` — inclusive para a redação manual, que não passa por
#: ele: a área já vem pronta de quem chama (a interface de revisão), sem
#: nenhum ``Entity`` por trás para localizá-la a partir de um span de texto.
BBox = tuple[float, float, float, float]

#: Chaves de ``Document.metadata`` que não são campos reais do dicionário
#: ``/Info`` — ``format`` é derivado da versão do PDF, ``encryption`` do
#: estado de criptografia. Contá-las como "metadado presente" inflaria o
#: relatório sem nenhum dado pessoal por trás.
_CHAVES_METADATA_NAO_REMOVIVEIS = frozenset({"format", "encryption"})

#: Anotações que DESENHAM algo na página: ficam, sem o texto que carregam.
_ANOTACOES_VISUAIS = frozenset(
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
    }
)
#: O texto de uma ``FreeText`` é o que ela desenha, e passa pela detecção.
_FREETEXT = "/FreeText"
#: Link continua; widget é de ``_remover_acroform``.
_ANOTACOES_INTOCADAS = frozenset({"/Link", "/Widget"})
_CHAVES_DE_TEXTO = ("Contents", "RC", "T", "Subj")
_CHAVES_DE_TEXTO_FREETEXT = ("T", "Subj")
#: A ``Popup`` e a anotação a que esta responde: as duas saem.
_CHAVES_DE_LIGACAO = ("Popup", "IRT")
#: Bits de ``/F`` com que a anotação existe mas não aparece: Hidden e NoView.
_FLAGS_SEM_APARENCIA = 2 | 32

_REFERENCIA = re.compile(r"(\d+)\s+(\d+)\s+R")
_TOKEN_SOLTO = re.compile(r"[^\s\[\]<>()/%]+")


@dataclass(frozen=True, slots=True)
class RelatorioRedacao:
    """O resultado de uma redação: quanto foi tocado, e os hashes de antes/depois.

    Os hashes vêm de ler os dois arquivos do disco depois de tudo pronto —
    não do que ficou em memória durante o processamento —, porque o que
    importa é o que está gravado, e só lendo de novo isso é garantido.

    Os quatro campos de limpeza de documento registram o que *havia* e foi
    removido — não se o passo rodou (ele sempre roda, incondicionalmente):
    ``anexos_removidos == 0`` diz "não havia anexo", não "a limpeza falhou".

    ``total_redacoes_manuais`` conta as áreas de ``redacoes_manuais_por_pagina``
    (ver :func:`redigir_pdf`) — bboxes marcados na interface sem ``Entity``
    por trás, por isso fora de ``total_entidades_tarjadas``.

    ``total_cpf_mascarado_sinalizados`` conta ``CPF_MASCARADO`` com
    ``acao == TARJAR`` que passaram pelo laço sem receber nenhuma marca — nem
    tarjados nem publicados, por isso um contador à parte (ver docstring do
    módulo).

    ``verificacao`` é o que um leitor independente achou ao reabrir o arquivo
    — os campos acima são o que a redação AFIRMA; este é o que foi CONFERIDO.
    Se os dois discordarem, vale ``verificacao``.

    Os quatro últimos (Fase 18) seguem a mesma regra dos de limpeza: contam
    o que havia. ``anotacoes_removidas`` são as de comentário, apagadas
    inteiras; ``anotacoes_esvaziadas``, as que desenham e perderam só o
    texto.
    """

    total_entidades_tarjadas: int
    total_entidades_publicadas: int
    total_redacoes_manuais: int
    total_cpf_mascarado_sinalizados: int
    paginas_processadas: int
    hash_original: str
    hash_resultado: str
    metadados_removidos: bool
    acroform_removido: bool
    anexos_removidos: int
    javascript_removido: bool
    verificacao: RelatorioVerificacao
    anotacoes_removidas: int = 0
    anotacoes_esvaziadas: int = 0
    miniaturas_removidas: int = 0
    marcadores_removidos: bool = False
    #: Fase 19: as que o revisor mandou remover (``anotacoes_a_remover``).
    anotacoes_removidas_pelo_revisor: int = 0


def _sha256_arquivo(caminho: Path) -> str:
    """O sha256 do conteúdo do arquivo, lido do disco agora."""
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def _tinha_metadados(documento: pymupdf.Document) -> bool:
    """``True`` se ``/Info`` (campo real, não ``format``/``encryption``) ou XMP existem."""
    info_preenchido = any(
        valor
        for chave, valor in documento.metadata.items()
        if chave not in _CHAVES_METADATA_NAO_REMOVIVEIS
    )
    return bool(info_preenchido) or bool(documento.get_xml_metadata())


def _limpar_metadados(documento: pymupdf.Document) -> None:
    """Zera ``/Info`` por completo e remove todo XMP, inclusive solto no xref.

    ``set_metadata({})`` não edita campo por campo: com ``/Info`` já
    existente, ele substitui a referência inteira no trailer por ``null`` —
    é por isso que também some campo customizado, fora do conjunto que a
    própria função sabe nomear (ver docstring do módulo, com a verificação).

    Para XMP, ``del_xml_metadata()`` cobre o caso comum (referenciado pelo
    catálogo), e a varredura de xref cobre o objeto ``/Type /Metadata``
    solto que ``del_xml_metadata`` sozinho não alcançaria — mesma técnica
    que ``Document.scrub()`` usa.
    """
    documento.set_metadata({})
    documento.del_xml_metadata()
    for xref in range(1, documento.xref_length()):
        if not documento.xref_object(xref):
            continue
        if documento.xref_get_key(xref, "Type")[1] == "/Metadata":
            documento.update_object(xref, "<<>>")
            documento.update_stream(xref, b"", new=True)


def _tinha_acroform(documento: pymupdf.Document) -> bool:
    if documento.is_form_pdf:
        return True
    return any(
        True
        for numero in range(documento.page_count)
        for _ in documento[numero].widgets()
    )


def _remover_acroform(documento: pymupdf.Document) -> None:
    """Apaga todo widget de toda página e anula ``/AcroForm`` no catálogo.

    Não tenta redigir o conteúdo de um campo de formulário ou de uma
    assinatura — remove o widget inteiro. Um certificado de assinatura
    carrega nome e CPF do signatário em DER binário, invisível a qualquer
    extração de texto; a única garantia é não deixar o objeto no arquivo.
    """
    for numero in range(documento.page_count):
        pagina = documento[numero]
        for widget in list(pagina.widgets()):
            pagina.delete_widget(widget)
    documento.xref_set_key(documento.pdf_catalog(), "AcroForm", "null")


def _remover_anexos(documento: pymupdf.Document) -> int:
    nomes = documento.embfile_names()
    for nome in nomes:
        documento.embfile_del(nome)
    return len(nomes)


def _remover_javascript(documento: pymupdf.Document) -> bool:
    """Esvazia todo objeto ``/S /JavaScript`` — ação de abertura, de campo, etc.

    Varre o xref inteiro em vez de seguir só ``/Root/Names/JavaScript``
    porque uma ação de JavaScript pode estar pendurada em outro lugar (ex.:
    ``/OpenAction``, ou a ``/AA`` de um widget já removido, mas cujo objeto
    de ação pode ter sido criado à parte). Mesma técnica de
    ``Document.scrub()``.
    """
    achou = False
    for xref in range(1, documento.xref_length()):
        if not documento.xref_object(xref):
            continue
        if documento.xref_get_key(xref, "S")[1] == "/JavaScript":
            documento.update_object(xref, "<</S/JavaScript/JS()>>")
            achou = True
    return achou


def _fim_da_string(texto: str, inicio: int) -> int | None:
    """O índice logo depois da string literal ``(...)`` que começa em ``inicio``."""
    profundidade = 0
    indice = inicio
    while indice < len(texto):
        char = texto[indice]
        if char == "\\":
            indice += 2
            continue
        if char == "(":
            profundidade += 1
        elif char == ")":
            profundidade -= 1
            if profundidade == 0:
                return indice + 1
        indice += 1
    return None


def _fim_do_dicionario(texto: str, inicio: int) -> int | None:
    """O índice logo depois do ``<<...>>`` que começa em ``inicio``."""
    profundidade = 0
    indice: int | None = inicio
    while indice is not None and indice < len(texto):
        if texto.startswith("<<", indice):
            profundidade += 1
            indice += 2
        elif texto.startswith(">>", indice):
            profundidade -= 1
            indice += 2
            if profundidade == 0:
                return indice
        elif texto[indice] == "(":
            indice = _fim_da_string(texto, indice)
        elif texto[indice] == "<":
            fecha = texto.find(">", indice)
            indice = None if fecha == -1 else fecha + 1
        else:
            indice += 1
    return None


def _elementos_do_array(fonte: str) -> list[str] | None:
    """Os elementos de primeiro nível de um array PDF, como texto.

    O PyMuPDF não dá acesso aos itens de um array: ``/Annots`` chega como o
    fonte inteiro. Para ele basta separar referência (``N G R``), dicionário
    inline (``<<...>>``, com string e dicionário aninhados) e token solto
    (``null``). ``None`` se o fonte não for um array que dê para separar —
    quem chama não mexe nele, e a verificação acusa o que tiver sobrado.
    """
    texto = fonte.strip()
    if not (texto.startswith("[") and texto.endswith("]")):
        return None
    elementos: list[str] = []
    indice, fim = 1, len(texto) - 1
    while indice < fim:
        if texto[indice].isspace():
            indice += 1
            continue
        if texto.startswith("<<", indice):
            final = _fim_do_dicionario(texto, indice)
            if final is None or final > fim:
                return None
            elementos.append(texto[indice:final])
            indice = final
            continue
        casado = _REFERENCIA.match(texto, indice) or _TOKEN_SOLTO.match(texto, indice)
        if casado is None:
            return None
        elementos.append(casado.group(0))
        indice = casado.end()
    return elementos


def _anular_chaves(
    documento: pymupdf.Document, xref: int, chaves: tuple[str, ...]
) -> bool:
    """Tira de ``xref`` as ``chaves`` presentes; ``True`` se alguma estava lá."""
    mudou = False
    for chave in chaves:
        if documento.xref_get_key(xref, chave)[0] != "null":
            documento.xref_set_key(xref, chave, "null")
            mudou = True
    return mudou


def _limpar_anotacoes(documento: pymupdf.Document) -> tuple[int, int]:
    """Apaga as anotações de comentário e tira o texto das que desenham.

    Devolve ``(removidas, esvaziadas)``. Ver o docstring do módulo para o
    que cai em cada grupo. Lê o ``/Annots`` cru de cada página: a API do
    PyMuPDF não devolve ``Popup`` nem anotação inline. Uma inline vira
    objeto próprio antes de ser classificada, como as demais. O array só é
    reescrito se algo saiu dele — sem anotação a remover, o documento fica
    como estava.
    """
    removidas: set[int] = set()
    esvaziadas: set[int] = set()
    for numero in range(documento.page_count):
        xref_pagina = documento.page_xref(numero)
        tipo, fonte = documento.xref_get_key(xref_pagina, "Annots")
        if tipo == "xref":
            fonte = documento.xref_object(int(fonte.split()[0]), compressed=True)
        elif tipo != "array":
            continue
        elementos = _elementos_do_array(fonte)
        if elementos is None:
            _log.warning("pagina %d: /Annots ilegivel, anotacoes nao limpas", numero)
            continue
        mantidos: list[str] = []
        mudou = False
        for elemento in elementos:
            referencia = _REFERENCIA.fullmatch(elemento)
            if referencia is not None:
                xref = int(referencia.group(1))
            elif elemento.startswith("<<"):
                xref = documento.get_new_xref()
                documento.update_object(xref, elemento)
                mudou = True
            else:
                mantidos.append(elemento)
                continue
            item = elemento if referencia is not None else f"{xref} 0 R"
            if xref in removidas:  # o mesmo objeto, em outra página
                mudou = True
                continue
            if not 0 < xref < documento.xref_length() or not documento.xref_object(
                xref
            ).startswith("<<"):
                mantidos.append(item)
                continue
            subtipo = documento.xref_get_key(xref, "Subtype")[1]
            if subtipo in _ANOTACOES_INTOCADAS:
                mantidos.append(item)
                continue
            tipo_flags, flags = documento.xref_get_key(xref, "F")
            oculta = tipo_flags == "int" and int(flags) & _FLAGS_SEM_APARENCIA
            if not oculta and (subtipo in _ANOTACOES_VISUAIS or subtipo == _FREETEXT):
                chaves = (
                    _CHAVES_DE_TEXTO_FREETEXT
                    if subtipo == _FREETEXT
                    else _CHAVES_DE_TEXTO
                )
                if _anular_chaves(documento, xref, chaves + _CHAVES_DE_LIGACAO):
                    esvaziadas.add(xref)
                mantidos.append(item)
                continue
            documento.update_object(xref, "<<>>")
            removidas.add(xref)
            mudou = True
        if mudou:
            documento.xref_set_key(
                xref_pagina,
                "Annots",
                f"[{' '.join(mantidos)}]" if mantidos else "null",
            )
    return len(removidas), len(esvaziadas)


@dataclass(frozen=True, slots=True)
class AnotacaoVisual:
    """Uma anotação que desenha na página e sobrevive à limpeza (Fase 19).

    ``indice`` é a posição dela no ``/Annots`` cru da página, como
    :func:`_limpar_anotacoes` o lê: é por ele que o revisor pede a remoção,
    e ele não muda, porque o original do job não muda. ``subtipo`` vem sem
    a barra (``Stamp``, ``Highlight``). ``caixa`` é o ``/Rect`` no espaço da
    página EXIBIDA (com ``/Rotate``), em pontos, origem no canto superior
    esquerdo: o mesmo das tarjas manuais desenhadas na tela.
    """

    pagina: int
    indice: int
    subtipo: str
    caixa: BBox


def _anotacoes_da_pagina(
    documento: pymupdf.Document, numero: int
) -> list[tuple[int, str, int | None]] | None:
    """Os elementos do ``/Annots`` cru: ``(indice, elemento, xref)``.

    ``xref`` é ``None`` para o que não é referência (dicionário inline ou
    token solto). ``None`` no lugar da lista se o ``/Annots`` não der para
    ler; lista vazia se a página não tiver ``/Annots``.
    """
    xref_pagina = documento.page_xref(numero)
    tipo, fonte = documento.xref_get_key(xref_pagina, "Annots")
    if tipo == "xref":
        fonte = documento.xref_object(int(fonte.split()[0]), compressed=True)
    elif tipo != "array":
        return []
    elementos = _elementos_do_array(fonte)
    if elementos is None:
        return None
    saida: list[tuple[int, str, int | None]] = []
    for indice, elemento in enumerate(elementos):
        referencia = _REFERENCIA.fullmatch(elemento)
        saida.append(
            (indice, elemento, int(referencia.group(1)) if referencia else None)
        )
    return saida


def _subtipo_visual(documento: pymupdf.Document, xref: int) -> str | None:
    """O subtipo, se ``xref`` é uma anotação que desenha e aparece; senão ``None``."""
    if not 0 < xref < documento.xref_length() or not documento.xref_object(
        xref
    ).startswith("<<"):
        return None
    subtipo = documento.xref_get_key(xref, "Subtype")[1]
    if subtipo not in _ANOTACOES_VISUAIS and subtipo != _FREETEXT:
        return None
    tipo_flags, flags = documento.xref_get_key(xref, "F")
    if tipo_flags == "int" and int(flags) & _FLAGS_SEM_APARENCIA:
        return None
    return subtipo


def anotacoes_visuais(caminho: str | Path) -> list[AnotacaoVisual]:
    """As anotações que desenham e que :func:`redigir_pdf` mantém.

    A redação não as apaga em silêncio (Fase 18): um carimbo ou destaque por
    cima de uma tarja manual faz a verificação reprovar. Esta lista é o que
    a interface de revisão mostra, para o revisor decidir remover uma delas
    (``anotacoes_a_remover`` de :func:`redigir_pdf`). Uma anotação inline
    entra também: aqui ela vira objeto só na memória, e o arquivo não muda.
    """
    saida: list[AnotacaoVisual] = []
    with pymupdf.open(str(caminho)) as documento:
        for numero in range(documento.page_count):
            elementos = _anotacoes_da_pagina(documento, numero)
            if not elementos:
                continue
            pagina = documento[numero]
            para_tela = pagina.transformation_matrix * pagina.rotation_matrix
            for indice, elemento, xref in elementos:
                if xref is None:
                    if not elemento.startswith("<<"):
                        continue
                    xref = documento.get_new_xref()
                    documento.update_object(xref, elemento)
                subtipo = _subtipo_visual(documento, xref)
                if subtipo is None:
                    continue
                tipo_rect, valor = documento.xref_get_key(xref, "Rect")
                numeros = (
                    re.findall(r"-?\d*\.?\d+", valor) if tipo_rect == "array" else []
                )
                if len(numeros) != 4:
                    continue
                caixa = (pymupdf.Rect(*map(float, numeros)) * para_tela).normalize()
                saida.append(
                    AnotacaoVisual(
                        pagina=numero,
                        indice=indice,
                        subtipo=subtipo.lstrip("/"),
                        caixa=(caixa.x0, caixa.y0, caixa.x1, caixa.y1),
                    )
                )
    return saida


def _remover_anotacoes_escolhidas(
    documento: pymupdf.Document, escolhidas: dict[int, set[int]]
) -> int:
    """Tira as anotações que o revisor mandou remover; devolve quantas.

    Só aceita o que :func:`anotacoes_visuais` lista: um índice que não é de
    anotação que desenha (ou uma página que não existe) é ``ValueError`` e
    nada é removido — o pedido não vira remoção de outra coisa. O objeto é
    esvaziado, além de sair do array, como em :func:`_limpar_anotacoes`.
    """
    plano: dict[int, tuple[list[tuple[int, str, int | None]], set[int]]] = {}
    for numero, indices in escolhidas.items():
        if not indices:
            continue
        if not 0 <= numero < documento.page_count:
            raise ValueError(f"pagina {numero} nao existe")
        elementos = _anotacoes_da_pagina(documento, numero) or []
        validos = set()
        for indice, elemento, xref in elementos:
            if indice not in indices:
                continue
            if xref is None and elemento.startswith("<<"):
                validos.add(indice)  # inline: avaliada abaixo, como objeto
                continue
            if xref is not None and _subtipo_visual(documento, xref) is not None:
                validos.add(indice)
        # Inline: classifica numa cópia temporária, sem tocar o documento.
        for indice, elemento, xref in elementos:
            if indice in validos and xref is None:
                with pymupdf.open() as rascunho:
                    temporario = rascunho.get_new_xref()
                    rascunho.update_object(temporario, elemento)
                    if _subtipo_visual(rascunho, temporario) is None:
                        validos.discard(indice)
        if validos != indices:
            raise ValueError(
                f"pagina {numero}: anotacao(oes) {sorted(indices - validos)}"
                " nao sao anotacoes visuais removiveis"
            )
        plano[numero] = (elementos, indices)

    removidas = 0
    for numero, (elementos, indices) in plano.items():
        mantidos: list[str] = []
        for indice, elemento, xref in elementos:
            if indice in indices:
                if xref is not None:
                    documento.update_object(xref, "<<>>")
                removidas += 1
                continue
            mantidos.append(elemento)
        documento.xref_set_key(
            documento.page_xref(numero),
            "Annots",
            f"[{' '.join(mantidos)}]" if mantidos else "null",
        )
    return removidas


def _remover_miniaturas(documento: pymupdf.Document) -> int:
    """Tira o ``/Thumb`` de cada página; o save com ``garbage`` leva a imagem."""
    removidas = 0
    for numero in range(documento.page_count):
        xref_pagina = documento.page_xref(numero)
        if documento.xref_get_key(xref_pagina, "Thumb")[0] != "null":
            documento.xref_set_key(xref_pagina, "Thumb", "null")
            removidas += 1
    return removidas


def _remover_marcadores(documento: pymupdf.Document) -> bool:
    """Apaga todos os marcadores e a raiz ``/Outlines`` do catálogo."""
    catalogo = documento.pdf_catalog()
    if documento.xref_get_key(catalogo, "Outlines")[0] == "null":
        return False
    documento.set_toc([])
    if documento.xref_get_key(catalogo, "Outlines")[0] != "null":
        documento.xref_set_key(catalogo, "Outlines", "null")
    return True


def _verificar_optional_content(documento: pymupdf.Document, caminho: Path) -> None:
    """Log de alerta, não tratamento: ver o docstring do módulo.

    Uma camada (OCG) desligada por padrão faz o texto dela ficar invisível
    a ``get_text``/``extract_pdf`` — logo, invisível a todo detector. Este
    módulo não sabe redigir o que nunca detectou, então a existência de
    QUALQUER camada é motivo para alguém olhar o documento à mão.
    """
    if documento.get_ocgs():
        _log.warning(
            "%s tem Optional Content (OCG); conteudo em camada desligada por"
            " padrao nao e visto por extract_pdf e pode conter dado pessoal"
            " nao detectado — revisar manualmente",
            caminho,
        )


def redigir_pdf(
    caminho_entrada: str | Path,
    caminho_saida: str | Path,
    entidades_por_pagina: dict[int, list[EntidadeComAcao]],
    *,
    redacoes_manuais_por_pagina: dict[int, list[BBox]] | None = None,
    tarjas_manuais_na_tela: dict[int, list[BBox]] | None = None,
    anotacoes_a_remover: dict[int, set[int]] | None = None,
    extraido: DocumentExtraction | None = None,
    paralelo: int = 1,
) -> RelatorioRedacao:
    """Grava em ``caminho_saida`` uma cópia com toda entidade TARJAR removida.

    Para cada página com entidades: cada uma com ``acao == TARJAR`` tem seus
    ``bboxes_for_entity`` marcados com ``add_redact_annot(fill=(0, 0, 0))``, e
    ao final da página ``apply_redactions()`` aplica tudo de uma vez — é
    isso que efetivamente apaga o texto e os desenhos sob a área, e não só
    desenha por cima. Os parâmetros de ``apply_redactions`` não são o
    default do PyMuPDF; o porquê de cada um está no docstring do módulo.
    Entidades com ``acao == PUBLICAR`` são ignoradas: nem marcadas, nem
    contadas como tarjadas. ``CPF_MASCARADO`` também não é marcado, mesmo com
    ``acao == TARJAR`` — ver "``CPF_MASCARADO`` nunca recebe redação
    automática" no docstring do módulo. Um CPF comum recebe tarja parcial
    (``***.456.789-**``) em PDF nativo e tarja total em OCR — ver "CPF: tarja
    parcial em PDF nativo, total em OCR" no docstring do módulo; os dois
    casos usam ``bboxes_for_entity`` e o chamador não precisa distinguir.

    ``redacoes_manuais_por_pagina`` são áreas marcadas à mão na interface de
    revisão, sem ``Entity`` por trás — por isso bboxes diretos, e não um span
    de texto: não há offset para pedir a ``bboxes_for_span``, porque não
    houve detector nenhum. Cada uma vira o mesmo ``add_redact_annot`` das
    entidades reais, na mesma página, no mesmo ``apply_redactions`` — uma
    passada só, para a verificação de saída conferir o estado final de
    verdade, não um resultado intermediário. Uma página que só tem redação
    manual (nenhuma entidade real) ainda é processada.
    ``redacoes_manuais_por_pagina`` está no espaço SEM rotação, o mesmo de
    ``bboxes_for_span``: quem recebe a caixa da tela converte antes.

    ``tarjas_manuais_na_tela`` são as mesmas tarjas manuais como foram
    desenhadas, no espaço da página exibida (girada, se tiver ``/Rotate``).
    Não são usadas na redação: vão para a verificação, que as converte por
    conta própria e confere que, sob cada uma, não sobrou texto e a área
    renderizada ficou preta. Sem elas (quem chama direto, fora da interface),
    saem das próprias ``redacoes_manuais_por_pagina`` com a
    ``rotation_matrix`` da página.

    ``anotacoes_a_remover`` são as anotações que o REVISOR mandou tirar, por
    página, pelo ``indice`` de :func:`anotacoes_visuais` (Fase 19): um
    carimbo ou destaque por cima de uma tarja manual, que de outro modo faz
    a verificação reprovar. Saem antes de qualquer redação. Nada sai sem
    estar aqui: a redação continua sem apagar anotação visual por conta
    própria.

    ``extraido`` é a extração de ``caminho_entrada`` que a detecção viu, se
    quem chama já a tem (a exportação, Fase 20: o job a grava). Os offsets
    das entidades valem sobre ela. Sem ela, o original é extraído aqui, pelo
    mesmo ``extrair_documento`` do job: o mesmo texto, com OCR de novo.
    ``paralelo`` vale só para o OCR da verificação (ver
    :func:`verificar_redacao`).

    O documento é salvo com reescrita completa (``garbage=4, deflate=True,
    clean=True``), não incremental — um save incremental manteria a versão
    anterior, não redigida, dentro do próprio arquivo, o que anularia a
    redação.

    ``caminho_saida`` tem de ser um arquivo novo: entrada e saída resolvendo
    para o mesmo caminho é erro, e nada é tocado antes dessa checagem — nunca
    se processa in-place.

    Ao final, o arquivo salvo passa por ``verificar_redacao`` com
    ``TODOS_DETECTORES`` — a assinatura pública não recebe detectores, e
    verificar com o conjunto completo é o lado seguro: só pode achar mais.
    Reprovado: o arquivo continua gravado e o relatório é devolvido
    normalmente, mas cada vazamento é logado como CRÍTICO — é um documento
    com dado pessoal não removido prestes a ser tratado como pronto.
    """
    entrada = Path(caminho_entrada)
    saida = Path(caminho_saida)
    if entrada.resolve() == saida.resolve():
        raise ValueError(f"saida igual a entrada: {entrada} — nunca processa in-place")

    # O mesmo texto que a detecção viu: os offsets das entidades valem sobre
    # ele, inclusive os que vieram do OCR de uma imagem.
    if extraido is None:
        extraido = extrair_documento(entrada)
    paginas_extraidas = {pagina.page: pagina for pagina in extraido.pages}
    manuais = redacoes_manuais_por_pagina or {}
    paginas_numeros = sorted(set(entidades_por_pagina) | set(manuais))
    derivar_da_tela = tarjas_manuais_na_tela is None
    na_tela: dict[int, list[BBox]] = (
        {} if tarjas_manuais_na_tela is None else tarjas_manuais_na_tela
    )

    total_tarjadas = 0
    total_publicadas = 0
    total_manuais = 0
    total_cpf_mascarado_sinalizados = 0

    documento = pymupdf.open(str(entrada))
    try:
        anotacoes_removidas_pelo_revisor = _remover_anotacoes_escolhidas(
            documento, anotacoes_a_remover or {}
        )
        for numero in paginas_numeros:
            if numero not in paginas_extraidas:
                raise IndexError(f"pagina {numero} nao existe em {entrada}")
            pagina_extraida = paginas_extraidas[numero]
            pagina_pdf = documento[numero]
            areas: list[pymupdf.Rect] = []
            for entidade_com_acao in entidades_por_pagina.get(numero, []):
                if entidade_com_acao.acao is AcaoRedacao.PUBLICAR:
                    total_publicadas += 1
                    continue
                entidade = entidade_com_acao.entity
                if entidade.type is EntityType.CPF_MASCARADO:
                    # Nunca redigido automaticamente — ver docstring do
                    # modulo. Nem tarjado nem publicado: contado a parte.
                    total_cpf_mascarado_sinalizados += 1
                    continue
                caixas = bboxes_for_entity(pagina_extraida, entidade)
                areas.extend(pymupdf.Rect(*bbox) for bbox in caixas)
                total_tarjadas += 1
            for bbox in manuais.get(numero, []):
                areas.append(pymupdf.Rect(*bbox))
                total_manuais += 1
                if derivar_da_tela:
                    tela = pymupdf.Rect(*bbox) * pagina_pdf.rotation_matrix
                    na_tela.setdefault(numero, []).append(
                        (tela.x0, tela.y0, tela.x1, tela.y1)
                    )
            desenhos_removidos = remover_desenhos_sob_tarjas(pagina_pdf, areas)
            for area in areas:
                pagina_pdf.add_redact_annot(area, fill=(0, 0, 0))
            pagina_pdf.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_PIXELS,  # type: ignore[attr-defined]
                graphics=(
                    pymupdf.PDF_REDACT_LINE_ART_NONE  # type: ignore[attr-defined]
                    if desenhos_removidos
                    else pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED  # type: ignore[attr-defined]
                ),
                text=pymupdf.PDF_REDACT_TEXT_REMOVE,  # type: ignore[attr-defined]
            )

        # Limpeza de documento inteiro: incondicional, roda sempre, depois
        # de toda redação de conteúdo e antes do save. Ver docstring do
        # módulo para o porquê de cada passo não ser opcional.
        _verificar_optional_content(documento, entrada)
        metadados_removidos = _tinha_metadados(documento)
        _limpar_metadados(documento)
        acroform_removido = _tinha_acroform(documento)
        _remover_acroform(documento)
        anexos_removidos = _remover_anexos(documento)
        anotacoes_removidas, anotacoes_esvaziadas = _limpar_anotacoes(documento)
        miniaturas_removidas = _remover_miniaturas(documento)
        marcadores_removidos = _remover_marcadores(documento)
        javascript_removido = _remover_javascript(documento)

        documento.save(str(saida), garbage=4, deflate=True, clean=True)
    finally:
        documento.close()

    verificacao = verificar_redacao(
        saida,
        list(TODOS_DETECTORES),
        entidades_por_pagina,
        tarjas_manuais_na_tela=na_tela,
        paralelo=paralelo,
    )
    if not verificacao.aprovado:
        # Sem ``vazamento.detalhe`` no log: ele pode carregar conteúdo do
        # documento (ex.: nome de anexo embutido). O detalhe fica no
        # relatório devolvido a quem chamou; o log diz só onde e de que tipo.
        for vazamento in verificacao.vazamentos:
            _log.critical(
                "verificacao pos-redacao REPROVOU %s: origem=%s pagina=%s tipo=%s",
                saida,
                vazamento.origem,
                vazamento.pagina,
                vazamento.entity.type.name if vazamento.entity else None,
            )

    return RelatorioRedacao(
        total_entidades_tarjadas=total_tarjadas,
        total_entidades_publicadas=total_publicadas,
        total_redacoes_manuais=total_manuais,
        total_cpf_mascarado_sinalizados=total_cpf_mascarado_sinalizados,
        paginas_processadas=len(paginas_numeros),
        hash_original=_sha256_arquivo(entrada),
        hash_resultado=_sha256_arquivo(saida),
        metadados_removidos=metadados_removidos,
        acroform_removido=acroform_removido,
        anexos_removidos=anexos_removidos,
        javascript_removido=javascript_removido,
        verificacao=verificacao,
        anotacoes_removidas=anotacoes_removidas,
        anotacoes_esvaziadas=anotacoes_esvaziadas,
        miniaturas_removidas=miniaturas_removidas,
        marcadores_removidos=marcadores_removidos,
        anotacoes_removidas_pelo_revisor=anotacoes_removidas_pelo_revisor,
    )
