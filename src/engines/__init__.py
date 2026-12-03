"""Central registry and dispatcher for GEE classification engines."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, Optional, Tuple

import ee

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


def build_task_config(
    engine_type: str,
    region_code: str,
    period: int,
    export_target: Optional[str] = None,
    drive_folder: Optional[str] = None,
    gcs_bucket: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Build (task_id, config) for a given engine, region code, and year/decade."""
    spec = ENGINES[engine_type]
    clean_code = region_code.strip()
    task_id = f"{clean_code}_{spec.id_prefix}{period}"
    config: Dict[str, Any] = {
        spec.region_key: clean_code,
        spec.period_key: period,
        "engine_type": engine_type,
    }
    if export_target:
        config["export_target"] = export_target
    if drive_folder:
        config["drive_folder"] = drive_folder.strip()
    if gcs_bucket:
        config["gcs_bucket"] = gcs_bucket.strip()
    return task_id, config


@contextmanager
def _export_target_override(config: Dict[str, Any]):
    """Permite alternar dinamicamente entre Google Drive e Cloud Storage sem duplicar código nos engines."""
    export_target = config.get("export_target")
    if not export_target:
        yield
        return

    orig_to_gcs = ee.batch.Export.image.toCloudStorage
    orig_to_drive = ee.batch.Export.image.toDrive

    def _to_drive_wrapper(*args, **kwargs):
        if export_target == "gcs":
            bucket = config.get("gcs_bucket") or "mapbiomas-public-temp"
            desc = kwargs.get("description") or "export"
            prefix = kwargs.get("fileNamePrefix") or desc
            gcs_kwargs = {
                "image": kwargs["image"],
                "description": desc,
                "bucket": bucket,
                "fileNamePrefix": prefix,
                "region": kwargs.get("region"),
                "scale": kwargs.get("scale"),
                "maxPixels": kwargs.get("maxPixels"),
                "crs": kwargs.get("crs"),
            }
            return orig_to_gcs(**{k: v for k, v in gcs_kwargs.items() if v is not None})

        if config.get("drive_folder"):
            kwargs["folder"] = config["drive_folder"]
        return orig_to_drive(*args, **kwargs)

    def _to_gcs_wrapper(*args, **kwargs):
        if export_target == "drive":
            desc = kwargs.get("description") or "export"
            prefix = kwargs.get("fileNamePrefix") or desc
            inferred_folder = PurePosixPath(prefix).parent.name or "MAPBIOMAS_PASTURE_EXPORT"
            drive_kwargs = {
                "image": kwargs["image"],
                "description": desc,
                "folder": config.get("drive_folder") or inferred_folder,
                "fileNamePrefix": desc,
                "region": kwargs.get("region"),
                "scale": kwargs.get("scale"),
                "maxPixels": kwargs.get("maxPixels"),
                "crs": kwargs.get("crs"),
            }
            return orig_to_drive(**{k: v for k, v in drive_kwargs.items() if v is not None})

        if config.get("gcs_bucket"):
            kwargs["bucket"] = config["gcs_bucket"]
        return orig_to_gcs(*args, **kwargs)

    ee.batch.Export.image.toDrive = _to_drive_wrapper
    ee.batch.Export.image.toCloudStorage = _to_gcs_wrapper
    try:
        yield
    finally:
        ee.batch.Export.image.toDrive = orig_to_drive
        ee.batch.Export.image.toCloudStorage = orig_to_gcs


def dispatch_task(config: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch a queued task config to the matching engine's submit_task."""
    engine_type = config.get("engine_type")
    spec = ENGINES.get(engine_type)
    if not spec:
        raise ValueError(f"Motor desconhecido: {engine_type}")
    with _export_target_override(config):
        return spec.submit_fn(config)
