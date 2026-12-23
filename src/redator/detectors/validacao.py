"""Link e código de validação de assinatura eletrônica.

O rodapé de assinatura eletrônica (1Doc/valida.ae, SEI, e outros) traz um
caminho de volta ao documento ORIGINAL, sem tarja: o "Link de validação"
(``https://valida.ae/...``), o código verificador e o CRC do SEI, e o hash
do original. Publicar o documento tarjado com esse caminho à mostra anula a
tarja. Pedido do Gabriel (17/12/2026): detectar e tarjar.

Dois tipos:

- ``LINK_VALIDACAO``: uma URL num domínio conhecido de validação, ou uma URL
  qualquer com uma palavra de validação logo antes (validação, autenticidade,
  conferir, verificar...). URL solta, sem esse contexto, não é tocada: o
  documento pode citar o site do órgão, e isso se publica.
- ``CODIGO_VALIDACAO``: o código verificador e o CRC do SEI, e "código de
  validação/autenticação: X". Também o código do próprio link, solto: o
  "Identificador" e o rodapé das páginas de auditoria do Autentique, que
  parecem hash mas remontam o link. Tarjado por padrão.
- ``HASH_ORIGINAL``: o hash do original (corrida de 32+ caracteres
  hexadecimais com letra e dígito, como o SHA256 do 1Doc). Só sugestão
  (decisão do Gabriel, 23/12/2026): não abre o original sozinho.

Uma URL ou um hash longo pode quebrar de linha na diagramação; a continuação
na linha seguinte entra junto quando é claramente o resto (só caracteres de
URL/hex, com dígito).
"""

from __future__ import annotations

import re

from ..entities import Entity, EntityType
from .base import Detector

__all__ = [
    "CONFIANCA_CODIGO",
    "CONFIANCA_LINK",
    "DETECTORES_VALIDACAO",
    "DOMINIOS_DE_VALIDACAO",
    "detector_codigo_validacao",
    "detector_link_validacao",
]

CONFIANCA_LINK = 0.95
CONFIANCA_CODIGO = 0.9

#: Domínios cujo link, por si só, leva ao documento original.
DOMINIOS_DE_VALIDACAO: tuple[str, ...] = (
    "valida.ae",
    "1doc.com.br",
    "1doc.app",
)

# Palavra de validação a até ~160 caracteres antes da URL.
_ANCORA_LINK = re.compile(
    r"(?i)valida[cç][aã]o|validar|validador|autenticidade|autentica[cç][aã]o|"
    r"autenticar|conferir|confer[eê]ncia|verificar|verifica[cç][aã]o|"
    r"verificador|documento_conferir|assinatura\s+eletr[oô]nica|"
    r"assinado\s+eletronicamente|assinado\s+digitalmente"
)
_JANELA_ANCORA = 160

_CHAR_URL = r"[A-Za-z0-9\-._~/?#\[\]@!$&'()*+,;=%:]"
_URL = re.compile(
    rf"(?<![\w@./])(?:https?://|www\.)?"
    rf"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{{2,}}(?::\d+)?(?:[/?#]{_CHAR_URL}*)?",
)
# Continuação de uma URL quebrada de linha: só caracteres de URL até o fim
# do token, com pelo menos um dígito (texto comum na linha seguinte não tem).
_CONTINUACAO_URL = re.compile(rf"[ \t]*\n[ \t]*({_CHAR_URL}+)(?=\s|$)")
# Pontuação que costuma colar no fim da URL e não faz parte dela.
_FINAL_SOLTO = ".,;:)]'\"!?"

_HEX = r"[0-9A-Fa-f]"
# Corrida hexadecimal longa, opcionalmente partida numa quebra de linha.
_HASH = re.compile(rf"(?<![\w/]){_HEX}{{8,}}(?:[ \t]*\n[ \t]*{_HEX}+)?(?![\w/])")
_TAMANHO_MINIMO_HASH = 32

# O que vem colado antes do código do link nas páginas do Autentique.
_ROTULO_DO_LINK = re.compile(r"(?i)(?:\bidentificador\s*:|\bautentique\.com\.br)\s*\Z")
_JANELA_ROTULO = 40

_CODIGO_ROTULADO = re.compile(
    r"(?i)(?P<rotulo>c[oó]digo\s+verificador|c[oó]digo\s+crc|"
    r"c[oó]digo\s+de\s+(?:valida[cç][aã]o|autentica[cç][aã]o|verifica[cç][aã]o|"
    r"autenticidade|acesso))"
    r"\s*(?:n[oº°]\.?\s*)?[:=]?\s*"
    r"(?P<codigo>(?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{3,}[A-Za-z0-9])"
)


def _host(url: str) -> str:
    sem_esquema = re.sub(r"^(?i:https?://)", "", url)
    return re.split(r"[/:?#]", sem_esquema, maxsplit=1)[0].lower()


def _dominio_de_validacao(host: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in DOMINIOS_DE_VALIDACAO)


def _codigo_do_link(texto: str, inicio: int, corrida: str) -> bool:
    """``True`` se a corrida hexadecimal é o código de um link de validação.

    Pelo rótulo colado antes dela, ou porque o link com esse código está na
    mesma página.
    """
    if _ROTULO_DO_LINK.search(texto[max(0, inicio - _JANELA_ROTULO) : inicio]):
        return True
    return any(
        corrida.lower() in re.sub(r"\s", "", entidade.text).lower()
        for entidade in detector_link_validacao.detect(texto)
    )


def _parece_url(url: str) -> bool:
    """Descarta o que o padrão de domínio pega sem ser URL ("Lei 14.063/2020")."""
    if re.match(r"(?i)https?://|www\.", url):
        return True
    host = _host(url)
    # Sem esquema: exige um TLD de letras e um caminho, ou domínio conhecido.
    return _dominio_de_validacao(host) or ("/" in url and not host[0].isdigit())


class _DetectorLinkValidacao:
    entity_type = EntityType.LINK_VALIDACAO
    name = "link_validacao"

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def detect(self, texto: str) -> list[Entity]:
        entidades: list[Entity] = []
        for m in _URL.finditer(texto):
            url = m.group()
            if not _parece_url(url):
                continue
            inicio, fim = m.start(), m.end()
            # A quebra de linha no meio do caminho (link longo).
            if any(c in url for c in "/?#"):
                cont = _CONTINUACAO_URL.match(texto, fim)
                if cont and re.search(r"\d", cont.group(1)):
                    fim = cont.end()
            while fim > inicio and texto[fim - 1] in _FINAL_SOLTO:
                fim -= 1
            host = _host(url)
            ancora = _ANCORA_LINK.search(texto, max(0, inicio - _JANELA_ANCORA), inicio)
            if not _dominio_de_validacao(host) and ancora is None:
                continue
            entidades.append(
                Entity(
                    type=self.entity_type,
                    start=inicio,
                    end=fim,
                    text=texto[inicio:fim],
                    confidence=CONFIANCA_LINK,
                    detector=self.name,
                    context=ancora.group() if ancora else host,
                )
            )
        return entidades


class _DetectorCodigoValidacao:
    """Hash (``HASH_ORIGINAL``) e código rotulado (``CODIGO_VALIDACAO``)."""

    entity_type = EntityType.CODIGO_VALIDACAO
    name = "codigo_validacao"

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def detect(self, texto: str) -> list[Entity]:
        entidades: list[Entity] = []
        vistos: set[tuple[int, int]] = set()
        for m in _HASH.finditer(texto):
            corrida = re.sub(r"\s", "", m.group())
            if (
                len(corrida) < _TAMANHO_MINIMO_HASH
                or not re.search(r"\d", corrida)
                or not re.search(r"[A-Fa-f]", corrida)
            ):
                continue
            # Continuação só se tiver dígito: "de", "cafe" na linha de baixo
            # são palavras, não o resto do hash.
            fim = m.end()
            if "\n" in m.group():
                resto = m.group().split("\n", 1)[1].strip()
                if not re.search(r"\d", resto):
                    fim = m.start() + m.group().index("\n")
                    while texto[fim - 1] in " \t":
                        fim -= 1
                    if fim - m.start() < _TAMANHO_MINIMO_HASH:
                        continue
            vistos.add((m.start(), fim))
            codigo = re.sub(r"\s", "", texto[m.start() : fim])
            do_link = _codigo_do_link(texto, m.start(), codigo)
            entidades.append(
                Entity(
                    type=self.entity_type if do_link else EntityType.HASH_ORIGINAL,
                    start=m.start(),
                    end=fim,
                    text=texto[m.start() : fim],
                    confidence=CONFIANCA_CODIGO,
                    detector=self.name,
                    context="código do link" if do_link else "hash",
                )
            )
        for m in _CODIGO_ROTULADO.finditer(texto):
            span = m.span("codigo")
            if span in vistos:
                continue
            entidades.append(
                Entity(
                    type=self.entity_type,
                    start=span[0],
                    end=span[1],
                    text=m.group("codigo"),
                    confidence=CONFIANCA_CODIGO,
                    detector=self.name,
                    context=" ".join(m.group("rotulo").split()),
                )
            )
        return entidades


detector_link_validacao = _DetectorLinkValidacao()
detector_codigo_validacao = _DetectorCodigoValidacao()

DETECTORES_VALIDACAO: list[Detector] = [
    detector_link_validacao,
    detector_codigo_validacao,
]
