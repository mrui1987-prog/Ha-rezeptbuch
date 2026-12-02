"""Entry point of the water dosing add-on (Add-on 4, stage 1)."""

from __future__ import annotations

import logging
import signal
import sys

from . import __version__, i18n
from .config import load_options, validate_config
from .device import Device
from .engine import Engine
from .ha_client import HAClient
from .localtime import setup_timezone
from .mixing import plan
from .orders import Orders
from .server import PORT, App, make_server
from .store import Store

DB_PATH = "/data/wasser.db"
log = logging.getLogger("rezeptbuch_wasser")


def selftest() -> int:
    """Build check: calculation, translations and database load."""
    store = Store(":memory:")
    cfg = validate_config({})
    p = plan(cfg, store.strands(), 10.0, None)
    assert p["ok"] and p["parts"][0]["seconds"] > 0
    assert set(i18n.table("de")) == set(i18n.table("en"))
    print(f"rezeptbuch_wasser {__version__}: Selbsttest ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--selbsttest" in argv:
        return selftest()
    options = load_options()
    logging.basicConfig(level=getattr(logging, str(options.get("log_level", "info")).upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    tz = setup_timezone()
    lang = options.get("language", "de")
    store = Store(DB_PATH)
    stale = store.fail_running()
    if stale:
        log.warning("%s Lauf/Läufe beim Neustart als Fehler markiert", stale)
    lost = store.fail_running_orders()
    if lost:
        log.warning("%s Wasserauftrag/-aufträge beim Neustart als Fehler markiert", lost)
    ha = HAClient()
    engine = Engine(store, ha, lang=lang)
    app = App(store, engine, ha, lang=lang, orders=Orders(store, engine))
    server = make_server(app)

    def on_term(signum, frame):  # add-on stops: close a valve that might be open
        if engine.busy:
            log.warning("Stopp während eines Laufs – Ventil wird geschlossen")
            engine.stop()
            try:
                Device(ha, store.config()["device"]).close()
            except Exception:  # noqa: BLE001
                log.exception("Schließen beim Beenden fehlgeschlagen")
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    log.info("Wasserdosierung %s startet (Port %s, Sprache %s, Zeitzone %s)", __version__, PORT, lang, tz)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
