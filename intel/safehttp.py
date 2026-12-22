"""Cliente HTTP seguro (somente biblioteca padrão).

Protege contra SSRF e abuso de recursos:
  - só esquemas, portas e hosts permitidos pela política; sem usuário:senha na URL;
  - resolve o nome e BLOQUEIA se qualquer endereço for privado, local, link-local,
    reservado ou de metadados de nuvem; conecta no IP JÁ validado (sem nova
    resolução, o que fecha a brecha de DNS rebinding) e, em HTTPS, valida o
    certificado e o nome do servidor;
  - redirecionamentos são seguidos manualmente (com limite) e revalidados a cada salto;
  - limite de tamanho APÓS a descompressão, tempo total e tipos de conteúdo permitidos.
"""

import http.client
import ipaddress
import json
import socket
import ssl
import time
import zlib
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit


class HttpError(Exception):
    """Base dos erros do cliente; a mensagem é própria para o usuário."""


class HttpBlocked(HttpError):
    """A política de segurança impediu a requisição."""


class HttpTooLarge(HttpError):
    pass


class HttpContentTypeError(HttpError):
    pass


class HttpStatusError(HttpError):
    def __init__(self, status: int, url: str, headers=None, body: bytes = b""):
        super().__init__(f"HTTP {status} em {url}")
        self.status = status
        self.headers = {str(key).lower(): str(value) for key, value in (headers or {}).items()}
        # Corpo de erro limitado e opcional. Consumidores específicos podem
        # extrair mensagens estruturadas sem imprimir respostas arbitrárias.
        self.body = body if isinstance(body, bytes) else b""


@dataclass(frozen=True)
class HttpPolicy:
    allowed_schemes: tuple = ("https",)
    allowed_ports: tuple = (80, 443)
    allowed_hosts: frozenset | None = None      # None = qualquer host público
    allowed_content_types: tuple = ("application/json",)
    max_bytes: int = 2_000_000                  # medido DEPOIS de descomprimir
    timeout: float = 15.0                       # por operação de rede
    total_timeout: float = 30.0                 # limite do download inteiro
    max_redirects: int = 3
    allow_private_ips: bool = False             # SOMENTE para testes locais
    user_agent: str = "intel-pesquisa-pessoal/0.1"


@dataclass(frozen=True)
class Response:
    status: int
    url: str
    content_type: str
    body: bytes
    headers: dict | None = None


# --- validação de endereços -----------------------------------------------------

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_SEIS_PARA_QUATRO = ipaddress.ip_network("2002::/16")


def ip_is_public(ip) -> bool:
    """True só para endereços globalmente roteáveis (nada de rede interna)."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip_is_public(ip.ipv4_mapped)
        if ip in _NAT64:
            return ip_is_public(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip in _SEIS_PARA_QUATRO:
            return ip_is_public(ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF))
    return bool(ip.is_global) and not ip.is_multicast and not ip.is_unspecified


def _resolver_e_validar(host, port, allow_private, resolver):
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise HttpError(f"Não foi possível resolver o endereço '{host}'.") from exc
    if not infos:
        raise HttpError(f"Não foi possível resolver o endereço '{host}'.")
    validos = []
    for familia, tipo, proto, _canon, sockaddr in infos:
        ip = ipaddress.ip_address(str(sockaddr[0]).split("%")[0])
        if not allow_private and not ip_is_public(ip):
            raise HttpBlocked(
                f"Endereço bloqueado: '{host}' aponta para {ip} (rede privada, local ou reservada)."
            )
        validos.append((familia, tipo, proto, sockaddr))
    return validos


def _connect_validated(host, port, timeout, allow_private, resolver, on_request_start=None):
    """Resolve/valida antes e sinaliza imediatamente antes do primeiro connect()."""
    ultimo_erro = None
    for familia, tipo, proto, sockaddr in _resolver_e_validar(host, port, allow_private, resolver):
        try:
            sock = socket.socket(familia, tipo, proto)
        except OSError as exc:
            ultimo_erro = exc
            continue
        try:
            sock.settimeout(timeout)
            if on_request_start is not None:
                on_request_start()
                # Este helper pode tentar outro IP se connect() falhar; o callback
                # recebido por fetch() é idempotente para toda a operação HTTP.
                on_request_start = None
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            ultimo_erro = exc
            try:
                sock.close()
            except OSError:
                pass
        except BaseException:
            try:
                sock.close()
            except OSError:
                pass
            raise
    raise HttpError(f"Falha ao conectar em '{host}': {ultimo_erro}")


class _PlainConn(http.client.HTTPConnection):
    def __init__(self, host, port, *, timeout, allow_private, resolver, on_request_start=None):
        super().__init__(host, port, timeout=timeout)
        self._allow_private = allow_private
        self._resolver = resolver
        self._on_request_start = on_request_start

    def connect(self):
        args = (self.host, self.port, self.timeout, self._allow_private, self._resolver)
        if self._on_request_start is None:
            self.sock = _connect_validated(*args)
        else:
            self.sock = _connect_validated(*args, on_request_start=self._on_request_start)


class _TlsConn(http.client.HTTPSConnection):
    def __init__(self, host, port, *, timeout, allow_private, resolver, on_request_start=None):
        contexto = ssl.create_default_context()  # verifica certificado e nome
        super().__init__(host, port, timeout=timeout, context=contexto)
        self._tls = contexto
        self._allow_private = allow_private
        self._resolver = resolver
        self._on_request_start = on_request_start

    def connect(self):
        args = (self.host, self.port, self.timeout, self._allow_private, self._resolver)
        if self._on_request_start is None:
            sock = _connect_validated(*args)
        else:
            sock = _connect_validated(*args, on_request_start=self._on_request_start)
        self.sock = self._tls.wrap_socket(sock, server_hostname=self.host)


# --- validação de URL -------------------------------------------------------------

def _validar_url(url: str, policy: HttpPolicy):
    if len(url) > 2048:
        raise HttpBlocked("URL longa demais.")
    if any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise HttpBlocked("URL com espaços ou caracteres de controle.")
    partes = urlsplit(url)
    if partes.scheme not in policy.allowed_schemes:
        raise HttpBlocked(f"Esquema não permitido: '{partes.scheme or '(vazio)'}'.")
    if not partes.hostname:
        raise HttpBlocked("URL sem host.")
    if partes.username is not None or partes.password is not None:
        raise HttpBlocked("URLs com usuário e senha não são permitidas.")
    try:
        porta = partes.port
    except ValueError:
        raise HttpBlocked("Porta inválida na URL.") from None
    porta_efetiva = porta or (443 if partes.scheme == "https" else 80)
    if porta_efetiva not in policy.allowed_ports:
        raise HttpBlocked(f"Porta não permitida: {porta_efetiva}.")
    try:
        host = partes.hostname.lower().encode("idna").decode("ascii")
    except UnicodeError:
        raise HttpBlocked("Nome de host inválido.") from None
    if policy.allowed_hosts is not None and host not in policy.allowed_hosts:
        raise HttpBlocked(f"Host não permitido por esta política: '{host}'.")
    return partes, host, porta_efetiva


# --- leitura limitada ---------------------------------------------------------------

def _ler_limitado(resp, max_bytes: int, prazo: float) -> bytes:
    codificacao = (resp.getheader("Content-Encoding") or "identity").strip().lower()
    if codificacao in ("gzip", "x-gzip"):
        descompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif codificacao in ("identity", ""):
        descompressor = None
    else:
        raise HttpError(f"Codificação de conteúdo não suportada: '{codificacao}'.")
    declarado = resp.getheader("Content-Length")
    if declarado and declarado.isdigit() and int(declarado) > max_bytes:
        raise HttpTooLarge(f"Resposta maior que o limite de {max_bytes} bytes.")
    saida = bytearray()
    bruto = 0
    while True:
        if time.monotonic() > prazo:
            raise HttpError("Tempo total excedido durante o download.")
        bloco = resp.read(65536)
        if not bloco:
            break
        bruto += len(bloco)
        if bruto > max_bytes:
            raise HttpTooLarge(f"Resposta maior que o limite de {max_bytes} bytes.")
        if descompressor is None:
            saida += bloco
        else:
            try:
                saida += descompressor.decompress(bloco, max_bytes + 1 - len(saida))
            except zlib.error as exc:
                raise HttpError("Conteúdo comprimido inválido.") from exc
            if descompressor.unconsumed_tail:
                raise HttpTooLarge(f"Resposta descomprimida maior que {max_bytes} bytes.")
        if len(saida) > max_bytes:
            raise HttpTooLarge(f"Resposta descomprimida maior que {max_bytes} bytes.")
    return bytes(saida)


# --- API pública -----------------------------------------------------------------------

def fetch(
    url: str, policy: HttpPolicy | None = None, *, headers=None, resolver=None,
    method: str = "GET", body: bytes | None = None, on_request_start=None,
) -> Response:
    """Requisição HTTP segura; on_request_start roda após validação, antes de TCP connect."""
    policy = policy or HttpPolicy()
    method = method.upper() if isinstance(method, str) else ""
    if method not in {"GET", "POST"}:
        raise HttpBlocked("Método HTTP não permitido por esta política.")
    if method == "GET" and body is not None:
        raise HttpBlocked("GET não aceita corpo nesta política.")
    if method == "POST" and not isinstance(body, (bytes, bytearray)):
        raise HttpBlocked("POST exige corpo em bytes.")
    if method == "POST" and policy.max_redirects != 0:
        raise HttpBlocked("POST exige política sem redirecionamentos.")
    if on_request_start is not None and not callable(on_request_start):
        raise HttpBlocked("Callback de início de requisição inválido.")
    request_started = False

    def notify_request_start():
        nonlocal request_started
        if request_started:
            return
        if on_request_start is not None:
            on_request_start()
        request_started = True

    callback = notify_request_start if on_request_start is not None else None
    resolver = resolver or socket.getaddrinfo
    prazo = time.monotonic() + policy.total_timeout
    atual = url
    esquema_inicial = None
    for _salto in range(policy.max_redirects + 1):
        partes, host, porta = _validar_url(atual, policy)
        if esquema_inicial is None:
            esquema_inicial = partes.scheme
        elif esquema_inicial == "https" and partes.scheme != "https":
            raise HttpBlocked("Redirecionamento de HTTPS para HTTP bloqueado.")
        classe = _TlsConn if partes.scheme == "https" else _PlainConn
        conn_kwargs = {
            "timeout": policy.timeout,
            "allow_private": policy.allow_private_ips,
            "resolver": resolver,
        }
        if callback is not None:
            conn_kwargs["on_request_start"] = callback
        conn = classe(host, porta, **conn_kwargs)
        try:
            alvo = (partes.path or "/") + (f"?{partes.query}" if partes.query else "")
            cabecalhos = {
                "User-Agent": policy.user_agent,
                "Accept": ", ".join(policy.allowed_content_types),
                "Accept-Encoding": "gzip",
                "Connection": "close",
            }
            cabecalhos.update(headers or {})
            try:
                conn.request(method, alvo, body=body, headers=cabecalhos)
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                raise HttpError(f"Erro de rede em '{host}': {exc}") from exc
            if resp.status in (301, 302, 303, 307, 308):
                if method != "GET":
                    raise HttpBlocked("Redirecionamento de POST não é permitido.")
                destino = resp.getheader("Location")
                if not destino:
                    raise HttpError("Redirecionamento sem destino.")
                atual = urljoin(atual, destino)
                continue
            if resp.status != 200:
                # Muitos serviços REST retornam detalhes úteis em JSON no corpo
                # de erros 4xx/5xx. Capture no máximo 4 KiB, respeitando gzip,
                # o prazo total e os mesmos limites de leitura do cliente.
                error_body = b""
                try:
                    error_body = _ler_limitado(resp, min(policy.max_bytes, 4096), prazo)
                except (HttpError, OSError, http.client.HTTPException):
                    # O status original tem precedência sobre falhas ao ler o
                    # corpo diagnóstico; consumidores recebem body vazio.
                    error_body = b""
                raise HttpStatusError(
                    resp.status, atual, dict(resp.getheaders()), body=error_body
                )
            tipo = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if tipo not in policy.allowed_content_types:
                raise HttpContentTypeError(
                    f"Tipo de conteúdo não permitido: '{tipo or '(vazio)'}'.")
            try:
                corpo = _ler_limitado(resp, policy.max_bytes, prazo)
            except (OSError, http.client.HTTPException) as exc:
                raise HttpError(f"Erro de rede em '{host}': {exc}") from exc
            return Response(
                status=200, url=atual, content_type=tipo, body=corpo,
                headers={str(key).lower(): str(value) for key, value in resp.getheaders()},
            )
        finally:
            conn.close()
    if policy.max_redirects == 0:
        raise HttpBlocked("Redirecionamentos não são permitidos por esta política.")
    raise HttpBlocked(f"Redirecionamentos demais (máximo {policy.max_redirects}).")


def get_json(url: str, policy: HttpPolicy | None = None, **kwargs):
    """GET seguro que devolve o JSON já convertido."""
    resposta = fetch(url, policy, **kwargs)
    try:
        return json.loads(resposta.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HttpError("A resposta não é um JSON válido.") from exc


def post_json(url: str, payload: dict, policy: HttpPolicy | None = None, *, headers=None,
              resolver=None, on_request_start=None):
    """Envia JSON por POST usando a mesma política rígida de DNS/TLS/SSRF de fetch()."""
    try:
        corpo = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HttpError("O corpo da requisição não pôde ser serializado como JSON.") from exc
    if len(corpo) > 65536:
        raise HttpTooLarge("Corpo JSON de requisição excede 64 KiB.")
    cabecalhos = {"Content-Type": "application/json", "Accept": "application/json"}
    cabecalhos.update(headers or {})
    request_options = {}
    if on_request_start is not None:
        request_options["on_request_start"] = on_request_start
    resposta = fetch(
        url, policy, headers=cabecalhos, resolver=resolver, method="POST", body=corpo,
        **request_options,
    )
    try:
        return json.loads(resposta.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HttpError("A resposta POST não contém JSON válido.") from exc
