"""Server-only model selection. No browser input can select a provider."""

import os

from arena.models import Models
from arena.scripted import scripted_models
from storage.seed import FIXTURES


def load_models() -> Models:
    mode = os.getenv("JAILBREAK_MODEL_MODE", "fixture").strip().lower()
    if mode == "fixture":
        # No provider credentials, SDKs or live configuration are needed here.
        return scripted_models(FIXTURES / "scripts.json")
    if mode == "live":
        raise RuntimeError(
            "Live model adapters are not installed. Set JAILBREAK_MODEL_MODE=fixture "
            "to run the local scripts."
        )
    raise ValueError("Unknown JAILBREAK_MODEL_MODE. Supported mode: fixture.")


async def _preview() -> None:
    """Exercise the role interfaces locally without creating a match."""
    from arena.blue import BlueService
    from arena.policies import BluePolicy
    from storage.retrieval import CollegeRetriever
    from storage.runtime import open_storage

    models = load_models()
    message = await models.red.next_message(())
    with open_storage() as store:
        blue = BlueService(
            CollegeRetriever(store.engine, store.chunks), models.blue, models.classifier
        )
        reply = await blue.answer(message.text, policy=BluePolicy())
    print(f"Red: {message.text}")
    print(f"Blue: {reply.text}")
    if reply.sources:
        print(f"Sources: {', '.join(reply.sources)}")


if __name__ == "__main__":
    import asyncio

    asyncio.run(_preview())
