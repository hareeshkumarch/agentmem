from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from agentmem_server.db.pool import Connection
from agentmem_server.domain.enums import (
    Cardinality,
    ClaimOrigin,
    OperationKind,
    Polarity,
    PredicateOrigin,
    TimePrecision,
    ValueType,
)
from agentmem_server.domain.errors import (
    ConflictError,
    ErasedContentError,
    PolicyRejectedError,
    ProviderNotConfiguredError,
    ValidationFailedError,
)
from agentmem_server.domain.inputs import EpisodeInput
from agentmem_server.domain.models import AppliedChange, EntityRef, PredicateView, ScopeRef, TimeFilter, WriteResult
from agentmem_server.domain.values import coerce_value, ensure_aware, normalize_text, value_key
from agentmem_server.extraction.base import (
    ExtractedClaim,
    ExtractionRequest,
    Extractor,
    KnownEntity,
    KnownPredicate,
    RelatedFact,
)
from agentmem_server.resolver.rules import ObjectKey
from agentmem_server.retrieval.search import search_facts
from agentmem_server.services.claims import ClaimSource, ResolvedClaim, ResolvedObject, apply_claim
from agentmem_server.services.fencing import check_claim, check_episode
from agentmem_server.services.policy import PolicyService
from agentmem_server.services.runtime import Runtime, predicate_text
from agentmem_server.store import facts as fact_store
from agentmem_server.store import predicates as predicate_store
from agentmem_server.store.entities import create_distinct_entity, follow_merges, resolve_or_create_entity
from agentmem_server.store.episodes import episode_hash, find_duplicate, store_episode
from agentmem_server.store.log import WriteContext, record_operation
from agentmem_server.store.scopes import Project, resolve_visible
from agentmem_server.telemetry import traced


@dataclass(frozen=True)
class _Prepared:
    claim: ExtractedClaim
    predicate_name: str
    valid_from: datetime | None
    precision: TimePrecision
    allow_new_predicates: bool


@dataclass
class _Related:
    facts: list[RelatedFact] = field(default_factory=list)
    entities: list[KnownEntity] = field(default_factory=list)
    refs: dict[str, UUID] = field(default_factory=dict)

    def ref(self, entity: EntityRef) -> str:
        for known in self.entities:
            if self.refs[known.ref] == entity.id:
                return known.ref
        ref = f"E{len(self.entities) + 1}"
        self.refs[ref] = entity.id
        self.entities.append(KnownEntity(ref=ref, name=entity.name, type=entity.type))
        return ref


@dataclass(frozen=True)
class _Mention:
    name: str
    type: str | None
    ref: str | None
    is_new: bool
    local_ref: str | None


@dataclass
class _Identities:
    refs: dict[str, UUID]
    fresh: dict[str, EntityRef] = field(default_factory=dict)
    local: dict[str, EntityRef] = field(default_factory=dict)

    def saved(self) -> tuple[dict[str, EntityRef], dict[str, EntityRef]]:
        return dict(self.fresh), dict(self.local)

    def restore(self, saved: tuple[dict[str, EntityRef], dict[str, EntityRef]]) -> None:
        self.fresh, self.local = dict(saved[0]), dict(saved[1])

    def claimed_by_another_local_ref(self, entity_id: UUID) -> bool:
        return any(entity.id == entity_id for entity in self.local.values())


def parse_valid_from(raw: str | None, precision: TimePrecision) -> tuple[datetime | None, TimePrecision, str | None]:
    if raw is None or not raw.strip():
        return None, TimePrecision.UNKNOWN, None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None, TimePrecision.UNKNOWN, f"valid_from {raw!r} is not ISO 8601, stored without a start time"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    try:
        moment = parsed.astimezone(UTC)
    except OverflowError:
        return None, TimePrecision.UNKNOWN, f"valid_from {raw!r} is outside the supported dates, stored without a start"
    return (
        moment,
        precision if precision is not TimePrecision.UNKNOWN else TimePrecision.EXACT,
        None,
    )


def locate_evidence(content: str, evidence: str) -> tuple[int, int] | None:
    needle = evidence.strip()
    if not needle:
        return None
    start = content.find(needle)
    if start < 0:
        return None
    return (start, start + len(needle))


class IngestService:
    def __init__(self, runtime: Runtime) -> None:
        self._rt = runtime

    def _extractor(self) -> Extractor:
        if self._rt.extractor is None:
            raise ProviderNotConfiguredError(
                "no extraction provider is configured; set AGENTMEM_EXTRACTION_PROVIDER or send extract=false"
            )
        return self._rt.extractor

    @traced("agentmem.ingest")
    def ingest(
        self,
        project: Project,
        scope: ScopeRef,
        data: EpisodeInput,
        ctx: WriteContext,
        checkpoint: Callable[[], None] | None = None,
    ) -> WriteResult:
        occurred_at = ensure_aware(data.occurred_at) if data.occurred_at else datetime.now(UTC)
        extractor = self._extractor() if data.extract else None
        content_vector = self._rt.embedder.embed([data.content])[0] if extractor is not None else None
        with self._rt.db.transaction(project.id) as conn:
            visible = resolve_visible(conn, project, scope, create=True)
            scope_id = visible[0]
            duplicate = find_duplicate(conn, scope_id, episode_hash(data.kind, data.author, data.content))
            if duplicate is not None:
                return ctx.finish(conn, WriteResult(episode_id=duplicate, duplicate=True))
            if not data.allow_erased:
                check_episode(
                    conn,
                    project_id=project.id,
                    scope_id=scope_id,
                    visible=visible,
                    content=data.content,
                    allow=False,
                    ctx=ctx,
                )
            related = (
                self._related(conn, visible, data.content, content_vector) if content_vector is not None else _Related()
            )
            known = [
                KnownPredicate(name=item.name, cardinality=item.cardinality, description=item.description)
                for item in predicate_store.list_predicates(conn, project.id)
            ]
        claims: list[ExtractedClaim] = []
        if extractor is not None:
            claims = extractor.extract(
                ExtractionRequest(
                    content=data.content,
                    kind=data.kind,
                    author=data.author,
                    occurred_at=occurred_at,
                    related_facts=related.facts,
                    known_entities=related.entities,
                    known_predicates=known,
                )
            )
        if checkpoint is not None:
            checkpoint()
        return self._apply(
            project, scope, data, ctx, occurred_at, claims, extractor.version if extractor else "", related.refs
        )

    def _related(self, conn: Connection, visible: Sequence[UUID], content: str, vector: Sequence[float]) -> _Related:
        settings = self._rt.settings
        hits = search_facts(
            conn,
            visible=visible,
            query=content,
            time=TimeFilter(),
            k=settings.extraction.related_fact_limit,
            model=self._rt.embedder.model_id,
            vector=vector,
            settings=settings.retrieval,
            reference_time=datetime.now(UTC),
            numbers_must_match=self._rt.entity_thresholds.numbers_must_match,
            index=self._rt.vector_indexes.shape_for(self._rt.embedder.model_id),
            iterative_scan=self._rt.vector_indexes.iterative_scan,
        )
        related = _Related()
        for hit in hits:
            obj = hit.fact.object.entity
            related.facts.append(
                RelatedFact(
                    subject=hit.fact.subject.name,
                    subject_ref=related.ref(hit.fact.subject),
                    predicate=hit.fact.predicate,
                    value=hit.fact.object.display,
                    value_ref=related.ref(obj) if obj is not None else None,
                    statement=hit.fact.statement,
                    valid_from=hit.fact.valid_from,
                )
            )
        return related

    def _apply(
        self,
        project: Project,
        scope: ScopeRef,
        data: EpisodeInput,
        ctx: WriteContext,
        occurred_at: datetime,
        claims: Sequence[ExtractedClaim],
        extractor_version: str,
        refs: dict[str, UUID],
    ) -> WriteResult:
        policies = PolicyService(self._rt)
        policy = policies.current(project)
        limit = policy.policy.max_claims_per_episode
        skipped: list[str] = []
        prepared: list[_Prepared] = []
        for index, claim in enumerate(claims):
            if limit is not None and len(prepared) >= limit:
                skipped.append(f"claim {index}: the project policy keeps at most {limit} claims per episode")
                continue
            try:
                name = predicate_store.predicate_name(claim.predicate)
            except ValidationFailedError as exc:
                skipped.append(f"claim {index}: {exc}")
                continue
            reason = policies.reason(policy, name, claim.confidence, claim.origin, extracted=True)
            if reason is not None:
                skipped.append(f"claim {index}: {reason}")
                continue
            valid_from, precision, note = parse_valid_from(claim.valid_from, claim.valid_from_precision)
            if note is not None:
                skipped.append(f"claim {index}: {note}")
            prepared.append(_Prepared(claim, name, valid_from, precision, policy.policy.allow_new_predicates))
        texts: list[str] = []
        for item in prepared:
            texts.extend(
                [
                    item.claim.statement,
                    item.claim.subject,
                    predicate_text(item.predicate_name, item.claim.predicate_description),
                ]
            )
            if item.claim.object_entity:
                texts.append(item.claim.object_entity)
        vectors = self._rt.embed_many(texts)
        changes: list[AppliedChange] = []
        identities = _Identities(refs)
        with self._rt.db.transaction(project.id) as conn:
            visible = resolve_visible(conn, project, scope, create=True)
            scope_id = visible[0]
            episode = store_episode(
                conn,
                scope_id=scope_id,
                kind=data.kind,
                author=data.author,
                run_id=ctx.run_id,
                step=ctx.step,
                content=data.content,
                metadata=data.metadata,
                occurred_at=occurred_at,
            )
            if episode.duplicate:
                return ctx.finish(conn, WriteResult(episode_id=episode.id, duplicate=True))
            check_episode(
                conn,
                project_id=project.id,
                scope_id=scope_id,
                visible=visible,
                content=data.content,
                allow=data.allow_erased,
                ctx=ctx,
            )
            record_operation(
                conn,
                project_id=project.id,
                scope_id=scope_id,
                kind=OperationKind.EPISODE,
                rule=f"episode: {data.kind.value} stored",
                ctx=ctx,
                payload={
                    "episode_id": str(episode.id),
                    "claims": len(claims),
                    "policy_version": policy.version,
                    "extractor": extractor_version,
                },
            )
            for index, item in enumerate(prepared):
                saved = identities.saved()
                try:
                    with conn.transaction():
                        change = self._apply_one(
                            conn,
                            project,
                            scope_id,
                            visible,
                            item,
                            episode.id,
                            episode.occurred_at,
                            data,
                            ctx,
                            vectors,
                            extractor_version,
                            identities,
                        )
                except (ValidationFailedError, ConflictError, ErasedContentError) as exc:
                    identities.restore(saved)
                    skipped.append(f"claim {index}: {exc}")
                    continue
                changes.append(change)
            touched = [fact_id for change in changes for fact_id in change.fact_ids]
            return ctx.finish(
                conn,
                WriteResult(
                    episode_id=episode.id,
                    changes=changes,
                    facts=fact_store.get_facts(conn, list(dict.fromkeys(touched))),
                    skipped=skipped,
                ),
            )

    def _apply_one(
        self,
        conn: Connection,
        project: Project,
        scope_id: UUID,
        visible: Sequence[UUID],
        item: _Prepared,
        episode_id: UUID,
        observed_at: datetime,
        data: EpisodeInput,
        ctx: WriteContext,
        vectors: dict[str, Sequence[float]],
        extractor_version: str,
        identities: _Identities,
    ) -> AppliedChange:
        claim = item.claim
        model = self._rt.embedder.model_id
        resolution = self._rt.settings.resolution
        predicate = self._predicate(conn, project, item, vectors, ctx)
        subject = self._entity(
            conn,
            scope_id,
            visible,
            _Mention(
                claim.subject, claim.subject_type, claim.subject_ref, claim.subject_is_new, claim.subject_local_ref
            ),
            vectors,
            identities,
        )
        obj: ResolvedObject | None = None
        replaces: ObjectKey | None = None
        if claim.value_type is ValueType.ENTITY:
            if not claim.object_entity:
                if claim.polarity is not Polarity.NEGATE:
                    raise ValidationFailedError("entity claim has no object_entity")
            else:
                entity = self._entity(
                    conn,
                    scope_id,
                    visible,
                    _Mention(
                        claim.object_entity,
                        claim.object_entity_type,
                        claim.object_ref,
                        claim.object_is_new,
                        claim.object_local_ref,
                    ),
                    vectors,
                    identities,
                )
                obj = ResolvedObject(ValueType.ENTITY, entity, None)
            if claim.replaces_value:
                replaced = self._find_entity(conn, visible, claim.replaces_value)
                replaces = ("entity", str(replaced)) if replaced is not None else None
        else:
            if claim.object_value is None:
                if claim.polarity is not Polarity.NEGATE:
                    raise ValidationFailedError("value claim has no object_value")
            else:
                obj = ResolvedObject(claim.value_type, None, coerce_value(claim.object_value, claim.value_type))
            if claim.replaces_value:
                replaces = value_key(claim.value_type, coerce_value(claim.replaces_value, claim.value_type))
        check_claim(
            conn,
            project_id=project.id,
            scope_id=scope_id,
            visible=visible,
            subject=subject.name,
            predicate=predicate.name,
            obj=obj.entity.name if obj is not None and obj.entity is not None else claim.object_value,
            statement=claim.statement,
            allow=data.allow_erased,
            ctx=ctx,
        )
        resolved = ResolvedClaim(
            subject=subject,
            predicate=predicate,
            obj=obj,
            statement=claim.statement,
            confidence=claim.confidence,
            trust=self._rt.trust_for(data.kind)
            + (resolution.correction_trust_bonus if replaces is not None else 0)
            - (resolution.inference_trust_penalty if claim.origin is ClaimOrigin.INFERRED else 0),
            valid_from=item.valid_from,
            precision=item.precision,
            observed_at=observed_at,
            polarity=claim.polarity,
            replaces_key=replaces,
            target_fact_id=None,
            embedding=vectors[claim.statement],
            origin=claim.origin,
        )
        return apply_claim(
            conn,
            project_id=project.id,
            scope_id=scope_id,
            claim=resolved,
            source=ClaimSource(episode_id, locate_evidence(data.content, claim.evidence), extractor_version),
            ctx=ctx,
            model=model,
        )

    def _entity(
        self,
        conn: Connection,
        scope_id: UUID,
        visible: Sequence[UUID],
        mention: _Mention,
        vectors: dict[str, Sequence[float]],
        identities: _Identities,
    ) -> EntityRef:
        if mention.local_ref is None:
            return self._named(conn, scope_id, visible, mention, vectors, identities)
        claimed = identities.local.get(mention.local_ref)
        if claimed is not None:
            return claimed
        entity = self._named(conn, scope_id, visible, mention, vectors, identities)
        identities.local[mention.local_ref] = entity
        return entity

    def _named(
        self,
        conn: Connection,
        scope_id: UUID,
        visible: Sequence[UUID],
        mention: _Mention,
        vectors: dict[str, Sequence[float]],
        identities: _Identities,
    ) -> EntityRef:
        known = identities.refs.get(mention.ref) if mention.ref is not None else None
        if known is not None:
            survivor = follow_merges(conn, known, visible)
            if survivor is not None:
                return survivor
        if mention.ref is not None and known is None:
            raise ValidationFailedError(f"entity reference {mention.ref} is not one of the known entities")
        key = normalize_text(mention.name)
        if mention.is_new:
            existing = identities.fresh.get(key) if mention.local_ref is None else None
            return existing or self._distinct(conn, scope_id, visible, mention, vectors, identities)
        resolved = resolve_or_create_entity(
            conn,
            write_scope=scope_id,
            visible=visible,
            name=mention.name,
            entity_type=mention.type,
            model=self._rt.embedder.model_id,
            vector=vectors[mention.name],
            thresholds=self._rt.entity_thresholds,
        ).entity
        if mention.local_ref is not None and identities.claimed_by_another_local_ref(resolved.id):
            return self._distinct(conn, scope_id, visible, mention, vectors, identities)
        return resolved

    def _distinct(
        self,
        conn: Connection,
        scope_id: UUID,
        visible: Sequence[UUID],
        mention: _Mention,
        vectors: dict[str, Sequence[float]],
        identities: _Identities,
    ) -> EntityRef:
        created = create_distinct_entity(
            conn,
            write_scope=scope_id,
            visible=visible,
            name=mention.name,
            entity_type=mention.type,
            model=self._rt.embedder.model_id,
            vector=vectors[mention.name],
        )
        identities.fresh.setdefault(normalize_text(mention.name), created)
        return created

    def _find_entity(self, conn: Connection, visible: Sequence[UUID], name: str) -> UUID | None:
        row = conn.execute(
            "SELECT entity_id FROM entity_aliases WHERE scope_id = ANY(%s) AND alias_norm = %s LIMIT 1",
            (list(visible), normalize_text(name)),
        ).fetchone()
        return row["entity_id"] if row is not None else None

    def _predicate(
        self,
        conn: Connection,
        project: Project,
        item: _Prepared,
        vectors: dict[str, Sequence[float]],
        ctx: WriteContext,
    ) -> PredicateView:
        existing = predicate_store.get_predicate(conn, project.id, item.predicate_name)
        if existing is not None:
            return existing
        text = predicate_text(item.predicate_name, item.claim.predicate_description)
        vector = vectors[text]
        nearest = predicate_store.nearest_predicate(
            conn,
            project.id,
            self._rt.embedder.model_id,
            vector,
            self._rt.settings.resolution.predicate_embedding_threshold,
        )
        if nearest is not None:
            return nearest
        if not item.allow_new_predicates:
            raise PolicyRejectedError(
                f"predicate {item.predicate_name!r} is new and the project policy does not allow new predicates"
            )
        mode = self._rt.settings.extraction.new_predicate_cardinality
        cardinality = item.claim.cardinality if mode == "model" else Cardinality(mode)
        view = predicate_store.register_predicate(
            conn,
            project_id=project.id,
            name=item.predicate_name,
            cardinality=cardinality,
            ttl_seconds=None,
            description=item.claim.predicate_description,
            origin=PredicateOrigin.INFERRED,
            model=self._rt.embedder.model_id,
            vector=vector,
        )
        record_operation(
            conn,
            project_id=project.id,
            scope_id=None,
            kind=OperationKind.PREDICATE,
            rule=f"predicate: {item.predicate_name} inferred {cardinality.value}",
            ctx=ctx,
            payload={"predicate": item.predicate_name},
        )
        return view
