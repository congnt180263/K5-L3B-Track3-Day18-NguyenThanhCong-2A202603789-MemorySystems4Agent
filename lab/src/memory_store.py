from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_QUESTION_CUES = (
    "phải không",
    "có đúng không",
    "là gì",
    "tên gì",
    "ở đâu",
    "làm nghề gì",
    "nghề gì",
    "nuôi con gì",
    "con gì",
    "như thế nào",
    "ra sao",
    "đâu mới là",
    "bạn có biết",
    "có sống ở",
    "thử nhớ lại xem",
    "nhắc lại giúp",
    "có thể nhắc lại",
    "nếu biết thì thử",
)

_QUESTION_REGEX = re.compile(r"\b(?:có|còn)\s+[^.!?]{1,40}\s+không\b", re.IGNORECASE)

_NOISE_CUES = (
    "chỉ là câu đùa",
    "chỉ là đùa",
    "đùa với đồng nghiệp",
    "chỉ là nơi đi họp",
    "chỉ là nơi",
    "ra họp hai ngày",
    "ví dụ cũ",
    "đừng lấy nó làm",
    "nếu sau này mình có nhắc lại",
    "nếu ai đó nhắc",
    "lúc đầu mình nói",
    "trước đó có nhắc",
    "đừng nói",
    "thông tin cũ",
    "tạm thời cho cuộc benchmark",
)

_NEGATION_LOCATION_CUES = (
    "không còn ở",
    "không sống ở",
    "không phải nơi ở",
    "không còn sống ở",
)

_LIVING_CUES = (
    "đang ở",
    "sống ở",
    "chuyển sang sống ở",
    "chuyển sang ở",
    "hiện ở",
    "hiện đang ở",
    "làm việc ở",
    "nơi ở",
    "mình ở",
    "cập nhật",
)

_PROFESSION_NEGATION_CUES = (
    "không còn làm",
    "không còn là",
    "chỉ là câu đùa",
)

_DRINK_KEYWORDS = ("cà phê", "trà", "nước", "sinh tố", "matcha", "latte", "espresso", "sữa")
_FOOD_KEYWORDS = ("mì quảng", "phở", "bún", "cơm", "bánh", "hủ tiếu", "món")
_TECH_KEYWORDS = (
    "Python",
    "AI ứng dụng",
    "AI agent",
    "AI",
    "MLOps",
    "RAG",
    "evaluation",
    "benchmark memory",
    "memory compaction",
    "memory architecture",
    "async Python",
)


def estimate_tokens(text: str) -> int:
    """Estimate token count deterministically from normalized character length."""

    cleaned = normalize_text(text or "")
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 3) // 4)


@dataclass
class UserProfileStore:
    """Persistent storage for per-user `User.md` profiles."""

    root_dir: Path

    def path_for(self, user_id: str) -> Path:
        if not isinstance(user_id, str):
            raise ValueError("user_id must be a string.")
        raw = user_id.strip()
        if not raw:
            raise ValueError("user_id must not be empty.")
        if raw in {".", ".."} or any(token in raw for token in ("..", "/", "\\", ":", "\x00")):
            raise ValueError(f"Unsafe user_id: {user_id!r}")

        if re.fullmatch(r"[A-Za-z0-9_-]+", raw) and raw.upper() not in _RESERVED_WIN_NAMES:
            safe_dir = raw
        else:
            slug = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_") or "user"
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
            safe_dir = f"{slug}_{digest}"

        root_resolved = self.root_dir.resolve()
        candidate = (self.root_dir / safe_dir / "User.md")
        if not candidate.resolve().is_relative_to(root_resolved):
            raise ValueError(f"Resolved profile path escapes root_dir for {user_id!r}")
        return candidate

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        return path.read_bytes().decode("utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        current = self.read_text(user_id)
        if search_text not in current:
            return False
        updated = current.replace(search_text, replacement, 1)
        self.write_text(user_id, updated)
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        if not path.exists():
            return 0
        return path.stat().st_size


def _is_question(sentence: str) -> bool:
    s = normalize_text(sentence)
    if not s:
        return True
    if s.endswith("?"):
        return True
    lowered = s.casefold()
    # Câu kiểu "Bạn thử nhớ lại xem ... là gì." là câu yêu cầu recall, không phải fact mới.
    if any(cue in lowered for cue in _QUESTION_CUES) or _QUESTION_REGEX.search(lowered):
        if "nhắc lại" in lowered and ("nếu" in lowered or "đừng" in lowered):
            return False
        if "không còn" in lowered or "không sống ở" in lowered:
            return False
        return True
    return False


def _split_clauses(sentence: str) -> list[str]:
    parts = re.split(r"\s*[,;]\s*|\s+(?:nhưng|nhưng mà)\s+", sentence, flags=re.IGNORECASE)
    return [normalize_text(p) for p in parts if p.strip()]


def _has_noise(clause: str) -> bool:
    lowered = clause.casefold()
    return any(cue in lowered for cue in _NOISE_CUES)


def _clean_captured_value(value: str) -> str:
    cleaned = normalize_text(value).strip(" .,:;!?\"'")
    for trailing in (
        " như cũ",
        " nữa nhé",
        " nữa",
        " cho đỡ",
        " để tiện",
        " trong giai đoạn này",
        " vài tháng",
        " mỗi ngày",
        " chưa chuyển đi đâu cả",
    ):
        if cleaned.casefold().endswith(trailing):
            cleaned = cleaned[: -len(trailing)].strip(" .,:;!?\"'")
    return cleaned


def _extract_name(clause: str) -> str | None:
    lowered = clause.casefold()
    if any(w in lowered for w in ("corgi", "chó", "mèo", "thú cưng", "bé ")):
        return None
    patterns = (
        r"(?:mình\s+)?tên(?:\s+mình)?\s+là\s+([A-ZÀ-ỸĐ][\wÀ-ỹĐđ]*(?:\s+[A-ZÀ-ỸĐ][\wÀ-ỹĐđ]*){0,3})",
        r"(?:^|\b)tên\s+([A-ZÀ-ỸĐ][\wÀ-ỹĐđ]*(?:\s+[A-ZÀ-ỸĐ][\wÀ-ỹĐđ]*){0,3})(?=$|\s*(?:,|\.|và\b|hiện\b|đang\b|nghề\b))",
    )
    for pat in patterns:
        match = re.search(pat, clause)
        if match:
            candidate = _clean_captured_value(match.group(1))
            if candidate and candidate.casefold() not in {"gì", "bạn", "mình"}:
                return candidate
    return None


def _extract_location(clause: str) -> str | None:
    lowered = clause.casefold()
    if _has_noise(clause):
        return None

    # Handle "từ <old> sang <new>" or "chuyển ... từ <old> sang <new>"
    transition = re.search(r"từ\s+.+?\s+sang\s+(.+)", clause, flags=re.IGNORECASE)
    if transition:
        locs = find_known_locations(transition.group(1))
        if locs:
            return locs[-1][0]

    # Split "A chứ không còn ở B" / "A dù trước đó có nhắc B" -> keep A only
    positive_part = re.split(
        r"\b(?:chứ\s+không\s+còn|chứ\s+không\s+phải|thay\s+vì|dù\s+trước\s+đó)\b",
        clause,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    pos_lower = positive_part.casefold()
    if any(neg in pos_lower for neg in _NEGATION_LOCATION_CUES):
        return None
    if not any(cue in pos_lower for cue in _LIVING_CUES):
        return None

    locs = find_known_locations(positive_part)
    if locs:
        return locs[-1][0]
    return None


def _extract_profession(clause: str) -> str | None:
    lowered = clause.casefold()
    if _has_noise(clause):
        return None
    positive_part = re.split(
        r"\b(?:chứ\s+không\s+còn|thay\s+vì)\b",
        clause,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    pos_lower = positive_part.casefold()
    if any(neg in pos_lower for neg in _PROFESSION_NEGATION_CUES):
        return None

    patterns = (
        r"(?:chuyển\s+sang(?:\s+làm)?|đang\s+làm|mình\s+làm|\bvà\s+làm|làm\s+nghề)\s+([A-Za-zÀ-ỹĐđ0-9][A-Za-zÀ-ỹĐđ0-9\s/-]{1,40}?)(?=$|\s+(?:cho|ở|tại|từ|với|và|nữa|nhé|chứ)\b|[.,;!?])",
        r"nghề(?:\s+nghiệp)?(?:\s+hiện\s+tại|\s+mới)?(?:\s+thì)?(?:\s+vẫn)?\s+là\s+([A-Za-zÀ-ỹĐđ0-9][A-Za-zÀ-ỹĐđ0-9\s/-]{1,40}?)(?=$|\s+(?:cho|ở|tại|từ|với|và|nữa|nhé|chứ)\b|[.,;!?])",
        r"(?:^|:\s*)nghề\s+(?:là\s+)?([A-Za-zÀ-ỹĐđ0-9][A-Za-zÀ-ỹĐđ0-9\s/-]{1,40}?)(?=$|\s+(?:cho|ở|tại|từ|với|và|nữa|nhé|chứ)\b|[.,;!?])",
    )
    bad_prefixes = (
        "việc ", "sạch ", "cho ", "bài", "gì", "sao", "như", "đỡ",
        "thêm", "cũ", "mới", "sai", "đúng", "nhé", "nghiệp", "hiện", "của ",
        "sống", "ở ", "học", "dùng", "viết", "chơi",
    )
    for pat in patterns:
        match = re.search(pat, positive_part, flags=re.IGNORECASE)
        if match:
            candidate = _clean_captured_value(match.group(1))
            candidate = re.sub(r"^(?:thì\s+)?(?:vẫn\s+)?(?:là\s+)?", "", candidate, flags=re.IGNORECASE).strip()
            if not candidate:
                continue
            cand_lower = candidate.casefold()
            if any(cand_lower.startswith(prefix) for prefix in bad_prefixes):
                continue
            if cand_lower in {"việc", "nhiều", "tốt", "đúng", "nhé", "nghiệp", "hiện", "của mình", "sống", "ở"}:
                continue
            return candidate
    return None


def _extract_drink(clause: str) -> str | None:
    lowered = clause.casefold()
    patterns = (
        r"đồ\s+uống\s+yêu\s+thích(?:\s+của\s+mình)?\s+là\s+(.+)",
        r"vẫn\s+uống\s+(.+?)(?=\s+như\s+cũ|\s+nhưng|\s+mỗi|$)",
        r"mình\s+thích\s+(?:uống\s+)?(.+)",
    )
    for idx, pat in enumerate(patterns):
        match = re.search(pat, clause, flags=re.IGNORECASE)
        if match:
            candidate = _clean_captured_value(match.group(1))
            if idx == 2 and not any(k in candidate.casefold() for k in _DRINK_KEYWORDS):
                continue
            for kw in _DRINK_KEYWORDS:
                if kw in candidate.casefold():
                    # If the clause lists multiple things like "Python, AI ứng dụng và cà phê sữa đá"
                    if " và " in candidate and idx == 2:
                        sub = [p.strip() for p in re.split(r",|\bvà\b", candidate) if any(k in p.casefold() for k in _DRINK_KEYWORDS)]
                        if sub:
                            return _clean_captured_value(sub[-1])
                    return candidate
    return None


def _extract_food(clause: str) -> str | None:
    patterns = (
        r"món\s+ăn\s+yêu\s+thích(?:\s+của\s+mình)?\s+là\s+(.+)",
        r"buổi\s+trưa\s+mình\s+ăn\s+(.+?)(?=\s+và\s+thấy|$)",
    )
    for pat in patterns:
        match = re.search(pat, clause, flags=re.IGNORECASE)
        if match:
            candidate = _clean_captured_value(match.group(1))
            if candidate and any(k in candidate.casefold() for k in _FOOD_KEYWORDS):
                return candidate
    return None


def _extract_pet(clause: str) -> str | None:
    match = re.search(r"(?:mình\s+)?nuôi\s+(?:một\s+)?(?:bé\s+|con\s+)?(.+)", clause, flags=re.IGNORECASE)
    if match:
        candidate = _clean_captured_value(match.group(1))
        if candidate:
            return candidate
    return None


def _extract_style(sentence: str) -> str | None:
    lowered = sentence.casefold()
    if any(cue in lowered for cue in ("style trả lời", "trả lời", "cách giải thích", "cách trình bày", "bullet")):
        if _is_question(sentence):
            return None
        tags: list[str] = []
        if "ngắn gọn" in lowered or "câu trả lời gọn" in lowered or "trả lời ngắn" in lowered or "đừng lan man" in lowered:
            tags.append("ngắn gọn")
        if "3 bullet" in lowered or "ba bullet" in lowered:
            tags.append("3 bullet")
        elif "bullet" in lowered:
            tags.append("bullet ngắn")
        if "ví dụ thực tế" in lowered or "ví dụ thực chiến" in lowered:
            tags.append("có ví dụ thực tế")
        if "trade-off" in lowered:
            tags.append("nhấn vào trade-off")
        if "cấu trúc" in lowered:
            tags.append("có cấu trúc")
        if "định lượng" in lowered or "số liệu" in lowered:
            tags.append("có số liệu minh họa")
        if tags:
            return ", ".join(tags)
    return None


def _extract_interests(sentence: str) -> str | None:
    if _is_question(sentence):
        return None
    lowered = sentence.casefold()
    if not any(cue in lowered for cue in ("thích", "quan tâm", "học thêm", "ôn lại", "đọc về", "đọc tài liệu", "liên quan nhiều tới")):
        return None
    found: list[str] = []
    for kw in _TECH_KEYWORDS:
        if kw.casefold() in lowered and not any(kw.casefold() in existing.casefold() for existing in found):
            found.append(kw)
    if found:
        return ", ".join(found)
    return None


def extract_profile_updates(message: str) -> dict[str, str]:
    """Convert raw user text into stable profile facts while ignoring questions and noise."""

    text = normalize_text(message)
    if not text:
        return {}

    updates: dict[str, str] = {}
    for sentence in split_sentences(text):
        if _is_question(sentence):
            continue
        if sentence.casefold().startswith(("nếu sau này", "ví dụ,")):
            continue

        style = _extract_style(sentence)
        if style:
            updates["response_style"] = style

        interests = _extract_interests(sentence)
        if interests:
            updates["interests"] = interests

        for clause in _split_clauses(sentence):
            if _has_noise(clause):
                continue

            name = _extract_name(clause)
            if name:
                updates["name"] = name

            location = _extract_location(clause)
            if location:
                updates["location"] = location

            profession = _extract_profession(clause)
            if profession:
                updates["profession"] = profession

            drink = _extract_drink(clause)
            if drink:
                updates["favorite_drink"] = drink

            food = _extract_food(clause)
            if food:
                updates["favorite_food"] = food

            pet = _extract_pet(clause)
            if pet:
                updates["pet"] = pet

    return updates


def _condense_message(role: str, content: str, max_chars: int = 120) -> str:
    cleaned = normalize_text(content)
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."
    return f"{role}: {cleaned}"


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Create a compact summary of older messages while preserving stable user facts."""

    if not messages:
        return ""

    pinned_facts: dict[str, str] = {}
    snippets: list[str] = []
    seen_snippets: set[str] = set()

    for msg in messages:
        role = str(msg.get("role", "user"))
        content = normalize_text(str(msg.get("content", "")))
        if not content:
            continue
        if role == "user":
            facts = extract_profile_updates(content)
            pinned_facts.update(facts)
        condensed = _condense_message(role, content)
        key = condensed.casefold()
        if key not in seen_snippets:
            seen_snippets.add(key)
            snippets.append(condensed)

    lines: list[str] = []
    if pinned_facts:
        fact_parts = [f"{k}={v}" for k, v in pinned_facts.items()]
        lines.append("Facts: " + "; ".join(fact_parts))

    kept_snippets = snippets[-max_items:] if max_items > 0 else []
    lines.extend(kept_snippets)
    return "\n".join(lines)


@dataclass
class CompactMemoryManager:
    """Compact memory manager for long threads."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _ensure_thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {
                "messages": [],
                "summary": "",
                "facts": {},
                "compactions": 0,
            }
        return self.state[thread_id]

    def _thread_tokens(self, entry: dict[str, object]) -> int:
        summary = str(entry["summary"])
        messages: list[dict[str, str]] = entry["messages"]  # type: ignore[assignment]
        return estimate_tokens(summary) + sum(estimate_tokens(m["content"]) for m in messages)

    def _merge_summary(self, entry: dict[str, object], older: list[dict[str, str]]) -> str:
        facts: dict[str, str] = entry["facts"]  # type: ignore[assignment]
        for msg in older:
            if msg.get("role") == "user":
                facts.update(extract_profile_updates(msg.get("content", "")))

        prev_summary = str(entry["summary"])
        prev_digest_lines = [
            line for line in prev_summary.splitlines()
            if line.strip() and not line.startswith("Facts:")
        ]
        new_digest_lines = [
            _condense_message(msg.get("role", "user"), msg.get("content", ""), max_chars=96)
            for msg in older
            if normalize_text(msg.get("content", ""))
        ]

        combined: list[str] = []
        seen: set[str] = set()
        for line in [*prev_digest_lines, *new_digest_lines]:
            key = line.casefold()
            if key not in seen:
                seen.add(key)
                combined.append(line)

        max_digest_lines = max(2, min(4, self.keep_messages + 1))
        combined = combined[-max_digest_lines:]

        parts: list[str] = []
        if facts:
            parts.append("Facts: " + "; ".join(f"{k}={v}" for k, v in facts.items()))
        parts.extend(combined)
        return "\n".join(parts)

    def append(self, thread_id: str, role: str, content: str) -> None:
        entry = self._ensure_thread(thread_id)
        messages: list[dict[str, str]] = entry["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})

        keep = max(0, int(self.keep_messages))
        if self._thread_tokens(entry) > self.threshold_tokens and len(messages) > keep:
            split_idx = len(messages) - keep
            older = messages[:split_idx]
            if older:
                entry["summary"] = self._merge_summary(entry, older)
                entry["messages"] = messages[split_idx:]
                entry["compactions"] = int(entry["compactions"]) + 1

    def context(self, thread_id: str) -> dict[str, object]:
        entry = self.state.get(thread_id)
        if not entry:
            return {"messages": [], "summary": "", "compactions": 0}
        messages: list[dict[str, str]] = entry["messages"]  # type: ignore[assignment]
        return {
            "messages": [dict(m) for m in messages],
            "summary": str(entry["summary"]),
            "compactions": int(entry["compactions"]),
        }

    def compaction_count(self, thread_id: str) -> int:
        entry = self.state.get(thread_id)
        if not entry:
            return 0
        return int(entry["compactions"])


def merge_profile_facts(existing: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    """Merge extracted updates into existing facts, overwriting scalar facts and combining tags."""

    merged = dict(existing)
    for key, value in updates.items():
        if not value:
            continue
        if key in {"interests", "response_style"} and key in merged:
            items = [normalize_text(x) for x in merged[key].split(",") if x.strip()]
            new_items = [normalize_text(x) for x in value.split(",") if x.strip()]
            for item in new_items:
                if item.casefold() == "3 bullet":
                    items = [x for x in items if x.casefold() != "bullet ngắn"]
                if item.casefold() == "bullet ngắn" and any(x.casefold() == "3 bullet" for x in items):
                    continue
                if not any(x.casefold() == item.casefold() for x in items):
                    items.append(item)
            merged[key] = ", ".join(items)
        else:
            merged[key] = value
    return merged


def parse_profile_markdown(content: str) -> dict[str, str]:
    """Parse stored `User.md` markdown into a structured fact dictionary."""

    facts: dict[str, str] = {}
    if not content:
        return facts
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^[-*]\s*([a-z_]+)\s*:\s*(.+)$", line)
        if match and match.group(1) in PROFILE_FIELDS:
            facts[match.group(1)] = normalize_text(match.group(2))
            continue
        if not line.startswith("#"):
            facts = merge_profile_facts(facts, extract_profile_updates(line))
    return facts


def render_profile_markdown(user_id: str, facts: dict[str, str]) -> str:
    """Render structured profile facts as clean, readable Markdown."""

    if not facts:
        return ""
    lines = [f"# User Profile: {user_id}", ""]
    for key in PROFILE_FIELDS:
        if key in facts and facts[key]:
            lines.append(f"- {key}: {facts[key]}")
    for key, val in facts.items():
        if key not in PROFILE_FIELDS and val:
            lines.append(f"- {key}: {val}")
    return "\n".join(lines) + "\n"


def _format_styled_response(parts: list[str], style: str) -> str:
    style_lower = style.casefold()
    if "3 bullet" in style_lower:
        bullets = [p for p in parts if p]
        while len(bullets) < 3:
            bullets.append(f"Ưu tiên trình bày: {style}.")
        if len(bullets) > 3:
            bullets = [bullets[0], bullets[1], "; ".join(bullets[2:])]
        return "\n".join(f"- {b}" for b in bullets[:3])
    if "bullet" in style_lower:
        return "\n".join(f"- {p}" for p in parts if p)
    return " ".join(p for p in parts if p)


def answer_recall_question(
    question: str,
    facts: dict[str, str],
    recent_messages: list[dict[str, str]] | None = None,
    summary: str = "",
) -> str:
    """Generate a deterministic offline answer from available memory layers."""

    q = normalize_text(question)
    q_lower = q.casefold()
    style = facts.get("response_style", "")

    wants_name = any(k in q_lower for k in ("tên", "là ai", "có biết ", "tóm tắt"))
    wants_location = any(k in q_lower for k in ("ở đâu", "nơi ở", "đang sống", "còn ở", "sống ở"))
    wants_profession = any(k in q_lower for k in ("nghề", "làm gì", "công việc"))
    wants_style = any(k in q_lower for k in ("style", "kiểu trả lời", "cách trả lời"))
    wants_drink = any(k in q_lower for k in ("đồ uống", "uống gì"))
    wants_food = any(k in q_lower for k in ("món ăn", "ăn gì"))
    wants_pet = any(k in q_lower for k in ("nuôi con gì", "thú cưng", "con gì"))
    wants_interests = any(k in q_lower for k in ("mối quan tâm", "quan tâm", "tóm tắt"))

    is_recall = _is_question(q) or any(
        (wants_name, wants_location, wants_profession, wants_style, wants_drink, wants_food, wants_pet, wants_interests)
    )

    if not is_recall:
        ack_parts = ["Đã ghi nhận thông tin mới của bạn."]
        if facts.get("name"):
            ack_parts.append(f"Mình đang đồng hành cùng {facts['name']}.")
        if style:
            ack_parts.append(f"Cách trả lời ưu tiên: {style}.")
        return _format_styled_response(ack_parts, style)

    parts: list[str] = []
    if wants_name and facts.get("name"):
        parts.append(f"Tên của bạn là {facts['name']}.")
    if wants_location and facts.get("location"):
        parts.append(f"Nơi ở hiện tại của bạn là {facts['location']}.")
    if wants_profession and facts.get("profession"):
        parts.append(f"Nghề nghiệp hiện tại của bạn là {facts['profession']}.")
    if wants_style and facts.get("response_style"):
        parts.append(f"Style trả lời bạn thích là {facts['response_style']}.")
    if wants_drink and facts.get("favorite_drink"):
        parts.append(f"Đồ uống yêu thích của bạn là {facts['favorite_drink']}.")
    if wants_food and facts.get("favorite_food"):
        parts.append(f"Món ăn yêu thích của bạn là {facts['favorite_food']}.")
    if wants_pet and facts.get("pet"):
        parts.append(f"Bạn đang nuôi {facts['pet']}.")
    if wants_interests and facts.get("interests"):
        parts.append(f"Mối quan tâm kỹ thuật chính của bạn gồm {facts['interests']}.")

    if not parts:
        # Fallback: kiểm tra trong summary/recent nếu người dùng hỏi ngữ cảnh gần đây
        if summary and ("chủ đề" in q_lower or "tin" in q_lower):
            return _format_styled_response([f"Tóm tắt ngữ cảnh gần đây: {summary}"], style)
        return "Mình chưa có thông tin đó trong bộ nhớ hiện tại."

    return _format_styled_response(parts, style)

