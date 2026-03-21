import os
import requests

GROQ_API_KEY = os.getenv("GROQ_API_KEY")


def ask_ai(prompt: str, system_msg: str = "你是一個專業助手") -> str:
    if not GROQ_API_KEY:
        return "AI Key not set"
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": "llama-3.3-70b-versatile",
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.2
    }
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=60)
        return r.json()["choices"][0]["message"]["content"]
    except:
        return "AI 摘要失敗"
