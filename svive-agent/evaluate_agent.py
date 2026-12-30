"""Evaluate saved cases or run deterministic grounding checks."""

import argparse
import asyncio
import csv
import json
import re
import sys
from types import SimpleNamespace

from mcp.types import CallToolResult, Tool

from agent import AgentError, FAILURE_PREFIX, InsuranceAgent, open_agent


def normalized(text):
    text = re.sub(r"\[S[1-9]\d*\]", "", text)
    return " ".join(text.casefold().split())


def load_cases(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"question", "expected_answer"}.issubset(reader.fieldnames or []):
            raise ValueError("CSV must have question and expected_answer columns.")
        cases = []
        for row in reader:
            question = (row["question"] or "").strip()
            expected = (row["expected_answer"] or "").strip()
            expected_status = (row.get("expected_status") or "").strip().upper()
            if not question or not (expected or expected_status):
                raise ValueError(f"CSV line {reader.line_num} requires a question and an expected answer or status.")
            cases.append((question, expected, expected_status))
    if not cases:
        raise ValueError("CSV must contain at least one case.")
    return cases


async def evaluate(agent, cases, *, contains=False):
    results = []
    for question, expected, *optional in cases:
        expected_status = optional[0] if optional else ""
        result = await agent.answer(question)
        answer = result["answer"]
        trace = result["tool_calls"]
        actual = normalized(answer)
        target = normalized(expected)
        failed = FAILURE_PREFIX in answer
        failures = [call["result_summary"] for call in trace if call["status"] in {"error", "malformed"}]
        status = result.get("status")
        correct = (not failed and (not expected_status or status == expected_status)
                   and (not target or (target in actual if contains else target == actual)))
        results.append({
            "question": question, "expected_answer": expected, "answer": answer,
            "expected_status": expected_status, "status": status,
            "untraceable_values": result.get("untraceable_values", []),
            "correct": correct, "failed": failed, "tool_failures": failures,
            "tool_calls": sum(call["status"] != "malformed" for call in trace),
        })
    total = len(results)
    correct = sum(row["correct"] for row in results)
    calls = sum(row["tool_calls"] for row in results)
    not_found = [row for row in results if row["expected_status"] == "NOT_FOUND"]
    correct_not_found = sum(row["status"] == "NOT_FOUND" for row in not_found)
    return {
        "cases": total, "correct": correct, "accuracy": correct / total,
        "failed_cases": sum(row["failed"] for row in results),
        "tool_failures": sum(len(row["tool_failures"]) for row in results),
        "total_tool_calls": calls, "mean_tool_calls": calls / total, "results": results,
        "expected_not_found": len(not_found), "correct_not_found": correct_not_found,
        "correct_not_found_rate": correct_not_found / len(not_found) if not_found else None,
    }


async def grounding_checks():
    hit = {"file": "guide.pdf", "path": "rating_docs/guide.pdf", "location": "page 2",
           "content": "Minimum premium is $125.", "grounded": True}
    search = Tool(name="search_documents", inputSchema={
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"],
    })
    fixtures = [
        ("What is the minimum premium with an empty index?", 0, False, None, "NO_INDEX"),
        ("Who won the match?", 1, False, None, "NOT_FOUND"),
        ("What is the hail deductible?", 1, False, None, "NOT_FOUND"),
        ("What is the minimum premium?", 1, True, "GROUNDED: $125 [S1].", "GROUNDED"),
        ("What are the minimum premium and deductible?", 1, True,
         "PARTIAL: The minimum is $125 [S1]. The deductible was unavailable.", "PARTIAL"),
        ("What is the base premium?", 1, True, "GROUNDED: $999 [S1].", "UNVERIFIED"),
    ]
    fixtures_by_question = {fixture[0]: fixture for fixture in fixtures}

    async def answer(question):
        _, chunks, grounded, draft, _ = fixtures_by_question[question]
        model_calls = 0

        async def tool(name, args, **kwargs):
            data = ({"total_chunks": chunks} if name == "get_index_status" else
                    {"results": [hit], "grounded": grounded})
            return CallToolResult(content=[], structuredContent=data)

        async def model(messages, tools=None):
            nonlocal model_calls
            model_calls += 1
            assert chunks, "An empty index reached the model"
            if model_calls == 1:
                return {"tool_calls": [{"function": {"name": "search_documents", "arguments": {"query": question}}}]}
            if tools:
                if not grounded:
                    assert hit["content"] not in messages[-1]["content"]
                return {"content": "Draft"}
            assert grounded, "An ungrounded search reached final generation"
            return {"content": draft}

        agent = InsuranceAgent(SimpleNamespace(call_tool=tool), [search], SimpleNamespace(chat=model))
        result = await agent.answer(question)
        if draft and "$999" in draft:
            assert result["untraceable_values"] == ["999"]
        return result

    return await evaluate(SimpleNamespace(answer=answer), [(q, "", status) for q, _, _, _, status in fixtures])


async def run(args, cases):
    async with open_agent(model=args.model, memory_turns=0) as agent:
        return await evaluate(agent, cases, contains=args.contains)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", nargs="?")
    parser.add_argument("--grounding-checks", action="store_true", help="Run the deterministic grounding scenarios.")
    parser.add_argument("--model", help="Override OLLAMA_CHAT_MODEL.")
    parser.add_argument("--contains", action="store_true", help="Match expected text anywhere in the answer.")
    args = parser.parse_args()
    if args.grounding_checks == bool(args.csv_path):
        parser.error("choose a CSV or --grounding-checks")
    try:
        report = asyncio.run(grounding_checks() if args.grounding_checks else run(args, load_cases(args.csv_path)))
    except (AgentError, ValueError, OSError, csv.Error) as exc:
        print(FAILURE_PREFIX + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["failed_cases"] > 0 or args.grounding_checks and report["accuracy"] < 1)


if __name__ == "__main__":
    raise SystemExit(main())
