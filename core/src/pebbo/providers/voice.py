"""The switch of ``pebbo.providers`` in a voice conversation, right before the model at home."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from pipecat.processors.aggregators.llm_context import LLMContext

from pebbo.providers.service import Providers

if TYPE_CHECKING:
    from pebbo.voice.assistant import Question
    from pebbo.voice.session import ConversationState


class OutsideFirst:
    """Asks a provider for the answer to a turn, if that turn may leave the home.

    Only a turn surely spoken by a recognised person has a question here (``PersonalContext``). A guess at a
    turn that is not over, a guest and an unclear voice have none. The provider gets that question
    alone, never the context. When the person speaks again, Pipecat cancels this and the request ends.
    """

    def __init__(
        self, providers: Providers, state: ConversationState, question: Callable[[], Question | None]
    ) -> None:
        self._providers = providers
        self._state = state
        self._question = question

    async def __call__(self, context: LLMContext) -> str:
        question = self._question()
        if question is None or question.context is not context:
            return ""
        asked = await self._providers.ask(
            question.person,
            question.text,
            known=question.known,
            allowed=lambda: self._state.still(question.person) is not None,
        )
        # When the provider fails, the model at home answers. Nothing is said about it: the control
        # centre shows it, and a spoken note would come before the answer the person waits for.
        return asked.answer
