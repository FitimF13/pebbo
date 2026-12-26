"""The phone app's types for the own voice against what the core really answers, see test_app_contracts.py."""

import re
from typing import Any, get_args

from test_app_contracts import CONTRACTS, App, Contract, app, home_network, store

from pebbo.voice_consent import AGREED_TO, Via, VoiceStatus

__all__ = ["app", "home_network", "store"]  # Fixtures.

VOICE = Contract("voice.ts")


def test_the_own_voice_is_what_the_app_expects(app: App) -> None:
    sara, noah = app.store.add_person("Sara", "adult"), app.store.add_person("Noah", "child")
    phone, childs_phone = app.phone(sara), app.phone(noah)
    # What the app sends when someone agrees to the words it shows.
    source = (CONTRACTS / "voice.ts").read_text(encoding="utf-8")
    terms = re.search(r"^export const VOICE_TERMS = '([^']*)';", source, re.MULTILINE)
    assert terms is not None and terms[1] == AGREED_TO

    def ask(method: str, route: str = "", headers: dict[str, str] = phone, **body: str) -> Any:
        return app.network.request(method, f"/api/app/voice{route}", headers=headers, json=body or None)

    answers = [
        ask("GET"),
        ask("POST", "/agree", agreed_to=terms[1]),
        ask("POST", "/pause"),
        ask("POST", "/resume"),
        ask("DELETE"),
        ask("GET", headers=childs_phone),
    ]
    for answer in answers:
        assert answer.status_code == 200, answer.text
        VOICE.check(answer.json(), "VoiceView", "voice")
    seen = [(answer.json()["status"], answer.json()["can_agree"]) for answer in answers]
    states = ["off", "on", "paused", "on", "off"]
    assert seen == [*((state, True) for state in states), ("off", False)]
    assert ask("POST", "/agree", childs_phone, agreed_to=terms[1]).status_code == 409
    assert ask("POST", "/agree", agreed_to="voice-0").status_code == 409

    assert VOICE.literals("VoiceStatus") == set(get_args(VoiceStatus))
    assert VOICE.literals("VoiceAgreedVia") == set(get_args(Via))
