# Forgetting and quotes

Pebbo keeps two kinds of memory about a person. A **fact** ("Mag Kaffee") is stored because they said so. A **quote** is a sentence of theirs from an earlier conversation, which the language model gets as context. Forgetting treats them differently, because the risks differ: a deleted fact is gone, while a quote that is no longer used stays visible in the control centre and only costs context. This page describes both rules (decision 111).

Pebbo has no command words. The action agent reads the conversation and may pick the `forget` tool with a fact, but it can be wrong about both. So the sentence itself is checked as well, in `pebbo.voice.forgetting`. The check never starts an action. It can only stop one.

## When a fact is deleted

A fact is deleted only if the sentence gives a reason to, and that reason fits this fact. The choice of the action agent is never a reason. There are two:

1. **The sentence asks to forget.** It then has to lead to the fact in one of these ways:

   | The sentence | What can be deleted |
   | --- | --- |
   | names the subject: "Vergiss das mit dem Kaffee", "Forget my alarm code", "Das mit dem Kaffee soll weg", "What I said about the coffee is not true" | a fact that has a word of what the topic is about, and only the one that fits best |
   | says the fact itself: "Ich mag Kaffee. Vergiss das." | that fact |
   | only says "das": "Vergiss das", "Forget what I said" | the last fact the person gave before it, if that is certain |
   | "Vergiss alles über mich" | the fact the agent names, one at a time |

2. **The sentence says that the fact has stopped being true for good.** "Ich trinke keinen Kaffee mehr" corrects "Trinkt Kaffee mit Zucker". It needs "mehr", "anymore" or "no longer" with a negation, the verb of the fact and, unless the fact is only a verb ("Raucht"), what it is about. After "is", "has" or "can" that is everything that carries meaning: "I'm not working anymore" does not correct "Is working on a novel". It must not contain a word that the fact does not have, and it must be the only thing said besides a recognised request.

Everything else keeps the fact:

| The sentence | Why |
| --- | --- |
| "Sag die Erinnerung an den Zahnarzt ab", "Ich brauche die Erinnerung nicht mehr", "Licht aus" | Asks for something else |
| "Lösch die Erinnerung, ich muss nicht mehr zum Zahnarzt", "Mach das Licht aus, ich muss mit dem Hund raus" | Only a reason for that |
| "Ich spiele heute kein Tennis", "Ich spiele nicht mehr" | "heute" is not in "Spielt Tennis", and the verb alone does not say what |
| "Ja", "Danke", "Ja, lösch sie" | Says nothing about a fact |
| "Tom will forget it", "Meine Eltern vergessen immer alles", "Vergiss es, ich mach das selbst", "Vergiss nicht, dass ..." | Nobody asks Pebbo to forget. This costs no quotes either |
| "Vergiss mein Lieblingsgetränk" with "Mag Kaffee" stored | No word in common, only the agent says that this fact is meant |

Words are compared without their endings. In English that can put a person and a thing together: "footballers" and "football" count as the same word, so "Forget about the footballers" can delete "Plays football".

### A whole statement

If the sentence says a whole statement ("Vergiss, dass ich in Bern wohne"), a fact is only deleted if all three of these hold, whatever fact the action agent names (decision 167):

1. **Every word of the statement is in the fact.** Only articles, "ich", "wir" and "mein" for the speaker, "dass" and fillers such as "bitte" do not count. Small words do: "vor" and "nach", "viel" and "wenig", "heute", "gern". Verbs may have another ending or vowel in the present tense ("esse" and "Isst"), other words only an "-n" or "-s" more ("Hunden" and "Hunde").
2. **The fact is about the same person and begins with the same verb.** After "ich" or "wir" that is the verb of the statement, otherwise the first person or thing it names. "Hat" and "ist" say little, so the next word that carries meaning has to match as well. "Geburtstag ist am 12. Mai" also fits "dass ich am 12. Mai Geburtstag habe".
3. **What only the fact says is no more than a detail**, such as "mit Zucker". It must not be another thing in a list, another number than "ein", a "nicht" or an "ohne" for a "mit".

| The sentence | Stays |
| --- | --- |
| "Vergiss, dass ich in Bern wohne" | "Wohnt in Basel", "Bruder wohnt in Bern" |
| "Vergiss, dass ich die Tabletten vor dem Essen nehme" | "Nimmt die Tabletten nach dem Essen" |
| "Vergiss, dass ich einen Hund habe" | "Hat Angst vor Hunden", "Hat einen Hund und eine Katze" |
| "Vergiss, dass Simon Tee trinkt" | "Simone trinkt Tee" |
| "Vergiss, dass ich gestern in Bern war" | "Wohnt in Bern" |
| "Vergiss, dass ich Kaffee mit Zucker trinke" | "Trinkt Kaffee ohne Zucker" |
| "Forget that I like dogs" | "Does not like dogs" |
| "Forget Tom lives in Bern with Anna" | "Tom lives in Bern" |

"Vergiss, dass ich Kaffee trinke" does delete "Trinkt Kaffee mit Zucker".

The same rule holds for what is said next to "Vergiss das", if it shares a word with the fact: "Ich habe Angst vor Hunden. Vergiss das." does not delete "Hat einen Hund", even if that was stored last. It also holds for what comes right after "forget", unless that is only a noun ("Forget my dog").

A list of the speaker's own says several statements: "Vergiss, dass ich Hunde und Katzen mag" can delete "Mag Hunde". "Vergiss, dass ich Angst vor Hunden und Katzen habe" is not about "Hat eine Katze".

### A topic

"Vergiss das mit dem Kaffee" and "Vergiss, was ich über Zucker gesagt habe" only name a topic and delete a fact about it, whatever it says.

- What a topic is about comes before the next preposition, article or possessive. A word of that has to be in the fact: "Vergiss meine Angst vor Hunden" is not about "Hat einen Hund", and "Vergiss den Geburtstag meiner Schwester" not about "Schwester heisst Mia".
- Whole words are compared. "Fussball" names "Fussballtraining", but "Müll" does not name "Müller". Without an article or a possessive it may be a name, and then only the same word counts: "Vergiss das mit Simon" is not about "Simone".
- If the fact lists several things, all of them have to be named, unless it says what something is ("Adresse ist Seeweg 1, 3000 Bern").

### What Pebbo answers

If the statement was corrected earlier in the conversation, Pebbo says that it has already replaced it. Otherwise it says that it has not stored it like that. If only the words differ, they may still mean the same, so it also suggests asking what it knows. The same goes for a topic that only resembles a fact. If an earlier sentence that may say it is still being stored, or could not be stored, it deletes nothing and asks. The quotes are withdrawn in all of these cases.

A fact also stays if Pebbo is asked to remember it in the same sentence, unless the `forget` tool is given its very text ([corrections](voices.md)), and if it shares a word only with another request in the sentence, with the reason for it or with what is to be kept ("..., aber nicht meine Adresse").

In doubt Pebbo deletes nothing, says so and asks to hear in a sentence of its own what to forget, or suggests asking first what it knows if an earlier sentence may be meant ([below](#what-das-means)). Every fact can also be deleted in the control centre.

## When quotes are no longer used

All quotes of a person up to then are withdrawn when

- the sentence asks to forget something, also if no fact is deleted because it is not clear which one is meant,
- it asks to keep something secret or is about who may know it: "Behalt das für dich", "Das geht niemanden etwas an", "Das soll unter uns bleiben", "Halt meine Adresse geheim", "Tom darf nichts davon wissen", "Die Nachbarn müssen das nicht wissen". That deletes no fact, and it is never a request to keep a fact either. In doubt it counts as a secret, because that only costs quotes: "unter uns", "geheim", "Geheimnis", "privat", "secret", "private" and "between us" protect whatever else the sentence says, as in "Meine Adresse ist ein Geheimnis vor Tom" or "Behandle das als Privatsache". Only a few clear descriptions do not: who lives below the speaker ("Unter uns wohnt eine Familie", "Die Nachbarn unter uns sind laut"), a thing that is called private or secret ("Meine private Nummer ist neu", "Play the song Secret Garden"), what someone does privately ("Tom und Anna treffen sich privat") and a question whether something is ("Ist das geheim?"). Other descriptions cost quotes without need, such as "Der Hund unter uns bellt", "Tom ist heute privat bei uns" or "Das ist kein Geheimnis". "Tom weiss nicht, wo der Schlüssel ist" only tells something and costs nothing,
- a fact is deleted, by voice or in the control centre.

The sentence decides this in the same way whether the action agent picks the `forget` tool, another one or none. An ordinary request keeps them, also if the agent picks `forget` for it. "Streich die Adresse" counts as one, because it sounds like "Streich die Milch". So do "Strike that", "Scrap that" and "Streich das Letzte", which often only take back a request. "Streich meine Adresse", "Lösch die Adresse" and "Streich das Gespräch" ask to forget. When a fact is corrected, only the quotes that repeat the old version are withdrawn. Withdrawn quotes stay visible and marked. Requests to forget count for the person Pebbo assumes is speaking, also when the voice is short or unclear, because they only reduce what Pebbo uses. Words left over from the conversation before are the exception: they withdraw nothing, whoever speaks now ([whose words count](voices.md)). A guest withdraws nothing, and an unclear or mixed turn is never quoted. A decision that is only in after the conversation ended leaves the quotes of later conversations alone.

## What "das" means

Deciding takes a moment, and a later decision may be in before an earlier one. So every tool goes by the sentence and the turn it was chosen for, kept in `ToolContext`. `pebbo.voice.sentences` keeps the last 50 sentences of a conversation in the order they were said, each with the facts stored because of it. "Vergiss das" means the last fact before that sentence. It is not certain, and Pebbo asks, if

- an earlier sentence of the person is still being decided, or failed and nothing was stored since. A sentence that asked to remember or forget something, but was not acted on because a word before it was missing (decision 100), counts as failed,
- someone else spoke in between,
- or the open sentence belongs to the conversation before.

If the sentence names a fact, a sentence of the person that failed does not stand in the way: "Vergiss das mit dem Kaffee" works, also right after Pebbo could not store something else about coffee. Pebbo deletes nothing and asks if a word of the request fits what was lost better than the stored fact. That is so for "Vergiss das mit dem Kaffee mit Milch", and for "Vergiss das mit dem Fussballtraining" when only "Spielt Fussball" is stored, which shares no more than a part of that word. It also asks if both only have a word like it ("Fussballtrainer" was lost), and if the request and the failed sentence say "nicht" or "kein" and the fact does not: "Vergiss, dass ich keinen Kaffee trinke" is not about "Trinkt Kaffee". This protection ends as soon as Pebbo has stored something else for the person: from then on the request goes by the stored facts alone. What a failed sentence itself asked to forget was not lost, so it can simply be asked again. One limit: after a correction that failed ("Ich trinke keinen Kaffee mehr"), "Vergiss, dass ich Kaffee trinke" does not delete "Mag Kaffee", because "trinke" is only in the correction. "Vergiss das mit dem Kaffee" does. Because saying the same again would not help, Pebbo then suggests asking what it knows and naming the fact in those words. It does not say which fact it found. A sentence that is still being decided can still store what is meant, so then Pebbo asks if the words fit that one too.

If the conversation ends before Pebbo has decided about "Vergiss das", the fact stays, even if it was stored long before. After the end it is no longer certain what "das" means. Nobody is told, because Pebbo says nothing about an earlier conversation in the next one. The person's quotes from before the end are withdrawn all the same. A request that names the fact is still carried out after the end, also without a word about it. Whether a fact is gone is shown in the control centre.

Removing a person or deleting their voice also ends what "das" refers to. Their sentences then count as someone else's, also for the same person once their voice is known again. A fact they name can still be forgotten.

Pebbo never waits for another decision.

## Limits

- The check knows common German and English wordings, not every one. An unknown wording keeps the fact, and also the quotes, so Pebbo's answer matters: it names a fact it deleted.
- Speech recognition often leaves out punctuation, so requests and reasons are told apart without it as far as possible. Where that fails, the fact stays, and sometimes the quotes too: "my knee hurts forget that" sounds like "my kids forget that", and "Meine Adresse vergessen" without "bitte" like "Meine Eltern vergessen".
- Words are compared, not meanings. A request in English does not find a fact stored in German, unless it is the last one and the sentence only says "that".
- Because meanings are not known, a whole statement in other words than the stored ones deletes nothing, and neither does one with a word more, a misheard word, another number of things or another tense: "Vergiss, dass ich gern Tennis spiele" with "Mag Tennis", "Vergiss, dass ich Hunde habe" with "Hat einen Hund", "Vergiss, dass ich in Bern gewohnt habe" with "Wohnt in Bern", "Vergiss, dass ich um 6 Uhr aufstehe" with "Steht um 6 Uhr auf". The words of the stored fact or its subject ("Vergiss das mit dem Tennis") work. Numbers are compared as they are written: "neun Uhr" and "9 Uhr" count as different.

In these cases Pebbo can still delete a fact that was not meant. Its answer names it:

- The order of the words is not compared: "Vergiss, dass ich Hunde lieber als Katzen mag" can delete "Mag Katzen lieber als Hunde".
- What only the fact says may change more than a detail: "Vergiss, dass ich einen Hund habe" can delete "Hat einen Hund verloren".
- "Jetzt", "wieder", "gleich" and a few other fillers are not noticed: "Vergiss, dass ich gleich Tennis spiele" can delete "Spielt Tennis".
- Names that differ only in an "-n" or "-s" at the end can count as the same ("Jen" and "Jens"). After an article that holds for other endings too: "Vergiss das mit dem Simon" can delete a fact about Simone.
- A topic needs only one word of the fact: "Vergiss Toms Geburtstag" can delete "Tom mag Tee".
- "Vergiss das" after a sentence that shares no word with the last fact still means that fact, if the agent picks it.

- A tool call without a sentence, such as one that runs after an approval, is not checked here.
