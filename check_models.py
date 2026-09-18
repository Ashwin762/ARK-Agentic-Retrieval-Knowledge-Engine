import requests, os
from dotenv import load_dotenv

load_dotenv()
r = requests.get(
    "https://api.groq.com/openai/v1/models",
    headers={"Authorization": f"Bearer {os.getenv('GROQ_API_KEY')}"}
)
data = r.json()
if "data" in data:
    for m in data["data"]:
        modalities = m.get("input_modalities", [])
        vision_tag = " [VISION]" if "image" in modalities else ""
        print(f"{m['id']:<35} input={modalities}{vision_tag}")
else:
    print(data)