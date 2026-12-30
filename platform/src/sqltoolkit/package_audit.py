"""Extract a dependency and declared-license inventory from built wheels."""

from email import policy
from email.parser import BytesParser
import hashlib
from pathlib import Path
import zipfile

MAX_METADATA = 256 * 1024
MAX_WHEEL = 256 * 1024 * 1024


def wheel_record(path: Path) -> dict:
    if not path.is_file() or path.suffix != ".whl" or path.stat().st_size > MAX_WHEEL:
        raise ValueError("Provide a wheel file of at most 256 MiB")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        with zipfile.ZipFile(stream) as wheel:
            files = [entry for entry in wheel.infolist()
                     if entry.filename.count("/") == 1 and entry.filename.endswith(".dist-info/METADATA")]
            if len(files) != 1 or files[0].file_size > MAX_METADATA:
                raise ValueError("Wheel must have exactly one bounded METADATA entry")
            fields = BytesParser(policy=policy.default).parsebytes(wheel.read(files[0]), headersonly=True)
    name, version = fields.get("Name"), fields.get("Version")
    if not name or not version:
        raise ValueError("Wheel metadata must declare Name and Version")
    return {
        "name": name, "version": version, "sha256": digest,
        "license_expression": fields.get("License-Expression"),
        "license": fields.get("License"),
        "license_files": sorted(fields.get_all("License-File", [])),
        "requires_dist": sorted(fields.get_all("Requires-Dist", [])),
    }
