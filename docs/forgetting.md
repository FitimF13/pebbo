# Forgetting and quotes

Pebbo keeps two kinds of memory about a person. A **fact** ("Mag Kaffee") is stored because they said so. A **quote** is a sentence of theirs from an earlier conversation, which the language model gets as context. Forgetting treats them differently, because the risks differ: a deleted fact is gone, while a quote that is no longer used stays visible in the control centre and only costs context. This page describes both rules (decisions 111 and 167).

Pebbo has no command words. The action agent reads the conversation and may pick the `forget` tool with a fact, but it can be wrong about both. So the sentence itself is checked as well, in `pebbo.voice.forgetting`, and in `pebbo.voice.named_fact` for whether it names a fact in full. The check never starts an action. It can only stop one.

## When a fact is deleted

A deleted fact cannot be brought back, and comparing words never tells for sure what someone means. So Pebbo deletes a fact at once only if the request itself names it in full. Otherwise it names the one fact that fits best and asks: "Soll ich «Hat einen Hund und eine Katze» vergessen?" Only a yes to that question deletes it (decision 167).

**At once**, also if the action agent names another fact:

| The sentence | What goes |
| --- | --- |
| names one fact in full: "Vergiss, dass ich Kaffee trinke", "Forget that I drink coffee", "Ich trinke keinen Kaffee mehr" | the fact it names, such as "Trinkt Kaffee" |
| "Vergiss alles über mich" | the facts, one after the other |

In full means the same words in the same order, with nothing left over on either side. Only articles, "ich", "mein" and "dass" may be missing, the verb after "ich" has the ending of the fact, and in "dass ich Kaffee trinke" it comes last. After "keinen ... mehr" or "no longer" that denial is left out, and because such a sentence asks for nothing, Pebbo does ask if the action agent took it for one about another fact. A number, a small word such as "gern" or "heute", a name or a comma that differs is enough for a question. A tool call without a sentence, which no conversation makes, deletes only the fact whose very text it gives.

**Asked first** is everything else that leads to a fact: a topic ("das mit dem Hund"), a fact or a sentence that says more than the other, similar words, another order, a name with an ending, and every request that only says "das", "es", "that" or "it", also right after the fact ("Merk dir, ich mag Kaffee." – "Vergiss das.") or in the same sentence ("Ich trinke Kaffee. Vergiss das." or "Vergiss das, ich trinke Kaffee", with or without the comma, and also with "den" or "die").

**Nothing is deleted or asked**

- if the sentence gives no reason to forget anything, whatever the action agent chose: "Sag die Erinnerung an den Zahnarzt ab", "Licht aus", "Danke", "Vergiss nicht, dass ...", "Ich spiele heute kein Tennis",
- if no fact has a word of the request, or only one that is to be kept ("..., aber nicht meine Adresse") or that Pebbo is asked to remember in the same sentence ([corrections](voices.md)),
- if an earlier sentence that may be meant is still being stored or could not be stored. Pebbo says that it deleted nothing, and suggests asking what it knows or saying it in a sentence of its own,
- if the fact was already replaced earlier in the conversation. Pebbo says so.

### What a yes does

The question is kept like the one before saving or deleting a [routine](routines.md): one at a time, for this person, in this conversation, about this entry as it read when Pebbo named it, for ten minutes, and in memory only.

- A yes is read a second time, with exactly this entry. Only if that finds a clear yes, and the entry still reads the same, is it deleted. A request to keep it, a hesitation or a question leaves it in place even if the model takes the answer for a yes.
- After a no, Pebbo says "Okay, das bleibt." If the answer is unclear or could not be checked, nothing is deleted and Pebbo asks again. "Vergiss es" or "Vergiss das" on its own is no yes, because it may mean "never mind".
- "Nein, das mit der Katze" is a new request, and Pebbo asks about that fact. The one it had asked about then stays, whatever the action agent and the second reading make of the answer. If the answer shares as many words with both facts, it counts like any other answer, and only a clear yes in the second reading deletes the one Pebbo named.
- With a goodbye in the same sentence ("Vergiss, dass ich Kaffee trinke, tschüss") the request says more than the fact, and nobody is left to say yes. Pebbo does not ask then. It says that it has forgotten nothing and still needed a yes.
- A yes from another person, a guest, another phone or an uncertain voice, after a restart, after the end of the conversation or after the person's voice was deleted deletes nothing.
- While the question is open, a mere yes from the person it was put to cancels no [reminder](delivery.md#cancelling-a-pending-reminder) and no [appointment](routines.md#calendar), even if the action agent picks that. Once it has expired, and for another person or another phone, only the second reading of the sentence stands in the way.
- The other way round, a sentence that asks for something else is no yes to the question, also a short one such as "Okay, sag den Zahnarzttermin ab" or "Ja, mach das Licht aus". The appointment goes and the fact stays. "Ja, lösch die Erinnerung" could mean either, so if the action agent takes it for the answer, Pebbo asks again. "Ja, vergiss den Termin" names something else to forget, so Pebbo forgets nothing and asks for a sentence of its own.
- Once something else was said, if the question was interrupted, or in a voice conversation if it was not spoken to its end, Pebbo asks once more before a yes counts.
- A request from before the question that takes effect or fails only later does not touch it.
- Once you have said yes, what another person says before the fact is gone does not take it back, if Pebbo surely recognises them. Anything else does, and the fact stays: words of your own, a guest's, words that nobody can place or understood, and the end of the conversation.

Quotes are withdrawn with the request already, not only with the yes. Every fact can also be deleted in the control centre.

## When quotes are no longer used

All quotes of a person up to then are withdrawn when

- the sentence asks to forget something, also if no fact is deleted because it is not clear which one is meant,
- it asks to keep something secret or is about who may know it: "Behalt das für dich", "Das geht niemanden etwas an", "Das soll unter uns bleiben", "Halt meine Adresse geheim", "Tom darf nichts davon wissen", "Die Nachbarn müssen das nicht wissen". That deletes no fact, and it is never a request to keep a fact either. In doubt it counts as a secret, because that only costs quotes: "unter uns", "geheim", "Geheimnis", "privat", "secret", "private" and "between us" protect whatever else the sentence says, as in "Meine Adresse ist ein Geheimnis vor Tom" or "Behandle das als Privatsache". Only a few clear descriptions do not: who lives below the speaker ("Unter uns wohnt eine Familie", "Die Nachbarn unter uns sind laut"), a thing that is called private or secret ("Meine private Nummer ist neu", "Play the song Secret Garden"), what someone does privately ("Tom und Anna treffen sich privat") and a question whether something is ("Ist das geheim?"). Other descriptions cost quotes without need, such as "Der Hund unter uns bellt", "Tom ist heute privat bei uns" or "Das ist kein Geheimnis". "Tom weiss nicht, wo der Schlüssel ist" only tells something and costs nothing,
- a fact is deleted, by voice or in the control centre.

The sentence decides this in the same way whether the action agent picks the `forget` tool, another one or none. An ordinary request keeps them, also if the agent picks `forget` for it. "Streich die Adresse" counts as one, because it sounds like "Streich die Milch". So do "Strike that", "Scrap that" and "Streich das Letzte", which often only take back a request. "Streich meine Adresse", "Lösch die Adresse" and "Streich das Gespräch" ask to forget. When a fact is corrected, only the quotes that repeat the old version are withdrawn. Withdrawn quotes stay visible and marked. Requests to forget count for the person Pebbo assumes is speaking, also when the voice is short or unclear, because they only reduce what Pebbo uses. Words left over from the conversation before are the exception: they withdraw nothing, whoever speaks now ([whose words count](voices.md)). A guest withdraws nothing, and an unclear or mixed turn is never quoted. A decision that is only in after the conversation ended leaves the quotes of later conversations alone.

If you change a fact in the phone app or the control centre, the quotes that repeat the old version go out of use as well, together with the change. A conversation that is still going on, by voice or in the app chat, drops the questions and answers that repeat it before its next answer, and they do not get into its summary (decision 182). What you say after the change stays.

## What "das" means

Deciding takes a moment, and a later decision may be in before an earlier one. So every tool goes by the sentence and the turn it was chosen for, kept in `ToolContext`. `pebbo.voice.sentences` keeps the last 50 sentences of a conversation in the order they were said, each with the facts stored because of it. "Vergiss das" leads to the last fact before that sentence, or to the one that stands in front of it in the same sentence. Pebbo names that fact and always asks, because "das" can mean something else: what Pebbo just offered ("Soll ich dir einen Timer stellen?" – "Nein danke, vergiss es."), a reminder it just gave, or only what was added to the fact last.

It is not even certain which fact to name, and Pebbo asks what is meant, if

- an earlier sentence of the person is still being decided, or failed and nothing was stored since. A sentence that asked to remember or forget something, but was not acted on because a word before it was missing (decision 100), counts as failed,
- someone else spoke in between,
- or the open sentence belongs to the conversation before.

If the sentence names a fact, a sentence of the person that failed does not stand in the way: Pebbo asks about it after "Vergiss das mit dem Kaffee", also right after Pebbo could not store something else about coffee. Pebbo names no fact and asks for other words if a word of the request fits what was lost better than the stored fact. That is so for "Vergiss das mit dem Kaffee mit Milch", and for "Vergiss das mit dem Fussballtraining" when only "Spielt Fussball" is stored, which shares no more than a part of that word. It also asks if both only have a word like it ("Fussballtrainer" was lost), and if the request and the failed sentence say "nicht" or "kein" and the fact does not: "Vergiss, dass ich keinen Kaffee trinke" is not about "Trinkt Kaffee". This protection ends as soon as Pebbo has stored something else for the person: from then on the request goes by the stored facts alone. What a failed sentence itself asked to forget was not lost, so it can simply be asked again. One limit: after a correction that failed ("Ich trinke keinen Kaffee mehr"), "Vergiss, dass ich Kaffee trinke" does not delete "Mag Kaffee", because "trinke" is only in the correction. "Vergiss das mit dem Kaffee" does. Because saying the same again would not help, Pebbo then suggests asking what it knows and naming the fact in those words. It does not say which fact it found. A sentence that is still being decided can still store what is meant, so then Pebbo asks if the words fit that one too.

### Taking a request back

Deciding takes a moment, and until something was really stored or deleted you can take it back: "Remind me at eight" – "No, don't". Right before it stores or deletes anything, Pebbo waits for words you have already begun and reads again what you said since (decision 176). That holds for every request of yours that is still open, also if Pebbo has answered something else in the meantime. A no, however short ("No", "Nö", "Cancel"), a change ("no, at nine") or a "Stopp" ends the request, also if it ends the conversation or comes after your goodbye. Another sentence, a single word such as "danke", the words of somebody else and the end of the conversation do not. So "Behalten" on its own does nothing while Pebbo is still busy with a request to forget: say "Nein" or "Nein, behalten". A request that was dropped this way is mentioned after the next answer, unless you said "Stopp".

In doubt, a request to forget is not carried out, and a fact or a reminder is stored: if that second reading fails, if nobody understood something that was said since, or if you spoke while Pebbo played a private reminder and it cannot tell your words from its own. The reminder heard back through the microphone alone changes nothing. If somebody speaks and Pebbo does not know yet who, it waits up to 5 seconds, once for everything the sentence asked for. If it never learns that, or if several people spoke in one sentence, the words count as yours, so a no still stops the request. One exception: if two people speak at the same time, their mixed voices can count as a guest's. A no in them then does not stop the request. When Pebbo is not sure that you know, it tells you once with its next answer to you: "Etwas, das du vorhin wolltest, habe ich nicht gemacht. Sag es mir noch einmal, wenn du es noch möchtest." It does not say what it was, and nobody else hears it.

What came too late to be taken back is still stored, and you can cancel or forget it like anything else. The same goes for a no in a new conversation, such as "Hey Pebbo, nein, lass das" after your goodbye: it no longer reaches the request from before.

If Pebbo stored or deleted something and you talked over its confirmation, or the conversation was over, it says so once with its next answer to you: "Von vorhin: Deine Erinnerung ist gestellt. Deine Einträge stehen in der App und im Kontrollzentrum." It says that only when it surely recognises you, on the same day and until it restarts. It never names the entry then, because others may be listening and you may have changed it since.

### If the conversation ends first

If the conversation ends before Pebbo has decided about "Vergiss das", or about your "Ja" to its question whether to forget a fact, the fact stays, even if it was stored long before. After the end it is no longer certain what "das" means. Pebbo only notes that a request came too late, not what it was about. With its next answer to the same surely recognised person it says once: "Deine letzte Bitte, etwas zu vergessen, kam zu spät. Gelöscht habe ich nichts. Was meintest du?" Someone else, a guest or an unclear voice never hears that. The note is dropped once it was said, when the person asks to forget something again, also in the app chat, when their voice is deleted or they are removed, and when Pebbo restarts. While the person says goodbye, it waits. The person's quotes from before the end are withdrawn all the same. A request that names the fact in full is still carried out after the end, and Pebbo mentions it with its next answer to the person. Nothing is asked after the end, so any other request leaves the fact. Whether a fact is gone is shown in the control centre.

Removing a person or deleting their voice also ends what "das" refers to. Their sentences then count as someone else's, also for the same person once their voice is known again. A fact they name in full can still be forgotten.

Pebbo never waits for another decision.

## Limits

- The check knows common German and English wordings, not every one. An unknown wording keeps the fact, and also the quotes, so Pebbo's answer matters: it names a fact it deleted.
- Speech recognition often leaves out punctuation, so requests and reasons are told apart without it as far as possible. Where that fails, the fact stays, and sometimes the quotes too: "my knee hurts forget that" sounds like "my kids forget that", and "Meine Adresse vergessen" without "bitte" like "Meine Eltern vergessen".
- Words are compared, not meanings. A request in English does not find a fact stored in German, unless it is the last one and the sentence only says "that".
- The question can name a fact that was not meant, because it only goes by shared words. Then the answer is no. A word for a person counts as another word than the thing: after "Forget about the footballers" Pebbo asks about "Is married to a footballer" and not about "Plays football". If only the football is stored, it asks about that. Words such as "roter" and "rot" differ in the same way, so they lead to a question too, and a fact with the very word goes first. Some German words for people look like a plural, so "Arbeiter" is still taken for a form of "Arbeit". Plurals that change their vowel, such as "Männer" for "Mann", are not recognised.
- Some things are deleted at once although they may be meant differently: "Ich trinke keinen Kaffee mehr" can be about this evening only, and two people or things with the same name are the same words. "Forget that, I drink coffee" without its comma reads like "Forget that I drink coffee", and "Vergiss das, ich rauche" like "Vergiss, dass ich rauche" if "das" is heard as "dass". Pebbo's answer names what it deleted.
- If one sentence asks to forget several things, only one question is open at a time. Pebbo asks about one of them, and the others need another request.
- If you repeat an old fact that Pebbo had replaced by a guess, both stay. Pebbo knows that for this conversation and the ten before it on the same connection, in memory only. After a restart, on another device or in the app chat the repeated fact can replace the new one, and Pebbo says so.
