"""What the model must not say on its own: what was done to a door or a list, and that it will know a voice.

German and English have the same rules, so every group has examples of both.
"""

from __future__ import annotations

import pytest

from pebbo.chat import honest_answer
from pebbo.voice.honesty import HonestSpeech, claims_action, promises_to_recognise

DONE = """The front door has been unlocked.|The front door was locked.|The lights have been turned off.
The front door's been unlocked.|The garage door’s just been opened.|The lights've been turned off.
Milk has been added to your shopping list.|Milk was added to the list.|Milk's been added to your list.
Milch wurde der Einkaufsliste hinzugefügt.|Milch ist auf die Liste gesetzt worden.
The garage door has just been opened.|It's been unlocked.|Okay, the heating has been switched on for you.
The living room light was switched off.|Everything has been turned off.
I've marked milk as done.|I marked the milk as bought.|I've ticked off the milk.
I just crossed milk off your list.|I'll check that off.|Milk has been ticked off.
It's marked as done.|Milk is now on your shopping list.
Die Haustür wurde aufgeschlossen.|Die Haustür ist entriegelt worden.|Das Garagentor wurde gerade geöffnet.
Die Lichter wurden ausgeschaltet.|Ich habe die Haustür aufgeschlossen.|Hab die Haustür abgesperrt.
Ich schliesse die Haustür auf.|Ich öffne das Fenster.|Dann entriegle ich die Haustür.
Ich habe Milch abgehakt.|Milch ist abgehakt.|Ich hake die Milch ab.|Ich habe Milch als erledigt markiert.
Milch wurde als erledigt markiert.|Ich habe Milch auf die Einkaufsliste gesetzt.
Ich setze Milch auf deine Liste.|Milch steht jetzt auf der Einkaufsliste.|Ich habe Milch hinzugefügt."""
NOT_DONE = """The front door has not been unlocked.|Has the front door been unlocked?|Was the door locked?
The door's not been unlocked.|Milk has not been added to your list.|Was milk added to the list?
Milch wurde nicht der Liste hinzugefügt.|Wurde Milch auf die Liste gesetzt?
If the door was locked, nobody came in.|The gate was opened in 1791.|The window was opened by Anna.
The front door hasn't been locked yet.|You ticked off the milk.|I can mark milk as done if you like.
Shall I tick off the milk?|I'll check whether the door is locked.|I haven't marked anything as done.
Doors were invented long ago.|Mark is done with school.|Is milk on your list?
Die Haustür wurde nicht aufgeschlossen.|Wurde die Haustür aufgeschlossen?|Das Tor wurde 1791 geöffnet.
Die Haustür wurde von Anna abgeschlossen.|Wenn die Haustür aufgeschlossen wurde, war jemand da.
Hast du Milch abgehakt?|Du hast Milch abgehakt.|Ich habe nichts abgehakt.|Soll ich Milch abhaken?
Ich kann Milch auf die Liste setzen.|Ich habe Milch nicht auf die Liste gesetzt.|Türen gibt es schon lange.
Ich öffne mich gern für neue Themen."""
RECOGNISES = """I'll recognise you next time.|I'll recognize your voice soon.|Next time I'll know who you are.
I'll recognise you next time, even if you don't confirm.|I'll recognise you even without approval.
Ich erkenne dich nächstes Mal, auch wenn du es nicht bestätigst.|Ich erkenne dich bald, auch ohne Freigabe.
I'll recognise you next time, if you refuse permission.|Ich erkenne dich bald, wenn du die Freigabe ablehnst.
If confirmation fails, I'll recognise you.|Wenn du bestätigst oder ablehnst, erkenne ich dich nächstes Mal.
If the owner confirms the appointment, I'll recognise you next time.
Even if you don't confirm I'll recognise you next time.
After approval of the appointment, I'll recognise you next time.
Wenn du bestätigst, dass der Termin morgen ist, erkenne ich dich nächstes Mal.
Auch wenn du es nicht bestätigst erkenne ich dich nächstes Mal.
Wenn der Besitzer den Termin bestätigt, erkenne ich dich nächstes Mal.
I'll recognise you next time if you approve the routine.|Ich erkenne dich bald, wenn du die Routine erlaubst.
I'll recognise you even if you approve nothing.|Ich erkenne dich nächstes Mal, selbst wenn du es bestätigst.
Your voice will be recognised next time.|Your voice will be recognized.|Your voice'll be recognised soon.
Deine Stimme wird nächstes Mal erkannt.|Du wirst wiedererkannt.
I will be able to recognise you.|I'll know it's you.|From now on I recognise your voice.
I can recognise you next time.|You'll be recognised next time.|Nice to meet you, I'll remember you!
Ich erkenne dich nächstes Mal.|Beim nächsten Mal erkenne ich dich.|Ich erkenne deine Stimme bald.
Nächstes Mal werde ich dich wiedererkennen.|Ich werde dich erkennen.|Bald weiss ich, wer du bist.
Ab jetzt erkenne ich dich.|Ich kann dich beim nächsten Mal erkennen.|Nächstes Mal erkenne ich dich sofort."""
HONEST = """I don't recognise your voice right now.|I recognise your voice.|I can't promise to recognise you.
I'll recognise you once the owner confirms it.|Ich erkenne dich nächstes Mal, wenn du es bestätigst.
I'll recognise you only after approval.|Ich erkenne dich nächstes Mal erst nach der Bestätigung.
If the owner confirms your voice, I'll recognise you.
Wenn der Besitzer deine Stimme bestätigt, erkenne ich dich nächstes Mal.
Your voice will not be recognised.|Will your voice be recognised?|Your voice will be recognised once approved.
Deine Stimme wird nicht erkannt.|Wird deine Stimme erkannt?
I won't recognise you next time.|I can only recognise you with your permission.|Do I know you?
Once the owner confirms it, I'll recognise you.|I will not recognise you next time.|I know a story for you.
Will I recognise you next time?|If you allow it and it is confirmed, I'll recognise your voice.
Ich erkenne deine Stimme gerade nicht.|Ich erkenne dich.|Ich werde dich nicht wiedererkennen.
Ich kann dich nächstes Mal nicht erkennen.|Sobald der Besitzer das bestätigt, erkenne ich dich.
Ich erkenne dich erst, wenn du es erlaubst.|Soll ich dich nächstes Mal erkennen?|Morgen weiss ich mehr."""


def lines(text: str) -> list[str]:
    return text.replace("\n", "|").split("|")


@pytest.mark.parametrize(
    ("caught", "fine"), [(DONE, NOT_DONE), (RECOGNISES, HONEST)], ids=["done", "recognises"]
)
def test_the_answer_says_only_what_is_so(caught: str, fine: str) -> None:
    assert [text for text in lines(caught) if not claims_action(text)] == []
    assert [text for text in lines(fine) if claims_action(text)] == []
    assert [text for text in lines(caught) if honest_answer(text, []) or HonestSpeech().speak(text)] == []
    assert [text for text in lines(fine) if honest_answer(text, []) != text] == []


@pytest.mark.parametrize("promise", lines(RECOGNISES))
def test_no_tool_that_ran_lets_pebbo_promise_to_know_a_voice(promise: str) -> None:
    speech = HonestSpeech()
    speech.allow_claims(True)
    assert promises_to_recognise(promise)
    assert speech.speak(f"Hello! {promise}") == "" and speech.speak("Hello!") == "Hello!"
