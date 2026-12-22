import gzip
import http.server
import ipaddress
import json
import socket
import sqlite3
import threading
import unittest
from unittest import mock

from intel import safehttp
from intel.safehttp import (HttpBlocked, HttpContentTypeError, HttpError,
                            HttpPolicy, HttpStatusError, HttpTooLarge, fetch,
                            get_json, ip_is_public)

JSON = b'{"ok": true}'


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _enviar(self, status, corpo=b"", tipo="application/json", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        for chave, valor in (extra or {}).items():
            self.send_header(chave, valor)
        self.end_headers()
        self.wfile.write(corpo)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.server.received_method = "POST"
        self.server.received_body = self.rfile.read(length)
        if self.path == "/redir-post":
            self._enviar(302, extra={"Location": "/json"})
        elif self.path == "/error-json":
            body = json.dumps({"error": {"message": "Invalid request schema"}}).encode()
            self._enviar(400, body)
        else:
            self._enviar(200, JSON)

    def do_GET(self):
        rota = self.path
        if rota == "/json":
            self._enviar(200, JSON)
        elif rota == "/json-charset":
            self._enviar(200, JSON, tipo="application/json; charset=UTF-8")
        elif rota == "/texto":
            self._enviar(200, b"oi", tipo="text/plain")
        elif rota == "/404":
            self._enviar(404, b"{}")
        elif rota == "/429":
            self._enviar(429, b"{}")
        elif rota == "/redir":
            self._enviar(302, extra={"Location": "/json"})
        elif rota == "/loop":
            self._enviar(302, extra={"Location": "/loop"})
        elif rota == "/para-fora":
            self._enviar(302, extra={"Location": "http://outro.exemplo/x"})
        elif rota == "/para-interno":
            self._enviar(302, extra={"Location": "http://169.254.169.254/latest/meta-data/"})
        elif rota == "/grande":
            self._enviar(200, b"x" * 5000)
        elif rota == "/gzip":
            self._enviar(200, gzip.compress(JSON), extra={"Content-Encoding": "gzip"})
        elif rota == "/bomba":
            self._enviar(200, gzip.compress(b"0" * 5_000_000),
                         extra={"Content-Encoding": "gzip"})
        elif rota == "/br":
            self._enviar(200, JSON, extra={"Content-Encoding": "br"})
        elif rota == "/gzip-invalido":
            self._enviar(200, b"isto nao e gzip", extra={"Content-Encoding": "gzip"})
        else:
            self._enviar(404, b"{}")


class ServidorLocal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.porta = cls.servidor.server_address[1]
        threading.Thread(target=cls.servidor.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()
        cls.servidor.server_close()

    def url(self, rota):
        return f"http://127.0.0.1:{self.porta}{rota}"

    def politica(self, **mudancas):
        base = dict(allowed_schemes=("http",), allowed_ports=(self.porta,),
                    allow_private_ips=True)
        base.update(mudancas)
        return HttpPolicy(**base)


class TestFluxoNormal(ServidorLocal):
    def test_json_simples(self):
        resposta = fetch(self.url("/json"), self.politica())
        self.assertEqual(resposta.status, 200)
        self.assertEqual(resposta.body, JSON)

    def test_content_type_com_charset_e_aceito(self):
        self.assertEqual(get_json(self.url("/json-charset"), self.politica()), {"ok": True})

    def test_gzip_pequeno_e_descomprimido(self):
        self.assertEqual(get_json(self.url("/gzip"), self.politica()), {"ok": True})

    def test_redirecionamento_valido_e_seguido(self):
        calls = []
        self.assertEqual(
            get_json(self.url("/redir"), self.politica(), on_request_start=lambda: calls.append("start")),
            {"ok": True},
        )
        self.assertEqual(calls, ["start"])

    def test_callback_ocorre_depois_do_timeout_e_imediatamente_antes_do_connect(self):
        from intel.safehttp import _connect_validated
        events = []
        fake_socket = mock.Mock()
        fake_socket.settimeout.side_effect = lambda _value: events.append("timeout")
        fake_socket.connect.side_effect = lambda _address: events.append("connect")
        resolved = lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
        ]
        with mock.patch("intel.safehttp.socket.socket", return_value=fake_socket):
            result = _connect_validated(
                "example.com", 443, 5, False, resolved,
                on_request_start=lambda: events.append("start"),
            )
        self.assertIs(result, fake_socket)
        self.assertEqual(events, ["timeout", "start", "connect"])

    def test_callback_nao_dispara_se_dns_falhar(self):
        calls = []
        def resolver(host, port, type=0):
            raise socket.gaierror("sem DNS")
        with self.assertRaises(HttpError):
            fetch(
                "https://example.com/", HttpPolicy(), resolver=resolver,
                on_request_start=lambda: calls.append("start"),
            )
        self.assertEqual(calls, [])

    def test_falha_ao_registrar_tentativa_impede_conexao_e_fecha_socket(self):
        from intel.safehttp import _connect_validated
        fake_socket = mock.Mock()
        resolved = lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
        ]
        def mark_attempt():
            raise sqlite3.OperationalError("database is locked")
        with mock.patch("intel.safehttp.socket.socket", return_value=fake_socket):
            with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                _connect_validated(
                    "example.com", 443, 5, False, resolved, on_request_start=mark_attempt,
                )
        fake_socket.connect.assert_not_called()
        fake_socket.close.assert_called_once()

    def test_post_json_seguro(self):
        resposta = safehttp.post_json(
            self.url("/json"), {"query": "invoice"}, self.politica(max_redirects=0),
        )
        self.assertEqual(resposta, {"ok": True})
        self.assertEqual(self.servidor.received_method, "POST")
        self.assertEqual(json.loads(self.servidor.received_body), {"query": "invoice"})

    def test_status_de_erro_preserva_corpo_json_limitado(self):
        with self.assertRaises(HttpStatusError) as ctx:
            safehttp.post_json(
                self.url("/error-json"), {"query": "invoice"},
                self.politica(max_redirects=0),
            )
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(
            json.loads(ctx.exception.body.decode("utf-8")),
            {"error": {"message": "Invalid request schema"}},
        )


class TestLimitesEErros(ServidorLocal):
    def test_tipo_de_conteudo_nao_permitido(self):
        with self.assertRaises(HttpContentTypeError):
            fetch(self.url("/texto"), self.politica())

    def test_status_nao_200(self):
        with self.assertRaises(HttpStatusError) as ctx:
            fetch(self.url("/404"), self.politica())
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(HttpStatusError) as ctx:
            fetch(self.url("/429"), self.politica())
        self.assertEqual(ctx.exception.status, 429)

    def test_corpo_maior_que_o_limite(self):
        with self.assertRaises(HttpTooLarge):
            fetch(self.url("/grande"), self.politica(max_bytes=1000))

    def test_bomba_de_descompressao_e_barrada(self):
        with self.assertRaises(HttpTooLarge):
            fetch(self.url("/bomba"), self.politica(max_bytes=1_000_000))

    def test_codificacao_desconhecida_e_recusada(self):
        with self.assertRaises(HttpError):
            fetch(self.url("/br"), self.politica())

    def test_gzip_invalido(self):
        with self.assertRaises(HttpError):
            fetch(self.url("/gzip-invalido"), self.politica())

    def test_json_invalido(self):
        falsa = safehttp.Response(200, "u", "application/json", b"nao e json")
        with mock.patch("intel.safehttp.fetch", return_value=falsa):
            with self.assertRaises(HttpError):
                get_json(self.url("/json"), self.politica())

    def test_post_nao_segue_redirecionamento(self):
        with self.assertRaises(HttpBlocked):
            safehttp.post_json(
                self.url("/redir-post"), {"query": "x"}, self.politica(max_redirects=0),
            )

    def test_post_nao_aceita_politica_com_redirecionamento(self):
        with self.assertRaises(HttpBlocked):
            safehttp.post_json(
                self.url("/json"), {"query": "x"}, self.politica(max_redirects=1),
            )

    def test_redirecionamento_em_loop(self):
        with self.assertRaises(HttpBlocked):
            fetch(self.url("/loop"), self.politica(max_redirects=3))

    def test_redirecionamento_proibido_quando_limite_e_zero(self):
        with self.assertRaises(HttpBlocked):
            fetch(self.url("/redir"), self.politica(max_redirects=0))

    def test_redirecionamento_para_host_nao_permitido(self):
        politica = self.politica(allowed_hosts=frozenset({"127.0.0.1"}))
        with self.assertRaises(HttpBlocked):
            fetch(self.url("/para-fora"), politica)

    def test_destino_do_redirecionamento_tambem_e_validado(self):
        # o destino (169.254.169.254, porta 80) não passa na política do teste
        with self.assertRaises(HttpBlocked):
            fetch(self.url("/para-interno"), self.politica())


class TestBloqueioSSRF(unittest.TestCase):
    POLITICA = HttpPolicy(allowed_schemes=("http",))

    def test_enderecos_internos_sao_bloqueados(self):
        urls = [
            "http://127.0.0.1/", "http://localhost/", "http://[::1]/",
            "http://10.1.2.3/", "http://192.168.0.10/", "http://172.16.5.5/",
            "http://169.254.169.254/latest/meta-data/",   # metadados de nuvem
            "http://100.64.0.1/", "http://0.0.0.0/",
            "http://2130706433/",                          # 127.0.0.1 em decimal
            "http://0x7f.0.0.1/",                          # 127.0.0.1 em hexadecimal
            "http://[::ffff:127.0.0.1]/", "http://[::ffff:10.0.0.1]/",
            "http://[64:ff9b::7f00:1]/",                   # NAT64 com 127.0.0.1
            "http://[fe80::1]/", "http://[fc00::1]/",
        ]
        for url in urls:
            with self.subTest(url=url):
                with self.assertRaises(HttpBlocked):
                    fetch(url, self.POLITICA)

    def test_resposta_dns_mista_e_bloqueada(self):
        def resolvedor(host, porta, type=0):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", porta)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", porta)),
            ]
        with self.assertRaises(HttpBlocked):
            fetch("http://site.exemplo/", self.POLITICA, resolver=resolvedor)

    def test_dns_que_aponta_para_interno_e_bloqueado(self):
        def resolvedor(host, porta, type=0):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", porta))]
        with self.assertRaises(HttpBlocked):
            fetch("http://parece-publico.exemplo/", self.POLITICA, resolver=resolvedor)

    def test_dns_que_falha(self):
        def resolvedor(host, porta, type=0):
            raise socket.gaierror("sem resolução")
        with self.assertRaises(HttpError):
            fetch("http://nao-existe.exemplo/", self.POLITICA, resolver=resolvedor)

    def test_ip_is_public(self):
        publicos = ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111",
                    "::ffff:8.8.8.8"]
        internos = ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.1.1",
                    "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1",
                    "fe80::1", "fc00::1", "::ffff:127.0.0.1", "64:ff9b::a00:1"]
        for ip in publicos:
            self.assertTrue(ip_is_public(ipaddress.ip_address(ip)), ip)
        for ip in internos:
            self.assertFalse(ip_is_public(ipaddress.ip_address(ip)), ip)


class TestValidacaoDeUrl(unittest.TestCase):
    def bloqueada(self, url, politica=None):
        with self.assertRaises(HttpBlocked):
            fetch(url, politica or HttpPolicy())

    def test_esquemas_nao_permitidos(self):
        for url in ("ftp://exemplo.com/", "file:///etc/passwd", "gopher://exemplo.com/",
                    "javascript:alert(1)", "http://exemplo.com/"):   # http fora da política padrão
            with self.subTest(url=url):
                self.bloqueada(url)

    def test_usuario_e_senha_na_url(self):
        self.bloqueada("https://usuario:senha@exemplo.com/")
        self.bloqueada("https://usuario@exemplo.com/")

    def test_porta_nao_permitida(self):
        self.bloqueada("https://exemplo.com:8443/")
        self.bloqueada("https://exemplo.com:22/")

    def test_host_fora_da_lista(self):
        politica = HttpPolicy(allowed_hosts=frozenset({"hn.algolia.com"}))
        self.bloqueada("https://exemplo.com/", politica)

    def test_caracteres_de_controle_e_espacos(self):
        self.bloqueada("https://exemplo.com/a\r\nHost: interno")
        self.bloqueada("https://exemplo.com/a b")

    def test_url_longa_demais(self):
        self.bloqueada("https://exemplo.com/" + "a" * 3000)

    def test_url_sem_host(self):
        self.bloqueada("https:///caminho")


class TestHttps(unittest.TestCase):
    def test_https_valida_o_nome_do_servidor_no_ip_ja_validado(self):
        contexto = mock.MagicMock()
        with mock.patch("intel.safehttp._connect_validated", return_value="SOCK") as conectar, \
                mock.patch("intel.safehttp.ssl.create_default_context", return_value=contexto):
            conn = safehttp._TlsConn("api.exemplo.com", 443, timeout=5,
                                     allow_private=False, resolver=None)
            conn.connect()
        conectar.assert_called_once_with("api.exemplo.com", 443, 5, False, None)
        contexto.wrap_socket.assert_called_once_with("SOCK", server_hostname="api.exemplo.com")


if __name__ == "__main__":
    unittest.main()
