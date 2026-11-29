"""Publish verified checkpoints to a separately administered filesystem."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol

from sqlalchemy import select

from . import main as core
from .evidence_chain import canonical, lock_project, verify


class AnchorProvider(Protocol):
    def read(self, project_id: str) -> dict | None: ...
    def publish(self, project_id: str, checkpoint: dict) -> None: ...


class DirectoryAnchor:
    def __init__(self, directory: Path):
        self.directory = directory

    def _path(self, project_id):
        return self.directory / (
            hashlib.sha256(project_id.encode()).hexdigest() + ".json"
        )

    def read(self, project_id):
        if not self.directory.is_dir():
            raise OSError("Anchor directory is unavailable")
        try:
            with self._path(project_id).open(encoding="utf-8") as file:
                value = json.loads(file.read(4096))
        except FileNotFoundError:
            return None
        if (
            not isinstance(value, dict)
            or value.get("project_id") != project_id
            or type(value.get("position")) is not int
            or value["position"] < 1
            or not isinstance(value.get("digest"), str)
            or len(value["digest"]) != 64
            or any(char not in "0123456789abcdef" for char in value["digest"])
        ):
            raise ValueError("Malformed external checkpoint")
        return value

    def publish(self, project_id, checkpoint):
        path = self._path(project_id)
        temporary = None
        try:
            with NamedTemporaryFile(
                dir=self.directory, delete=False, mode="w", encoding="utf-8"
            ) as file:
                temporary = Path(file.name)
                file.write(canonical(checkpoint))
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def configured_provider() -> AnchorProvider | None:
    directory = os.getenv("EVIDENCE_ANCHOR_DIRECTORY")
    return DirectoryAnchor(Path(directory)) if directory else None


def verification(db, project_id, *, selected=None):
    provider = configured_provider()
    checkpoint, status = None, "unconfigured"
    if provider:
        try:
            checkpoint = provider.read(project_id)
            status = "pending"
        except (OSError, ValueError):
            status = "unavailable"
    result = verify(db, project_id, checkpoint, selected=selected)
    if checkpoint:
        status = "anchored" if result["checkpoint_matches"] else "mismatch"
    return {
        **result,
        "anchor_status": status,
        "anchor_through": checkpoint["position"] if checkpoint else None,
    }


def publish_checkpoint(db, project_id, provider: AnchorProvider):
    lock_project(db, project_id)
    previous = provider.read(project_id)
    result = verify(db, project_id, previous)
    if result["status"] == "invalid" or result["checkpoint_matches"] is False:
        raise ValueError("Evidence verification failed")
    position = result["head_position"]
    if position and (previous is None or previous["position"] < position):
        provider.publish(
            project_id,
            {
                "project_id": project_id,
                "position": position,
                "digest": result["head_hash"],
            },
        )


def main():
    provider = configured_provider()
    if provider is None:
        raise SystemExit("Evidence anchoring is unconfigured")
    with core.SessionLocal() as db:
        projects = db.scalars(select(core.Project.id)).all()
    failed = False
    for project_id in projects:
        try:
            with core.SessionLocal.begin() as db:
                publish_checkpoint(db, project_id, provider)
        except (OSError, ValueError):
            failed = True
    if failed:
        raise SystemExit("One or more evidence checkpoints could not be published")


if __name__ == "__main__":
    main()
