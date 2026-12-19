import argparse
import secrets

import uvicorn

from .app import create_app


def main():
    cli = argparse.ArgumentParser(description="CSI Lab Hub")
    cli.add_argument("--root", default="lab-data")
    cli.add_argument("--port", type=int, default=8780)
    args = cli.parse_args()
    code = secrets.token_urlsafe(24)
    print(f"PC-A 本机一次性引导码（5 分钟有效） {code}", flush=True)
    uvicorn.run(
        create_app(args.root, code),
        host="127.0.0.1",
        port=args.port,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
