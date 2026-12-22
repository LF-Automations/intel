"""Normalização conservadora da identidade de empresas e produtos."""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit


class IdentityError(ValueError):
    """Nome ou domínio de concorrente inválido/ambíguo."""


def normalize_name(value: str) -> str:
    if not isinstance(value, str):
        raise IdentityError("O nome precisa ser um texto.")
    value = unicodedata.normalize("NFKC", value).strip()
    if not value or len(value) > 160:
        raise IdentityError("O nome precisa ter entre 1 e 160 caracteres.")
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        raise IdentityError("O nome contém caracteres de controle.")
    folded = unicodedata.normalize("NFKD", value.casefold())
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    key = re.sub(r"[\W_]+", " ", folded, flags=re.UNICODE).strip()
    if not key:
        raise IdentityError("O nome não contém caracteres identificáveis.")
    return key


def normalize_domain(value: str | None) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise IdentityError("O domínio precisa ser um texto.")
    raw = value.strip()
    if len(raw) > 2048 or any(unicodedata.category(ch).startswith("C") for ch in raw):
        raise IdentityError("O domínio é inválido ou longo demais.")
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urlsplit(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise IdentityError("Informe um domínio ou URL HTTP(S).")
        if parsed.username is not None or parsed.password is not None:
            raise IdentityError("URLs com usuário ou senha não são aceitas.")
        _ = parsed.port  # força validação de porta, mesmo que ela não componha a identidade
        host = parsed.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, IdentityError):
            raise
        raise IdentityError("Domínio inválido.") from None
    if host.startswith("www."):
        host = host[4:]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise IdentityError("Informe um domínio DNS, não um endereço IP.")
    if len(host) > 253 or "." not in host:
        raise IdentityError("Informe um domínio completo, como exemplo.com.br.")
    labels = host.split(".")
    if any(
        not label or len(label) > 63
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
        for label in labels
    ):
        raise IdentityError("O domínio contém rótulos inválidos.")
    return host
