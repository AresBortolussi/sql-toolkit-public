"""A deterministic review receipt containing hashes and the operation, never file paths."""

import hashlib

SCHEMA = "sqltoolkit-review/v1"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def receipt(version: str, operation: str, inputs: list[bytes], result: bytes) -> dict:
    return {
        "schema": SCHEMA,
        "tool": "sqltoolkit",
        "version": version,
        "operation": operation,
        "inputs": [sha256(data) for data in inputs],
        "output": sha256(result),
    }
