from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import tempfile
from typing import Any
import unicodedata

from tabulate import tabulate

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Read JSON conversations from disk."""

    return json.loads(path.read_text(encoding="utf-8"))


def recall_points(answer: str, expected: list[str]) -> float:
    """Return 0, 0.5, or 1 depending on how many expected facts appear (NFC + casefold)."""

    if not expected:
        return 0.0
    normalized_answer = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in normalized_answer)
    if hits == len(expected):
        return 1.0
    if hits > 0:
        return 0.5
    return 0.0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Lightweight offline quality heuristic on a [0, 5] scale.

    Formula:
    - 3.5 * recall_points(answer, expected)
    - +1.0 if non-empty and not an "unknown" fallback (or +0.5 if very short < 10 chars)
    - +0.5 if concise (<= 500 chars) and structured/complete (>= 5 words or bullet list)
    Clamped to [0.0, 5.0]. Does not measure true LLM semantic quality.
    """

    cleaned = unicodedata.normalize("NFC", answer or "").strip()
    if not cleaned:
        return 0.0

    recall = recall_points(cleaned, expected)
    score = 3.5 * recall

    lowered = cleaned.casefold()
    is_unknown = "chưa có thông tin" in lowered or "không biết" in lowered
    if not is_unknown:
        score += 1.0 if len(cleaned) >= 10 else 0.5
        if len(cleaned) <= 500 and ("- " in cleaned or len(cleaned.split()) >= 5):
            score += 0.5

    return round(min(5.0, max(0.0, score)), 2)


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """Evaluate one agent across conversations using fresh recall threads after each conversation."""

    users = sorted({str(conv["user_id"]) for conv in conversations})
    initial_sizes = {user_id: int(agent.memory_file_size(user_id)) for user_id in users}

    seen_threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for conv_idx, conv in enumerate(conversations):
        conv_id = str(conv["id"])
        user_id = str(conv["user_id"])
        train_thread = f"{conv_id}__train_{conv_idx}"
        seen_threads.append(train_thread)

        for turn in conv["turns"]:
            agent.reply(user_id, train_thread, turn)

        for q_idx, question_item in enumerate(conv["recall_questions"]):
            recall_thread = f"{conv_id}__recall_{conv_idx}_{q_idx}"
            seen_threads.append(recall_thread)
            result = agent.reply(user_id, recall_thread, str(question_item["question"]))
            answer = str(result.get("response", ""))
            expected = list(question_item.get("expected_contains", []))
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    agent_tokens_only = sum(int(agent.token_usage(t)) for t in seen_threads)
    prompt_tokens_processed = sum(int(agent.prompt_token_usage(t)) for t in seen_threads)
    compactions = sum(int(agent.compaction_count(t)) for t in seen_threads)
    memory_growth_bytes = sum(int(agent.memory_file_size(u)) - initial_sizes[u] for u in users)

    avg_recall = round(sum(recall_scores) / len(recall_scores), 3) if recall_scores else 0.0
    avg_quality = round(sum(quality_scores) / len(quality_scores), 2) if quality_scores else 0.0

    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=agent_tokens_only,
        prompt_tokens_processed=prompt_tokens_processed,
        recall_score=avg_recall,
        response_quality=avg_quality,
        memory_growth_bytes=memory_growth_bytes,
        compactions=compactions,
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Format benchmark rows as a GitHub-flavored Markdown table."""

    headers = [
        "Agent",
        "Agent tokens only",
        "Prompt tokens processed",
        "Cross-session recall",
        "Response quality",
        "Memory growth (bytes)",
        "Compactions",
    ]
    table_data = [
        [
            row.agent_name,
            row.agent_tokens_only,
            row.prompt_tokens_processed,
            f"{row.recall_score:.3f}",
            f"{row.response_quality:.2f}",
            row.memory_growth_bytes,
            row.compactions,
        ]
        for row in rows
    ]
    return tabulate(table_data, headers=headers, tablefmt="github", disable_numparse=True)


def _run_suite(suite_title: str, conversations: list[dict[str, Any]], base_config) -> str:
    rows: list[BenchmarkRow] = []
    for agent_name, agent_cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        with tempfile.TemporaryDirectory() as tmp_dir:
            isolated_config = replace(base_config, state_dir=Path(tmp_dir), live_mode=False)
            agent = agent_cls(isolated_config, force_offline=True)
            rows.append(run_agent_benchmark(agent_name, agent, conversations, isolated_config))
    return f"## {suite_title}\n\n{format_rows(rows)}"


def main() -> None:
    """Run Standard and Long-Context Stress benchmark suites with isolated clean state."""

    root = Path(__file__).resolve().parents[2]
    config = load_config(root)

    standard = load_conversations(config.data_dir / "conversations.json")
    stress = load_conversations(config.data_dir / "advanced_long_context.json")

    print(_run_suite("Standard Benchmark (10 conversations, 101 turns, 14 recall questions)", standard, config))
    print()
    print(_run_suite("Long-Context Stress Benchmark (1 conversation, 16 turns, 3 recall questions)", stress, config))


if __name__ == "__main__":
    main()
