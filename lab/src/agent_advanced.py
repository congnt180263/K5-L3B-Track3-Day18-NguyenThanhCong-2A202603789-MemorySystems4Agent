from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    CompactMemoryManager,
    UserProfileStore,
    answer_recall_question,
    estimate_tokens,
    extract_profile_updates,
    merge_profile_facts,
    parse_profile_markdown,
    render_profile_markdown,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """Agent B: combines within-session recent messages, persistent `User.md`, and compact memory."""

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}
        self._thread_keys_by_id: dict[str, set[str]] = {}
        self.langchain_agent = None

    def _thread_key(self, user_id: str, thread_id: str) -> str:
        key = f"{user_id}::{thread_id}"
        self._thread_keys_by_id.setdefault(thread_id, set()).add(key)
        return key

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Route between offline mode and optional live mode."""

        if self.langchain_agent is not None and not self.force_offline:
            result = self.langchain_agent.invoke(
                {"messages": [{"role": "user", "content": message}]},
                config={"configurable": {"thread_id": self._thread_key(user_id, thread_id)}},
            )
            return {"response": str(result), "mode": "live"}
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        keys = self._thread_keys_by_id.get(thread_id)
        if not keys:
            return 0
        return sum(self.compact_memory.compaction_count(k) for k in keys)

    def _persist_profile_updates(self, user_id: str, updates: dict[str, str]) -> None:
        if not updates:
            return
        existing_text = self.profile_store.read_text(user_id)
        existing_facts = parse_profile_markdown(existing_text)
        merged = merge_profile_facts(existing_facts, updates)
        if merged == existing_facts and existing_text:
            return

        # Use targeted edit_text when updating existing fields in an already structured profile.
        if existing_text.startswith(f"# User Profile: {user_id}") and set(merged.keys()) == set(existing_facts.keys()):
            all_edited = True
            for key, new_val in merged.items():
                old_val = existing_facts.get(key)
                if old_val != new_val:
                    changed = self.profile_store.edit_text(
                        user_id,
                        f"- {key}: {old_val}",
                        f"- {key}: {new_val}",
                    )
                    if not changed:
                        all_edited = False
                        break
            if all_edited:
                return

        rendered = render_profile_markdown(user_id, merged)
        if rendered:
            self.profile_store.write_text(user_id, rendered)

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Deterministic offline path: extract -> persist -> compact -> prompt -> respond -> account."""

        updates = extract_profile_updates(message)
        self._persist_profile_updates(user_id, updates)

        t_key = self._thread_key(user_id, thread_id)
        self.compact_memory.append(t_key, "user", message)

        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)
        response_text = self._offline_response(user_id, thread_id, message)

        self.compact_memory.append(t_key, "assistant", response_text)

        turn_tokens = estimate_tokens(message) + estimate_tokens(response_text)
        self.thread_tokens[thread_id] = self.thread_tokens.get(thread_id, 0) + turn_tokens
        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens

        return {
            "response": response_text,
            "prompt_tokens": prompt_tokens,
            "mode": "offline",
        }

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        profile_text = self.profile_store.read_text(user_id)
        ctx = self.compact_memory.context(self._thread_key(user_id, thread_id))
        summary_text = str(ctx.get("summary", ""))
        recent_messages: list[dict[str, str]] = ctx.get("messages", [])  # type: ignore[assignment]
        return (
            estimate_tokens(profile_text)
            + estimate_tokens(summary_text)
            + sum(estimate_tokens(m["content"]) for m in recent_messages)
        )

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        profile_text = self.profile_store.read_text(user_id)
        facts = parse_profile_markdown(profile_text)
        ctx = self.compact_memory.context(self._thread_key(user_id, thread_id))
        summary_text = str(ctx.get("summary", ""))
        recent_messages: list[dict[str, str]] = ctx.get("messages", [])  # type: ignore[assignment]
        return answer_recall_question(
            message,
            facts,
            recent_messages=recent_messages,
            summary=summary_text,
        )

    def _maybe_build_langchain_agent(self):
        return build_chat_model(self.config.model)
