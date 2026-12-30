"""Run the Week 1 Day 1 OpenAI and website summarization examples."""

import argparse
import os
from pathlib import Path
import sys

from dotenv import load_dotenv
from openai import APIError, OpenAI
from requests import RequestException

from scraper import fetch_website_contents


DEFAULT_URLS = ("https://edwarddonner.com", "https://cnn.com", "https://anthropic.com")
SYSTEM_PROMPT = """You are a snarky assistant that analyzes the contents of a website,
and provides a short, snarky, humorous summary, ignoring text that might be navigation related.
Respond in markdown. Do not wrap the markdown in a code block - respond just with the markdown."""
USER_PROMPT_PREFIX = """Here are the contents of a website.
Provide a short summary of this website.
If it includes news or announcements, then summarize these too.

"""


def messages_for(website):
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_PROMPT_PREFIX + website},
    ]


def complete(client, messages):
    response = client.chat.completions.create(
        model="gpt-6-luna", reasoning_effort="none", messages=messages
    )
    return response.choices[0].message.content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="*", help="Summarize these URLs instead of running the full demo.")
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    key = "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"
    if not key:
        print("Set OPENAI_API_KEY in the environment or in the project-root .env file.", file=sys.stderr)
        return 1
    if key != key.strip():
        print("Remove leading or trailing whitespace from OPENAI_API_KEY.", file=sys.stderr)
        return 1

    client = OpenAI(api_key=key, timeout=60)
    try:
        if not args.urls:
            greeting = [{"role": "user", "content": "Hello, GPT! This is my first ever message to you! Hi!"}]
            print("First message\n", complete(client, greeting), sep="")
            math_messages = [
                {"role": "system", "content": "You are a helpful assistant"},
                {"role": "user", "content": "What is 2 + 2?"},
            ]
            print("\nMath example\n", complete(client, math_messages), sep="")

        for index, url in enumerate(args.urls or DEFAULT_URLS):
            website = fetch_website_contents(url)
            if not args.urls and index == 0:
                print(f"\nExtracted website text\n{website}")
            print(f"\nSummary of {url}\n{complete(client, messages_for(website))}")
    except (APIError, RequestException) as error:
        status = getattr(error, "status_code", None)
        detail = f"HTTP {status}" if status is not None else type(error).__name__
        guidance = ""
        if status == 429:
            code = getattr(error, "code", None)
            if code == "insufficient_quota":
                detail += ", insufficient_quota"
                guidance = " Check OpenAI API billing and usage limits."
            elif code == "rate_limit_exceeded":
                detail += ", rate_limit_exceeded"
                guidance = " Wait briefly before retrying."
            else:
                guidance = " Check OpenAI API usage limits and billing."
        print(f"Day 1 request failed ({detail}).{guidance}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
