from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
import unicodedata

import pytest

_SRC_DIR = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    """Build an isolated offline LabConfig pointing state into tmp_path."""

    root = Path(__file__).resolve().parents[3]
    base = load_config(root)
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return replace(
        base,
        state_dir=state_dir,
        compact_threshold_tokens=80,
        compact_keep_messages=2,
        live_mode=False,
    )


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    """Verify `User.md` can be created, updated, edited once, and isolated per user."""

    store = UserProfileStore(tmp_path / "profiles")
    assert store.read_text("alice") == ""
    assert store.file_size("alice") == 0

    path = store.write_text("alice", "- name: Alice\n- location: Hà Nội và Hà Nội\n")
    store.write_text("bob", "- name: Bob\n- location: Cần Thơ\n")

    assert path == store.path_for("alice")
    assert store.edit_text("alice", "Hà Nội", "Huế") is True
    assert store.read_text("alice") == "- name: Alice\n- location: Huế và Hà Nội\n"
    assert store.edit_text("alice", "không tồn tại", "Đà Lạt") is False
    assert store.read_text("bob") == "- name: Bob\n- location: Cần Thơ\n"
    assert store.file_size("alice") == len(store.read_text("alice").encode("utf-8"))

    with pytest.raises(ValueError):
        store.path_for("../../etc/passwd")


def test_compact_trigger(tmp_path: Path) -> None:
    """Verify long threads trigger compaction, preserve recent messages, and keep summary facts."""

    manager = CompactMemoryManager(threshold_tokens=80, keep_messages=2)
    manager.append("thread-long", "user", "Mình tên là Minh Thư.")
    for idx in range(12):
        manager.append(
            "thread-long",
            "user",
            ("Nội dung kỹ thuật dài dùng để kiểm tra nén bộ nhớ hội thoại. " * 6) + str(idx),
        )
    manager.append("thread-long", "user", "tin gần nhất A")
    manager.append("thread-long", "assistant", "phản hồi gần nhất B")

    ctx = manager.context("thread-long")
    assert manager.compaction_count("thread-long") >= 2
    assert ctx["compactions"] == manager.compaction_count("thread-long")
    assert "minh thư" in _norm(str(ctx["summary"]))
    assert ctx["messages"] == [
        {"role": "user", "content": "tin gần nhất A"},
        {"role": "assistant", "content": "phản hồi gần nhất B"},
    ]
    assert manager.compaction_count("thread-other") == 0


def test_cross_session_recall(tmp_path: Path) -> None:
    """Verify Advanced remembers across sessions & restart while Baseline forgets."""

    cfg = make_config(tmp_path)
    baseline = BaselineAgent(cfg, force_offline=True)
    advanced = AdvancedAgent(cfg, force_offline=True)

    baseline.reply("u_custom", "t1", "Mình tên là Bảo Trâm. Mình ở Cần Thơ và làm data engineer.")
    advanced.reply("u_custom", "t1", "Mình tên là Bảo Trâm. Mình ở Cần Thơ và làm data engineer.")

    assert "bảo trâm" in _norm(baseline.reply("u_custom", "t1", "Mình tên gì?")["response"])
    base_new = _norm(baseline.reply("u_custom", "t2", "Mình tên gì và ở đâu?")["response"])
    assert "bảo trâm" not in base_new and "cần thơ" not in base_new
    assert baseline.memory_file_size("u_custom") == 0

    restarted = AdvancedAgent(cfg, force_offline=True)
    adv_new = _norm(restarted.reply("u_custom", "t2", "Mình tên gì, ở đâu và làm nghề gì?")["response"])
    assert "bảo trâm" in adv_new and "cần thơ" in adv_new and "data engineer" in adv_new
    assert restarted.memory_file_size("u_custom") > 0


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    """Compare cumulative prompt load of Baseline vs Advanced on a long thread."""

    cfg = make_config(tmp_path)
    baseline = BaselineAgent(cfg, force_offline=True)
    advanced = AdvancedAgent(cfg, force_offline=True)

    for idx in range(25):
        turn = ("Phân tích hệ thống memory và tối ưu ngữ cảnh trong thực tế sản xuất. " * 6) + str(idx)
        baseline.reply("u_stress", "long_1", turn)
        advanced.reply("u_stress", "long_1", turn)

    assert advanced.compaction_count("long_1") > 0
    assert baseline.compaction_count("long_1") == 0
    assert 0 < advanced.prompt_token_usage("long_1") < baseline.prompt_token_usage("long_1")


def test_correction_noise_and_same_thread_name_isolation(tmp_path: Path) -> None:
    """Out-of-dataset check: corrections overwrite stale facts and users do not share same thread_id."""

    cfg = make_config(tmp_path)
    agent = AdvancedAgent(cfg, force_offline=True)

    agent.reply("user_x", "shared_name", "Mình tên là Quốc Huy. Mình đang sống ở Hải Phòng.")
    agent.reply("user_x", "shared_name", "Mình không còn ở Hải Phòng, giờ chuyển sang sống ở Quy Nhơn.")
    agent.reply("user_x", "shared_name", "Vinh chỉ là nơi đi họp, mình không sống ở đó.")
    agent.reply("user_x", "shared_name", "Mình có sống ở Hải Phòng không?")

    agent.reply("user_y", "shared_name", "Mình tên là Thảo Vy. Mình ở Đà Lạt.")

    ans_x = _norm(agent.reply("user_x", "recall_x", "Mình tên gì và hiện đang ở đâu?")["response"])
    assert "quốc huy" in ans_x and "quy nhơn" in ans_x
    assert "hải phòng" not in ans_x and "vinh" not in ans_x and "đà lạt" not in ans_x

    ans_y = _norm(agent.reply("user_y", "recall_y", "Mình tên gì và hiện đang ở đâu?")["response"])
    assert "thảo vy" in ans_y and "đà lạt" in ans_y
    assert "quốc huy" not in ans_y and "quy nhơn" not in ans_y
