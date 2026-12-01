"""Central registry and dispatcher for GEE classification engines."""

from dataclasses import dataclass
from typing import Any, Callable, Dict, Tuple

from engines.landsat import (
    c11_32day_decade,
    c11_32day_decade_v2,
    c11_32day_year,
    c11_decade,
    c11_v2_decade,
    c11_year,
    c12_pasture_discrimination,
)
from engines.sentinel2 import c4, c5, c5_v2_main, cenargen_v2_base


@dataclass(frozen=True)
class EngineSpec:
    submit_fn: Callable[[Dict[str, Any]], Dict[str, Any]]
    region_key: str
    period_key: str
    id_prefix: str


ENGINES: Dict[str, EngineSpec] = {
    # Sentinel-2
    "s2_c4": EngineSpec(c4.submit_task, "carta", "year", ""),
    "s2_c5": EngineSpec(c5.submit_task, "carta", "year", ""),
    "s2_c5_v2_main": EngineSpec(c5_v2_main.submit_task, "carta", "year", ""),
    "s2_cenargen_v2_base": EngineSpec(cenargen_v2_base.submit_task, "carta", "year", ""),
    # Landsat
    "ls_c11_year": EngineSpec(c11_year.submit_task, "grid", "year", "Y"),
    "ls_c11_decade": EngineSpec(c11_decade.submit_task, "grid", "decade", "D"),
    "ls_c11_32dayMosaic_year": EngineSpec(c11_32day_year.submit_task, "grid", "year", "Y"),
    "ls_c11_32dayMosaic_decade": EngineSpec(c11_32day_decade.submit_task, "grid", "decade", "D"),
    "ls_c11_32dayMosaic_decade_v2": EngineSpec(c11_32day_decade_v2.submit_task, "grid", "decade", "D"),
    "ls_c11_v2_decade": EngineSpec(c11_v2_decade.submit_task, "grid", "decade", "D"),
    "ls_c12_pasture_discrimination": EngineSpec(c12_pasture_discrimination.submit_task, "grid", "year", "Y"),
}


def build_task_config(engine_type: str, region_code: str, period: int) -> Tuple[str, Dict[str, Any]]:
    """Build (task_id, config) for a given engine, region code, and year/decade."""
    spec = ENGINES[engine_type]
    clean_code = region_code.strip()
    task_id = f"{clean_code}_{spec.id_prefix}{period}"
    config = {
        spec.region_key: clean_code,
        spec.period_key: period,
        "engine_type": engine_type,
    }
    return task_id, config


def dispatch_task(config: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch a queued task config to the matching engine's submit_task."""
    engine_type = config.get("engine_type")
    spec = ENGINES.get(engine_type)
    if not spec:
        raise ValueError(f"Motor desconhecido: {engine_type}")
    return spec.submit_fn(config)
