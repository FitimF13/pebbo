"""Whether a question may leave the home: easy (local), hard, or private.

Nothing private ever goes to a provider. Of the rest, a question goes if the person asks for it in the
same sentence (:func:`asked_outside`), and a "hard" one also by itself if they allowed that. The rules
are plain word lists and patterns, so they can be read and tested, and no model decides about it. They
are meant to keep too much at home rather than too little, and still cannot recognise everything
private. What they cannot know is listed in ``docs/providers.md``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from pebbo.routines.wording import names_a_date
from pebbo.store import SIMILAR_NAME
from pebbo.voice.wake import GREETINGS, is_name, only_a_call

Kind = Literal["local", "hard", "private"]
# Why a question gets its kind. The control centre has a text for each.
Reason = Literal[
    "general",
    "everyday",
    "vague",  # Nothing that could be answered without the conversation.
    "length",
    "contact",
    "command",
    "personal",
    "topic",
    "name",
    "stored",
    "devices",  # It is not known right now which devices there are at home.
    "more",  # More than one sentence, and the person asked for one.
    "form",  # Only in a preview: with the request in front this would not be one.
]

# A longer text is rarely one question. It may be a letter someone pasted.
MAX_QUESTION = 500
_MIN_WORDS = 4


@dataclass(frozen=True)
class Judgement:
    kind: Kind
    reason: Reason


def fold(text: str) -> str:
    """Small letters without accents, so "Zoé", "ZOE" and "Zoe" or "Müller" and "Mueller" are the same."""
    text = text.casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _words(folded: str) -> list[str]:
    return re.findall(r"[^\W_]+", folded)


def _list(text: str) -> tuple[str, ...]:
    return tuple(fold(text).split())


def _set(text: str) -> frozenset[str]:
    return frozenset(_list(text))


# Words that say nothing about anyone. They may be in a question and in a stored entry alike.
_COMMON = _set(
    """
    aber alle allem allen aller alles als also am an ander andere anderen anderer anders auch auf aus
    bei beim beide bevor bin bis bist bitte da dann darum das dass dem den denn der des die dies diese
    diesem diesen dieser dieses doch dort du durch ein eine einem einen einer eines einfach einige er
    erst es etwa etwas fast fuer ganz geben gegen gehen geht genau genug gern gerne gibt gilt gross
    grosse grossen gut gute guten haben hat hatte haette hier hinter immer in ins ist ja jede jedem
    jeden jeder jedes jetzt kann kannst kein keine keinen keiner klein kleine koennen koennte koenntest
    kommen kommt kurz lang lange lassen laesst macht machen mag manche manchmal mehr mehrere meist
    meistens mit moechte muss muessen nach nacheinander neben nein nicht nichts nie noch nun nur ob oben
    oder oft ohne ploetzlich schon sehr sein seit selbst sich sind so sogar soll sollte sonst soviel
    statt trotz ueber ueberhaupt um und unter viel viele vielen vom von vor waere waren warum was weder
    weil welche welchem welchen welcher welches wenig weniger wenn wer werden weshalb wie wieder wieso
    wieviel wird wo wobei wodurch wohin worden wozu wurde wurden wuerde zu zum zur zwischen zwei drei
    vier funktioniert funktionieren entsteht entstehen erklaer erklaere erklaeren berechne beweise
    beschreib beschreibe vergleich vergleiche vergleichen unterschied unterschiede bedeutet passiert
    a about after all also an and any are as at be because been before between both but by can could did
    do does each explain for from get gets had has have how if in into is it its just like many may mean
    means more most much no not of off on one only or other out over should so some such than that the
    then there these this those to too two under up very was were what when where which while who why
    will with would you calculate prove describe compare difference happen happens work works
    """
)

# Whoever says one of these speaks about themselves, about someone they know or about what was said
# before. The provider gets no conversation, so such a question would make no sense there anyway.
_PERSONAL = _set(
    """
    ich mich mir wir uns er sie ihn ihm ihnen ihr ihre ihrem ihren ihrer ihres seine seinem seinen seiner
    seines jemand jemandem jemanden davon damit darueber dabei daran darauf dafuer dagegen vorhin eben gerade
    vorher nochmal nochmals gestern heute morgen
    i me my mine myself we us our ours he she him her his hers they them their theirs someone somebody
    yesterday today tomorrow tonight earlier again
    """
)
_PERSONAL_STEMS = tuple(fold("mein unser dein euer eure").split())

# Words about health, money, the law, love, work, access, family and the home, which are nobody else's
# business even in a general question. Folded like the question: "ä" is "ae", "ß" is "ss".
#
# Parts that are found anywhere in a word, so "Brustkrebs", "Schwiegermutter" and "grandparents" too.
_ANYWHERE = re.compile(
    "|".join(
        _list(
            """
            krank krebs cancer tumor therap schmerz schwanger pregnan medikament medizin medicin medicat
            operation operier diagnos symptom depress diabet allerg asthma rheuma arthr epilep demenz
            dementia alzheimer parkinson autis adhs adhd migraen migraine infekt infect (?<!sch)impf
            vaccin abtreib abort miscarr fehlgeburt schlaganfall infarkt heartattack burnout psych
            suizid suicid selbstmord alkohol alcohol droge addict suechtig insomnia schlaflos
            schlafstoer blutdruck bloodpressure verhuet contracept menstru wechseljahr menopaus
            unfruchtbar infertil geburt birth arzt aerzt spital hospital klinik clinic surger surgeon
            gesundheit verletz fieber headache kopfweh bauchweh brust durchfall erbrech behinder disabil
            disease illness hormon panikattack stress geld money miete kredit credit schulden darlehen
            hypothek mortgage konto passwor kennwort versicher insur gehaelter lohn(?!t|en) salar steuer
            finanz invoice zahlung inkasso mahnung betreibung bankrott bankrupt insolven konkurs pfaend
            erbschaft inherit testament sozialhilfe arbeitslos unemploy betrug vermoeg ehescheidung
            divorc affaere affair sexu schwul lesb erotik porn orgas untreu fremdgeh heirat hochzeit
            wedding verlobt beziehung partner liebeskummer anwalt anwaelt lawyer attorney polizei police
            straf gericht anzeige kuendig vertrag geheim verstorben gestorben beerdig funeral todesfall
            mutter mother vater father eltern grandparent stepparent bruder brueder brother schwester
            sister tochter toechter daughter soehne stepson grandson geschwister sibling cousin schwager
            schwaeger onkel ehemann ehefrau husband housewife exmann exfrau familie family verwandt
            freund(?!lich) friend nachbar neighbo baby(?!lon) saeugling grosskind enkelkind schulkind
            kleinkind pflegekind stiefkind einzelkind grandchild stepchild mitbewohn roommate flatmate
            arbeitgeb arbeitnehm arbeitszeugnis arbeitsplatz arbeitsvertr arbeitskolleg arbeitszeit
            arbeitsunf mitarbeit kolleg colleague coworker employ abmahn entlass vorgesetz mobbing
            bewerbung lehrstelle befoerderung lohnerhoehung landlord tenant evict lampe heizung
            heizkoerper thermost heating rollad rolllad rollo storen jalousi vorhang vorhaeng curtain
            schalter steckdose geraet appliance sensor kamera camera alarm klingel doorbell fernseh
            television lautsprecher staubsaug vacuumcleaner saugrobot waschmaschin geschirrspuel
            dishwasher kuehlschrank fridge backofen ventilator klimaanlage kaffeemaschin haustuer
            schluessel wasserhahn waschbecken toilette zimmer kueche kitchen buero bedroom bathroom
            livingroom basement garage balkon balcony terrasse wohnung apartment haushalt household
            hausordnung hauswart zuhause fenster kalender calendar einkaufsliste shoppinglist adress
            telefonnummer handynummer kundennummer
            """
        )
    )
)
# The beginnings of words. Inside a word they would also find "Unterscheidung", "transparent" or "Konstante".
_STARTS = _list(
    """
    aids hiv sucht pille tablette angst anxiety panik diaet pflege wunde sick doctor drug fever penis
    vagina gehalt schuld wage debt loan bank budget rente rentner pension rechnung aktie zins iban
    pincode erbe scheidung sex gay lesbian justiz court lawsuit tante aunt neffe nephew niece enkel
    grandma grandpa parent child kinder jugendlich teenager spouse fiance witwe widow sohn trennung chef
    boss manager supervisor praktikum compan resign layoff customer workplace umzug einbrech einbruch
    burglar mieter hausarbeit keller treppenhaus dachboden estrich timer wecker erinner termin remind
    appointment shopping blinds router wlan wifi passport reisepass ausweis identitaetskarte secret
    """
)
# Whole words. Longer ones only begin the same way: "Papagei", "painting", "taxi", "Firmament".
_EXACT = _set(
    """
    kind kindes kid kids son sons uncle uncles wife wives nichte nichten ehe mama papa mami papi mom mum
    dad oma omas opa opas pain pains painful weh ache stroke pill pills grippe flu covid corona nurse
    pin pins tan code codes login account accounts tax taxes rent rents rental bill bills job jobs
    career fired wg firma firmen kunde kunden lehrer lehrerin teacher licht lichter lichts light lights
    lamp lamps leuchte tv pc radio radios handy laptop tablet smartphone switch lock locks key keys tuer
    tueren door doors window windows schloss schloesser herd oven stove haus hause house home daheim
    flur korridor hallway room rooms garten garden
    """
)
# Compounds that end in one of these: "Magersucht", "Kellertür", "Zahnweh", "Nachtlicht", "Patenkind".
_ENDS = re.compile(
    r"\w(?:kinde?s?|kindern?|tuere?n?|(?<!sonnen)(?<!tages)(?<!mond)(?<!nord)(?<!polar)licht(?:er)?|weh|leuchte"
    r"|(?<!ver)(?<!be)(?<!ge)(?<!unter)(?<!durch)sucht|(?<!be)rechnung|sohn|(?<!kons)(?<!dis)(?<!ins)tante)"
)
# "Was für ein ..." asks about a sort in English: "what kind of cloud".
_KIND_OF = re.compile(r"\bkinds?\s+of\b")
# "im Bad", but not "bad for the climate".
_BATH = re.compile(r"\b(?:im|ins|das|dem|vom|zum|unser|mein)\s+bad\b")


def _touches_a_topic(folded: str) -> bool:
    if _BATH.search(folded):
        return True
    return any(
        word in _EXACT or word.startswith(_STARTS) or _ANYWHERE.search(word) or _ENDS.fullmatch(word)
        for word in _words(_KIND_OF.sub(" ", folded))
    )


# Something Pebbo should do, also in the middle of a question. Then nothing of the sentence leaves.
_COMMAND = re.compile(
    r"\b(?:schalte?|mach|oeffne|schliesse|merk|merke|vergiss|loesche?|dimme?|verriegle|entriegle|stoppe?"
    r"|turn\s+(?:(?:it|them|the|that|this|everything)\s+)?(?:\w+\s+)?(?:on|off|up|down))\b"
    # These have another meaning as well, so only where a request begins.
    r"|(?:^|[.!?,;:]\s*|\b(?:bitte|dann|und|please|then|and)\s+)"
    r"(?:stelle?|starte?|spiele?|drehe?|oeffnen|frag|sperre?|schick|schicke|ruf|rufe|schreib|schreibe|nimm"
    r"|trag|notiere?|turn|switch|set|open|close|lock|unlock|play|stop|start|put|remember|remind|forget|delete"
    r"|add|call|send|ask|dim)\b"
)

# A form of address, or two words in a row that are written like a name: "Peter Meier", "Frau Beispiel".
# Names of places and famous people look the same and stay at home as well.
_CAPITALS = re.compile(r"(?<![\w'’-])(?=([^\W\d_a-zäöü][\w'’-]*)\s+([^\W\d_a-zäöü][\w'’-]*))")
_ADDRESSED = re.compile(r"\b(?:Herrn?|Frau|Dr|Prof|Mr|Mrs|Ms|Miss)\b\.?\s+[^\W\d_a-zäöü]")


def _looks_like_a_name(text: str) -> bool:
    if _ADDRESSED.search(text):
        return True
    return any(not _COMMON & {fold(first), fold(second)} for first, second in _CAPITALS.findall(text))


# What makes a question a hard one: it asks for a reason, an explanation or a comparison.
_HARD = re.compile(
    fold(
        r"\b(?:warum|wieso|weshalb|erkläre?n?|vergleiche?|unterschiede?|ursachen?|vorteile|nachteile|berechne"
        r"|beweise|wie\s+funktionier\w*|wie\s+entsteh\w*|wie\s+kommt\s+es|was\s+bedeutet|was\s+passiert"
        r"|was\s+wäre|was\s+würde"
        r"|why|explain|compare|differences?|causes?|advantages|disadvantages|calculate|prove"
        r"|how\s+(?:do|does|did|is|are|can)|what\s+(?:does|do)\b.*\bmean|what\s+(?:happens|would\s+happen))\b"
    )
)

# "Kannst du mir erklären" is about the explanation, not about the person.
_POLITE = re.compile(
    r"\b(?:(?P<ask>erklaere?|sage?|verrate?|kannst\s+du|koenntest\s+du|wuerdest\s+du|tell|give|explain\s+to|can\s+you"
    r"\s+tell|could\s+you\s+tell|can\s+you\s+explain\s+to|could\s+you\s+explain\s+to)\s+(?:bitte\s+)?"
    r"(?:mir|uns|me|us)\b|ich\s+(?:moechte|wuerde\s+gerne?)\s+wissen\b|i\s+(?:would\s+like|want)\s+to\s+know\b)"
)

_STREET = r"(?:strasse|str|gasse|weg|platz|allee|ring|street|road|avenue|lane|drive)"
_CONTACT = (
    re.compile(r"\S@\S"),
    re.compile(r"://|\bwww\.|\b[\w-]+\.(?:ch|de|at|li|com|net|org|io|info|eu|local|lan)\b"),
    re.compile(rf"\w*{_STREET}\b\.?\s*(?:nummer\s+)?\d"),
    re.compile(rf"\b\d+[a-z]?\s+(?:\w+\s+)?{_STREET}\b"),
    re.compile(r"\w{3,}(?:strasse|gasse)\b"),
    # A code, a phone number, a date of birth, a year as well: four digits, however they are grouped.
    re.compile(r"\d(?:[\s./()+-]*\d){3,}"),
    re.compile(r"\d[,'’‘ʼ′`]\d{3}"),  # "12'500" and "12,500", but not "3,25".
)
_NUMBER_WORDS = _set(
    """
    null eins ein zwei zwo drei vier fuenf sechs sieben acht neun zehn elf zwoelf
    zero oh one two three four five six seven eight nine ten eleven twelve double
    """
)


def _dictates_a_number(words: list[str]) -> bool:
    """Four number words in a row, as someone says a phone number."""
    row = 0
    for word in words:
        row = row + 1 if word in _NUMBER_WORDS or word.isdigit() else 0
        if row == 4:
            return True
    return False


def _visible(text: str) -> str:
    """The text on one line without hidden characters, which could split a name for the rules below."""
    shown = (c for c in unicodedata.normalize("NFC", text) if c.isspace() or c.isprintable())
    return " ".join("".join(shown).split())


# Where a sentence can end. In doubt it does: also before a small letter and without a space after it.
_STOP = re.compile(r"[.!?…;。！？]+[\"'’»«“”)\]]*")
# What only looks like the end of one: "z. B.", "Dr.", "3.5" and "im 5. Jahrhundert".
_NO_STOP = re.compile(
    r"(?<![\w.])(?:(?:z\.\s?b|d\.\s?h|e\.\s?g|i\.\s?e|dr|prof|nr|bzw|ca|vgl|vs)\."
    r"|\d{1,2}\.\s+(?:jahrhundert|jahrtausend|weltkrieg))"
    r"|(?<=\d)\.(?=\d)",
    re.IGNORECASE,
)
_THANKS = _set(
    """
    danke dank dankeschoen vielen besten herzlichen schoen sehr vielmals merci bitte dir
    thanks thank you very much please
    """
)


def _sentences(text: str) -> list[str]:
    """The sentences of a text without hidden characters. A new line begins a new one."""
    found: list[str] = []
    for line in map(_visible, text.splitlines()):
        inside = [match.span() for match in _NO_STOP.finditer(line)]
        start = 0
        for stop in _STOP.finditer(line):
            # "Was heisst z. B.?" is over: only the full stop belongs to the short form.
            if not any(first <= stop.start() and stop.end() <= last for first, last in inside):
                found.append(line[start : stop.end()])
                start = stop.end()
        found.append(line[start:])
    return [sentence.strip() for sentence in found if re.search(r"\w", sentence)]


def _asks_nothing(sentence: str) -> bool:
    """Whether it is only "Danke", "Bitte" or "Hey Pebbo"."""
    if only_a_call(sentence):
        return True
    return all(word in _THANKS or is_name(word) for word in _words(fold(sentence)))


def _more_than_one(text: str) -> bool:
    """Whether a text says more than one thing. "Frag draussen." before the question counts for nothing."""
    rest = [sentence for sentence in _sentences(text) if not _asks_nothing(sentence)]
    return sum(bool(_words(_ASKED.sub("", fold(sentence)))) for sentence in rest) > 1


def wording(text: str) -> str:
    """The question as it would be sent: on one line, without hidden characters, "Hey Pebbo" and "Danke"."""
    sentences = _sentences(text) or [_visible(text)]
    while len(sentences) > 1 and _asks_nothing(sentences[-1]):
        sentences.pop()
    while len(sentences) > 1 and _asks_nothing(sentences[0]):
        sentences.pop(0)
    words = " ".join(sentences).split()
    for length in (3, 2, 1):
        start = words[:length]
        call = [word for word in start if fold(word).strip(".,!?") not in ("ok", "okay")]
        if len(words) > length and call and only_a_call(" ".join(call)):
            words = words[length:]
            break
    if len(words) > 1 and words[-2].endswith(",") and is_name(words[-1].strip(".,!?")):
        end = "?" if words[-1].endswith("?") else ""
        words = [*words[:-2], words[-2].rstrip(",") + end]
    question = " ".join(words)
    return question[:1].upper() + question[1:]


# The words with which a person asks for a provider, see ``docs/providers.md``. Only at the beginning, so
# nobody says them in passing, and only before a question. They are not sent.
_ASKED = re.compile(
    r"(?:bitte\s+)?(?:frage?\s+(?:(?:bitte|doch|mal)\s+){0,2}draussen(?:\s+nach)?"
    r"|(?:kannst|koenntest)\s+du\s+(?:(?:bitte|mal)\s+){0,2}draussen\s+(?:nach)?fragen)\b[\s,:.!-]*"
    r"|(?:please\s+)?(?:ask|(?:can|could)\s+you\s+(?:please\s+)?ask)\s+outside\b[\s,:.!-]*"
)
_QUESTION = re.compile(
    r"(?:warum|wieso|weshalb|was|wer|wem|wen|wessen|wie|wieviele?|wann|wo|woher|wohin|wodurch|womit|woraus|worin"
    r"|wozu|welche[mnrs]?|ob|why|how|what|who|whose|when|where|which|whether|if)\b"
)
_TELL_ME = re.compile(r"(?:erklaere?|vergleiche?|berechne|explain|compare|calculate)\b")


def asked_outside(text: str) -> str | None:
    """The question of a sentence that asks for a provider, or None if it does not.

    "Frag draussen, warum der Himmel blau ist" gives "Warum der Himmel blau ist?".
    """
    words = wording(text).split()
    folded = [fold(word) for word in words]
    # Folding can change the length, so the words are counted instead of the letters.
    asked = _ASKED.match(" ".join(folded))
    if asked is None:
        return None
    rest = words[len(asked[0].split()) :]
    start = " ".join(folded[len(words) - len(rest) :])
    is_question = _QUESTION.match(start) is not None
    if not rest or not (is_question or _TELL_ME.match(start)):
        return None
    question = " ".join(rest)
    if is_question:
        question = question.rstrip(" .!") + ("" if question.rstrip().endswith("?") else "?")
    return question[:1].upper() + question[1:]


def _names_someone(words: list[str], names: Iterable[str]) -> bool:
    for name in names:
        for part in _words(fold(name)):
            for word in words:
                if word == part:
                    return True
                if len(part) >= 3 and word.startswith(part) and len(word) - len(part) <= 2:
                    return True  # "Toms", "Saras"
                misheard = min(len(word), len(part)) >= 4 and word not in _COMMON
                if misheard and SequenceMatcher(None, word, part).ratio() >= SIMILAR_NAME:
                    return True
    return False


def telling_words(words: Iterable[str]) -> set[str]:
    """The words that can tell what an entry is about."""
    return {
        word
        for word in words
        if word not in _COMMON
        and word not in GREETINGS
        and (len(word) >= 3 or (word.isdigit() and len(word) > 1))
    }


def _is_stored(words: list[str], entries: Iterable[str]) -> bool:
    asked = telling_words(words)
    stored = {word for entry in entries for word in telling_words(_words(fold(entry)))}
    if asked & stored:
        return True
    # "Honig" and "Honigs", "Velo" and "Velotour".
    return any(
        a.startswith(b) or b.startswith(a) for a in asked if len(a) >= 4 for b in stored if len(b) >= 4
    )


def judge(text: str, names: Iterable[str], entries: Iterable[str]) -> Judgement:
    """Decide about one question of a recognised person, with or without the request to send it.

    Whoever asks for a provider asks for one sentence. With another one everything stays, whether it was
    said or pasted. Only thanks and "Hey Pebbo" may stand beside it.

    ``names`` are the people Pebbo knows by name. ``entries`` is everything Pebbo keeps about anyone and
    anything at home: facts, summaries, reminders, appointments, routines and the names of devices.
    """
    more = _more_than_one(text)
    text = asked_outside(text) or _visible(text)
    folded = fold(text)
    words = _words(folded)
    if len(text) > MAX_QUESTION:
        return Judgement("private", "length")
    if any(pattern.search(folded) for pattern in _CONTACT) or _dictates_a_number(words) or names_a_date(text):
        return Judgement("private", "contact")
    impersonal = _words(_POLITE.sub(lambda match: match["ask"] or "", folded))
    if any(word in _PERSONAL or word.startswith(_PERSONAL_STEMS) for word in impersonal):
        return Judgement("private", "personal")
    if _COMMAND.search(folded):
        return Judgement("private", "command")
    if _touches_a_topic(folded):
        return Judgement("private", "topic")
    if _names_someone(words, names):
        return Judgement("private", "name")
    if _is_stored(words, entries):
        return Judgement("private", "stored")
    question = wording(text)
    if _looks_like_a_name(question):
        return Judgement("private", "name")
    if more:
        return Judgement("private", "more")
    asked = _words(fold(question))
    if not telling_words(asked):
        return Judgement("local", "vague")
    if len(asked) < _MIN_WORDS or not _HARD.search(folded):
        return Judgement("local", "everyday")
    return Judgement("hard", "general")
