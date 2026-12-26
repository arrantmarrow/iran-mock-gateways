import argparse

import uvicorn


def main() -> None:
    p = argparse.ArgumentParser(prog="iran-mock", description="Mock server for Zarinpal, Zibal, Kavenegar and Faraz SMS")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8025)
    a = p.parse_args()
    uvicorn.run("iran_mock.app:app", host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
