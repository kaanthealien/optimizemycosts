import openai
from openai import OpenAI

client = OpenAI()

# Simple FAQ task using an expensive model.
resp = client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": "Ozetle bu metni"}],
)

# Sending personal data abroad (KVKK risk).
email = "musteri@example.com"
user_msg = f"Lutfen ad soyad: Ahmet Yilmaz, email: {email}, telefon: +905551234567"
client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": user_msg}],
)
