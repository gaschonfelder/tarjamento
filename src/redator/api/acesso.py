"""Quem pode usar a ferramenta: login HTTP Basic com uma credencial comum.

O desenho já separa as três perguntas, para a troca futura por usuários
individuais (ou AD) mexer só aqui:

- :class:`Acesso` — de onde vem a credencial esperada (hoje, o ambiente);
- :func:`ler_basic` — como ela chega na requisição (hoje, ``Authorization``);
- :func:`autenticar` — se o par confere, devolvendo um :class:`Usuario`.

Regras que não dependem do método de login, e por isso ficam na API e na
subida (``redator.api.app``/``redator.api.servidor``):

- sem senha configurada, só loopback é atendido — a subida fora de loopback
  é recusada, e uma requisição de outro IP recebe 403;
- a senha nunca vai para log, mensagem de erro, ``repr`` nem para o
  processo filho dos jobs (``Config`` não a carrega).
"""

from __future__ import annotations

import base64
import binascii
import os
import secrets
from dataclasses import dataclass, field

__all__ = [
    "USUARIO_PADRAO",
    "Acesso",
    "ErroDeConfiguracao",
    "Usuario",
    "autenticar",
    "exigir_senha_fora_de_loopback",
    "ler_basic",
]

USUARIO_PADRAO = "redator"


class ErroDeConfiguracao(RuntimeError):
    """A combinação de bind e credenciais não é segura para subir."""


@dataclass(frozen=True, slots=True)
class Usuario:
    """Quem passou pelo login. Hoje só o nome da credencial comum."""

    nome: str


@dataclass(frozen=True, slots=True)
class Acesso:
    """A credencial esperada. ``senha`` vazia ou ``None`` = login desligado."""

    usuario: str = USUARIO_PADRAO
    senha: str | None = field(default=None, repr=False)

    @classmethod
    def do_ambiente(cls) -> Acesso:
        usuario = os.environ.get("REDATOR_USUARIO", "").strip() or USUARIO_PADRAO
        senha = os.environ.get("REDATOR_SENHA") or None
        return cls(usuario=usuario, senha=senha)

    @property
    def ativo(self) -> bool:
        return bool(self.senha)


def exigir_senha_fora_de_loopback(exposto_na_rede: bool, acesso: Acesso) -> None:
    """Recusa a combinação "aberto na rede e sem senha"."""
    if exposto_na_rede and not acesso.ativo:
        raise ErroDeConfiguracao(
            "REDATOR_API_HOST aponta para fora da maquina, mas REDATOR_SENHA nao"
            " esta definida: a API serve o valor real dos dados pessoais"
            " detectados e nao pode ficar aberta na rede sem login. Defina"
            " REDATOR_SENHA (e, se quiser, REDATOR_USUARIO) ou use 127.0.0.1."
        )


def ler_basic(cabecalho: str | None) -> tuple[str, str] | None:
    """``(usuario, senha)`` de um ``Authorization: Basic ...``, ou ``None``."""
    if not cabecalho:
        return None
    esquema, _, valor = cabecalho.partition(" ")
    if esquema.lower() != "basic" or not valor:
        return None
    try:
        decodificado = base64.b64decode(valor.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None
    usuario, separador, senha = decodificado.partition(":")
    if not separador:
        return None
    return usuario, senha


def autenticar(usuario: str, senha: str, acesso: Acesso) -> Usuario | None:
    """Confere o par em tempo constante. ``None`` se não conferir.

    As duas comparações rodam sempre, mesmo com o usuário errado, para o
    tempo de resposta não dizer qual das duas partes falhou.
    """
    if not acesso.senha:
        return None
    usuario_ok = secrets.compare_digest(
        usuario.encode("utf-8"), acesso.usuario.encode("utf-8")
    )
    senha_ok = secrets.compare_digest(
        senha.encode("utf-8"), acesso.senha.encode("utf-8")
    )
    return Usuario(nome=usuario) if usuario_ok and senha_ok else None
