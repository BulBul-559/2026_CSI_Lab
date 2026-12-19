"""Explicit HTTPS listeners, sharing the local Hub lifetime and writer."""

import time
from contextlib import ExitStack, asynccontextmanager, contextmanager
from threading import Thread

import uvicorn

from .nodes import node_app


@contextmanager
def listener(app, address, port, cert, key):
    config = uvicorn.Config(
        app,
        host=address,
        port=port,
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
        proxy_headers=False,
        access_log=False,
        lifespan="off",
        ws="none",
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    thread = Thread(target=server.run, name=f"csi-https-{port}")
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            if not thread.is_alive():
                raise RuntimeError(f"HTTPS listener failed on {address}:{port}")
            time.sleep(0.05)
        else:
            raise TimeoutError("HTTPS startup")
        yield
    finally:
        server.should_exit = True
        thread.join()


def attach(app, *, address, cert, key, node_port=None, web_port=None):
    original = app.router.lifespan_context

    @asynccontextmanager
    async def context(main):
        async with original(main):
            with ExitStack() as stack:
                if node_port:
                    stack.enter_context(
                        listener(
                            node_app(app.state.store), address, node_port, cert, key
                        )
                    )
                if web_port:
                    stack.enter_context(listener(app, address, web_port, cert, key))
                yield

    app.router.lifespan_context = context
