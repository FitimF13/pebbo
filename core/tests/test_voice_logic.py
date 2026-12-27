"""Unit tests for the voice logic that does not need speech models."""

import asyncio

import numpy as np
import pytest
from pipecat.frames.frames import (
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
)
from pipecat.tests.utils import run_test

from pebbo.voice.backchannel import SpokenTextMemory, Utterance, classify
from pebbo.voice.emotion import split_emotion
from pebbo.voice.pitch import StreamingSpeedup
from pebbo.voice.speech_text import StageNoteFilter, StageNotes, clean_for_speech
from pebbo.voice.wake import (
    addresses_pebbo,
    is_farewell,
    is_fragment,
    is_name,
    is_sleep_command,
    only_a_call,
)


@pytest.mark.parametrize(
    "text",
    [
        "Hey Pebbo",
        "Hey Pebo, erzähl mir was",
        "Hallo Bebo!",
        "Pecco, wie geht es dir heute?",
        "hey peppo wie spät ist es",
    ],
)
def test_wakes_on_greeting_or_name_followed_by_words(text: str) -> None:
    assert addresses_pebbo(text)


@pytest.mark.parametrize(
    "text",
    [
        "Bebbo",
        "Pebbo?",
        "Wie spät ist es eigentlich?",
        "Tempo ist wichtig heute",
        "Peter kommt heute",
        "Ja genau",
    ],
)
def test_ignores_lone_names_and_other_sentences(text: str) -> None:
    assert not addresses_pebbo(text)


GOODBYES = [
    "Okay, tschüss Pebbo",
    "Gute Nacht Pebbo, schlaf gut",
    "Gute Nacht, Pebbo, bis morgen früh",
    "Pebbo, gute Nacht",
    "Pebbo, bis morgen dann",
    "Tschüss Pebbo, vielen lieben Dank",
    "Okay, danke Pebbo",
    "Okay Pebbo, danke",
    "Danke Pebbo, das war alles",
    "Danke dir, Pebbo, schönen Abend noch",
    "Ok, bye Pebbo",
    "Good night Pebbo, sleep well",
    "Okay, goodnight Pebbo",
    "Goodbye Pebbo, see you tomorrow",
    "Okay, thank you Pebbo",
    "Pebbo, thank you very much",
    "Thanks Pebbo, that's all",
    "Okay, tschüss Pei Bo",
    "Tschüss Pebbo, bis heute Abend",
    "Danke Pebbo, sehr nett",
    "Good night Pebbo, thanks for your help",
    "Okay, tschüssi Pebbo",
    "Tschüss Pebbo, bis übermorgen",
    "Bye Pebbo, until tomorrow",
    "Pebbo, bis heute Abend",
    "Tschüss Pebbo bis nächste Woche",
    "Ciao Pebbo, bis 18 Uhr",
    "Tschüss Pebbo, bis nach dem Einkaufen",
    "Tschüss Pebbo, bis zum nächsten Mal",
    "Tschüss Pebbo, bis zum Sommer",
    "Danke Pebbo, du bist ein Schatz",
    "Danke Pebbo, das war lieb von dir",
    "Danke Pebbo, gut gemacht",
    "Danke Pebbo für deine Hilfe",
    "Danke Pebbo, dass du mir geholfen hast",
    "Gute Nacht Pebbo, ich geh jetzt ins Bett",
    "Gute Nacht, Pebbo, schlaf schön und träum was Schönes",
    "Tschüss Pebbo, wir sehen uns morgen",
    "Bye Pebbo, talk to you later",
    "Thanks Pebbo, that was really helpful",
    "Good night Pebbo, I'm going to bed",
    "Thank you Pebbo, you're the best",
]


@pytest.mark.parametrize("text", GOODBYES)
def test_a_goodbye_or_thanks_with_the_name_is_no_call(text: str) -> None:
    assert not addresses_pebbo(text)


@pytest.mark.parametrize(
    "text",
    [
        "Okay Pebbo",
        "Okay Pebbo, mach das Licht aus",
        "Gute Nacht Pebbo, mach das Licht aus",
        "Okay, tschüss Pebbo, Licht aus",
        "Danke Pebbo, und wie wird das Wetter?",
        "Danke, Pebbo, noch lauter bitte",
        "Pebbo, sag Sara gute Nacht",
        "Good night Pebbo, lights off please",
        "Thanks Pebbo, turn it off",
        "Danke Pebbo, mach noch das Licht aus",
        "Tschüss Pebbo, wie wird morgen das Wetter?",
        "Tschüss Pebbo, regnet es morgen?",
        "Danke Pebbo, Timer zehn Minuten",
        # Requests that begin like a remark. In doubt a sentence wakes Pebbo.
        "Danke Pebbo, für zehn Minuten Musik spielen",
        "Danke Pebbo, für morgen um sieben einen Termin eintragen",
        "Danke Pebbo, für die Küche Licht",
        "Danke Pebbo, für heute das Licht aus",
        "Thanks Pebbo, for ten minutes some music",
        "Tschüss Pebbo, bis sieben Uhr Musik spielen",
        "Tschüss Pebbo, bis 18 Uhr Musik spielen",
        "Tschüss Pebbo, bis morgen die Heizung runterdrehen",
        "Tschüss Pebbo, bis Montag einen Termin eintragen",
        "Tschüss Pebbo, bis zum Abend Musik",
        "Bye Pebbo, until tomorrow heating down",
        "Danke Pebbo, dass du mich morgen um sieben weckst",
        "Danke Pebbo, dass das Licht an bleibt",
        "Danke Pebbo, dass du das Licht nicht ausgemacht hast",
        "Danke Pebbo, du spielst jetzt Musik",
        "Danke Pebbo, du bist jetzt leise",
        "Danke Pebbo, du bist leise",
        "Thanks Pebbo, you play some music",
        "Danke Pebbo, ich habe kalt",
        "Danke Pebbo, ich nehme noch zehn Minuten Musik",
        "Gute Nacht Pebbo, ich stehe morgen um sieben auf",
        "Danke Pebbo, wir hören jetzt Musik",
        "Good night Pebbo, I get up at seven",
        "Danke Pebbo, das ist dunkel hier",
        "Danke Pebbo, es ist kalt",
        "Danke Pebbo, das war zehn Minuten Musik",
        "Thanks Pebbo, it is dark in here",
        "Danke Pebbo, schön warm machen",
        "Danke Pebbo, super laut Musik",
        "Danke Pebbo, dann Licht im Flur",
        "Good night Pebbo, take care of the lights",
        "Danke Pebbo, schönen Abend Szene starten",
        "Danke Pebbo, bis zum Essen Licht aus",
        "Danke Pebbo, wir brauchen Milch",
        "Danke Pebbo, bis 20 Grad heizen",
        "Danke Pebbo, nächstes Lied bitte",
        "Danke Pebbo, das Licht aus",
        "Danke Pebbo, das war das falsche Licht",
        "Danke Pebbo, das ist zu laut",
        "Danke Pebbo, ich brauche noch einen Timer",
        "Danke Pebbo, ich möchte Musik hören",
        "Danke Pebbo, du sollst leiser sein",
        "Danke Pebbo, bis wann hat der Laden offen?",
        # A question is no remark, whatever its words are.
        "Danke Pebbo, das reicht?",
        "Danke Pebbo, sehr nett?",
        "Thanks Pebbo, that was all?",
        "Tschüss Pebbo, bis morgen Licht aus",
        "Gute Nacht Pebbo, schlaf gut und mach das Licht aus",
        "Gute Nacht Pebbo, ich geh ins Bett, mach das Licht aus",
        "Gute Nacht Pebbo ich geh ins Bett mach das Licht aus",
        "Gute Nacht Pebbo, weck mich um sieben",
        "Thanks Pebbo, for tomorrow set an alarm",
        "Good night Pebbo, I need an alarm",
        "Bye Pebbo, is the door locked?",
        # The wake phrase itself is a call, whatever follows it.
        "Hey Pebbo, danke",
        "Hallo Pebbo, gute Nacht",
        "Danke, hey Pebbo",
        # Words that Pebbo cannot read are not a goodbye.
        "Danke Pebbo, 20 Grad bitte",
    ],
)
def test_a_goodbye_with_a_request_or_the_wake_phrase_is_a_call(text: str) -> None:
    assert addresses_pebbo(text)


def test_name_matching_is_phonetic_but_not_too_loose() -> None:
    assert is_name("Pecco")
    assert is_name("pebble")
    assert not is_name("Pablo")
    assert not is_name("Tempo")


def test_short_transcripts_are_fragments() -> None:
    assert is_fragment("Hey, hey, bohr.")
    assert not is_fragment("Erzähl mir bitte eine Geschichte")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mhm.", Utterance.BACKCHANNEL),
        ("Ja, genau.", Utterance.BACKCHANNEL),
        ("Okay cool", Utterance.BACKCHANNEL),
        ("Danke", Utterance.BACKCHANNEL),
        ("Halt, stopp bitte!", Utterance.STOP),
        ("Nein, morgen", Utterance.STOP),
        ("Warte mal kurz", Utterance.STOP),
        ("Erzähl mir lieber was über Katzen", Utterance.CONTENT),
    ],
)
def test_classifies_speech_while_pebbo_talks(text: str, expected: Utterance) -> None:
    assert classify(text) is expected


def test_recognises_its_own_voice_as_echo() -> None:
    memory = SpokenTextMemory()
    memory.add("Es war einmal ein kleiner Roboter, der fliegen lernen wollte.")

    assert classify("ein kleiner Roboter der fliegen", memory.recent_words()) is Utterance.ECHO
    assert classify("Erzähl lieber von Katzen", memory.recent_words()) is Utterance.CONTENT


def test_splits_known_emotion_tags() -> None:
    assert split_emotion("[happy] Hoi!") == ("happy", "Hoi!")
    assert split_emotion("  [ Proud ]Geschafft.") == ("proud", "Geschafft.")
    assert split_emotion("[excited] Wow") == (None, "Wow")
    assert split_emotion("Ohne Tag") == (None, "Ohne Tag")


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("Oh, das ist ja ein *perfekter* Anlass!", "Oh, das ist ja ein perfekter Anlass!"),
        ("Warum fragst du? *flattert mit den Flügeln*", "Warum fragst du?"),
        ("*kichert* Na klar!", "Na klar!"),
        ("Dann tanze ich. 😊", "Dann tanze ich."),
        ("Ich bin **super** – wirklich.", "Ich bin super, wirklich."),
        ("Hast du Angst? (lacht) Nein.", "Hast du Angst? Nein."),
        # Pocket TTS does not find the end of a sentence with typographic quotes and apostrophes
        # and babbles for seconds: "Mir geht’s super, danke!" took 5.4 s instead of 1.5 s.
        ("Mir geht’s super, danke!", "Mir geht's super, danke!"),
        ("Das ist „super“, ehrlich.", "Das ist super, ehrlich."),
        ('Er sagt «Hallo» und "Tschüss".', "Er sagt Hallo und Tschüss."),
        # A stage note the model wraps over two sentences, and its lone closing asterisk.
        ("*Erinnerung bestätigt: Du bist Sara.", ""),
        ("*", ""),
        ("*Das System hat deine Erinnerung an Saras Kaffeetrinkgewohnheiten aktualisiert.*", ""),
        ("*(Das System hat deine Erinnerung an deinen Kaffee bestätigt.)*", ""),
        ("(Das merkt sich das System.)", ""),
        # Seen in the end-to-end test: a note in parentheses and asterisks over two sentences.
        (
            'Mach ich! (Nach der Antwort: *Erinnerung aktiviert: "Sara, du wolltest über Tee reden. '
            'Frag Pebbo, wenn du magst!")*',
            "Mach ich!",
        ),
        ("Oh, das ist ein *guter* Kaffee-Wunsch!", "Oh, das ist ein guter Kaffee-Wunsch!"),
        ("Ich schweig dann. *zwinkert*", "Ich schweig dann."),
        ("Klar! [Pebbo lächelt] Gern.", "Klar! Gern."),
        ("Pfefferminztee, klar! *Erinnerung für morgen: Tasse bereitlegen*", "Pfefferminztee, klar!"),
    ],
)
def test_cleans_text_before_speaking(text: str, spoken: str) -> None:
    assert clean_for_speech(text) == spoken


def streamed(text: str, size: int) -> str:
    """What the stage-note filter lets through when the text arrives in pieces of ``size``."""
    notes = StageNotes()
    pieces = [notes.feed(text[i : i + size]) for i in range(0, len(text), size)]
    return "".join(pieces) + notes.flush()


@pytest.mark.parametrize("size", [1, 3, 7, 1000])
def test_stage_notes_are_removed_from_a_streamed_answer(size: int) -> None:
    note = 'Mach ich! (Nach der Antwort: *Erinnerung aktiviert: "Sara, du wolltest Tee. Frag Pebbo!")*'
    assert streamed(note, size).strip() == "Mach ich!"
    assert streamed("Gern! *Erinnerung bestätigt: Du bist Sara. Viel Spass.", size).strip() == "Gern!"
    assert streamed("Hast du Angst? (lacht) Nein. [neutral] Gut.", size) == "Hast du Angst?  Nein.  Gut."
    # Emphasis keeps its words, an action at the start or end of a sentence is dropped.
    assert streamed("Ein *guter* Plan. *zwinkert*", size) == "Ein guter Plan. "
    assert streamed("*kichert* Ein **echt** guter Plan.", size) == " Ein echt guter Plan."


def test_stage_notes_start_over_with_each_answer() -> None:
    notes = StageNotes()
    assert notes.feed("Gern! (Das merkt sich") == "Gern! "
    notes.reset()
    assert notes.feed("Hallo!") == "Hallo!"


@pytest.mark.parametrize(
    "text",
    [
        "Okay, bye bye!",
        "Tschüss Pebbo",
        "Gute Nacht",
        "Bis später!",
        "Ciao",
        "Goodbye",
        "Good night, Pebbo",
        "Goodnight",
        # With a request before or after it, also when speech recognition leaves out the comma.
        "Mach das Licht aus, tschüss",
        "Mach das Licht aus tschüss",
        "Mach das Licht aus und gute Nacht",
        "Gute Nacht Pebbo, mach das Licht aus",
        "Turn off the light, good night",
        "Good night, Pebbo, turn off the light",
        "Erstelle eine Routine für morgens, tschüss",
        "Create a routine for the morning, goodbye",
        "Sag Anna gute Nacht, und tschüss",
        "Say good night to Anna, goodbye",
        "Sag Anna Bescheid, tschüss",
        "Sag Anna Bescheid tschüss",
        "Tell Anna dinner is ready, bye",
        "Tell Anna dinner is ready bye",
        "Okay goodbye and thank you Pebbo",
        "That's all goodbye",
        "Sag mir noch das Wetter, tschüss",
        "Schreib Milch auf und tschüss",
        "Okay, gute Nacht und Musik aus",
        "Okay gute Nacht und Musik aus",
        "Schreib Milch auf die Einkaufsliste tschüss",
        "Lösche die Routine, tschüss",
        "Delete the routine, good night",
        # Said by the person to Pebbo.
        "Ich sag dann mal tschüss",
        "Dann sag ich mal gute Nacht",
        "Ich wünsche dir eine gute Nacht",
        "Ich wünsche dir wie immer gute Nacht",
        "Ich wünsche dir eine gute Nacht und schöne Träume",
        "Mach das Licht aus gute Nacht zusammen",
        "Mach die Tür zu tschüss",
        "Wenn Anna kommt, sag ihr Bescheid, tschüss",
        "When Anna comes, tell her I'm out, bye",
        "Ich wollte noch gute Nacht sagen",
        "Sag tschüss, Pebbo",
        "Have a good night",
        # No routine is called "tschüss" unless the sentence says so, so it needs no comma.
        "Lösche sie tschüss",
        "Lösch die Routine tschüss",
        "Schreib Milch auf tschüss",
        "Schick Anna eine Nachricht tschüss",
        "Antworte nicht mehr tschüss",
        "Danke für die Routine tschüss",
        "Vergiss das tschüss",
        "Sag Anna sie soll kommen tschüss",
        "Sag mir jeden Morgen das Wetter tschüss",
        "Tell Anna to come bye",
        "Erstelle eine neue Routine, tschüss",
        "Create a new routine, bye",
        "Mach das Licht aus, tschüss, und die Musik auch",
        "Gute Nacht Musik aus",
        "Sag nichts mehr gute Nacht",
        "«Gute Nacht»",
        # "Until tomorrow" on its own, beside another goodbye or after a comma.
        "Bis morgen",
        "Bis bald, Pebbo",
        "Ich muss los bis später",
        "Mach das Licht aus, bis morgen",
        "Mach das Licht aus und bis morgen",
        "Bis morgen, mach noch das Licht aus",
        "Verschiebe den Termin bis morgen, tschüss",
        "Verschiebe den Termin bis morgen tschüss",
        # A sentence of its own, also between two requests.
        "Mach das Licht aus. Gute Nacht! Stell den Wecker auf sieben.",
        "Turn off the lights. Good night! Set an alarm for seven.",
        "Alles klar bis später",
    ],
)
def test_recognises_farewells(text: str) -> None:
    assert is_farewell(text)


@pytest.mark.parametrize(
    "text",
    [
        # The name of something.
        "Erstelle eine Gute-Nacht-Routine",
        "Erstell eine Gute Nacht Routine, die alle Lichter ausmacht",
        "Erstelle eine Routine «Gute Nacht», die alle Lichter ausmacht",
        "Erstelle eine Routine namens Gute Nacht",
        "Erstelle eine Routine, die Gute Nacht heißt",
        "Erstelle eine Routine für Gute Nacht, die alle Lichter ausmacht",
        "Die Routine soll Gute Nacht heißen",
        "Speichere sie als Gute Nacht",
        "Benenne die Routine in Gute Nacht um",
        "Gute Nacht soll auch den Fernseher ausmachen",
        "Neue Routine, Gute Nacht, alle Lichter aus",
        "Erstelle eine neue Routine, Gute Nacht, die alle Lichter ausmacht",
        "Erstelle eine Routine, die um zehn das Licht ausmacht und gute Nacht sagt",
        "Starte die Routine Gute Nacht",
        "Erstelle eine Routine namens Gute Nacht und mach dann alle Lichter aus",
        "Starte Gute Nacht",
        "Die Szene heißt Gute Nacht",
        "Erzähl mir eine Gute-Nacht-Geschichte",
        "Create a good night routine",
        "Create a goodnight routine that turns off all lights",
        "Create a routine for good night that turns off the lights",
        "Set up a routine called good night",
        "Create a routine called good night and turn off all the lights",
        "Run the good night scene",
        "Run good night",
        "Disable good night",
        "Forget good night",
        "Rename it to good night",
        "Save it as good night",
        "Add the lamp to good night",
        "Make good night turn off the TV too",
        "Goodnight should turn off everything",
        "Good night turns off the lights",
        "Create a routine, good night, that turns off the lights",
        "Create a routine that starts with good night",
        "The trigger is good night",
        "Tell me a good night story",
        "Erstelle eine Routine namens Tschüss",
        "Erstelle eine Routine «Tschüss»",
        "Erstelle eine neue Routine, Tschüss, die alle Lichter ausmacht",
        "Erstelle eine Tschüss-Routine",
        "Erstelle eine Routine Tschüss, die alle Lichter ausmacht",
        "Create a routine bye, that turns everything off",
        "Create a routine that turns off the TV, says bye, and locks the door",
        "Nenn sie bitte gute Nacht",
        "Nein, nenn sie lieber Tschüss",
        "Nenn sie Tschüss",
        "Speichere sie als Tschüss",
        "Lösch Tschüss",
        "Create a routine called bye",
        "Create a routine called, bye",
        "Name it, good night",
        "Set up a scene, good night",
        "I want a routine, good night, that turns off the lights",
        "Create a routine for good morning, good night, and movie time",
        "Erstelle eine Routine, gute Nacht",
        "Erstelle eine Routine, die abends das Licht ausmacht, gute Nacht sagt und abschließt",
        # A message for someone else.
        "Sag Anna gute Nacht",
        "Sag Anna gute Nacht und mach das Licht aus",
        "Tell the kids good night and turn off the lights",
        "Sag Anna bitte gute Nacht von mir",
        "Sag Anna: «Gute Nacht»",
        "Sag Anna, gute Nacht",
        "Sag den Kindern im Wohnzimmer gute Nacht",
        "Sag Anna und Tom gute Nacht",
        "Wünsch Anna eine gute Nacht",
        "Kannst du Anna gute Nacht sagen?",
        "Sag Anna tschüss",
        "Sag im Kinderzimmer gute Nacht",
        "Say good night to Anna",
        "Say goodbye to Anna",
        'Say "good night" in the kitchen',
        "Tell Anna good night",
        "Tell Anna, good night",
        "Wish Anna a good night",
        "Please say goodnight to the kids",
        "Remind me to say good night to Anna",
        "Erinnere mich daran, Anna gute Nacht zu sagen",
        "Mach eine Durchsage: Gute Nacht",
        "Schick Anna eine Nachricht: Tschüss",
        "Schick Anna eine Nachricht gute Nacht",
        "Antworte mit tschüss",
        "Sag Anna, tschüss",
        "Sag Anna von mir gute Nacht",
        "Tell Anna bye",
        "Say bye to Anna",
        # Words that something else waits for, or that were said by someone.
        "Sag mir jeden Abend um zehn Uhr gute Nacht",
        "Tell me good night every evening at ten",
        "Wenn ich gute Nacht sage, mach alle Lichter aus",
        "Wenn jemand gute Nacht sagt, mach das Licht aus",
        "When I say good night, turn off all lights",
        "When I say, good night, turn off the lights",
        "When I go to bed, say good night",
        "When I leave the house, say goodbye",
        "Every evening at ten, please say good night",
        "Wenn ich ins Bett gehe, sag gute Nacht",
        "At good night, turn off the lights",
        "Lock the door at good night",
        "Each time I say good night turn off the lights",
        "As soon as I say good night, turn off the lights",
        "If someone says goodbye, turn off the light",
        "Anna hat gute Nacht gesagt",
        "Wie sagt man tschüss auf Italienisch?",
        "How do you say goodbye in Italian?",
        "Tell the kids I said good night",
        "When I say bye, turn off the lights",
        "Turn off the lights when I say bye",
        "Every time I say, good night, turn off the lights",
        "Wenn ich sage, tschüss, mach alle Lichter aus",
        "When I leave, say bye",
        "When I go to bed, tell the kids, good night",
        "Lass die Musik laufen, bis ich gute Nacht sage",
        "Keep the lights on until I say bye",
        # A time.
        "Verschiebe den Termin bis morgen",
        "Merk dir das bis morgen",
        "Merk dir das bis später",
        "Lass das Licht bis morgen an",
        # "Good night" and "goodbye" are one's own only between commas. Otherwise Pebbo goes on listening.
        "Turn off the light goodbye",
    ],
)
def test_a_goodbye_that_is_only_spoken_of_ends_nothing(text: str) -> None:
    assert not is_farewell(text)


@pytest.mark.parametrize("text", ["Stopp.", "Halt, stopp bitte!", "Ruhe jetzt", "Pebbo, schlafen"])
def test_recognises_short_sleep_commands(text: str) -> None:
    assert is_sleep_command(text)


@pytest.mark.parametrize(
    "text", ["Nein, warte", "Erzähl mir mehr über das Stopp-Schild und seine Farbe", "Danke"]
)
def test_ignores_other_sentences_as_sleep_commands(text: str) -> None:
    assert not is_sleep_command(text)


def test_ignore_tag_is_recognised() -> None:
    assert split_emotion("[ignore]") == ("ignore", "")


def test_streaming_speedup_raises_pitch_without_clicks() -> None:
    samples = (np.sin(np.arange(24_000) / 24_000 * 2 * np.pi * 200) * 10_000).astype(np.int16)
    speedup = StreamingSpeedup(1.1)
    output = np.concatenate([speedup.process(chunk) for chunk in np.array_split(samples, 37)])

    assert abs(len(samples) / len(output) - 1.1) < 0.01
    assert np.abs(np.diff(output.astype(int))).max() < 1.2 * np.abs(np.diff(samples.astype(int))).max()


def test_removes_emotion_tags_in_the_middle_of_a_reply() -> None:
    assert (
        clean_for_speech("Und abends lache ich. [neutral] Mir geht's gut!")
        == "Und abends lache ich. Mir geht's gut!"
    )


def test_a_greeting_run_together_with_the_name_wakes_pebbo() -> None:
    assert addresses_pebbo("Eipepo, merk dir bitte, dass ich Tee mag.")
    assert addresses_pebbo("Heipebbo")
    assert addresses_pebbo("Pei Pei Bo Bitte, dass ich meinen Kaffee mit Milch trinke.")
    assert addresses_pebbo("Hey Pe Bo")
    assert addresses_pebbo("Hey people")  # how Whisper hears it through a body's Opus audio
    assert not addresses_pebbo("Die Bo ist da")
    assert not addresses_pebbo("Eis essen wir morgen")
    assert not addresses_pebbo("Heimat ist schön")


def test_stage_note_filter_cleans_the_streamed_answer_but_not_system_sentences() -> None:
    answer = ["Mach ich! ", "(Nach der", " Antwort: *Erinnerung", ' aktiviert: "Sara."', ")*"]
    frames = [
        LLMFullResponseStartFrame(),
        *[LLMTextFrame(piece) for piece in answer],
        LLMFullResponseEndFrame(),
        TTSSpeakFrame("Ich erinnere dich um 14:02: Tee."),
    ]

    down, _up = asyncio.run(run_test(StageNoteFilter(), frames_to_send=frames))

    texts = [frame.text for frame in down if isinstance(frame, (LLMTextFrame, TTSSpeakFrame))]
    assert texts == ["Mach ich! ", "Ich erinnere dich um 14:02: Tee."]


@pytest.mark.parametrize("text", ["Hey Pebbo.", "Pebbo!", "Hallo Pebbo …", "Hey, Pei Bo?", "Eipepo"])
def test_a_call_and_nothing_else(text: str) -> None:
    assert only_a_call(text)


@pytest.mark.parametrize(
    "text",
    ["", "Okay", "Pebbo, ja", "Pebbo 2", "Pebbo ²", "Pebbo, да", "Pebbo はい", "Pebbo, نعم", "Hey Pebbo, œ"],
)
def test_a_call_with_anything_else_is_no_call(text: str) -> None:
    assert not only_a_call(text)
