import socket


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
