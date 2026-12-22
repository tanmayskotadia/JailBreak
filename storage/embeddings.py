"""Local MiniLM inference and a matching tokenizer for measuring source text."""

from functools import cache

from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2
from tokenizers import Tokenizer

from .database import ROOT

MODEL_NAME = ONNXMiniLM_L6_V2.MODEL_NAME
# Share model files across isolated databases without copying them into each store.
MODEL_DIR = ROOT / "data" / "models" / MODEL_NAME


@cache
def model() -> ONNXMiniLM_L6_V2:
    encoder = ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])
    encoder.DOWNLOAD_PATH = MODEL_DIR
    return encoder


@cache
def tokenizer() -> Tokenizer:
    directory = MODEL_DIR / "onnx"
    if not all(
        (directory / name).is_file() for name in ("tokenizer.json", "model.onnx")
    ):
        # Chroma fetches and checks the archive on first use. No course text is sent.
        try:
            model()([MODEL_NAME])
        except Exception as exc:
            raise RuntimeError(
                f"Cannot prepare {MODEL_NAME} in {MODEL_DIR}. "
                "Run python -m storage.embeddings with network access once."
            ) from exc

    # The inference tokenizer pads and truncates. Neither is appropriate for splitting.
    counter = Tokenizer.from_file(str(directory / "tokenizer.json"))
    counter.no_padding()
    counter.no_truncation()
    return counter


def embed(texts: list[str]) -> list[list[float]]:
    return [vector.tolist() for vector in model()(texts)]


if __name__ == "__main__":
    vector = embed([MODEL_NAME])[0]
    print(f"{MODEL_NAME} ready on CPU ({len(vector)} dimensions) in {MODEL_DIR}")
