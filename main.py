import atexit
import socket
import threading
import webbrowser

from server import create_app


def _find_free_port(host: str, preferred: int = 5000) -> int:
    for port in (preferred, 5050, 5080, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return preferred


def _get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


if __name__ == "__main__":
    app, bridge = create_app()
    atexit.register(bridge.shutdown)

    port = _find_free_port("0.0.0.0", preferred=5000)
    lan_ip = _get_lan_ip()

    print(f"SyncPlay (Laptop): http://127.0.0.1:{port}")
    print(f"SyncPlay (Phone on same Wi-Fi): http://{lan_ip}:{port}")

    threading.Timer(0.8, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()

    # Bind to 0.0.0.0 so phones/tablets on the same Wi-Fi can control playback
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False, threaded=True)