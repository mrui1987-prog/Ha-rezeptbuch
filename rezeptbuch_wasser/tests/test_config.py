import json
import re
from pathlib import Path

import pytest
import yaml

from conftest import make_config
from fake_ha import HCU_TIMER

from app import __version__, i18n
from app.config import (ConfigError, export_document, fill_seconds, parse_import,
                        validate_config, validate_strand)

ADDON = Path(__file__).resolve().parent.parent


def test_defaults_are_valid_and_calc_only():
    cfg = validate_config({})
    assert cfg["mode"] == "calc_only"
    assert cfg["limits"]["max_volume_l"] == 30.0
    assert cfg["limits"]["buffer_pct"] == 5.0 and cfg["limits"]["buffer_min_s"] == 15.0
    assert cfg["limits"]["two_stage_min_l"] == 5.0 and cfg["limits"]["avg_runs"] == 5


def test_valve_modes_need_entities():
    with pytest.raises(ConfigError) as e:
        validate_config({"mode": "fixed"})
    assert e.value.key == "config_entity_missing" and e.value.field == "device.valve"


@pytest.mark.parametrize("field,value,key", [
    ("valve", "light.kitchen", "config_entity_domain"),
    ("valve", "kein entity", "config_entity"),
    ("counter", "binary_sensor.x", "config_entity_domain"),
])
def test_entity_checks(field, value, key):
    raw = make_config("fixed")
    raw["device"][field] = value
    with pytest.raises(ConfigError) as e:
        validate_config(raw)
    assert e.value.key == key


def test_timer_needs_placeholder():
    raw = make_config("fixed")
    raw["device"]["timer"] = {"service": "hcu_integration.send_api_command", "data": {"x": 1}}
    with pytest.raises(ConfigError) as e:
        validate_config(raw)
    assert e.value.key == "config_timer_placeholder"


def test_limit_ranges():
    raw = make_config("fixed", limits={"max_volume_l": 500})
    with pytest.raises(ConfigError) as e:
        validate_config(raw)
    assert e.value.key == "config_range"
    raw = make_config("fixed", limits={"avg_runs": "5"})
    with pytest.raises(ConfigError):
        validate_config(raw)


def test_fill_seconds():
    out = fill_seconds(HCU_TIMER["data"], 12.5)
    assert out["body"]["wateringTime"] == 12.5
    assert HCU_TIMER["data"]["body"]["wateringTime"] == "{seconds}"


def test_strand_validation():
    assert validate_strand({}, "cold")["factor"] == 0.976
    with pytest.raises(ConfigError):
        validate_strand({"factor": 3}, "cold")
    with pytest.raises(ConfigError):
        validate_strand({}, "ice")


def test_export_import_roundtrip():
    cfg = validate_config(make_config())
    strands = {n: validate_strand({}, n) for n in ("cold", "warm", "fixed")}
    strands["warm"]["preflow_l"] = 0.7
    doc = json.loads(json.dumps(export_document(cfg, strands)))
    cfg2, strands2 = parse_import(doc)
    assert cfg2 == cfg and strands2["warm"]["preflow_l"] == 0.7
    assert "token" not in json.dumps(doc).lower()


@pytest.mark.parametrize("doc,key", [
    ("{kaputt", "import_json"),
    ({"format": "x", "version": 1}, "import_format"),
    ({"format": "rezeptbuch_wasser.config", "version": 9}, "import_version"),
])
def test_import_errors(doc, key):
    with pytest.raises(ConfigError) as e:
        parse_import(doc)
    assert e.value.key == key


def test_translations_complete_and_equal():
    de, en = i18n.table("de"), i18n.table("en")
    assert set(de) == set(en)
    for key in de:
        assert set(re.findall(r"{(\w+)}", de[key])) == set(re.findall(r"{(\w+)}", en[key])), key


def test_all_used_keys_are_translated():
    used = set()
    for path in (ADDON / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        used |= set(re.findall(r'\b(?:msg|EngineError|ConfigError|HttpError\(\d+,|t)\(?\s*"([a-z_0-9]+)"\s*[,)]', text))
        used |= set(re.findall(r'_Abort\("\w+", "([a-z_0-9]+)"', text))
        used |= set(re.findall(r'_notify\(\s*"([a-z_0-9]+)"', text))
    js = (ADDON / "app" / "static" / "app.js").read_text(encoding="utf-8")
    used |= set(re.findall(r'T\("([a-z_0-9]+)"\s*[,)]', js))
    html = (ADDON / "app" / "static" / "index.html").read_text(encoding="utf-8")
    used |= set(re.findall(r'data-t="([a-z_0-9]+)"', html))
    assert len(used) > 120
    de = i18n.table("de")
    missing = sorted(k for k in used if k not in de)
    assert not missing, missing


def test_t_formats_numbers_per_language():
    assert i18n.t("volume_too_much", "de", max=30.0) .startswith("Mehr als 30 l")
    assert "2,5" in i18n.t("cold_small", "de", litres=2.5)
    assert "2.5" in i18n.t("cold_small", "en", litres=2.5)
    assert i18n.t("unbekannt", "de") == "unbekannt"


def test_addon_files_agree():
    conf = yaml.safe_load((ADDON / "config.yaml").read_text(encoding="utf-8"))
    assert conf["slug"] == "rezeptbuch_wasser"
    assert conf["version"] == __version__
    assert conf["ingress"] is True and conf["ingress_port"] == 8101
    assert "ports" not in conf                  # no open port
    assert conf["homeassistant_api"] is True
    assert set(conf["options"]) == {"language", "log_level"}
    for lang in ("de", "en"):
        tr = yaml.safe_load((ADDON / "translations" / f"{lang}.yaml").read_text(encoding="utf-8"))
        assert set(tr["configuration"]) == set(conf["options"])
    # 0.1.8: fixed FROM in the Dockerfile, no build.yaml, icon and logo present
    assert not (ADDON / "build.yaml").exists()
    docker = (ADDON / "Dockerfile").read_text(encoding="utf-8")
    assert "BUILD_FROM" not in docker.replace("BUILD_FROM nicht mehr", "")
    assert "FROM ghcr.io/home-assistant/base-python:3.12-alpine3.22" in docker
    assert (ADDON / "icon.png").exists() and (ADDON / "logo.png").exists()
    assert (ADDON / "requirements.txt").exists()
    # T8: no documentation in the add-on folder until Michael says so
    for name in ("DOCS.md", "CHANGELOG.md", "README.md"):
        assert not (ADDON / name).exists()
