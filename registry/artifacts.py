"""内容hashで識別するローカルartifactの保存。"""

import hashlib
import os
from pathlib import Path
import tempfile


def store_file(source, directory):
    """既存artifactを上書きせず、コピーのhashと保存先を返す。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=directory)
    temporary = Path(temporary)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(descriptor, "wb") as output, Path(source).open("rb") as input_file:
            for block in iter(lambda: input_file.read(1024 * 1024), b""):
                output.write(block)
                digest.update(block)
                size += len(block)
            output.flush()
            os.fsync(output.fileno())
        sha256 = digest.hexdigest()
        destination = directory / sha256
        try:
            os.link(temporary, destination)
        except FileExistsError:
            existing = hashlib.sha256()
            existing_size = 0
            with destination.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    existing.update(block)
                    existing_size += len(block)
            if existing_size != size or existing.hexdigest() != sha256:
                raise ValueError("existing artifact does not match its hash")
        return {"path": str(destination.resolve()), "sha256": sha256, "size_bytes": size}
    finally:
        temporary.unlink(missing_ok=True)
