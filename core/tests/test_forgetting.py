"""Which sentences ask Pebbo to forget something, and which only concern a reminder or a light."""

import time

import pytest

from pebbo.voice.forgetting import asks_to_forget, is_everyday_request, is_outdated

GERMAN_FORGET = """
Vergiss das wieder.
Nein, vergiss das.
Behalte das für dich.
Das musst du dir nicht merken.
Vergiss das mit meinen Kaffees.
Kannst du das bitte wieder vergessen?
Lösch das bitte.
Merk dir das bitte nicht.
Vergiss es.
Vergiss es bitte wieder.
Vergiss bitte, was ich gesagt habe.
Vergiss, was ich über die Lampe gesagt habe.
Vergiss das mit der Lampe.
Äh, also, vergiss das mit dem Kaffee bitte wieder.
Kannst du, äh, das mit dem Kaffee ... wieder vergessen?
Kannst du das, was ich vorhin gesagt habe? Also das mit dem Kaffee, wieder vergessen?
Das mit dem Kaffee, weisst du noch? Vergiss das bitte.
Vergiss das, nicht wahr?
Vergiss das bitte nicht wahr
Vergiss das ähm nicht weitersagen
Vergiss das mit dem Kaffee das stimmt nicht
Vergiss das bitte, das ist nicht wichtig.
Kannst du das, was ich gesagt habe, wieder vergessen?
kannst du das was ich gesagt habe wieder vergessen
Kannst du das nicht vergessen?
Kannst du das nicht einfach vergessen?
Du kannst das mit dem Kaffee vergessen.
Das mit dem Kaffee kannst du streichen.
Das mit dem Kaffee kannst du wieder löschen.
Lösch alles, was du über mich weisst.
Lösch meine Adresse.
Lösch deine Erinnerungen an mich.
Lösch die Erinnerung und vergiss, was ich gesagt habe.
Mach das Licht aus und vergiss das mit dem Arzt.
Lösch die Erinnerung und alles, was ich gesagt habe.
Vergiss meinen Arzttermin.
Vergiss meine Lampenallergie.
Vergiss, dass ich das Licht nicht mag.
Kannst du die Erinnerung löschen und das mit dem Arzt vergessen?
Kannst du meine Adresse und die Erinnerung löschen?
Ich möchte, dass du das vergisst.
Ich will nicht, dass du dir das merkst.
Ich bitte dich, das zu vergessen.
Kannst du versuchen, das zu vergessen?
Das bitte wieder vergessen!
Merk dir bitte nichts davon.
Speicher das bitte nicht.
Merk dir meine Adresse nicht.
Du sollst dir nichts von mir merken.
Bitte nicht aufschreiben.
Schreib das nicht auf.
Kannst du das für dich behalten?
Das bleibt unter uns.
Unter uns: ich mag Tom nicht.
Unter uns gesagt mag ich Tom nicht.
Sag das niemandem.
Sag es bitte niemand.
Sag Tom nichts davon.
Erzähl das nicht weiter.
Das darf niemand wissen.
Bitte nicht weitersagen!
Forget my light allergy.
Delete my address.
Vergiss es, das stimmt nicht.
vergiss was ich gesagt habe
Streich das wieder.
Vergiss bitte mal, dass ich krank bin.
Vergiss Leon.
Du, vergiss das einfach wieder, ja?
Ach weisst du was, vergiss das.
Pebbo, das vorhin mit meinem Lohn, das musst du wieder vergessen.
Das mit meinem Lohn solltest du besser vergessen, okay?
Könntest du bitte alles löschen, was ich über Tom gesagt habe?
Lösch alles.
Bitte lösche alle Daten über mich.
Lösch, was du über mich gespeichert hast.
Das will ich nicht gespeichert haben, lösch es.
Kannst du es bitte löschen?
Speichere nichts davon.
Bitte merk dir das nicht, ja?
Das brauchst du dir nicht zu merken.
Behalt das bitte für dich, ja?
Erzähl Tom bitte nichts davon.
Verrat das niemandem.
Vergiss bitte den Kaffee.
Vergiss das, was ich eben gesagt habe, wie spät ist es?
Wie spät ist es? Und vergiss das mit dem Arzt.
Vergiss das mit dem Arzt. Ach, und mach das Licht aus.
Mach das Licht aus. Das mit dem Arzt kannst du vergessen.
Ich will, dass du das mit dem Arzt vergisst.
Kannst du das mit dem Termin bitte vergessen?
Lösch das mit dem Termin.
Kannst du bitte vergessen, was ich gesagt habe?
Kannst du vergessen, dass ich krank bin?
Du sollst vergessen, was ich über das Licht gesagt habe.
Bitte vergiss alles, was wir gerade besprochen haben.
Nicht merken bitte!
Vergiss die Sache mit dem Licht.
Vergiss was ich über meine Schwester und die Lampe gesagt habe
Lösche bitte alles über meine Gesundheit und mach das Licht aus.
"""
ENGLISH_FORGET = """
Forget that.
Please forget what I said about the lamp.
Um, well, could you, uh, forget that again?
Can you, you know, forget that?
What I said about the coffee? Can you forget that, please?
You can forget about that coffee thing.
I want you to forget that.
You need to forget what I told you.
No, forget it.
Forget about what I said.
Turn off the light and forget what I said.
Delete the reminder and everything I told you.
Delete that.
Remove that from your memory.
Erase everything you know about me.
Can't you forget that?
Don't remember that.
Please don't save that.
Please do not write that down.
You don't have to remember that.
Never store what I said.
I don't want you to remember that.
Keep that to yourself.
Keep this between us.
That's just between us.
Don't tell anyone.
Please don't tell Tom.
Nobody should know that.
Off the record, I dislike Tom.
forget that i like coffee
i drink coffee without sugar forget that
Okay forget everything I just said.
Would you mind forgetting that?
Could you please delete everything about my job?
Hey Pebbo, forget about my salary, okay?
Please forget I said that.
Forget that I said I was sick, what time is it?
What time is it? And please forget what I said about Tom.
Turn off the lamp. Oh, and forget the thing about the doctor.
You should forget that.
I'd like you to forget that.
I would prefer you didn't remember that.
Please don't keep that.
Don't write this down.
Let's keep this between you and me.
Don't share that with anyone.
Erase that, please.
Forget the thing with the lamp.
"""
GERMAN_KEEP = """
Lösch die Erinnerung an den Zahnarzt.
Lösch bitte die Erinnerung für morgen.
Lösch alle Erinnerungen.
Kannst du die Erinnerung an den Zahnarzt löschen?
Kannst du bitte, äh, die Erinnerung löschen?
Die Erinnerung an den Zahnarzt kannst du löschen.
Die Erinnerung brauche ich nicht mehr, du kannst sie löschen.
Kannst du mir die Erinnerung löschen?
Vergiss die Erinnerung an den Zahnarzt.
Sag die Erinnerung an den Zahnarzt ab.
Du kannst den Wecker um sieben streichen.
Lösch den Timer.
Lösch das Licht im Wohnzimmer.
lösch das licht
Kannst du das Licht löschen?
Kannst du im Flur das Licht löschen?
Kannst du das Licht ausmachen und die Erinnerung löschen?
Mach bitte das Licht aus.
Schalt die Stehlampe aus.
Vergiss das Licht, ich mache es selbst aus.
Vergiss es, ich mach das selbst.
Lösch den Termin am Montag.
Streich Milch von der Einkaufsliste.
Lösch die Milch von der Liste.
Lösch das Lied aus der Playlist.
Lösch die Routine am Morgen.
Vergiss nicht, dass ich am Freitag frei habe.
Vergiss bitte nicht das Licht auszumachen.
Vergiss das bitte nicht.
Vergiss das doch bitte mal nicht.
Vergiss das mit dem Paket nicht.
Vergiss das nie.
Lösch das bitte nicht.
Du darfst das Paket nicht vergessen.
Du musst nicht vergessen, mich zu erinnern.
Kannst du bitte nicht vergessen, mich zu erinnern?
Nicht vergessen, morgen kommt Leon.
Das darf ich nicht vergessen.
Ich habe den Schlüssel vergessen.
Kannst du mir sagen, was ich vergessen habe?
Kannst du das Licht anmachen? Ich habe den Schlüssel vergessen.
Kannst du kurz warten ich habe das Paket vergessen
Kannst du mir helfen, das Paket nicht zu vergessen?
Kannst du mich erinnern, das Licht zu löschen?
Ich lösche jetzt das Licht.
Morgen streiche ich die Wand.
Kannst du die Wand streichen?
Ich kann mir Namen nicht merken.
Ich konnte mir das nie merken.
Tom kann sich nichts merken.
Warum kannst du dir nichts merken?
Kannst du mir das nicht aufschreiben?
Ich muss das nicht aufschreiben.
Ich merke nichts davon.
Merk dir, dass ich Tee nicht gern trinke.
Merk dir, dass Tee nicht gesund ist
Ich will nicht, dass du das vergisst.
Die Nachbarn unter uns sind laut.
Unter uns wohnt eine Familie.
Sag mir, warum niemand anruft.
Erzähl mal, kommt niemand zum Essen?
Sag mal, ist niemand zuhause?
Das kann niemand wissen.
Behalte das Licht an.
Delete my appointment on Monday.
Kannst du die Erinnerung von heute Abend löschen?
Die Erinnerung kannst du vergessen.
Kannst du bitte alle Timer löschen?
Bitte die Erinnerung löschen.
Erinnerung löschen.
Licht löschen bitte.
Lösch mir bitte die nächste Erinnerung.
Lösch die Erinnerung, ich war schon beim Zahnarzt.
Lösch die Erinnerung, die ich dir gestern gesagt habe.
Ich brauche die Erinnerung nicht mehr, lösch sie bitte.
Den Wecker morgen kannst du löschen.
Lösch bitte Toms Geburtstagserinnerung.
Vergiss die Heizung.
Vergiss den Wecker, ich bin schon wach.
Kannst du das Licht in der Küche und im Flur löschen?
Lösch das Licht und den Timer.
Lösch die Kerzen.
Mach das Licht aus und lösch die Erinnerung.
Stell den Wecker ab, bitte nicht vergessen.
Hast du die Erinnerung vergessen?
Ich habe vergessen, das Licht zu löschen.
Hast du vergessen, wer ich bin?
Kannst du mir verraten, wie spät es ist?
Kannst du mir nicht verraten, wie das geht?
Wir dürfen das Paket nicht vergessen.
Damit ich das nicht vergesse, erinnere mich morgen.
Ich will das nie vergessen.
Vergiss mich nicht!
Vergiss ja nicht den Müll.
Das Licht nicht vergessen!
Merk dir, dass ich keine Nüsse esse.
Merk dir bitte, dass Leon das nicht verträgt.
Schreib auf, dass Milch nichts kostet.
Sag Leon, dass das Essen fertig ist.
Sag bitte Bescheid, wenn niemand mehr da ist.
Wenn niemand zuhause ist, mach das Licht aus.
Niemand soll das Licht ausmachen.
Behalte die Lampe im Auge.
Nein, mach das Licht aus.
Was habe ich vergessen?
Soll ich das löschen?
"""
ENGLISH_KEEP = """
Delete the reminder about the dentist.
Can you delete my dentist reminder?
Cancel the reminder for tomorrow.
Remove the alarm at seven.
Forget the light, I'll do it.
Forget it, I'll do it myself.
Forget about the timer.
Turn off the light.
Can you turn the lights off, please?
Remove milk from the shopping list.
Don't forget the parcel.
Please don't forget that.
Please do not ever forget that.
You must not forget that.
I always forget names.
I'll never forget that.
Did you forget the light?
I didn't want to forget that.
Can you help me not to forget the parcel?
What did I forget?
I don't remember that.
Don't you remember what I said?
Do you remember what I said?
Can you remove the stain from my shirt?
Don't tell me it is raining.
I don't tell anyone what to do.
The neighbours below us are loud.
What is the difference between us?
Don't store the milk outside.
Turn the light off and don't forget the door.
Please delete the seven o'clock alarm.
Can you delete all my reminders?
Delete it from my calendar.
I need you to turn the lights off.
Never forget to turn off the light.
Can you make sure I don't forget the parcel?
You forgot the light.
I want to forget that day.
Can you remove the lamp from the bedroom?
Forget the alarm, I'm awake.
Remember that I don't like tea.
Don't let me forget the parcel.
Remind me so I don't forget.
I can't remember that.
Don't save me a seat.
Is there a difference between us and them?
Did you delete the reminder?
"""


def lines(*texts: str) -> list[str]:
    return [line for text in texts for line in text.strip().splitlines()]


@pytest.mark.parametrize("text", lines(GERMAN_FORGET, ENGLISH_FORGET))
def test_requests_to_forget_are_recognised(text: str) -> None:
    assert asks_to_forget(text)


@pytest.mark.parametrize("text", lines(GERMAN_KEEP, ENGLISH_KEEP))
def test_other_sentences_are_not_taken_for_one(text: str) -> None:
    assert not asks_to_forget(text)


@pytest.mark.parametrize("text", ["Lösch sie bitte.", "Ja, lösch ihn.", "Kannst du sie löschen?"])
def test_a_word_for_something_named_before_is_left_to_the_action_agent(text: str) -> None:
    # After "Soll ich die Erinnerung löschen?" it is the reminder. The sentence alone cannot tell.
    assert not asks_to_forget(text)
    assert asks_to_forget(f"Ach, meine Adresse, {text}")


def test_everyday_requests_concern_a_thing_and_nothing_else() -> None:
    for text in ("Sag die Erinnerung ab.", "Kannst du bitte das Licht ausmachen?", "Turn off the lamp."):
        assert is_everyday_request(text), text
    for text in (
        "Meine Lampe ist kaputt.",
        "Das mit dem Kaffee kannst du streichen.",
        "Lösch die Erinnerung und vergiss, was ich gesagt habe.",
        "Ich mache das Licht immer um zehn aus.",
    ):
        assert not is_everyday_request(text), text


def test_a_quote_is_outdated_only_if_it_is_about_what_was_corrected() -> None:
    sugar = ("Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker")
    assert is_outdated("Ich trinke meinen Kaffee mit viel Zucker.", *sugar)
    assert not is_outdated("Mein Bruder Leon spielt mit mir Fussball.", *sugar)
    assert is_outdated("In Bern gefällt es mir.", "Wohnt in Bern", "Wohnt in Basel")
    assert not is_outdated("Am Freitag gehe ich in Basel ins Kino.", "Wohnt in Bern", "Wohnt in Basel")
    assert is_outdated("I drink my coffee with sugar.", "Drinks coffee with sugar", "Drinks coffee black")


@pytest.mark.parametrize("text", ["darf niemand ", "behalte es ", "ich will dass du ", "vergiss das und "])
def test_a_long_text_is_checked_quickly(text: str) -> None:
    started = time.perf_counter()
    asks_to_forget(text * 600)
    assert time.perf_counter() - started < 5
