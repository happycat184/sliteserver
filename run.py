import signal

from sliteserver.server import SLiteServer


def main() -> None:
    server = SLiteServer.from_default_config()

    def _handle_stop(_signum, _frame) -> None:
        server.shutdown()

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    try:
        if server.config.four_process_mode:
            from sliteserver.four_process_runtime import run_four_process_server

            run_four_process_server(server)
        else:
            server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
