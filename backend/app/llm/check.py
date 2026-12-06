"""Check the configured Groq key, model availability, and rate-limit headers."""
import json
import sys

from app.config import get_settings
from app.llm.groq import check


def main() -> int:
    settings = get_settings()
    if settings.provider != "groq":
        print(json.dumps({"provider": settings.provider, "error": "Set LLM_PROVIDER=groq to check Groq"}, indent=2))
        return 2
    result = check(settings.groq_api_key, settings.groq_base_url,
                   [settings.groq_model_main, settings.groq_model_fast])
    print(json.dumps(result, indent=2, sort_keys=True))
    valid = result["key"] == "ok" and all(result["models"].values())
    return 0 if valid else 1


if __name__ == "__main__":
    sys.exit(main())
