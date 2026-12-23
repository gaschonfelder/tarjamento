"""Endereço de IP do registro de assinatura eletrônica.

O Autentique (e outros: D4Sign, Clicksign, ZapSign) anexa ao documento o
registro de quem assinou, com o endereço de IP, que identifica a conexão da
pessoa. Pedido do Gabriel (23/12/2026): tarjar só o IP. Porta, latitude e
longitude, navegador e sistema ficam visíveis, por decisão dele.

Vale IPv4 e IPv6. Com rótulo ("Endereço de IP", "IP") logo antes, qualquer
endereço bem-formado entra. Sem rótulo colado, "3.3.90.39" é natureza de
despesa e "1.2.3.4" é numeração de cláusula: só entra o que tem cara
inequívoca de IP, e sai para revisão.

IP de rede interna (192.168.x.x, 10.x.x.x...) é de equipamento, igual em
milhares de redes, e não identifica pessoa: não é detectado.
"""

from __future__ import annotations

import ipaddress
import re

from ..entities import Entity, EntityType
from .base import Detector

__all__ = [
    "CONFIANCA_COM_ROTULO",
    "CONFIANCA_SEM_ROTULO",
    "detector_ip",
]

CONFIANCA_COM_ROTULO = 0.95
CONFIANCA_SEM_ROTULO = 0.7

# Entre o rótulo e o valor: espaço, dois-pontos e no máximo uma quebra.
_ENTRE = r"[ \t]*[:=\-]?[ \t]*\n?[ \t]*"
# Pode vir colado ao número: o OCR come o ": " de "Endereço de IP: 203...".
_ROTULO_IP = r"(?<!\w)(?:endere[cç]o[ \t]+(?:de[ \t]+)?)?IP(?:v[46])?(?![^\W\d])"
_ROTULO_IP_ANTES = re.compile(rf"(?i:{_ROTULO_IP}){_ENTRE}\Z")
_JANELA_ROTULO = 40

_IPV4 = re.compile(r"(?<![\w.,/-])\d{1,3}(?:\.\d{1,3}){3}(?![\w/-]|[.,]\d)")
# Leitura de OCR, aceita só com rótulo: espaço junto ao ponto, ou vírgula.
_IPV4_OCR = re.compile(r"\d{1,3}(?:[ \t]?[.,][ \t]?\d{1,3}){3}(?![\w/-]|[.,]\d)")
_ROTULO_IP_SOLTO = re.compile(rf"(?i:{_ROTULO_IP}){_ENTRE}(?=\d)")

# O fim pode ser um IPv4 ("::ffff:203.0.113.62"): entra inteiro ou não entra.
_IPV6 = re.compile(
    r"(?:(?<![\w:.])|(?<=\bIP))[0-9A-Fa-f:]{2,39}"
    r"(?:(?<=:)\d{1,3}(?:\.\d{1,3}){3})?(?![\w:]|\.\d)"
)
# O resto de um IPv6 partido na quebra de linha da coluna.
_RESTO_IPV6 = re.compile(r"[ \t]*\n[ \t]*([0-9A-Fa-f:]+)(?![\w:.,/-])")


# Escrito aqui em vez de usar ``is_private``, que inclui faixas a mais.
_REDES_INTERNAS = [
    ipaddress.ip_network(rede)
    for rede in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::/127",
        "fc00::/7",
        "fe80::/10",
    )
]


def _ip_valido(texto: str) -> bool:
    """Bem-formado e fora das redes internas."""
    try:
        ip = ipaddress.ip_address(texto)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not any(ip in rede for rede in _REDES_INTERNAS)


def _cara_de_ip(ipv4: str) -> bool:
    """Dois grupos de três dígitos: nem cláusula nem natureza de despesa."""
    return sum(len(grupo) == 3 for grupo in ipv4.split(".")) >= 2


def _rotulo_antes(texto: str, inicio: int) -> str | None:
    trecho = texto[max(0, inicio - _JANELA_ROTULO) : inicio]
    achado = _ROTULO_IP_ANTES.search(trecho)
    return " ".join(achado.group().strip(" \t\n:=-").split()) if achado else None


class _DetectorIp:
    entity_type = EntityType.ENDERECO_IP
    name = "endereco_ip"

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def _entidade(self, texto: str, inicio: int, fim: int) -> Entity:
        rotulo = _rotulo_antes(texto, inicio)
        return Entity(
            type=self.entity_type,
            start=inicio,
            end=fim,
            text=texto[inicio:fim],
            confidence=CONFIANCA_COM_ROTULO if rotulo else CONFIANCA_SEM_ROTULO,
            detector=self.name,
            context=rotulo,
            requires_review=rotulo is None,
        )

    def detect(self, texto: str) -> list[Entity]:
        spans: set[tuple[int, int]] = set()
        for m in _IPV4.finditer(texto):
            if _ip_valido(m.group()) and (
                _cara_de_ip(m.group()) or _rotulo_antes(texto, m.start())
            ):
                spans.add(m.span())
        for rotulo in _ROTULO_IP_SOLTO.finditer(texto):
            lido = _IPV4_OCR.match(texto, rotulo.end())
            if lido and _ip_valido(
                re.sub(r"[ \t]", "", lido.group()).replace(",", ".")
            ):
                spans.add(lido.span())
        for m in _IPV6.finditer(texto):
            fim = self._fim_ipv6(texto, m)
            if fim is not None:
                spans.add((m.start(), fim))
        # O IPv4 no fim de um IPv6 já está dentro dele.
        return [
            self._entidade(texto, i, f)
            for i, f in sorted(spans)
            if not any(a <= i and f <= b and (a, b) != (i, f) for a, b in spans)
        ]

    @staticmethod
    def _fim_ipv6(texto: str, m: re.Match[str]) -> int | None:
        """O fim do IPv6 que começa em ``m``, com a linha seguinte se for o resto."""
        corrida = m.group()
        # "::" e "a::b" soltos são pontuação; hora ("12:30") não é válida.
        if corrida.count(":") < 3 and not _rotulo_antes(texto, m.start()):
            return None
        if corrida.count(":") < 2:
            return None
        resto = _RESTO_IPV6.match(texto, m.end())
        if (
            resto
            and re.search(r"\d", resto.group(1))
            and _ip_valido(corrida + resto.group(1))
        ):
            return resto.end()
        return m.end() if _ip_valido(corrida) else None


detector_ip: Detector = _DetectorIp()
