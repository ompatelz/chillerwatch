import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(prog="chillerwatch")
    parser.add_argument("command", choices=["fetch", "train", "serve"])
    parser.add_argument("--data", type=Path, default=Path("data"), help="data directory")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "fetch":
        from .data import fetch

        fetch(args.data)
    elif args.command == "train":
        from .train import train

        train(args.data)
    else:
        import uvicorn

        from .app import create_app

        uvicorn.run(create_app(args.data), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
