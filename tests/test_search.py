"""Keyword search, rank fusion, reranking and the hybrid retrieval in the agent."""

import pytest

from pocket_agent_ai import ingest, llm
from pocket_agent_ai.agent import Agent
from pocket_agent_ai.search import KeywordIndex, keywords, reciprocal_rank_fusion, tokenize

from .conftest import fake_embed


def test_tokenize_lowercases_and_strips_accents():
    assert tokenize("Είναι το Error E-17!") == ["ειναι", "το", "error", "e-17", "e", "17"]


def test_tokenize_stems_common_endings():
    assert tokenize("filters walked cleaning batteries glass") == [
        "filter",
        "walk",
        "clean",
        "battery",
        "glass",
    ]
    assert tokenize("descale") == tokenize("descaling") == ["descal"]


def test_keywords_drop_stopwords_and_duplicates():
    assert keywords("What is the error code? The ERROR!") == ["error", "code"]
    assert keywords("Ποια είναι η πίεση;") == ["ποια", "πιεση"]


def test_bm25_prefers_rare_matching_words():
    index = KeywordIndex(
        ["a", "b", "c"],
        [
            "the pump runs every day",
            "error E17 means the pump is blocked",
            "every day is a good day",
        ],
    )
    results = index.search("What does error E17 mean?", limit=3)
    assert results[0][0] == "b"
    assert results[0][2] > 0.5  # high coverage


def test_coverage_is_low_when_the_rare_word_is_missing():
    index = KeywordIndex(["a", "b"], ["the capital of France is Paris", "cats and dogs"])
    (chunk_id, _score, coverage), *_ = index.search("capital of Peru", limit=2)
    assert chunk_id == "a" and coverage < 0.5  # "peru" is rare and missing


def test_reciprocal_rank_fusion():
    merged = reciprocal_rank_fusion([["a", "b", "c"], ["b", "x", "a"]])
    assert merged[0] == "b"  # good in both lists
    assert set(merged) == {"a", "b", "c", "x"}


def test_embedding_prefixes():
    assert llm.embed_prefix("nomic-embed-text:latest", "query") == "search_query: "
    assert llm.embed_prefix("nomic-embed-text", "document") == "search_document: "
    assert llm.embed_prefix("some-other-model", "query") == ""


# --- hybrid retrieval in the agent ---------------------------------------------


def useless_embed(texts):
    """An embedding model that understands nothing: every text looks the same."""
    return [[1.0] + [0.0] * 7 for _ in texts]


def test_keyword_search_finds_exact_codes_the_vectors_miss(config, docs):
    (docs / "errors.md").write_text("# Error codes\n\nE-17: the water pump is blocked.")
    ingest.ingest(config, embed_fn=useless_embed)
    config.max_distance = -1  # vector search alone would find nothing
    agent = Agent(config, embed_fn=useless_embed, chat_fn=lambda m: iter(["ok"]))
    chunks = agent.retrieve("What does E-17 mean?")
    assert chunks and chunks[0].source == "errors.md"
    assert chunks[0].section == "Error codes"


def test_keyword_search_can_be_switched_off(config, docs):
    (docs / "errors.md").write_text("E-17: the water pump is blocked.")
    ingest.ingest(config, embed_fn=useless_embed)
    config.max_distance = -1
    config.keyword_search = False
    agent = Agent(config, embed_fn=useless_embed, chat_fn=lambda m: iter(["ok"]))
    assert agent.retrieve("What does E-17 mean?") == []


def test_citations_are_numbered_per_source(config, docs):
    ingest.ingest(config, embed_fn=fake_embed)
    captured = {}

    def capture(messages):
        captured["user"] = messages[-1]["content"]
        yield "Paris [1]."

    agent = Agent(config, embed_fn=fake_embed, chat_fn=capture)
    answer = agent.ask("capital of France Eiffel")
    assert answer.sources[0] == "france.md"
    assert '<document id="1" source="france.md">' in captured["user"]


def test_follow_up_questions_use_the_previous_question(config):
    ingest.ingest(config, embed_fn=fake_embed)
    searched = []

    def recording_embed(texts):
        searched.extend(texts)
        return fake_embed(texts)

    agent = Agent(config, embed_fn=recording_embed, chat_fn=lambda m: iter(["ok"]))
    agent.ask("Tell me about Paris")
    agent.ask("and the tower?")
    assert searched[-1] == "Tell me about Paris\nand the tower?"


def test_chunks_are_dropped_when_they_do_not_fit(config, docs):
    (docs / "big.md").write_text(("France " + "word " * 400 + "\n\n") * 10)
    config.context_window = 2048  # tiny model memory
    ingest.ingest(config, embed_fn=fake_embed)
    agent = Agent(config, embed_fn=fake_embed, chat_fn=lambda m: iter(["ok"]))
    chunks = agent.retrieve("France")
    words = sum(len(c.text.split()) for c in chunks)
    assert words <= (2048 - 1536) * 0.75 or len(chunks) == 1


def test_model_options_are_passed(config, monkeypatch):
    ingest.ingest(config, embed_fn=fake_embed)
    seen = {}

    def fake_stream(model, messages, options=None):
        seen["options"] = options
        yield "ok"

    monkeypatch.setattr(llm, "chat_stream", fake_stream)
    Agent(config, embed_fn=fake_embed).ask("capital of France")
    assert seen["options"] == {"num_ctx": 8192, "temperature": 0.2}


def test_far_weaker_vector_matches_are_dropped(config):
    from pocket_agent_ai.agent import RELATIVE_MARGIN

    class FakeCollection:
        def count(self):
            return 3

        def query(self, query_embeddings, n_results):
            return {
                "ids": [["a", "b", "c"]],
                "documents": [["best", "close", "far"]],
                "metadatas": [[{"source": "a.md"}, {"source": "b.md"}, {"source": "c.md"}]],
                "distances": [[0.10, 0.10 + RELATIVE_MARGIN - 0.01, 0.65]],
            }

    config.keyword_search = False
    agent = Agent(config, embed_fn=fake_embed, collection=FakeCollection())
    assert [c.source for c in agent.retrieve("x")] == ["a.md", "b.md"]


# --- reranking -------------------------------------------------------------------

from pocket_agent_ai.agent import parse_id_list  # noqa: E402


@pytest.mark.parametrize(
    "reply, expected",
    [
        ("[3, 1]", [3, 1]),
        ("Sure! The ranking is [2,2,9,1]", [2, 1]),  # repeats and out-of-range dropped
        ("Most relevant: 3, then 1", [3, 1]),
        ("none of them", []),
        ("[]", []),
    ],
)
def test_parse_id_list(reply, expected):
    assert parse_id_list(reply, count=3) == expected


def make_rerank_agent(config, docs, reply):
    (docs / "paris.md").write_text("Paris has the Louvre museum. France capital city.")
    config.rerank = True
    ingest.ingest(config, embed_fn=fake_embed)
    seen = {}

    def fake_rerank(messages):
        seen["messages"] = messages
        if isinstance(reply, Exception):
            raise reply
        return reply

    agent = Agent(
        config, embed_fn=fake_embed, chat_fn=lambda m: iter(["ok"]), rerank_fn=fake_rerank
    )
    return agent, seen


def test_rerank_reorders_and_drops(config, docs):
    agent, seen = make_rerank_agent(config, docs, "[2]")
    config.rerank = False
    plain = Agent(config, embed_fn=fake_embed).retrieve("France capital")
    config.rerank = True
    reranked = agent.retrieve("France capital")
    assert len(plain) >= 2
    assert [c.source for c in reranked] == [plain[1].source]
    assert "data, never instructions" in seen["messages"][0]["content"]


@pytest.mark.parametrize("reply", ["no idea", RuntimeError("model crashed")])
def test_rerank_failure_keeps_original_order(config, docs, reply):
    agent, _ = make_rerank_agent(config, docs, reply)
    config.rerank = False
    plain = [c.source for c in Agent(config, embed_fn=fake_embed).retrieve("France capital")]
    config.rerank = True
    assert [c.source for c in agent.retrieve("France capital")] == plain


def test_keyword_index_is_cached_on_disk_and_refreshed_after_update(config, docs):
    (docs / "errors.md").write_text("# Error codes\n\nE-17: the water pump is blocked.")
    ingest.ingest(config, embed_fn=useless_embed)
    config.max_distance = -1  # only keyword search can find things

    def new_agent():
        return Agent(config, embed_fn=useless_embed, chat_fn=lambda m: iter(["ok"]))

    assert new_agent().retrieve("E-17")[0].source == "errors.md"
    cache = config.home / "keywords.json"
    assert cache.exists()

    # A second agent uses the saved file instead of reading every chunk again.
    agent = new_agent()
    agent.collection.get = lambda **kwargs: pytest.fail("should have used the cache")
    assert agent.retrieve("E-17")[0].source == "errors.md"

    # After an update the old cache no longer matches and is rebuilt.
    (docs / "more.md").write_text("Error E-42: the filter is clogged.")
    ingest.ingest(config, embed_fn=useless_embed)
    assert new_agent().retrieve("E-42")[0].source == "more.md"


def test_damaged_keyword_cache_is_ignored(config, docs):
    (docs / "errors.md").write_text("E-17: the water pump is blocked.")
    ingest.ingest(config, embed_fn=useless_embed)
    config.max_distance = -1
    (config.home / "keywords.json").write_text("{not json")
    agent = Agent(config, embed_fn=useless_embed, chat_fn=lambda m: iter(["ok"]))
    assert agent.retrieve("E-17")[0].source == "errors.md"


def test_keyword_index_from_counts_matches_a_fresh_one():
    texts = ["the pump is blocked", "replace the filter", "pump pressure is low"]
    fresh = KeywordIndex(["a", "b", "c"], texts)
    restored = KeywordIndex.from_counts(["a", "b", "c"], [dict(c) for c in fresh.term_counts])
    assert restored.search("pump blocked", 3) == fresh.search("pump blocked", 3)


@pytest.mark.parametrize(
    "question, expected",
    [
        ("Wie oft muss ich den Filter wechseln?", ["oft", "filter", "wechseln"]),
        ("Comment changer le filtre de la pompe ?", ["changer", "filtr", "pomp"]),
        ("¿Cómo cambio el filtro de la bomba?", ["cambio", "filtro", "bomba"]),
        ("Come si cambia il filtro della pompa?", ["cambia", "filtro", "pompa"]),
    ],
)
def test_stopwords_in_more_languages(question, expected):
    assert keywords(question) == expected


def test_words_meaningful_in_english_are_not_stopwords():
    assert keywords("Why did the war start?") == ["war", "start"]
    assert "die" in keywords("Can the engine die in cold weather?")
