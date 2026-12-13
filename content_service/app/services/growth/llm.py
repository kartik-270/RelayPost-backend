"""Fast, timeout-guarded JSON LLM helper for Growth workflows (reuses existing GEMINI_API_KEY)."""
import asyncio
import json
import os
from typing import Any, Optional

import google.generativeai as genai


async def call_growth_llm_json(
    prompt: str,
    temperature: float = 0.6,
    timeout_seconds: float = 25.0,
) -> Optional[dict]:
    """
    Call Gemini/Gemma once with a hard timeout so interactive growth endpoints never hang.
    Defaults to gemma-4-26b-a4b-it (matching content_service/app/main.py) for fast responses.
    """
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return None

    model_name = (
        os.getenv("GROWTH_GEMINI_MODEL")
        or os.getenv("GEMINI_MODEL_NAME")
        or "gemma-4-26b-a4b-it"
    )
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(model_name)

    try:
        response = await asyncio.wait_for(
            model.generate_content_async(
                prompt,
                generation_config={"temperature": temperature, "top_p": 0.95},
            ),
            timeout=timeout_seconds,
        )
        text = getattr(response, "text", "") or ""
        decoder = json.JSONDecoder()
        pos = 0
        parsed_objects: list[Any] = []
        while pos < len(text):
            start = text.find("{", pos)
            if start == -1:
                break
            try:
                obj, end_pos = decoder.raw_decode(text[start:])
                if isinstance(obj, dict):
                    parsed_objects.append(obj)
                pos = start + end_pos
            except json.JSONDecodeError:
                pos = start + 1

        if parsed_objects:
            return parsed_objects[-1]
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None
    except Exception as e:
        print(f"[GROWTH LLM] Fallback triggered ({model_name}): {type(e).__name__}: {str(e)[:160]}")
        return None
