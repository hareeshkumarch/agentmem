from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from agentmem_server.services.runtime import Runtime
from agentmem_server.store.scopes import Project

from benchmark.locomo import Reply, Verdict, episode_text, load, parse_session_time, run

from .helpers import ScriptedExtractor, claim


def _sample(path: Path) -> Path:
    data = [
        {
            "sample_id": "conv-test",
            "conversation": {
                "speaker_a": "Caroline",
                "speaker_b": "Mel",
                "session_10_date_time": "9:00 am on 1 March, 2024",
                "session_10": [{"speaker": "Caroline", "dia_id": "D10:1", "text": "Still loving Denver."}],
                "session_2_date_time": "10:00 am on 1 June, 2023",
                "session_2": [{"speaker": "Caroline", "dia_id": "D2:1", "text": "I moved to Denver last week."}],
                "session_1_date_time": "1:56 pm on 8 May, 2023",
                "session_1": [
                    {"speaker": "Caroline", "dia_id": "D1:1", "text": "I live in Boston now."},
                    {"speaker": "Mel", "dia_id": "D1:2", "text": "Look at this!", "blip_caption": "a sunset"},
                ],
                "session_3_date_time": "11:00 am on 2 June, 2023",
                "session_3": [],
            },
            "qa": [
                {"question": "Where does Caroline live?", "answer": "Denver", "evidence": ["D2:1"], "category": 4},
                {"question": "Where did Caroline live in May 2023?", "answer": "Boston", "category": 2},
                {"question": "Which year?", "answer": 2023, "category": 2},
                {"question": "Trick question?", "adversarial_answer": "no", "category": 5},
            ],
        }
    ]
    target = path / "locomo.json"
    target.write_text(json.dumps(data))
    return target


class EchoAnswerer:
    def answer(self, question: str, memory: str) -> Reply:
        return Reply(memory, 10, 2)


class ContainsJudge:
    def judge(self, question: str, gold: str, predicted: str) -> Verdict:
        return Verdict(gold.casefold() in predicted.casefold(), 5, 1)


def test_session_times_are_parsed_as_utc():
    assert parse_session_time("1:56 pm on 8 May, 2023") == datetime(2023, 5, 8, 13, 56, tzinfo=UTC)
    assert parse_session_time(" 12:04 am on 19 December, 2023") == datetime(2023, 12, 19, 0, 4, tzinfo=UTC)


def test_loading_orders_sessions_by_number_and_skips_adversarial_and_empty(tmp_path: Path):
    (conversation,) = load(_sample(tmp_path))
    assert [session.number for session in conversation.sessions] == [1, 2, 10]
    assert [question.category for question in conversation.questions] == [4, 2, 2]
    assert conversation.questions[2].answer == "2023"
    assert episode_text(conversation.sessions[0]) == (
        "Caroline: I live in Boston now.\nMel: Look at this! [shares a photo: a sunset]"
    )


def test_run_ingests_sessions_at_their_dates_and_grades_answers(runtime: Runtime, project: Project, tmp_path: Path):
    conversations = load(_sample(tmp_path))
    sessions = conversations[0].sessions
    extractor = ScriptedExtractor()
    extractor.script[episode_text(sessions[0])] = [
        claim("Caroline", "lives_in", "Boston", "Caroline lives in Boston", "I live in Boston now.")
    ]
    extractor.script[episode_text(sessions[1])] = [
        claim("Caroline", "lives_in", "Denver", "Caroline lives in Denver", "I moved to Denver last week.")
    ]
    scripted = Runtime(
        db=runtime.db,
        settings=runtime.settings,
        embedder=runtime.embedder,
        extractor=extractor,
        counter=runtime.counter,
    )
    result = run(conversations, scripted, project, EchoAnswerer(), ContainsJudge(), 500, None)
    assert [request.occurred_at for request in extractor.requests] == [session.at for session in sessions]
    assert result["sessions"] == 3
    assert result["overall"]["total"] == 3
    assert result["by_category"]["4"] == {"right": 1, "total": 1, "score": 1.0}
    assert result["by_category"]["2"]["total"] == 2
    assert result["model_tokens"] == {"answer_input": 30, "answer_output": 6, "judge_input": 15, "judge_output": 3}
    assert result["context"]["count"] == 3
    assert result["ingest_per_session"]["count"] == 3
