"""Generate the cover and heroine portraits of a novel via ComfyUI and store the URLs in meta.json.

Usage:
  .venv\\Scripts\\python novel_images.py tsuiho-kantei          # only missing images
  .venv\\Scripts\\python novel_images.py tsuiho-kantei --redo   # regenerate all
"""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from app.server import comfy_generate  # noqa: E402


async def main(slug: str, redo: bool) -> None:
    p = ROOT / "novels" / slug / "meta.json"
    meta = json.loads(p.read_text(encoding="utf-8"))

    def save():
        p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    if redo or not meta.get("cover"):
        print("cover ...", flush=True)
        meta["cover"] = await comfy_generate(meta["cover_prompt"], nsfw=False)
        save()
        print("  ->", meta["cover"])
    for h in meta["heroines"]:
        if redo or not h.get("image"):
            print(h["name"], "...", flush=True)
            h["image"] = await comfy_generate(h["prompt"], nsfw=False)
            save()
            print("  ->", h["image"])


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], "--redo" in sys.argv))
