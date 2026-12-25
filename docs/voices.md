# Whose words count

A short instruction after a pause might come from a different speaker. Pebbo can still answer general questions when it cannot tell who spoke. Personal answers, actions, confirmations and quotes require evidence from the turn itself. See [decisions 98, 101, 151 and 160](decisions.md).

## Evidence in a turn

Each stretch of speech between pauses must be complete and match the person independently. What several stretches sound like together can guide the conversation but cannot authorise anything. A short, unclear opening call is the one exception. It must last at most one second in total, have its own transcript containing only a greeting, Pebbo's name or both, and show no clear sign of a different speaker. Everything after it must match. “Hey Pebbo” can qualify. “Pebbo, ja” cannot.

What several stretches sound like together is only a guess at who is speaking, used while the newest stretch does not clearly match a person on its own. The audio before it can hold Pebbo's echo or a “mhm” from someone else, and it stays after Pebbo has dropped those words. A clear sentence right after them is therefore still recognised. Words that were not dropped remain in the turn, so another voice still makes it uncertain.

Pipecat may keep a turn open through a pause, a late transcript or an interruption by Pebbo. All voices whose words might still be in it count. For an action, Pebbo can disregard a sound before more than five seconds of silence if it left no words in the turn. Quotes also require fresh audio from that turn alone.

Pebbo learns only from complete stretches that individually match the person. To associate a new name with a voice, each stretch in the introduction must be long enough to recognise and clearly belong to an unknown speaker. Its similarity to every enabled voice must be below 0.45. With a score of 0.50 over four seconds, Pebbo stops assuming the previous person is speaking but still asks for another introduction. Every pair of stretches must sound alike. Even if the final stretch sounds like both speakers, a mismatch between the first two means Pebbo asks for the introduction again.

A new speech start cancels the proposal even before another transcript arrives. Pebbo does not yet know the name at speech start, so it records one revision number for all people and voices. All stretches must have the same revision, checked again when saving the proposal. Even an unrelated change to a name or a stored voice can mean the speaker needs to introduce themselves again. This condition applies only to introductions.

## Late and discarded words

Speech detection can report another voice while a transcript marked as final is still in the queue. Pebbo's speech recogniser attaches the start of the corresponding stretch to each transcript. Just before aggregation, Pebbo checks whether another stretch has started. An older transcript cannot answer for a newer voice or rule out a pending “Stopp”. A transcript that the recogniser cannot associate with any stretch gives no personal rights.

Pebbo can still be doing what a sentence with a goodbye asked for when its own goodbye has ended. The voices of the conversation end with that goodbye, and whoever speaks afterwards is recognised anew (decision 161).

After a stop, goodbye or timeout, words can still be on their way or in an unfinished sentence. Pebbo keeps a marker without a name, fingerprint or text. A later sound without a transcript cannot clear words already in that sentence. A turn that may contain these words stands alone. It grants no personal rights and supplies no quote, name or exception for the opening call.

A correction or request to forget cannot change the next conversation's facts, quotes or summary, even for the same person. A decision already under way can still add a distinct fact but cannot replace a fact or withdraw quotes after the conversation ends. Pebbo checks for corrections against the facts from the start of the decision as well as the current ones. This includes close variants under decision 51, even if the old fact has since been deleted.

Each sentence is decided on separately, so the decisions on two sentences can run side by side. A decision builds on the facts it was shown and on what the memory tools did since for the same voice in the same conversation, either in this decision or for a sentence taken up before it. A second fact in one decision can therefore correct the first. “No, without sugar” corrects the fact from the sentence before, even if that fact was stored only after the second decision had begun.

Every other difference is someone else's doing: an edit or deletion in the control centre, a fact stored for a later sentence, another person's fact or a reused number. It leaves a correction without a valid target, and nothing is stored. This also holds for a fact the conversation stored itself and someone else changed right afterwards. Pebbo does not confirm a correction it dropped. When replacing a fact, the database must delete the exact entry selected before it can insert the new one in the same transaction.

A correction can still name a fact the conversation has already removed itself. If the conversation replaced that fact, the correction applies to what took its place, through every further correction: sugar, then no sugar, then milk in place of the sugar leaves the milk. The successor must still be stored exactly as the conversation stored it. If someone else edited or deleted it, if its number was reused, or if the same words now find a fact that someone else stored, nothing is written. If the conversation only forgot the fact, there is no successor. The new fact is stored on its own, and a similar fact, such as the tea next to the coffee, is not replaced in its place. A later correction that still names the forgotten fact is therefore stored as another fact.

Only a name leads from a removed fact to its successor. Without a name, decision 51 applies to the facts that stand, and a fact the conversation replaced is out of the question. The new fact replaces the standing fact it is a close variant of, which can be the successor itself or another fact. If the tea was stored without sugar, “coffee without sugar now, but tea with sugar” corrects both, although the tea with sugar is even closer to the coffee with sugar that is gone. A fact that is close to no standing fact is a fact of its own. Without a stored tea, the tea with sugar is kept next to the coffee without. Coffee without sugar and coffee with milk can both be true and are kept the same way. The result is the same whether the sentences are handled in one decision, in two that run side by side or one after the other.

A fact the conversation only forgot is different. If the new fact is closer to it than to any fact that stands, the new fact is about the forgotten one. A replaced fact does not count here either, however close it is. After “forget the honey, I take my coffee with milk”, the milk does not replace the sugar that still stands. Only a decision made after the request to forget never knew the honey, and decision 51 alone applies to it. A fact stored without a name still needs the facts it resembles to be as the decision knew them. If someone else stored or edited such a fact in the meantime, nothing is written, so a later edit is never overwritten.

Within the same conversation, a request to forget marks the sentence that asked. A later speaker keeps their own quotes. A request from an uncertain voice still stops the use of earlier quotes as a precaution.

“Forget the last one” refers to the last fact saved for the speaker in that conversation when they asked, or saved since then for a sentence before theirs. A fact saved for a later sentence is never meant. If the decision on the earlier sentence is still under way when the request is carried out, the request only reaches what was saved before. Removing someone else leaves that reference intact. An edit in the control centre before the request counts as the current wording. A later edit prevents deletion. An in-memory counter distinguishes a new entry even when SQLite reuses the number and the text and timestamp are identical.

When Pipecat discards a sentence while Pebbo sleeps, it also clears the unfinished sentence. A later wake phrase starts without either. If newer speech has already overtaken the discarded words, Pebbo keeps the evidence until it can safely separate the speakers. The same caution applies to ignored backchannels and echoes.

## When a person leaves or a voice is deleted

SQLite can reuse the number of a removed person. The store keeps an in-memory counter for each number. Removing the person, resetting their voice or disabling recognition advances it. At speech start Pebbo records the counters only for people with a stored voice and recognition enabled. A voice first registered during recognition can count from the next stretch. When recognition finishes, a changed counter invalidates the old speaker's part of the conversation, including any open question, pending decision and summary. Other people can continue.

- Voice learning, fact changes, reminder tools and the saving, withdrawal and pruning of quotes check the counter when writing. Saving a routine draft checks the original speaker's counter under the same lock as voice resets and removals.
- Open requests to link a voice are stored and outlive the counter, so the same change deletes them: those in the person's name, and those that name nobody, because they could be assigned to that person. Nothing brings one back, also after a restart. A new introduction makes a new request, also in the same conversation. After a rejection in the control centre it does not, until the conversation ends or the voice of the person it named is taken back ([decision 129](decisions.md)).
- The action agent checks the person or phone pairing after reading device information. For the decision, the second look and each attempt to turn the original sentence into a routine, Pebbo checks again after address lookup, connection and any TLS handshake, before sending HTTP headers or content. The tool registry checks before a call and again after consent and approval checks. Routine changes also recheck permission. Pebbo drops a spoken confirmation still waiting for a pause.
- Opening an approval for a spoken request checks the original voice counter under the same lock as removing the voice. This check covers creation only. It does not cancel an approval already on file.
- Presence and [reminder delivery](delivery.md) use the same counter. A deleted voice cannot establish an arrival or departure or allow private speech. It still counts as another listener until the nearby listener window expires.

## Limits

Two voices without a pause produce a single fingerprint. Pebbo cannot distinguish them within that stretch. It can also act only on the words that speech recognition transcribes. Unclear fragments, nearby voices or words still in transit can cost a repeat.

The one-second limit for a call is an estimate. Tests use synthetic voices and real Pipecat aggregation. They do not measure recognition accuracy with people. A voice reset can prevent a reminder up to its first sound. It cannot recall speech already heard, a request already sent to a model or an action already under way.
