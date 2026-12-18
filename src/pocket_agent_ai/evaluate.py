"""`pocket-agent eval`: measure how well an agent finds the right passages.

Write a YAML file with questions you know the answer to:

    - question: How often should I descale the machine?
      expect_source: coffee-machine-manual.md › Descaling   # part of a source label
      expect_answer: 2 months                                # optional, see --answers
    - question: What is the capital of Peru?
      expect_not_found: true                                 # it should NOT find anything

By default only the *search* is tested (fast, needs only the embedding model).
With --answers the chat model also answers, and `expect_answer` is checked.

Scores:
  hit rate      share of questions where an expected source was among the passages
  MRR           "mean reciprocal rank": 1.0 if the right passage is always first,
                0.5 if it is usually second, ... (higher is better)
  not-found     share of `expect_not_found` questions where nothing was found
  answers       share of `expect_answer` texts found in the answers (--answers only)

Use it before and after changing a setting (max_distance, top_k, chunk_size,
the model...) to see whether the change actually helped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .agent import NOT_FOUND, Agent


@dataclass
class Case:
    question: str
    expect_source: list[str] = field(default_factory=list)  # any of these counts
    expect_answer: str | None = None
    expect_not_found: bool = False


@dataclass
class CaseResult:
    case: Case
    rank: int | None = None  # 1 = expected source was the first passage; None = not found
    retrieved: list[str] = field(default_factory=list)  # source labels, best first
    answer: str | None = None
    answer_ok: bool | None = None  # None = not checked

    @property
    def passed(self) -> bool:
        if self.case.expect_not_found:
            ok = not self.retrieved
        elif self.case.expect_source:
            ok = self.rank is not None
        else:
            ok = True
        return ok and self.answer_ok is not False


@dataclass
class Report:
    results: list[CaseResult]

    def _with_sources(self) -> list[CaseResult]:
        return [r for r in self.results if r.case.expect_source and not r.case.expect_not_found]

    @property
    def hit_rate(self) -> float | None:
        cases = self._with_sources()
        return sum(r.rank is not None for r in cases) / len(cases) if cases else None

    @property
    def mrr(self) -> float | None:
        cases = self._with_sources()
        return sum(1 / r.rank for r in cases if r.rank) / len(cases) if cases else None

    @property
    def not_found_accuracy(self) -> float | None:
        cases = [r for r in self.results if r.case.expect_not_found]
        return sum(not r.retrieved for r in cases) / len(cases) if cases else None

    @property
    def answer_accuracy(self) -> float | None:
        cases = [r for r in self.results if r.answer_ok is not None]
        return sum(bool(r.answer_ok) for r in cases) / len(cases) if cases else None

    def scores(self) -> dict[str, float | None]:
        return {
            "hit_rate": self.hit_rate,
            "mrr": self.mrr,
            "not_found_accuracy": self.not_found_accuracy,
            "answer_accuracy": self.answer_accuracy,
        }


def load_cases(path: Path) -> list[Case]:
    """Read and check the questions file."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("The questions file must be a non-empty YAML list.")
    cases = []
    for number, item in enumerate(data, start=1):
        if not isinstance(item, dict) or not str(item.get("question", "")).strip():
            raise ValueError(f"Item {number} needs a 'question'.")
        sources = item.get("expect_source") or []
        if isinstance(sources, str):
            sources = [sources]
        cases.append(
            Case(
                question=str(item["question"]).strip(),
                expect_source=[str(s) for s in sources],
                expect_answer=(
                    str(item["expect_answer"]) if item.get("expect_answer") is not None else None
                ),
                expect_not_found=bool(item.get("expect_not_found", False)),
            )
        )
    return cases


def first_match(labels: list[str], expected: list[str]) -> int | None:
    """1-based position of the first label containing any expected text (case-insensitive)."""
    wanted = [e.lower() for e in expected]
    for position, label in enumerate(labels, start=1):
        if any(w in label.lower() for w in wanted):
            return position
    return None


def run_eval(agent: Agent, cases: list[Case], answers: bool = False, on_case=None) -> Report:
    """Run every case. `on_case(result)` is called after each one (for progress)."""
    results = []
    for case in cases:
        agent.reset()  # every question is asked on its own
        chunks = agent.retrieve(case.question)
        labels = []
        for chunk in chunks:
            if chunk.label not in labels:
                labels.append(chunk.label)
        result = CaseResult(
            case=case, retrieved=labels, rank=first_match(labels, case.expect_source)
        )

        if answers and (case.expect_answer is not None or case.expect_not_found):
            agent.reset()
            result.answer = agent.ask(case.question).text
            if case.expect_answer is not None:
                result.answer_ok = case.expect_answer.lower() in result.answer.lower()
            else:
                result.answer_ok = NOT_FOUND.lower().rstrip(".") in result.answer.lower()
        results.append(result)
        if on_case:
            on_case(result)
    agent.reset()
    return Report(results)
