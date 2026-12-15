"""Process entry point: `python -m app.serve`.

Runs the app on plain HTTP (HTTP_PORT, default 8080) and, once a certificate has been
installed on the Certificates page, also on HTTPS (HTTPS_PORT, default 8443). Installing,
replacing or removing a certificate takes effect immediately, without a restart.
Both listeners share one process, so the live cluster monitor runs once."""
import asyncio
import contextlib
import logging
import os
import signal

import uvicorn

from . import webtls

log = logging.getLogger("rcm.serve")


class _Server(uvicorn.Server):
    """uvicorn server that leaves signal handling to us (two servers share one loop)."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield

    def install_signal_handlers(self) -> None:  # older uvicorn versions
        pass


def _config(port: int, **extra) -> uvicorn.Config:
    return uvicorn.Config("app.main:app", host=os.getenv("HOST", "0.0.0.0"), port=port,
                          proxy_headers=True, forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "*"),
                          log_level=os.getenv("LOG_LEVEL", "info"), **extra)


async def _stop(server: uvicorn.Server, task: asyncio.Task, grace: float = 3.0) -> None:
    """Stop a listener without waiting for idle keep-alive or live-update connections forever."""
    server.should_exit = True
    try:
        await asyncio.wait_for(asyncio.shield(task), grace)
    except asyncio.TimeoutError:
        server.force_exit = True
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(task, grace)


async def main() -> None:
    http_port = int(os.getenv("HTTP_PORT", "8080"))
    https_port = int(os.getenv("HTTPS_PORT", "8443"))
    webtls.runtime.managed = True
    webtls.runtime.https_port = https_port
    webtls.runtime.https_public_port = int(os.getenv("HTTPS_PUBLIC_PORT", str(https_port)))

    http = _Server(_config(http_port))
    https: dict = {"server": None, "task": None, "ctx": None, "current": None}
    lock = asyncio.Lock()

    async def apply_cb(cert_pem: str | None, key_pem: str | None) -> None:
        async with lock:
            if cert_pem is None:  # certificate removed: stop the HTTPS listener
                if https["server"]:
                    await _stop(https["server"], https["task"])
                    https.update(server=None, task=None, ctx=None, current=None)
                    log.info("HTTPS listener stopped")
                webtls.runtime.https_running = False
                return
            fresh = webtls._context(cert_pem, key_pem)
            if https["ctx"] is not None:  # swap the certificate for new connections
                https["current"] = fresh
                log.info("HTTPS certificate replaced")
                return
            # The listening context hands every handshake to the newest certificate's context.
            # (Reloading one context in place would keep the old certificate next to the new one
            # when the key type changes, e.g. EC -> RSA, because OpenSSL keeps one per key type.)
            https["current"] = fresh
            listen_ctx = webtls._context(cert_pem, key_pem)

            def pick_current(sslobj, _server_name, _ctx):
                sslobj.context = https["current"]

            listen_ctx.sni_callback = pick_current
            # startup/shutdown run once, in the HTTP server; open streams get 2 s to finish on stop
            cfg = _config(https_port, lifespan="off", timeout_graceful_shutdown=2)
            cfg.load()
            cfg.ssl = listen_ctx
            server = _Server(cfg)
            https.update(server=server, ctx=listen_ctx, task=asyncio.create_task(server.serve()))
            for _ in range(100):
                if server.started or https["task"].done():
                    break
                await asyncio.sleep(0.05)
            if https["task"].done():
                https.update(server=None, task=None, ctx=None)
                raise webtls.CertError(f"Could not start the HTTPS listener on port {https_port}")
            webtls.runtime.https_running = True
            log.info("HTTPS listener started on port %s", https_port)

    webtls.runtime.apply_cb = apply_cb

    loop = asyncio.get_running_loop()

    def stop(*_):
        http.should_exit = True
        if https["server"]:
            https["server"].should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows
            loop.add_signal_handler(sig, stop)

    # The app's lifespan (in the HTTP server) loads any stored certificate and calls apply_cb.
    await http.serve()
    if https["task"]:
        await _stop(https["server"], https["task"])


if __name__ == "__main__":
    asyncio.run(main())
