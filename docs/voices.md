# Whose words count

A short instruction after a pause might come from a different speaker. Pebbo can still answer general questions when it cannot tell who spoke. Personal answers, actions, confirmations and quotes require evidence from the turn itself. See [decisions 98, 101, 151 and 160](decisions.md).

## Evidence in a turn

Each stretch of speech between pauses must be complete and match the person independently. A combined match can guide the conversation but cannot authorise anything. A short, unclear opening call is the one exception. It must last at most one second in total, have its own transcript containing only a greeting, Pebbo's name or both, and show no clear sign of a different speaker. Everything after it must match. “Hey Pebbo” can qualify. “Pebbo, ja” cannot.

Pipecat may keep a turn open through a pause, a late transcript or an interruption by Pebbo. All voices whose words might still be in it count. For an action, Pebbo can disregard a sound before more than five seconds of silence if it left no words in the turn. Quotes also require fresh audio from that turn alone.

Pebbo learns only from complete stretches that individually match the person. To associate a new name with a voice, each stretch in the introduction must be long enough to recognise and clearly belong to an unknown speaker. Every pair must sound alike. Even if the final stretch sounds like both speakers, a mismatch between the first two means Pebbo asks for the introduction again.

A new speech start cancels the proposal even before another transcript arrives. Pebbo does not yet know the name at speech start, so it records one revision number for all people and voices. All stretches must have the same revision, checked again when saving the proposal. Even an unrelated change to a name or a stored voice can mean the speaker needs to introduce themselves again. This condition applies only to introductions.

## Late and discarded words

Speech detection can report another voice while a transcript marked as final is still in the queue. Pebbo's speech recogniser attaches the start of the corresponding stretch to each transcript. Just before aggregation, Pebbo checks whether another stretch has started. An older transcript cannot answer for a newer voice or rule out a pending “Stopp”. A transcript that the recogniser cannot associate with any stretch gives no personal rights.

After a stop, goodbye or timeout, words can still be on their way or in an unfinished sentence. Pebbo keeps a marker without a name, fingerprint or text. A later sound without a transcript cannot clear words already in that sentence. A turn that may contain these words stands alone. It grants no personal rights and supplies no quote, name or exception for the opening call.

A correction or request to forget cannot change the next conversation's facts, quotes or summary, even for the same person. A decision already under way can still add a distinct fact but cannot replace a fact or withdraw quotes after the conversation ends. An explicit correction stays a correction even if the old fact has since been deleted. Within the same conversation, a request to forget from an uncertain voice still stops the use of earlier quotes as a precaution.

When Pipecat discards a sentence while Pebbo sleeps, it also clears the unfinished sentence. A later wake phrase starts without either. If newer speech has already overtaken the discarded words, Pebbo keeps the evidence until it can safely separate the speakers. The same caution applies to ignored backchannels and echoes.

## When a person leaves or a voice is deleted

SQLite can reuse the number of a removed person. The store keeps an in-memory counter for each number. Removing the person, resetting their voice or disabling recognition advances it. Pebbo records the counters when speech starts and checks them when recognition finishes. A change invalidates the old speaker's part of the conversation, including any open question, pending decision and summary. Other people can continue.

- Voice learning, fact changes and the saving, withdrawal and pruning of quotes check the counter when writing. A pending voice registration can still be confirmed separately in the control centre.
- The action agent checks the person or phone pairing after reading device information. For both the decision and the second look, it checks again after address lookup, connection and any TLS handshake, before sending HTTP headers or content. The tool registry checks before a call and again after consent and approval checks. Routine changes also recheck permission. Pebbo drops a spoken confirmation still waiting for a pause.
- Opening an approval for a spoken request checks the original voice counter under the same lock as removing the voice. This check covers creation only. It does not cancel an approval already on file.
- Presence and [reminder delivery](delivery.md) use the same counter. A deleted voice cannot establish an arrival or departure or allow private speech. It still counts as another listener until the nearby listener window expires.

## Limits

Two voices without a pause produce a single fingerprint. Pebbo cannot distinguish them within that stretch. It can also act only on the words that speech recognition transcribes. Unclear fragments, nearby voices or words still in transit can cost a repeat.

The one-second limit for a call is an estimate. Tests use synthetic voices and real Pipecat aggregation. They do not measure recognition accuracy with people. A voice reset can prevent a reminder up to its first sound. It cannot recall speech already heard, a request already sent to a model or an action already under way.
