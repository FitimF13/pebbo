"""Control centre API for providers outside the home. No answer ever contains a person's key."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException
from fastapi import Path as InPath
from pydantic import BaseModel, Field, SecretStr

from pebbo.providers.privacy import MAX_QUESTION, Kind, Reason
from pebbo.providers.service import Providers, seen, start_of_day
from pebbo.providers.storage import DAILY_LIMIT, FAILED, MAX_DAILY_LIMIT, Outcome, Provider, Request
from pebbo.vault import NOT_STORED, VaultError

NO_PROVIDER = "Diesen Anbieter gibt es nicht mehr."
NO_PERSON = "Diese Person gibt es nicht."
NO_CONSENT = "Diese Person hat diesem Anbieter nicht zugestimmt."
NOT_FOR_CHILDREN = "Fragen von Kindern gehen nie an einen Anbieter."
NOT_SEEN = "Sieh dir zuerst an, was dieser Anbieter bekäme. Die Vorschau gilt nicht mehr."

# A number the database can hold.
_Id = Annotated[int, InPath(ge=1, le=2**63 - 1)]


class RequestOut(BaseModel):
    person_id: int | None
    host: str
    at: float
    seconds: float | None
    outcome: Outcome
    status: int | None


class ConsentOut(BaseModel):
    person_id: int
    agreed_at: float
    daily_limit: int
    # Whether hard questions also go when the person does not ask for it in the sentence.
    by_itself: bool
    used_today: int
    # The key cannot be read, so nothing is asked for this person.
    locked: bool


class ProviderOut(BaseModel):
    id: int
    name: str
    base_url: str
    host: str
    model: str
    enabled: bool
    consents: list[ConsentOut]
    # The latest answer and the latest failure, whoever asked.
    last_answer: RequestOut | None
    last_error: RequestOut | None


class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=40, pattern=r"\S")
    base_url: str = Field(min_length=8, max_length=200)
    model: str = Field(min_length=1, max_length=120, pattern=r"\S")


class ProviderPatch(BaseModel):
    enabled: bool


class PreviewIn(BaseModel):
    question: str = Field(min_length=1, max_length=2 * MAX_QUESTION)


class PreviewOut(BaseModel):
    # What Pebbo would do with this question. The content is shown in every case.
    kind: Kind
    reason: Reason
    # Whether it goes if the person asks for it in the sentence, and with the second switch without that.
    on_request: bool
    by_itself: bool
    url: str
    content: str
    seen: str


class ConsentIn(BaseModel):
    # Never repeated: not in an answer, an error or a log.
    key: SecretStr = Field(min_length=1, max_length=600)
    # From the preview, so the consent is for what was shown.
    seen: str = Field(max_length=100)
    daily_limit: int = Field(default=DAILY_LIMIT, ge=1, le=MAX_DAILY_LIMIT)
    # Off unless the person turns it on themselves.
    by_itself: bool = False


class ConsentPatch(BaseModel):
    by_itself: bool


def _request(request: Request | None) -> RequestOut | None:
    if request is None:
        return None
    return RequestOut(
        person_id=request.person_id,
        host=request.host,
        at=request.at,
        seconds=request.seconds,
        outcome=request.outcome,
        status=request.status,
    )


def provider_router(providers: Providers) -> APIRouter:
    router = APIRouter(prefix="/api/control/providers")
    book = providers.book

    def require(provider_id: int) -> Provider:
        provider = book.provider(provider_id)
        if provider is None:
            raise HTTPException(404, NO_PROVIDER)
        return provider

    def out(provider: Provider) -> ProviderOut:
        today = start_of_day()
        return ProviderOut(
            id=provider.id,
            name=provider.name,
            base_url=provider.base_url,
            host=provider.host,
            model=provider.model,
            enabled=provider.enabled,
            consents=[
                ConsentOut(
                    person_id=consent.person_id,
                    agreed_at=consent.agreed_at,
                    daily_limit=consent.daily_limit,
                    by_itself=consent.by_itself,
                    used_today=book.used(consent.person_id, today),
                    locked=not consent.key,
                )
                for consent in book.consents()
                if consent.provider.id == provider.id
            ],
            last_answer=_request(book.last(provider.id, ("answered",))),
            last_error=_request(book.last(provider.id, FAILED)),
        )

    @router.get("")
    def listed() -> list[ProviderOut]:
        return [out(provider) for provider in book.providers()]

    @router.get("/requests")
    def requests() -> list[RequestOut]:
        """The latest attempts to send a question: who, when, where to, for how long and how it ended."""
        return [shown for request in book.requests() if (shown := _request(request)) is not None]

    @router.post("", status_code=201)
    def add(body: ProviderIn) -> ProviderOut:
        try:
            return out(book.add(body.name, body.base_url, body.model))
        except ValueError as error:
            raise HTTPException(400, str(error)) from None

    @router.patch("/{provider_id}")
    def switch(provider_id: _Id, body: ProviderPatch) -> ProviderOut:
        require(provider_id)
        providers.switch(provider_id, body.enabled)
        return out(require(provider_id))

    @router.delete("/{provider_id}", status_code=204)
    def remove(provider_id: _Id) -> None:
        if not providers.remove(provider_id):
            raise HTTPException(404, NO_PROVIDER)

    @router.post("/{provider_id}/preview")
    async def preview(provider_id: _Id, body: PreviewIn) -> PreviewOut:
        """Exactly what the provider would get for a question. Sends nothing to it.

        The devices are read from the integrations at home if the last reading is too old.
        """
        shown = await providers.preview(require(provider_id), body.question)
        return PreviewOut(
            kind=shown.judgement.kind,
            reason=shown.judgement.reason,
            on_request=shown.on_request,
            by_itself=shown.by_itself,
            url=shown.url,
            content=shown.content,
            seen=shown.seen,
        )

    @router.put("/{provider_id}/people/{person_id}")
    def agree(provider_id: _Id, person_id: _Id, body: ConsentIn) -> ProviderOut:
        provider = require(provider_id)
        person = providers.store.person(person_id)
        if person is None:
            raise HTTPException(404, NO_PERSON)
        if person.role == "child":
            raise HTTPException(403, NOT_FOR_CHILDREN)
        if body.seen != seen(provider):
            raise HTTPException(409, NOT_SEEN)
        try:
            key = body.key.get_secret_value()
            providers.agree(provider, person_id, key, body.daily_limit, body.by_itself)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except LookupError:
            raise HTTPException(409, NOT_SEEN) from None
        except VaultError:
            raise HTTPException(409, NOT_STORED) from None
        return out(require(provider_id))

    @router.patch("/{provider_id}/people/{person_id}")
    def let_go_by_itself(provider_id: _Id, person_id: _Id, body: ConsentPatch) -> ProviderOut:
        """The second switch of a consent. Counts at once, also for a question under way."""
        if not providers.let_go_by_itself(provider_id, person_id, body.by_itself):
            raise HTTPException(404, NO_CONSENT)
        return out(require(provider_id))

    @router.delete("/{provider_id}/people/{person_id}", status_code=204)
    def withdraw(provider_id: _Id, person_id: _Id) -> None:
        # Also when there was none: afterwards there is none, which is what was asked for.
        providers.withdraw(provider_id, person_id)

    return router
