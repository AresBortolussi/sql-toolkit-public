"""Assemble a DBA review bundle from the same input bytes that are fingerprinted."""

from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import __version__
from .capabilities import acceptance_matrix
from .catalog import compare, read_inventory
from .domain.schema.model import Database
from .domain.schema.types import SqlDialect
from .sheets import import_sheets
from .receipt import sha256
from .rehearsal import rehearse

DIALECTS = {"sqlite": SqlDialect.SQLITE, "postgres": SqlDialect.POSTGRES, "sqlserver": SqlDialect.SQL_SERVER}



def archive(files: dict[str, bytes]) -> bytes:
    if sum(map(len, files.values())) > 64 * 1024 * 1024:
        raise ValueError("Bundle exceeds 64 MiB uncompressed")
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as output:
        for name, content in sorted(files.items()):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            output.writestr(entry, content, compress_type=ZIP_DEFLATED)
    return stream.getvalue()


def prepare(paths: list[Path], baseline: Path, engine: str, version: str,
            schema: str | None, image: str | None) -> tuple[bytes, bool]:
    from .cli import checked, diff, documentation, erd, json_text, read_bytes, render_schema, schema_review

    def encoded(obj) -> bytes:
        return json_text(obj).encode("utf-8")

    if not 1 <= len(paths) <= 100:
        raise ValueError("Provide 1 to 100 workbook or CSV inputs")
    inputs = []
    total = 0
    for path in paths:
        data = read_bytes(path)
        total += len(data)
        if total > 32 * 1024 * 1024:
            raise ValueError("Design inputs exceed 32 MiB combined")
        inputs.append((path, data))
    baseline_data = read_bytes(baseline)
    old = json.loads(baseline_data)
    catalog_mode = isinstance(old, dict) and old.get("format") == "sqltoolkit-catalog/v1"
    if catalog_mode:
        baseline_model = read_inventory(baseline_data)
        native_schema = "dbo" if engine == "sqlserver" else "public"
        if engine == "sqlite" or (baseline_model["engine"], baseline_model["schema"]) != (engine, native_schema):
            raise ValueError("The baseline catalog must match the target engine and default schema")
    else:
        baseline_model = checked(Database.from_json(baseline_data.decode("utf-8-sig")))
        if baseline_model.dialect not in {DIALECTS[engine], SqlDialect.GENERIC}:
            raise ValueError("Baseline schema dialect does not match the target")
    namespace = schema or ("dbo" if engine == "sqlserver" else "public")
    design = checked(import_sheets(inputs, namespace))
    sql = render_schema(design, engine)
    result, staged_catalog = rehearse(engine, version, sql, image=image, capture_catalog=catalog_mode)
    if catalog_mode:
        differences = compare(baseline_model, staged_catalog) if staged_catalog else {
            "status": "unavailable", "reason": "The rehearsal did not produce a target catalog",
        }
    else:
        old_ir = baseline_model.model_copy(update={"dialect": DIALECTS[engine]})
        proposed = design.model_copy(update={"dialect": DIALECTS[engine]})
        differences = diff(old_ir, proposed)
    files = {
        "deployment.sql": sql.encode("utf-8"),
        "schema.json": encoded(design.canonical()),
        "schema.md": documentation(design).encode("utf-8"),
        "diagram.dot": erd(design).encode("utf-8"),
        "dependency-plan.json": encoded(schema_review("plan", [design])),
        "differences.json": encoded(differences),
        "rehearsal.json": encoded(result),
        "acceptance-matrix.json": encoded(acceptance_matrix(engine)),
    }
    if staged_catalog:
        files["target-catalog.json"] = encoded(staged_catalog)
    receipt = {
        "format": "sqltoolkit-delivery-receipt/v1", "tool_version": __version__,
        "target": {"engine": engine, "version": version, "schema": namespace},
        "baseline_kind": "native_catalog" if catalog_mode else "schema_ir",
        "inputs": {
            "designs": [sha256(data) for _, data in inputs],
            "baseline": sha256(baseline_data),
        },
        "artifacts": {name: sha256(content) for name, content in sorted(files.items())},
    }
    files["receipt.json"] = encoded(receipt)
    return archive(files), result["status"] == "passed"


def verify(package: Path, input_paths: list[Path], baseline: Path | None) -> dict:
    from .cli import read_bytes

    required = {
        "deployment.sql", "schema.json", "schema.md", "diagram.dot", "dependency-plan.json",
        "differences.json", "rehearsal.json", "acceptance-matrix.json",
    }
    if bool(input_paths) != (baseline is not None):
        raise ValueError("To verify inputs, provide both the baseline and the ordered design files")
    with ZipFile(package) as bundle:
        entries = bundle.infolist()
        names = {entry.filename for entry in entries}
        if (len(entries) != len(names)
                or names - (required | {"receipt.json", "target-catalog.json"})
                or not (required | {"receipt.json"}) <= names
                or sum(entry.file_size for entry in entries) > 64 * 1024 * 1024):
            raise ValueError("Invalid bundle structure or size")
        receipt = json.loads(bundle.read("receipt.json"))
        if not isinstance(receipt, dict) or receipt.get("format") != "sqltoolkit-delivery-receipt/v1":
            raise ValueError("Unrecognized delivery receipt")
        expected = receipt.get("artifacts")
        if not isinstance(expected, dict) or set(expected) != names - {"receipt.json"}:
            raise ValueError("Receipt does not cover every artifact")
        mismatched = [name for name in sorted(expected)
                      if sha256(bundle.read(name)) != expected[name]]
        reference = receipt.get("inputs")
        result = json.loads(bundle.read("rehearsal.json"))
        if not isinstance(result, dict) or result.get("status") not in {"passed", "failed"}:
            raise ValueError("Invalid rehearsal status")
    input_match = None
    if baseline:
        input_match = reference == {
            "designs": [sha256(read_bytes(path)) for path in input_paths],
            "baseline": sha256(read_bytes(baseline)),
        }
    return {
        "matches": not mismatched and input_match is not False,
        "mismatched_artifacts": mismatched, "inputs_match": input_match,
        "rehearsal_status": result["status"],
    }
