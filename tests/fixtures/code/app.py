import openai
from openai import OpenAI

# Realistic mistake: the key is hardcoded in source, not in env.
OPENAI_API_KEY = "sk-proj-9a8f2b1c7d4e6a3f0b9c1d2e3f4a5b6c7d8e9f0a1b2c"

client = OpenAI()

# Simple FAQ task using an expensive model.
resp = client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": "Ozetle bu metni"}],
)

# Another call with the key passed inline (also bad).
client.chat.completions.create(
    model="gpt-4o",
    api_key="sk-proj-another-real-key-value-1234567890abcdef",
    messages=[{"role": "user", "content": "SSS cevabi uret"}],
)
