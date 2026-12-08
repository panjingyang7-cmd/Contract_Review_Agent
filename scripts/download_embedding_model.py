"""Download the vetted BGE Chinese embedding weights into the project."""

from hashlib import sha256
from pathlib import Path

from modelscope import snapshot_download


MODEL_ID = "AI-ModelScope/bge-small-zh-v1.5"
MODEL_SHA256 = "354763b9b1357bc9c44f62c6be2276321081ed2567773608c0d0785b61d5a026"
TARGET = Path(__file__).resolve().parents[1] / "models" / "bge-small-zh-v1.5"


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    snapshot_download(MODEL_ID, revision="master", local_dir=str(TARGET),
                      ignore_file_pattern=["*.bin"], max_workers=4)
    weights = TARGET / "model.safetensors"
    if not weights.is_file():
        raise RuntimeError("下载未包含 model.safetensors")
    digest = sha256(weights.read_bytes()).hexdigest()
    if digest != MODEL_SHA256:
        raise RuntimeError(f"模型权重校验失败：{digest}")
    print(f"模型已下载并校验：{TARGET}")


if __name__ == "__main__":
    main()
