"""Logradouro com número (Fase 21, A14).

O perfil sempre mandou tarjar ENDERECO, mas nada o detectava: o endereço
residencial era publicado se o revisor não fizesse tarja manual. Decisão do
Gabriel (11/12/2026): um detector simples, que só sinaliza para revisão.

Procura o tipo de logradouro (Rua, Av., Travessa…), um nome curto e o número
(ou ``s/n``), com o complemento logo depois (apto, casa, bloco, sala…). Não
tenta bairro, cidade nem CEP: o CEP tem detector próprio.

Tudo sai com confiança baixa e ``requires_review=True``. Endereço de órgão
público também casa, e é o revisor quem decide publicá-lo.
"""

from __future__ import annotations

import re

from ..entities import Entity, EntityType

__all__ = ["CONFIANCA_ENDERECO", "detector_endereco"]

CONFIANCA_ENDERECO = 0.5

# O tipo vale em qualquer caixa (RUA, Rua, rua); o nome continua exigindo
# maiúscula ou dígito, para "a rua estava fechada em 2025" não virar endereço.
_TIPO = (
    r"(?i:Rua|R\.|Avenida|Av\.?|Travessa|Tv\.|Trav\.|Alameda|Al\.|Pra[cç]a|P[cç]a\.|"
    r"Rodovia|Rod\.|Estrada|Estr\.|Largo|Viela|Beco|Servid[aã]o)"
)
# Palavra do nome: começa com maiúscula ou dígito, ou é conectivo minúsculo.
_PALAVRA = r"(?:[A-ZÁ-Ú0-9][\wÀ-ú.'-]*|d[aeo]s?|e)"
_NOME = rf"{_PALAVRA}(?:[ \t]+{_PALAVRA}){{0,7}}"
_NUMERO = r"(?i:n[o°º]\.?\s*|n\.\s*|n[uú]mero\s*)?(?:\d{1,5}[A-Za-z]?|s/n[o°º]?)"
_COMPLEMENTO = (
    r"(?:[,\s-]+(?:apto\.?|apartamento|ap\.|casa|bloco|bl\.|sala|conj\.?|"
    r"conjunto|lote|quadra|qd\.|andar|fundos)\s*[\w-]+)*"
)
_PADRAO_ENDERECO = re.compile(
    rf"(?<![^\W_]){_TIPO}[ \t]+{_NOME}\s*,?\s*{_NUMERO}(?![^\W_]){_COMPLEMENTO}",
)


class _DetectorEndereco:
    entity_type = EntityType.ENDERECO
    name = "endereco_logradouro"

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.entity_type.name})"

    def detect(self, texto: str) -> list[Entity]:
        return [
            Entity(
                type=self.entity_type,
                start=m.start(),
                end=m.end(),
                text=m.group(),
                confidence=CONFIANCA_ENDERECO,
                detector=self.name,
                requires_review=True,
            )
            for m in _PADRAO_ENDERECO.finditer(texto)
        ]


detector_endereco = _DetectorEndereco()
