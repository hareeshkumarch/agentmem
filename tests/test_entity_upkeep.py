from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import anyio
import httpx
import pytest
from agentmem import AgentMemError, AsyncMemory, Memory
from fastapi.testclient import TestClient


def _entity(memory: Memory, name: str) -> UUID:
    return next(entity.id for entity in memory.entities(name) if entity.name == name)


def _priya(memory: Memory) -> UUID:
    memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one")
    return _entity(memory, "Priya")


def _fails(code: str, status: int, action: object) -> None:
    with pytest.raises(AgentMemError) as caught:
        action()  # type: ignore[operator]
    assert (caught.value.code, caught.value.status_code) == (code, status)


def test_rename_keeps_the_old_name_as_an_alias(memory: Memory):
    priya = _priya(memory)
    change = memory.edit_entity(priya, name="Priya Raman")
    assert change.operation_id is not None
    assert change.entity.name == "Priya Raman"
    assert set(change.entity.aliases) == {"Priya", "Priya Raman"}


def test_a_renamed_entity_is_found_by_old_and_new_name(memory: Memory):
    priya = _priya(memory)
    memory.edit_entity(priya, name="Priya Raman")
    memory.remember_fact("Priya Raman", "works_at", entity="Acme", cardinality="one")
    memory.remember_fact("Priya", "likes", entity="Filter coffee", cardinality="many")
    subjects = {fact.subject.id for fact in memory.facts()}
    assert subjects == {priya}


def test_rename_changes_how_facts_show_the_entity(memory: Memory):
    priya = _priya(memory)
    memory.edit_entity(priya, name="Priya Raman")
    assert {fact.subject.name for fact in memory.facts(entity_id=priya)} == {"Priya Raman"}


def test_type_can_change_without_a_new_name(memory: Memory):
    priya = _priya(memory)
    change = memory.edit_entity(priya, entity_type="person")
    assert change.entity.type == "person" and change.entity.name == "Priya"


def test_an_edit_that_changes_nothing_records_no_operation(memory: Memory):
    priya = _priya(memory)
    assert memory.edit_entity(priya, name="Priya").operation_id is None


def test_an_empty_edit_is_refused(memory: Memory):
    priya = _priya(memory)
    _fails("validation_failed", 422, lambda: memory.edit_entity(priya))


def test_a_blank_name_is_refused(memory: Memory):
    priya = _priya(memory)
    _fails("validation_failed", 422, lambda: memory.edit_entity(priya, name="  \t "))


def test_rename_to_another_entitys_name_is_refused(memory: Memory):
    priya = _priya(memory)
    memory.remember_fact("Ravi", "lives_in", entity="Pune", cardinality="one")
    _fails("conflict", 409, lambda: memory.edit_entity(priya, name="ravi"))


def test_rename_only_changing_letter_case_is_allowed(memory: Memory):
    priya = _priya(memory)
    assert memory.edit_entity(priya, name="PRIYA").entity.name == "PRIYA"


def test_rename_of_an_unknown_entity_is_not_found(memory: Memory):
    _fails("not_found", 404, lambda: memory.edit_entity(uuid4(), name="Nobody"))


def test_rename_of_a_merged_entity_is_not_found(memory: Memory):
    priya = _priya(memory)
    memory.remember_fact("P. Raman", "works_at", entity="Acme", cardinality="one")
    memory.merge_entities(priya, into=_entity(memory, "P. Raman"))
    _fails("not_found", 404, lambda: memory.edit_entity(priya, name="Priya R"))


def test_add_alias_lets_writes_reach_the_entity(memory: Memory):
    priya = _priya(memory)
    change = memory.add_alias(priya, "Pri")
    assert "Pri" in change.entity.aliases and change.operation_id is not None
    memory.remember_fact("pri", "works_at", entity="Acme", cardinality="one")
    assert {fact.subject.id for fact in memory.facts()} == {priya}


def test_adding_an_existing_alias_is_a_no_op(memory: Memory):
    priya = _priya(memory)
    assert memory.add_alias(priya, "  priya ").operation_id is None


def test_an_alias_owned_by_another_entity_is_refused(memory: Memory):
    priya = _priya(memory)
    memory.remember_fact("Ravi", "lives_in", entity="Pune", cardinality="one")
    _fails("conflict", 409, lambda: memory.add_alias(priya, "Ravi"))


def test_a_blank_alias_is_refused(memory: Memory):
    priya = _priya(memory)
    _fails("validation_failed", 422, lambda: memory.add_alias(priya, "   "))


def test_an_alias_with_a_nul_character_is_refused(client: TestClient, api_key: str, memory: Memory):
    priya = _priya(memory)
    response = client.post(
        f"/v1/entities/{priya}/aliases",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"scope": {"user": "hareesh", "agent": "support-bot"}, "alias": "Pri\u0000ya"},
    )
    assert response.status_code == 422


def test_remove_alias_stops_the_name_reaching_the_entity(memory: Memory):
    priya = _priya(memory)
    memory.add_alias(priya, "Pri")
    change = memory.remove_alias(priya, "PRI")
    assert "Pri" not in change.entity.aliases and change.operation_id is not None
    memory.remember_fact("Pri", "lives_in", entity="Delhi", cardinality="one")
    assert len({fact.subject.id for fact in memory.facts()}) == 2


def test_removing_the_entitys_own_name_is_refused(memory: Memory):
    priya = _priya(memory)
    _fails("validation_failed", 422, lambda: memory.remove_alias(priya, "Priya"))


def test_removing_an_alias_it_does_not_have_is_not_found(memory: Memory):
    priya = _priya(memory)
    _fails("not_found", 404, lambda: memory.remove_alias(priya, "Someone"))


def test_an_alias_with_a_slash_round_trips(memory: Memory):
    priya = _priya(memory)
    memory.add_alias(priya, "P/R")
    assert "P/R" not in memory.remove_alias(priya, "P/R").entity.aliases


def test_an_alias_longer_than_the_limit_is_refused(client: TestClient, api_key: str, memory: Memory):
    priya = _priya(memory)
    response = client.delete(
        f"/v1/entities/{priya}/aliases/{'x' * 501}",
        headers={"Authorization": f"Bearer {api_key}"},
        params={"user": "hareesh", "agent": "support-bot"},
    )
    assert response.status_code == 422


def _look_alikes(memory: Memory) -> tuple[UUID, UUID]:
    memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one")
    memory.remember_fact("Priyanka", "lives_in", entity="Pune", cardinality="one")
    pair = memory.possible_duplicates()[0]
    return pair.entity.id, pair.candidate.id


def test_keep_apart_clears_the_review_pair(memory: Memory):
    entity, candidate = _look_alikes(memory)
    result = memory.keep_apart(candidate, entity)
    assert {result.entity.id, result.candidate.id} == {entity, candidate}
    assert memory.possible_duplicates() == []


def test_keep_apart_is_recorded_as_an_operation(memory: Memory):
    entity, candidate = _look_alikes(memory)
    result = memory.keep_apart(entity, candidate)
    kinds = {(operation.id, operation.kind) for operation in memory.operations()}
    assert (result.operation_id, "entity_distinct") in kinds


def test_keep_apart_twice_reports_no_pair_left(memory: Memory):
    entity, candidate = _look_alikes(memory)
    memory.keep_apart(entity, candidate)
    _fails("not_found", 404, lambda: memory.keep_apart(entity, candidate))


def test_keep_apart_with_itself_is_refused(memory: Memory):
    entity, _ = _look_alikes(memory)
    _fails("validation_failed", 422, lambda: memory.keep_apart(entity, entity))


def test_entity_edits_are_recorded_with_their_own_kinds(memory: Memory):
    priya = _priya(memory)
    memory.edit_entity(priya, name="Priya Raman")
    memory.add_alias(priya, "Pri")
    memory.remove_alias(priya, "Pri")
    kinds = [operation.kind for operation in memory.operations() if operation.kind.startswith("entity_")]
    assert sorted(kinds) == ["entity_alias", "entity_alias", "entity_rename"]


def test_another_users_scope_cannot_edit_the_entity(client: TestClient, api_key: str, memory: Memory):
    priya = _priya(memory)
    stranger = Memory(api_key=api_key, user="someone-else", http_client=client)
    _fails("not_found", 404, lambda: stranger.edit_entity(priya, name="Taken"))
    _fails("not_found", 404, lambda: stranger.add_alias(priya, "Taken"))


def test_a_repeated_rename_request_is_replayed_not_reapplied(client: TestClient, api_key: str, memory: Memory):
    priya = _priya(memory)
    headers = {"Authorization": f"Bearer {api_key}", "Idempotency-Key": "rename-" + uuid4().hex}
    body = {"scope": {"user": "hareesh", "agent": "support-bot"}, "name": "Priya Raman"}
    first = client.patch(f"/v1/entities/{priya}", headers=headers, json=body)
    second = client.patch(f"/v1/entities/{priya}", headers=headers, json=body)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert second.headers.get("Idempotent-Replayed") == "true"


def test_profile_lists_what_the_entity_holds_and_where_it_is_mentioned(memory: Memory):
    memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one")
    memory.remember_fact("Hareesh", "sister", entity="Priya", cardinality="many")
    profile = memory.entity_profile(_entity(memory, "Priya"))
    assert [fact.object.display for fact in profile.facts] == ["Chennai"]
    assert [fact.subject.name for fact in profile.mentioned_in] == ["Hareesh"]
    assert profile.more is False and profile.as_of is None


def test_profile_as_of_shows_the_value_held_then(memory: Memory):
    moved = datetime(2026, 6, 1, tzinfo=UTC)
    memory.remember_fact(
        "Priya", "lives_in", entity="Chennai", cardinality="one", valid_from=moved - timedelta(days=400)
    )
    memory.remember_fact("Priya", "lives_in", entity="Pune", cardinality="one", valid_from=moved)
    priya = _entity(memory, "Priya")
    earlier = memory.entity_profile(priya, as_of=moved - timedelta(days=1))
    assert [fact.object.display for fact in earlier.facts] == ["Chennai"]
    assert earlier.as_of == moved - timedelta(days=1)
    assert [fact.object.display for fact in memory.entity_profile(priya).facts] == ["Pune"]


def test_profile_known_at_hides_what_was_learned_later(memory: Memory):
    memory.remember_fact("Priya", "lives_in", entity="Chennai", cardinality="one")
    learned = datetime.now(UTC)
    memory.remember_fact("Priya", "works_at", entity="Acme", cardinality="one")
    profile = memory.entity_profile(_entity(memory, "Priya"), known_at=learned)
    assert [fact.predicate for fact in profile.facts] == ["lives_in"]


def test_profile_of_a_merged_entity_shows_the_survivor(memory: Memory):
    priya = _priya(memory)
    memory.remember_fact("P. Raman", "works_at", entity="Acme", cardinality="one")
    survivor = _entity(memory, "P. Raman")
    memory.merge_entities(priya, into=survivor)
    profile = memory.entity_profile(priya)
    assert profile.entity.id == survivor
    assert sorted(fact.predicate for fact in profile.facts) == ["lives_in", "works_at"]


def test_profile_says_when_there_is_more_than_the_limit(memory: Memory):
    for city in ("Chennai", "Pune", "Delhi"):
        memory.remember_fact("Priya", "visited", entity=city, cardinality="many")
    profile = memory.entity_profile(_entity(memory, "Priya"), limit=2)
    assert len(profile.facts) == 2 and profile.more is True


def test_profile_of_an_unknown_entity_is_not_found(memory: Memory):
    _fails("not_found", 404, lambda: memory.entity_profile(uuid4()))


def test_profile_rejects_a_limit_out_of_range(client: TestClient, api_key: str, memory: Memory):
    priya = _priya(memory)
    response = client.get(
        f"/v1/entities/{priya}/profile",
        headers={"Authorization": f"Bearer {api_key}"},
        params={"user": "hareesh", "agent": "support-bot", "limit": 0},
    )
    assert response.status_code == 422


def test_async_client_edits_entities(client: TestClient, api_key: str):
    async def scenario() -> None:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            memory = AsyncMemory(api_key=api_key, user="async-upkeep", http_client=http)
            await memory.remember_fact("Ada", "lives_in", entity="London", cardinality="one")
            ada = next(entity.id for entity in await memory.entities("Ada") if entity.name == "Ada")
            renamed = await memory.edit_entity(ada, name="Ada Lovelace")
            assert renamed.entity.name == "Ada Lovelace"
            assert "Countess" in (await memory.add_alias(ada, "Countess")).entity.aliases
            profile = await memory.entity_profile(ada)
            assert [fact.object.display for fact in profile.facts] == ["London"]
            assert [operation.kind for operation in await memory.operations(limit=1)] == ["entity_alias"]

    anyio.run(scenario)
