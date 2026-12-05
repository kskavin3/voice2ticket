"""Check the configured cloud model with a synthetic prompt and no ticket connector."""

import argparse
import asyncio
import os

from dotenv import load_dotenv

from voice2ticket.live import GeminiLiveSettings, build_live_backend


async def check() -> None:
    settings = GeminiLiveSettings.from_environment()
    if settings.backend == "mock":
        raise SystemExit("Select a cloud backend to test a real audio reply.")
    async with asyncio.timeout(30), build_live_backend(settings).open("en") as session:
        await session.send_text("Say hello briefly for this audio check.")
        audio_bytes = 0
        async for event in session.events():
            if event.type == "audio":
                audio_bytes += len(event.data)
            if event.type == "turn_complete" and audio_bytes >= 4800:
                print(f"{settings.model} completed a reply with {audio_bytes} bytes of audio.")
                return
        raise RuntimeError("The session ended before an audio reply arrived.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["agent_platform", "developer"])
    args = parser.parse_args()
    load_dotenv(".env")
    if args.backend:
        os.environ["LIVE_BACKEND"] = args.backend
    asyncio.run(check())
