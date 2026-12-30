"""Run the API examples from the Week 1 Day 2 notebook."""

import argparse
import os
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("openai", "gemini", "ollama", "all"), default="openai")
    parser.add_argument("--prompt", default="Tell me a fun fact")
    args = parser.parse_args()

    import requests
    from dotenv import load_dotenv
    from openai import APIError, OpenAI

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    messages = [{"role": "user", "content": args.prompt}]

    def chat(label, client, model, **options):
        response = client.chat.completions.create(model=model, messages=messages, **options)
        print(f"\n{label}\n{response.choices[0].message.content}")

    def run_openai():
        key = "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"
        if not key:
            raise ValueError("Set OPENAI_API_KEY in the environment or in the project-root .env file.")
        model = "gpt-6-luna"
        response = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "reasoning_effort": "none", "messages": messages},
            timeout=60,
        )
        response.raise_for_status()
        print(f"OpenAI via HTTP\n{response.json()['choices'][0]['message']['content']}")
        chat("OpenAI via SDK", OpenAI(api_key=key, timeout=60), model, reasoning_effort="none")

    def run_gemini():
        key = os.getenv("GOOGLE_API_KEY")
        if not key:
            raise ValueError("Set GOOGLE_API_KEY in the environment or in the project-root .env file.")
        client = OpenAI(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            api_key=key,
            timeout=60,
        )
        chat("Gemini", client, "gemini-3.1-flash-lite")

    def run_ollama():
        url = "http://localhost:11434"
        response = requests.get(url, timeout=5)
        response.raise_for_status()
        print(response.text)
        client = OpenAI(base_url=f"{url}/v1", api_key="ollama", timeout=120)
        for model in ("llama3.2", "deepseek-r1:1.5b"):
            subprocess.run(["ollama", "pull", model], check=True)
            chat(f"Ollama ({model})", client, model)

    failed = False
    for provider, run in (("openai", run_openai), ("gemini", run_gemini), ("ollama", run_ollama)):
        if args.provider not in (provider, "all"):
            continue
        try:
            run()
        except (requests.RequestException, APIError, OSError, subprocess.CalledProcessError) as error:
            response = getattr(error, "response", None)
            status = getattr(response, "status_code", None)
            detail = f"HTTP {status}" if status is not None else type(error).__name__
            if provider == "openai" and status == 429:
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                api_error = payload.get("error") if isinstance(payload, dict) else None
                code = api_error.get("code") if isinstance(api_error, dict) else None
                if code == "insufficient_quota":
                    detail += " (insufficient_quota). Check OpenAI API billing and usage limits."
                elif code == "rate_limit_exceeded":
                    detail += " (rate_limit_exceeded). Wait briefly before retrying."
                else:
                    detail += ". Check OpenAI API usage limits and billing."
            print(f"{provider}: {detail}")
            failed = True
        except ValueError as error:
            print(f"{provider}: {error}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
