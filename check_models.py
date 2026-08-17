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
        print(m["id"])
else:
    print(data)