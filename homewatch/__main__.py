"""Entry point: python -m homewatch -c config.yaml"""
from __future__ import annotations

import argparse
import logging
import signal
import sys

from . import restart
from .app import HomeWatch
from .config import load_config, login_configured
from .web import create_app


def main(argv=None):
    ap = argparse.ArgumentParser(prog="homewatch")
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if not login_configured(cfg.web):
        sys.exit("Set web.password (8+ characters) in the config before starting - "
                 "this app shows your cameras, so it must not run without a login.")

    if restart.is_restart():
        restart.wait_until_free(cfg.web.host, cfg.web.port)
    hw = HomeWatch(cfg)
    hw.restart = restart.make_restarter(hw)
    hw.start()
    app = create_app(hw)

    def shutdown(*_):
        logging.info("Shutting down...")
        hw.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    try:
        from waitress import serve
        logging.info("Web UI on http://%s:%s", cfg.web.host, cfg.web.port)
        serve(app, host=cfg.web.host, port=cfg.web.port, threads=16, channel_timeout=3600)
    except ImportError:
        app.run(host=cfg.web.host, port=cfg.web.port, threaded=True)


if __name__ == "__main__":
    main()
