"""One web server port that speaks https when it has a certificate (and sends a browser that asks
in plain http:// to https on the same port). The MediGuide page (8090) and the nurses' station
(8765) both use it, with the robot's own certificate that robot/start.sh makes."""
import os
import socket
import ssl
import sys
from http.server import ThreadingHTTPServer


class PageServer(ThreadingHTTPServer):
    """The page's one port. With a certificate (context) it speaks https, and a browser that asks
    in plain http (someone typed http://) is sent to https on the same port."""
    daemon_threads = True
    context = None

    def process_request_thread(self, request, client_address):
        conn = request
        try:
            if self.context is not None:
                # the handshake happens in this connection's own thread (with a time limit), so a
                # slow or half-open browser connection can't hold up everyone else
                conn.settimeout(10)
                if conn.recv(1, socket.MSG_PEEK) != b"\x16":      # not the start of an https handshake
                    self.to_https(conn)
                    return
                conn = self.context.wrap_socket(conn, server_side=True)
            self.finish_request(conn, client_address)
        except Exception:
            self.handle_error(conn, client_address)
        finally:
            self.shutdown_request(conn)

    def to_https(self, conn):
        head = conn.recv(8192).decode("latin-1")
        lines = head.split("\r\n")
        path = (lines[0].split(" ") + ["", "/"])[1] or "/"
        host = next((l.split(":", 1)[1].strip() for l in lines[1:] if l.lower().startswith("host:")), "")
        host = host or "%s:%d" % (conn.getsockname()[0], self.server_address[1])
        conn.sendall(("HTTP/1.1 307 Temporary Redirect\r\nLocation: https://%s%s\r\n"
                      "Content-Length: 0\r\nConnection: close\r\n\r\n" % (host, path)).encode("latin-1"))

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ssl.SSLError, ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)   # a browser refusing the certificate is no news


def make(address, handler, cert="", key=""):
    """A PageServer on address; https if cert and key name a readable certificate.
    Returns (server, is_https)."""
    server = PageServer(address, handler)
    if cert and key and os.path.exists(cert) and os.path.exists(key):
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.context = context
        except (OSError, ssl.SSLError) as e:          # a broken certificate
            print("no https: %s" % e, flush=True)
    return server, server.context is not None
