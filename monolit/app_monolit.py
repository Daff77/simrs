"""SIMRS modular monolith used as the pre-microservices comparison app."""
import importlib.util
import os
from pathlib import Path

import psycopg
from flask import Flask, jsonify

ROOT = Path(__file__).resolve().parent.parent
SERVICE_MODULES = (
    "service-pasien",
    "service-dokter",
    "service-jadwal",
    "service-apotek",
    "service-rawat-inap",
    "service-billing",
)

if not os.environ.get("DATABASE_URL"):
    raise RuntimeError("DATABASE_URL wajib diatur untuk aplikasi monolitik")

app = Flask(__name__)
app.json.ensure_ascii = False
app.json.sort_keys = False
modules = []


def load_service(name):
    source = ROOT / "services" / name / "app.py"
    spec = importlib.util.spec_from_file_location("monolit_" + name.replace("-", "_"), source)
    if spec is None or spec.loader is None:
        raise RuntimeError("Tidak dapat memuat modul domain: " + name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    modules.append((name, module))


for service_name in SERVICE_MODULES:
    load_service(service_name)

for service_name, module in modules:
    for rule in module.app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        app.add_url_rule(
            rule.rule,
            endpoint=service_name + "." + rule.endpoint,
            view_func=module.app.view_functions[rule.endpoint],
            methods=rule.methods,
            defaults=rule.defaults,
            strict_slashes=rule.strict_slashes,
        )


@app.after_request
def add_headers(response):
    response.headers["X-Served-By"] = "monolit"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(psycopg.IntegrityError)
def on_integrity(_exc):
    return jsonify(error="Data duplikat atau masih dipakai data lain"), 409


@app.errorhandler(404)
def on_404(_exc):
    return jsonify(error="Endpoint tidak ditemukan"), 404


@app.errorhandler(405)
def on_405(_exc):
    return jsonify(error="Method tidak diizinkan"), 405


@app.errorhandler(500)
def on_500(_exc):
    return jsonify(error="Kesalahan internal server"), 500


@app.teardown_appcontext
def close_db_connections(exc):
    for _, module in modules:
        module.close_db(exc)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
