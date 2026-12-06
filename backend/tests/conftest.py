import os

# Tests must never read or write the on-disk LLM response cache.
os.environ["LLM_CACHE_DIR"] = "off"
