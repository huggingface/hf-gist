import logging

from .web import create_app

# Uvicorn's default handlers cover only its own loggers. Keep HTTP clients quiet.
store_log = logging.getLogger("gist.store")
if not store_log.hasHandlers():
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    store_log.addHandler(handler)
    store_log.setLevel(logging.INFO)

app = create_app()
