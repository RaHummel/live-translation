import re
import socket

_HOSTNAME_RE = re.compile(
    r'^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$'
)


def normalize_hostname(value: str) -> str:
    """Strip scheme, path, port and trailing dot from a user-entered host name ('' if invalid)."""
    host = value.strip().lower()
    host = re.sub(r'^[a-z]+://', '', host)
    host = host.split('/', 1)[0].split(':', 1)[0].rstrip('.')
    return host if _HOSTNAME_RE.match(host) else ''


def build_web_url(host: str, port: int) -> str:
    """Listener URL; the port is omitted for the HTTP default port 80 to keep it short."""
    return f'http://{host}/' if port == 80 else f'http://{host}:{port}/'


def get_local_ip() -> str:
    """Best-effort determination of the machine's LAN IP address (not 127.0.0.1)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Doesn't actually send any traffic, just used to let the OS pick the outbound interface.
        sock.connect(('8.8.8.8', 80))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return '127.0.0.1'
    finally:
        sock.close()


def port_open(port: int, host: str = '127.0.0.1', timeout: float = 0.5) -> bool:
    """Returns True if a TCP connection to *host*:*port* can be established."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
