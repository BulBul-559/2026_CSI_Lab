import argparse
import secrets
from pathlib import Path

import uvicorn

from .app import create_app
from .listeners import attach


def main():
    cli = argparse.ArgumentParser(description="CSI Lab Hub")
    cli.add_argument("--root", default="lab-data")
    cli.add_argument("--port", type=int, default=8780)
    cli.add_argument("--tls-address", default="127.0.0.1")
    cli.add_argument(
        "--web-host", help="HTTPS browser hostname, if different from bind address"
    )
    cli.add_argument("--web-port", type=int)
    cli.add_argument("--node-port", type=int)
    cli.add_argument("--cert", type=Path)
    cli.add_argument("--key", type=Path)
    cli.add_argument(
        "--require-auth", action="store_true", help="启用引导码和终端、节点配对"
    )
    cli.add_argument("--dynamic-lan", action="store_true")
    cli.add_argument(
        "--iq-bindings", type=Path, help="本机有线双应用设备的受信清单（默认不探测）"
    )
    cli.add_argument(
        "--iq-profiles", type=Path, help="已验证的本机有线 IQ 采样档位清单"
    )
    cli.add_argument(
        "--iq-anchor",
        action="store_true",
        help="开发台架，仅允许本机管理员逐站确认的 CH11 单轮参考发射与双板接收",
    )
    cli.add_argument(
        "--iq-matlab",
        type=Path,
        metavar="EXE",
        help="可选。使用本机 MATLAB 和 WLAN Toolbox 独立验证完整 CH11 双收的业务帧，需绝对路径",
    )
    cli.add_argument(
        "--iq-replay",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help="向可访问 Hub 的用户提供只读 IQ H5 回放，限可信本机文件，可重复指定",
    )
    args = cli.parse_args()
    if args.iq_anchor and not args.iq_bindings:
        cli.error("--iq-anchor requires --iq-bindings")
    if args.dynamic_lan and not (args.web_port and args.node_port):
        cli.error("--dynamic-lan requires both HTTPS ports")
    code = secrets.token_urlsafe(24) if args.require_auth else None
    app = create_app(
        args.root,
        code,
        iq_bindings=args.iq_bindings,
        iq_profiles=args.iq_profiles,
        iq_anchor=args.iq_anchor,
        iq_matlab=args.iq_matlab,
        iq_files=args.iq_replay,
        hosts=(
            "127.0.0.1",
            "localhost",
            "::1",
            "" if args.dynamic_lan else (args.web_host or args.tls_address).lower(),
        ),
    )
    if args.web_port or args.node_port:
        if not all(p and p.is_file() for p in (args.cert, args.key)):
            cli.error("HTTPS 需要 --cert 和 --key")
        if (
            args.tls_address in {"0.0.0.0", "::"}
            and args.web_port
            and not args.web_host
        ):
            cli.error("请指定 --web-host")
        start = attach
        if args.dynamic_lan:
            from .lan import attach_dynamic

            start = attach_dynamic
        start(
            app,
            address=args.tls_address,
            cert=args.cert,
            key=args.key,
            node_port=args.node_port,
            web_port=args.web_port,
        )
    if code:
        print(f"PC-A 本机一次性引导码（5 分钟有效） {code}", flush=True)
    else:
        print(
            "免登录测试模式 · 可访问网页的设备可直接操作工作台，节点可自动接入。仅在可信网络使用。",
            flush=True,
        )
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=args.port,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
