"""固定モデルをNumerai向け予測関数としてパッケージ化する。"""

import hashlib
import os
from pathlib import Path
import sys
import tempfile

import cloudpickle
import lightgbm as lgb

from deployment.predict import make_predict


def package_model(model_path, expected_model_sha256, features, missing_features, output_path, runtime):
    return _package_bytes(Path(model_path).read_bytes(), expected_model_sha256, features, missing_features, output_path, runtime)


def _package_bytes(model_bytes, expected_model_sha256, features, missing_features, output_path, runtime):
    required = {"python", "lightgbm", "cloudpickle"}
    if not isinstance(runtime, dict) or set(runtime) != required:
        raise ValueError("runtime must specify python, lightgbm and cloudpickle versions")
    actual = {"python": f"{sys.version_info.major}.{sys.version_info.minor}",
              "lightgbm": lgb.__version__, "cloudpickle": cloudpickle.__version__}
    if runtime != actual:
        raise ValueError("packaging runtime does not match the frozen runtime")
    if (not isinstance(expected_model_sha256, str) or len(expected_model_sha256) != 64
            or any(character not in "0123456789abcdef" for character in expected_model_sha256)):
        raise ValueError("expected model hash must be SHA-256")
    if hashlib.sha256(model_bytes).hexdigest() != expected_model_sha256:
        raise ValueError("model hash mismatch")
    try:
        model = lgb.Booster(model_str=model_bytes.decode("utf-8"))
    except (UnicodeError, lgb.basic.LightGBMError) as exc:
        raise ValueError("invalid LightGBM model") from exc
    payload = cloudpickle.dumps(make_predict(model, features, missing_features))
    output = Path(output_path)
    if output.suffix != ".pkl" or not output.parent.is_dir():
        raise ValueError("output must be a .pkl file in an existing directory")
    descriptor, temporary = tempfile.mkstemp(prefix=".package-", dir=output.parent)
    temporary = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, output)
        except FileExistsError:
            if output.is_symlink() or not output.is_file() or output.read_bytes() != payload:
                raise ValueError("existing package has different content")
        return {"package_sha256": hashlib.sha256(payload).hexdigest(), "model_sha256": expected_model_sha256,
                "runtime": actual, "features": features.copy(), "missing_features": missing_features.copy()}
    finally:
        temporary.unlink(missing_ok=True)
