from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

import psycopg

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import (
    Cardinality,
    ClaimOrigin,
    EpisodeKind,
    FactStatus,
    OperationKind,
    Polarity,
    PredicateOrigin,
    ScopeKind,
    TimePrecision,
    ValueType,
)
from agentmem_server.domain.errors import AgentMemError, ConflictError, ValidationFailedError
from agentmem_server.domain.inputs import (
    CorrectionInput,
    FactInput,
    ObjectInput,
    PredicateInput,
    PredicatePatch,
    RetractionInput,
)
from agentmem_server.domain.models import EntityRef, Model, PredicateView, ScopeRef, WriteResult
from agentmem_server.domain.policy import PolicyView
from agentmem_server.domain.values import (
    coerce_value,
    display_value,
    ensure_aware,
    infer_value_type,
)
from agentmem_server.services.claims import ClaimSource, ResolvedClaim, ResolvedObject, apply_claim
from agentmem_server.services.fencing import check_claim
from agentmem_server.services.policy import PolicyService
from agentmem_server.services.runtime import Runtime, predicate_text
from agentmem_server.store import facts as fact_store
from agentmem_server.store import predicates as predicate_store
from agentmem_server.store.entities import get_entity, resolve_or_create_entity
from agentmem_server.store.episodes import store_episode
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project, ancestor_of_kind, resolve_scope, visible_scope_ids
from agentmem_server.telemetry import traced

DIRECT_EXTRACTOR_VERSION = "direct-api/1"


@dataclass(frozen=True)
class _Names:
    subject: str
    object_entity: str | None


@dataclass(frozen=True)
class _Prepared:
    data: FactInput
    name: str
    names: _Names
    draft: str
    texts: list[str]


class BatchItem(Model):
    index: int
    ok: bool
    result: WriteResult | None = None
    error_code: str | None = None
    error: str | None = None


class BatchResult(Model):
    items: list[BatchItem]
    applied: int
    atomic: bool


class WriteService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime
        self._policies = PolicyService(runtime)

    def register_predicate(self, project: Project, data: PredicateInput, ctx: WriteContext) -> PredicateView:
        name = predicate_store.predicate_name(data.name)
        vectors = self._rt.embed_many([predicate_text(name, data.description)])
        with self._rt.db.transaction(project.id) as conn:
            existing = predicate_store.get_predicate(conn, project.id, name)
            if existing is not None:
                if (
                    existing.cardinality is data.cardinality
                    and existing.description == data.description
                    and (existing.ttl_seconds == data.ttl_seconds)
                ):
                    return ctx.finish(conn, existing)
                return ctx.finish(
                    conn,
                    predicate_store.update_predicate(
                        conn,
                        project_id=project.id,
                        name=name,
                        cardinality=data.cardinality,
                        ttl_seconds=data.ttl_seconds,
                        clear_ttl=data.ttl_seconds is None,
                        description=data.description,
                    ),
                )
            view = predicate_store.register_predicate(
                conn,
                project_id=project.id,
                name=name,
                cardinality=data.cardinality,
                ttl_seconds=data.ttl_seconds,
                description=data.description,
                origin=PredicateOrigin.DECLARED,
                model=self._rt.embedder.model_id,
                vector=vectors[predicate_text(name, data.description)],
            )
            record_operation(
                conn,
                project_id=project.id,
                scope_id=None,
                kind=OperationKind.PREDICATE.value,
                rule=f"predicate: {name} declared {data.cardinality.value}",
                ctx=ctx,
                payload={"predicate": name},
            )
            return ctx.finish(conn, view)

    def update_predicate(self, project: Project, name: str, patch: PredicatePatch, ctx: WriteContext) -> PredicateView:
        clean = predicate_store.predicate_name(name)
        with self._rt.db.transaction(project.id) as conn:
            view = predicate_store.update_predicate(
                conn,
                project_id=project.id,
                name=clean,
                cardinality=patch.cardinality,
                ttl_seconds=patch.ttl_seconds,
                clear_ttl=patch.clear_ttl,
                description=patch.description,
            )
            record_operation(
                conn,
                project_id=project.id,
                scope_id=None,
                kind=OperationKind.PREDICATE.value,
                rule=f"predicate: {clean} updated",
                ctx=ctx,
                payload={"predicate": clean},
            )
            return ctx.finish(conn, view)

    def _prepare(self, project: Project, scope: ScopeRef, data: FactInput, policy: PolicyView) -> _Prepared:
        name = predicate_store.predicate_name(data.predicate)
        self._policies.enforce(policy, name, data.confidence, data.origin)
        names = self._lookup_names(project, scope, data)
        draft = data.statement or _default_statement(
            names.subject, name, _input_display(data, names), negate=data.negate
        )
        texts = [names.subject, predicate_text(name, ""), draft]
        if names.object_entity is not None:
            texts.append(names.object_entity)
        return _Prepared(data=data, name=name, names=names, draft=draft, texts=texts)

    @traced("agentmem.remember")
    def remember(self, project: Project, scope: ScopeRef, data: FactInput, ctx: WriteContext) -> WriteResult:
        prepared = self._prepare(project, scope, data, self._policies.current(project))
        vectors = self._rt.embed_many(prepared.texts)
        with self._rt.db.transaction(project.id) as conn:
            return ctx.finish(conn, self._remember_in(conn, project, scope, prepared, vectors, ctx))

    @traced("agentmem.remember_many")
    def remember_many(
        self, project: Project, scope: ScopeRef, items: Sequence[FactInput], ctx: WriteContext, *, atomic: bool
    ) -> BatchResult:
        limit = self._rt.settings.batch_max_items
        if not items:
            raise ValidationFailedError("a batch needs at least one fact")
        if len(items) > limit:
            raise ValidationFailedError(f"a batch can hold at most {limit} facts")
        policy = self._policies.current(project)
        prepared: list[_Prepared] = []
        failures: dict[int, AgentMemError] = {}
        for index, item in enumerate(items):
            try:
                prepared.append(self._prepare(project, scope, item, policy))
            except AgentMemError as exc:
                if atomic:
                    message = f"fact {index} failed, so nothing in the batch was written: {exc}"
                    raise type(exc)(message) from exc
                failures[index] = exc
                prepared.append(
                    _Prepared(data=item, name="", names=_Names(subject="", object_entity=None), draft="", texts=[])
                )
        vectors = self._rt.embed_many(text for item in prepared for text in item.texts)
        order = sorted(
            range(len(prepared)), key=lambda index: (prepared[index].names.subject.casefold(), prepared[index].name)
        )
        outcomes: dict[int, BatchItem] = {}
        try:
            with self._rt.db.transaction(project.id) as conn:
                for index in order:
                    if index in failures:
                        failed = failures[index]
                        outcomes[index] = BatchItem(index=index, ok=False, error_code=failed.code, error=str(failed))
                        continue
                    if atomic:
                        try:
                            result = self._remember_in(conn, project, scope, prepared[index], vectors, ctx)
                        except AgentMemError as exc:
                            message = f"fact {index} failed, so nothing in the batch was written: {exc}"
                            raise type(exc)(message) from exc
                        outcomes[index] = BatchItem(index=index, ok=True, result=result)
                        continue
                    try:
                        with conn.transaction():
                            result = self._remember_in(conn, project, scope, prepared[index], vectors, ctx)
                    except AgentMemError as exc:
                        outcomes[index] = BatchItem(index=index, ok=False, error_code=exc.code, error=str(exc))
                    else:
                        outcomes[index] = BatchItem(index=index, ok=True, result=result)
                items_out = [outcomes[index] for index in range(len(prepared))]
                return ctx.finish(
                    conn,
                    BatchResult(items=items_out, applied=sum(1 for item in items_out if item.ok), atomic=atomic),
                )
        except psycopg.errors.DeadlockDetected as exc:
            raise ConflictError("another write locked the same facts in a different order; retry the batch") from exc

    def _remember_in(
        self,
        conn: Connection,
        project: Project,
        scope: ScopeRef,
        prepared: _Prepared,
        vectors: dict[str, Sequence[float]],
        ctx: WriteContext,
    ) -> WriteResult:
        data, name, names = prepared.data, prepared.name, prepared.names
        model = self._rt.embedder.model_id
        scope_id = resolve_scope(conn, project, scope, create=True)
        visible = visible_scope_ids(conn, scope_id)
        predicate = self._ensure_predicate(
            conn, project, name, data.cardinality, vectors[predicate_text(name, "")], ctx
        )
        subject = self._subject(conn, scope_id, visible, data, names, vectors)
        obj = self._object(conn, scope_id, visible, data.object, names, vectors) if data.object else None
        statement = data.statement or _default_statement(subject.name, name, _resolved_display(obj), negate=data.negate)
        check_claim(
            conn,
            project_id=project.id,
            scope_id=scope_id,
            visible=visible,
            subject=subject.name,
            predicate=name,
            obj=_resolved_display(obj) or None,
            statement=statement,
            allow=data.allow_erased,
            ctx=ctx,
        )
        statement_vector = vectors.get(statement) or vectors[prepared.draft]
        episode = store_episode(
            conn,
            scope_id=scope_id,
            kind=data.source_kind,
            author=data.author,
            run_id=ctx.run_id,
            step=ctx.step,
            content=data.source_text or statement,
            metadata={"origin": "fact_api"},
            occurred_at=None,
        )
        claim = ResolvedClaim(
            subject=subject,
            predicate=predicate,
            obj=obj,
            statement=statement,
            confidence=data.confidence,
            trust=self._rt.trust_for(data.source_kind)
            - (self._rt.settings.resolution.inference_trust_penalty if data.origin is ClaimOrigin.INFERRED else 0),
            valid_from=ensure_aware(data.valid_from) if data.valid_from else None,
            precision=data.valid_from_precision or (TimePrecision.EXACT if data.valid_from else TimePrecision.UNKNOWN),
            observed_at=episode.occurred_at,
            polarity=Polarity.NEGATE if data.negate else Polarity.ASSERT,
            replaces_key=None,
            target_fact_id=None,
            embedding=statement_vector,
            origin=data.origin,
        )
        change = apply_claim(
            conn,
            project_id=project.id,
            scope_id=scope_id,
            claim=claim,
            source=ClaimSource(episode.id, _whole_span(data.source_text, statement), DIRECT_EXTRACTOR_VERSION),
            ctx=ctx,
            model=model,
        )
        return WriteResult(episode_id=episode.id, changes=[change], facts=fact_store.get_facts(conn, change.fact_ids))

    @traced("agentmem.publish")
    def publish(
        self, project: Project, scope: ScopeRef, fact_id: UUID, target_kind: ScopeKind, ctx: WriteContext
    ) -> WriteResult:
        model = self._rt.embedder.model_id
        with self._rt.db.connection(project.id) as conn:
            caller = resolve_scope(conn, project, scope, create=False)
            fact = fact_store.get_fact(conn, fact_id, visible_scope_ids(conn, caller))
            if fact.superseded_at is not None or fact.status is not FactStatus.ASSERTED:
                raise ConflictError("only a current, asserted fact can be published")
            target_scope = ancestor_of_kind(conn, fact.scope_id, target_kind)
            stored = conn.execute(
                "SELECT embedding FROM fact_embeddings WHERE fact_id = %s AND model = %s", (fact.id, model)
            ).fetchone()
            sources = [str(source.episode_id) for source in fact_store.fact_sources(conn, fact.id)]
            conn.rollback()
        object_name = fact.object.entity.name if fact.object.entity is not None else None
        vectors = self._rt.embed_many([fact.subject.name, object_name or "", fact.statement])
        embedding = stored["embedding"].to_list() if stored is not None else vectors[fact.statement]
        with self._rt.db.transaction(project.id) as conn:
            visible = visible_scope_ids(conn, target_scope)
            predicate = predicate_store.require_predicate(conn, project.id, fact.predicate)
            subject = resolve_or_create_entity(
                conn,
                write_scope=target_scope,
                visible=visible,
                name=fact.subject.name,
                entity_type=fact.subject.type,
                model=model,
                vector=vectors[fact.subject.name],
                thresholds=self._rt.entity_thresholds,
            ).entity
            if fact.object.entity is not None and object_name is not None:
                obj = ResolvedObject(
                    ValueType.ENTITY,
                    resolve_or_create_entity(
                        conn,
                        write_scope=target_scope,
                        visible=visible,
                        name=object_name,
                        entity_type=fact.object.entity.type,
                        model=model,
                        vector=vectors[object_name],
                        thresholds=self._rt.entity_thresholds,
                    ).entity,
                    None,
                )
            else:
                obj = ResolvedObject(fact.object.value_type, None, fact.object.value)
            check_claim(
                conn,
                project_id=project.id,
                scope_id=target_scope,
                visible=visible,
                subject=subject.name,
                predicate=fact.predicate,
                obj=fact.object.display or None,
                statement=fact.statement,
                allow=False,
                ctx=ctx,
            )
            episode = store_episode(
                conn,
                scope_id=target_scope,
                kind=EpisodeKind.MANUAL,
                author=ctx.actor,
                run_id=ctx.run_id,
                step=ctx.step,
                content=fact.statement,
                metadata={"origin": "publish", "published_from": str(fact.id), "source_episodes": sources},
                occurred_at=None,
            )
            change = apply_claim(
                conn,
                project_id=project.id,
                scope_id=target_scope,
                claim=ResolvedClaim(
                    subject=subject,
                    predicate=predicate,
                    obj=obj,
                    statement=fact.statement,
                    confidence=fact.confidence,
                    trust=fact.trust,
                    valid_from=fact.valid_from,
                    precision=fact.valid_from_precision,
                    observed_at=episode.occurred_at,
                    polarity=Polarity.ASSERT,
                    replaces_key=None,
                    target_fact_id=None,
                    embedding=embedding,
                    origin=fact.origin,
                ),
                source=ClaimSource(episode.id, (0, len(fact.statement)), DIRECT_EXTRACTOR_VERSION),
                ctx=ctx,
                model=model,
            )
            record_operation(
                conn,
                project_id=project.id,
                scope_id=target_scope,
                kind=OperationKind.PUBLISH.value,
                rule=f"publish: {fact.predicate} shared to the {target_kind.value} scope",
                ctx=ctx,
                fact_ids=[fact.id, *change.fact_ids],
                payload={"published_from": str(fact.id), "result_fact_id": str(change.result_fact_id)},
            )
            return ctx.finish(
                conn,
                WriteResult(episode_id=episode.id, changes=[change], facts=fact_store.get_facts(conn, change.fact_ids)),
            )

    @traced("agentmem.correct")
    def correct(
        self, project: Project, scope: ScopeRef, fact_id: UUID, data: CorrectionInput, ctx: WriteContext
    ) -> WriteResult:
        with self._rt.db.connection(project.id) as conn:
            scope_id = resolve_scope(conn, project, scope, create=False)
            target = fact_store.get_fact(conn, fact_id, visible_scope_ids(conn, scope_id))
            object_name = None
            if data.object.entity_id is not None:
                object_name = get_entity(conn, data.object.entity_id, visible_scope_ids(conn, scope_id)).name
            conn.rollback()
        names = _Names(subject=target.subject.name, object_entity=data.object.entity or object_name)
        value = "" if data.object.value is None else str(data.object.value)
        draft = data.statement or _default_statement(
            target.subject.name, target.predicate, names.object_entity or value, negate=False
        )
        vectors = self._rt.embed_many([names.object_entity or "", draft])
        with self._rt.db.transaction(project.id) as conn:
            target_scope = target.scope_id
            visible = visible_scope_ids(conn, target_scope)
            predicate = predicate_store.require_predicate(conn, project.id, target.predicate)
            obj = self._object(conn, target_scope, visible, data.object, names, vectors)
            statement = data.statement or _default_statement(
                target.subject.name, target.predicate, _resolved_display(obj), negate=False
            )
            check_claim(
                conn,
                project_id=project.id,
                scope_id=target_scope,
                visible=visible,
                subject=target.subject.name,
                predicate=target.predicate,
                obj=_resolved_display(obj) or None,
                statement=statement,
                allow=data.allow_erased,
                ctx=ctx,
            )
            statement_vector = vectors.get(statement) or vectors[draft]
            episode = store_episode(
                conn,
                scope_id=target_scope,
                kind=data.source_kind,
                author=data.author,
                run_id=ctx.run_id,
                step=ctx.step,
                content=data.source_text or statement,
                metadata={"origin": "correction_api", "corrects": str(fact_id)},
                occurred_at=None,
            )
            claim = ResolvedClaim(
                subject=target.subject,
                predicate=predicate,
                obj=obj,
                statement=statement,
                confidence=data.confidence,
                trust=self._rt.trust_for(data.source_kind) + self._rt.settings.resolution.correction_trust_bonus,
                valid_from=ensure_aware(data.valid_from) if data.valid_from else None,
                precision=data.valid_from_precision
                or (TimePrecision.EXACT if data.valid_from else TimePrecision.UNKNOWN),
                observed_at=episode.occurred_at,
                polarity=Polarity.ASSERT,
                replaces_key=None,
                target_fact_id=self._current_version(conn, target.lineage_id, fact_id),
                embedding=statement_vector,
            )
            change = apply_claim(
                conn,
                project_id=project.id,
                scope_id=target_scope,
                claim=claim,
                source=ClaimSource(episode.id, _whole_span(data.source_text, statement), DIRECT_EXTRACTOR_VERSION),
                ctx=ctx,
                model=self._rt.embedder.model_id,
            )
            return ctx.finish(
                conn,
                WriteResult(episode_id=episode.id, changes=[change], facts=fact_store.get_facts(conn, change.fact_ids)),
            )

    @traced("agentmem.retract")
    def retract(
        self, project: Project, scope: ScopeRef, fact_id: UUID, data: RetractionInput, ctx: WriteContext
    ) -> WriteResult:
        with self._rt.db.transaction(project.id) as conn:
            scope_id = resolve_scope(conn, project, scope, create=False)
            target = fact_store.get_fact(conn, fact_id, visible_scope_ids(conn, scope_id))
            predicate = predicate_store.require_predicate(conn, project.id, target.predicate)
            content = data.source_text or f"Retracted: {target.statement}"
            episode = store_episode(
                conn,
                scope_id=target.scope_id,
                kind=data.source_kind,
                author=data.author,
                run_id=ctx.run_id,
                step=ctx.step,
                content=content,
                metadata={"origin": "retraction_api", "retracts": str(fact_id), "reason": data.reason},
                occurred_at=None,
            )
            claim = ResolvedClaim(
                subject=target.subject,
                predicate=predicate,
                obj=None,
                statement=target.statement,
                confidence=1.0,
                trust=self._rt.trust_for(data.source_kind) + self._rt.settings.resolution.correction_trust_bonus,
                valid_from=None,
                precision=TimePrecision.UNKNOWN,
                observed_at=episode.occurred_at,
                polarity=Polarity.ASSERT,
                replaces_key=None,
                target_fact_id=self._current_version(conn, target.lineage_id, fact_id),
                embedding=[],
            )
            change = apply_claim(
                conn,
                project_id=project.id,
                scope_id=target.scope_id,
                claim=claim,
                source=ClaimSource(episode.id, None, DIRECT_EXTRACTOR_VERSION),
                ctx=ctx,
                model=self._rt.embedder.model_id,
            )
            return ctx.finish(
                conn,
                WriteResult(episode_id=episode.id, changes=[change], facts=fact_store.get_facts(conn, change.fact_ids)),
            )

    def _current_version(self, conn: Connection, lineage_id: UUID, requested: UUID) -> UUID:
        row = conn.execute(
            "SELECT id FROM facts WHERE lineage_id = %s AND superseded_at IS NULL AND status <> 'retracted' "
            "ORDER BY recorded_at DESC LIMIT 1",
            (lineage_id,),
        ).fetchone()
        if row is None:
            raise ConflictError(f"fact {requested} has no current version to change; it was already retracted")
        current: UUID = row["id"]
        return current

    def _lookup_names(self, project: Project, scope: ScopeRef, data: FactInput) -> _Names:
        subject = data.subject
        object_entity = data.object.entity if data.object is not None else None
        needs_subject = subject is None and data.subject_id is not None
        needs_object = data.object is not None and data.object.entity_id is not None
        if needs_subject or needs_object:
            with self._rt.db.connection(project.id) as conn:
                scope_id = resolve_scope(conn, project, scope, create=False)
                visible = visible_scope_ids(conn, scope_id)
                if needs_subject and data.subject_id is not None:
                    subject = get_entity(conn, data.subject_id, visible).name
                if needs_object and data.object is not None and data.object.entity_id is not None:
                    object_entity = get_entity(conn, data.object.entity_id, visible).name
                conn.rollback()
        if subject is None:
            raise ValidationFailedError("subject is required")
        return _Names(subject=subject, object_entity=object_entity)

    def _ensure_predicate(
        self,
        conn: Connection,
        project: Project,
        name: str,
        cardinality: Cardinality | None,
        vector: Sequence[float],
        ctx: WriteContext,
    ) -> PredicateView:
        existing = predicate_store.get_predicate(conn, project.id, name)
        if existing is not None:
            if cardinality is not None and cardinality is not existing.cardinality:
                raise ConflictError(
                    f"predicate {name!r} is {existing.cardinality.value}-valued; update the registry to change it"
                )
            return existing
        if cardinality is None:
            raise ValidationFailedError(
                f"predicate {name!r} is not registered; register it or pass cardinality with the fact"
            )
        view = predicate_store.register_predicate(
            conn,
            project_id=project.id,
            name=name,
            cardinality=cardinality,
            ttl_seconds=None,
            description="",
            origin=PredicateOrigin.DECLARED,
            model=self._rt.embedder.model_id,
            vector=vector,
        )
        record_operation(
            conn,
            project_id=project.id,
            scope_id=None,
            kind=OperationKind.PREDICATE.value,
            rule=f"predicate: {name} declared {cardinality.value}",
            ctx=ctx,
            payload={"predicate": name},
        )
        return view

    def _subject(
        self,
        conn: Connection,
        scope_id: UUID,
        visible: Sequence[UUID],
        data: FactInput,
        names: _Names,
        vectors: dict[str, Sequence[float]],
    ) -> EntityRef:
        if data.subject_id is not None:
            return get_entity(conn, data.subject_id, visible)
        return resolve_or_create_entity(
            conn,
            write_scope=scope_id,
            visible=visible,
            name=names.subject,
            entity_type=data.subject_type,
            model=self._rt.embedder.model_id,
            vector=vectors[names.subject],
            thresholds=self._rt.entity_thresholds,
        ).entity

    def _object(
        self,
        conn: Connection,
        scope_id: UUID,
        visible: Sequence[UUID],
        obj: ObjectInput,
        names: _Names,
        vectors: dict[str, Sequence[float]],
    ) -> ResolvedObject:
        if obj.entity_id is not None:
            return ResolvedObject(ValueType.ENTITY, get_entity(conn, obj.entity_id, visible), None)
        if obj.entity is not None and names.object_entity is not None:
            entity = resolve_or_create_entity(
                conn,
                write_scope=scope_id,
                visible=visible,
                name=names.object_entity,
                entity_type=obj.entity_type,
                model=self._rt.embedder.model_id,
                vector=vectors[names.object_entity],
                thresholds=self._rt.entity_thresholds,
            ).entity
            return ResolvedObject(ValueType.ENTITY, entity, None)
        value_type = obj.value_type or infer_value_type(obj.value)
        return ResolvedObject(value_type, None, coerce_value(obj.value, value_type))


def _default_statement(subject: str, predicate: str, obj: str, *, negate: bool) -> str:
    words = predicate.replace("_", " ")
    if negate:
        return f"{subject} {words} {obj} (no longer true)".strip()
    return f"{subject} {words} {obj}".strip()


def _input_display(data: FactInput, names: _Names) -> str:
    if names.object_entity is not None:
        return names.object_entity
    if data.object is None or data.object.value is None:
        return ""
    return str(data.object.value)


def _whole_span(source_text: str | None, statement: str) -> tuple[int, int] | None:
    text = source_text or statement
    return (0, len(text)) if text else None


def _resolved_display(obj: ResolvedObject | None) -> str:
    if obj is None:
        return ""
    if obj.entity is not None:
        return obj.entity.name
    if obj.value is None:
        return ""
    return display_value(obj.value_type, obj.value)
