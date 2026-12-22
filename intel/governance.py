"""Portão único para qualquer chamada a provedores externos.

Regras:
  1. sem autorização individual -> não chama;
  2. sem chave, quando o provedor exige -> não chama;
  3. cota local rígida: ao esgotar, interrompe. Nunca paga e nunca troca de
     provedor sozinho (não existe fallback automático).
Falhas de rede também gastam cota (conservador: o provedor pode ter contado).

authorize() deve ser chamada ANTES de cada requisição e fora de qualquer
transação aberta.
"""

import os
from datetime import datetime, timedelta, timezone

from intel.db import transaction
from intel.providers import REGISTRY, WINDOWS, get_spec

_FMT = "%Y-%m-%dT%H:%M:%SZ"


class GovernanceError(Exception):
    """Base dos erros do portão; a mensagem é própria para o usuário."""


class ProviderNotAuthorized(GovernanceError):
    pass


class MissingApiKey(GovernanceError):
    pass


class QuotaExceeded(GovernanceError):
    pass


class ProviderCoolingDown(GovernanceError):
    pass


def _agora(now):
    return now if now is not None else datetime.now(timezone.utc)


def _ts(dt) -> str:
    return dt.strftime(_FMT)


# --- autorização individual ---------------------------------------------------

def set_enabled(conn, name: str, enabled: bool, now=None) -> None:
    get_spec(name)
    with transaction(conn):
        conn.execute(
            "INSERT INTO provider_consent(provider, enabled, changed_at) VALUES (?, ?, ?) "
            "ON CONFLICT(provider) DO UPDATE SET "
            "enabled = excluded.enabled, changed_at = excluded.changed_at",
            (name, int(enabled), _ts(_agora(now))),
        )


def is_enabled(conn, name: str) -> bool:
    get_spec(name)
    linha = conn.execute(
        "SELECT enabled FROM provider_consent WHERE provider = ?", (name,)
    ).fetchone()
    return bool(linha and linha["enabled"])


def enabled_providers(conn, kind=None) -> list:
    """Nomes dos provedores autorizados (opcionalmente de um tipo)."""
    return [
        nome for nome, spec in sorted(REGISTRY.items())
        if (kind is None or spec.kind == kind) and is_enabled(conn, nome)
    ]


# --- cota local -----------------------------------------------------------------

def used(conn, name: str, unit: str, window: str, now=None) -> int:
    """Quanto da unidade foi gasto na janela móvel que termina agora."""
    corte = _ts(_agora(now) - timedelta(seconds=WINDOWS[window]))
    linha = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM usage_event "
        "WHERE provider = ? AND unit = ? AND occurred_at > ?",
        (name, unit, corte),
    ).fetchone()
    return linha[0]


def usage_summary(conn, name: str, now=None) -> list:
    """Uma linha por limite local: unidade, janela, usado e máximo."""
    spec = get_spec(name)
    return [
        {
            "unit": limit.unit,
            "window": limit.window,
            "used": used(conn, name, limit.unit, limit.window, now),
            "maximum": limit.maximum,
        }
        for limit in spec.limits
    ]


def cooldown_remaining(conn, name: str, now=None) -> int:
    """Segundos restantes do cooldown persistido; zero quando disponível."""
    get_spec(name)
    row = conn.execute(
        "SELECT blocked_until FROM provider_cooldown WHERE provider=?", (name,)
    ).fetchone()
    if row is None:
        return 0
    try:
        until = datetime.strptime(row["blocked_until"], _FMT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return 0
    return max(0, int((until - _agora(now)).total_seconds() + 0.999))


def cooldown_info(conn, name: str):
    get_spec(name)
    return conn.execute(
        "SELECT blocked_until, reason FROM provider_cooldown WHERE provider=?", (name,)
    ).fetchone()


def defer_provider(conn, name: str, seconds: int, reason: str, now=None) -> None:
    """Persiste a pausa exigida pelo provedor; nunca reduz uma pausa existente."""
    get_spec(name)
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
        raise ValueError("seconds precisa ser um inteiro positivo")
    if seconds > 7 * 86400:
        raise ValueError("cooldown maior que sete dias foi recusado")
    current = _agora(now)
    until = _ts(current + timedelta(seconds=seconds))
    with transaction(conn):
        existing = conn.execute(
            "SELECT blocked_until FROM provider_cooldown WHERE provider=?", (name,)
        ).fetchone()
        if existing and existing["blocked_until"] > until:
            until = existing["blocked_until"]
        conn.execute(
            "INSERT INTO provider_cooldown(provider, blocked_until, reason, updated_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(provider) DO UPDATE SET "
            "blocked_until=excluded.blocked_until, reason=excluded.reason, updated_at=excluded.updated_at",
            (name, until, str(reason or "")[:500], _ts(current)),
        )


def authorize(conn, name: str, costs: dict, *, investigation_id=None,
              note: str = "", now=None, environ=None) -> None:
    """Autoriza (e já registra) um gasto. Levanta GovernanceError se não puder.

    costs: {"request": 1} ou {"request": 1, "token": 3000} etc.
    Tudo ou nada: se qualquer unidade estourar o limite, nada é registrado.
    """
    spec = get_spec(name)
    environ = os.environ if environ is None else environ
    if not costs:
        raise ValueError("costs não pode ser vazio")
    for unit, amount in costs.items():
        if unit not in spec.units:
            raise ValueError(f"'{name}' não tem a unidade '{unit}'")
        if not isinstance(amount, int) or amount <= 0:
            raise ValueError("cada custo precisa ser um inteiro positivo")

    if not is_enabled(conn, name):
        raise ProviderNotAuthorized(
            f"O provedor '{name}' não está autorizado. "
            f"Autorize com: python -m intel provider enable {name}"
        )
    if spec.key_env and not environ.get(spec.key_env, "").strip():
        raise MissingApiKey(
            f"Falta a chave de '{name}': defina a variável de ambiente {spec.key_env}."
        )

    remaining = cooldown_remaining(conn, name, now)
    if remaining:
        info = cooldown_info(conn, name)
        reason = f" Motivo: {info['reason']}." if info and info['reason'] else ""
        raise ProviderCoolingDown(
            f"O provedor '{name}' exige uma pausa de aproximadamente {remaining} segundo(s)."
            f" Aguarde antes de executar outra consulta.{reason}"
        )

    agora = _agora(now)
    with transaction(conn):
        for unit, amount in costs.items():
            for limit in spec.limits:
                if limit.unit != unit:
                    continue
                ja_usado = used(conn, name, unit, limit.window, agora)
                if ja_usado + amount > limit.maximum:
                    raise QuotaExceeded(
                        f"Cota local de '{name}' esgotada: {ja_usado} de "
                        f"{limit.maximum} {unit} usados na janela '{limit.window}' "
                        f"(pedido: {amount}). Chamada interrompida."
                    )
        for unit, amount in costs.items():
            conn.execute(
                "INSERT INTO usage_event(provider, unit, amount, occurred_at, "
                "investigation_id, note) VALUES (?, ?, ?, ?, ?, ?)",
                (name, unit, amount, _ts(agora), investigation_id, note),
            )
