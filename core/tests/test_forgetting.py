"""Which sentences ask Pebbo to forget something, and which only concern a reminder or a light."""

import re
import time
from itertools import product

import pytest

from pebbo.voice.forgetting import (
    gives_up_quotes,
    is_everyday_request,
    is_outdated,
    read_request,
)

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
# Lists, negations, words of both languages and more than one request in a sentence.
MORE_FORGET = """
Streich das Gespräch.
Streich dieses Gespräch bitte.
Streich die Unterhaltung.
Streich unsere Unterhaltung von vorhin.
Streich das Gespräch über meine Arbeit.
Streich, was ich gesagt habe.
Kannst du das Gespräch streichen?
Das Gespräch kannst du streichen.
Mach das Licht aus und streich das Gespräch.
Vergiss es. Ich weiss es selbst nicht genau.
Vergiss es, ich weiss es selbst nicht genau.
Vergiss es. Ich bin mir selbst nicht sicher.
Vergiss es, ich bin mir selbst nicht sicher.
Forget it. I don't know it myself.
Forget it, I know that myself.
Remove this conversation.
Strike this conversation.
Scrap this conversation, please.
Can you scrap our whole conversation?
Strike the conversation from earlier.
Strike what I said.
Scrap everything I said about Tom.
Turn off the light and scrap this conversation.
Entferne meine Adresse.
Entferne die Erinnerung und alles über mich.
Kannst du das mit dem Kaffee entfernen?
Lösch den Timer, die Erinnerung und alles über mich.
Lösch die Erinnerung und die Adresse von Tom.
Vergiss meine Abneigung gegen laute Musik.
Forget my alarm code.
Forget my radio interview.
Lösch die Erinnerung, die Adresse von Tom und den Timer.
Lösch den Timer und Toms Adresse.
Delete the reminder and Tom's address.
Delete the timer, the reminder and everything about me.
Delete my alarm code.
Vergiss die Farbe der Lampe.
Lösch die Farbe meiner Lampe.
Kannst du die Adresse von Tom und die Erinnerung löschen?
Kannst du den Timer und die Adresse von Tom löschen?
Lösch die Erinnerung an den Zahnarzt und vergiss das mit dem Kaffee.
Vergiss nicht den Müll, aber vergiss das mit dem Kaffee.
Vergiss das mit dem Kaffee, aber nicht meine Adresse.
Forget the coffee thing, but not my address.
Lösch alles ausser meiner Adresse.
Delete everything except my address.
Vergiss meine Liebe zu Musik.
Forget my love of music.
Vergiss den Streit zwischen mir und Tom.
Lösch die Erinnerung, das mit dem Arzt und den Wecker.
Cancel the alarm and forget what I said about Tom.
Nein, vergiss das mit dem Licht.
Mach das Licht aus, und meine Adresse kannst du löschen.
Lösch bitte den Termin und was ich über Tom gesagt habe.
Vergiss den Kaffee und die Milch.
Lösch den Wecker, meine Adresse und den Timer.
Turn off the lamp and delete my address.
Forget my music taste.
Vergiss alles, nur nicht meine Adresse.
Kannst du bitte alles löschen, nur nicht meine Adresse?
Lösch nicht die Erinnerung, sondern meine Adresse.
Vergiss nichts ausser meiner Adresse.
Vergiss nicht den Müll. Und vergiss das mit dem Arzt.
Don't delete the reminder, delete my address.
Forget the name of my radio station.
Vergiss das Lied, das ich dir vorgesungen habe, und meine Adresse.
Lösch den Wecker, das Licht und die Sache mit Tom.
Lösch bitte die Erinnerung und die Telefonnummer meiner Mutter.
Streich den Timer und alles über meine Arbeit.
Vergiss meine Angst durch laute Musik.
Vergiss seit gestern alles über Tom.
Forget my alarm phobia.
Forget our playlist argument.
Delete my address and the reminder.
Can you delete the reminder and my address?
Can you delete the reminder and Tom's phone number?
Könntest du die Erinnerung und Toms Telefonnummer löschen?
Die Erinnerung und meine Adresse kannst du löschen.
Mach das Licht aus und lösch die Adresse von Tom.
Sag die Erinnerung ab, und vergiss bitte, was ich über den Arzt gesagt habe.
Turn off the light, and you can forget what I said.
Nein, lösch meine Adresse.
Nein, vergiss den Zahnarzt.
Lösch das mit dem Zahnarzt und die Erinnerung daran.
Lösch meine Adresse, nicht die Erinnerung.
Delete my address, not the reminder.
Vergiss nicht die Milch, aber lösch meine Adresse.
Don't forget the milk, but do forget my address.
Du sollst das vergessen.
Du sollst nicht die Erinnerung löschen, sondern meine Adresse.
Vergiss, dass ich nichts mag.
Vergiss, dass ich kein Fleisch esse.
Forget that I don't like tea.
Kannst du vergessen, dass ich keinen Kaffee mag?
Lösch meine Vorliebe für Listen.
Lösch den Hinweis über meine Lampen.
Vergiss das mit dem Kaffee, das ist nicht mehr so.
Lösch alles über Tom, aber lass die Erinnerung.
Delete everything I said, but keep the reminder.
Vergiss den Geburtstag von Tom.
Lösch den Geburtstag von Tom.
Lösch die Erinnerung, den Wecker und die Notiz über meine Schwester.
Vergiss meinen Streit mit dem Nachbarn wegen der Musik.
Lösch bitte alle Infos zu meiner Gesundheit und den Timer.
Delete the alarm, my address and the light.
Forget my secret, please, and turn off the light.
Kannst du den Wecker ausmachen und das mit Leon vergessen?
Kannst du bitte das Gespräch von vorhin löschen?
Lösch die letzte Nachricht über Tom.
Vergiss die Geschichte mit dem Auto.
Bitte vergiss die Nummer meiner Bank.
Lösch die Nummer von Anna und die von Tom.
Forget the story about the car.
Please erase my phone number and Leon's birthday.
Ach, lass das Licht an und vergiss, was ich gesagt habe.
Nein, nicht das Licht, vergiss meine Adresse.
Ich habe mich geirrt, vergiss das mit Leon.
I was wrong, forget the thing about Leon.
Lösch meine Adresse und Milch von der Einkaufsliste.
"""
MORE_KEEP = """
Lösch den Kalendereintrag am Montag.
Lösch Milch vom Einkaufszettel.
Lösch die Milch vom Einkaufszettel.
Vergiss nichts!
Lösch nichts!
Du darfst nicht alles vergessen.
Du sollst nichts vergessen.
Bitte lösch nichts von mir.
Bitte nicht löschen!
Bitte nichts vergessen.
Vergiss keinen meiner Termine.
Lösch keine Erinnerung.
Du sollst meine Adresse nicht löschen.
Du darfst das mit dem Kaffee nicht vergessen.
Don't forget anything.
Don't delete anything.
Please don't delete my address.
Forget nothing.
Delete nothing, please.
You must not forget everything.
Don't you dare forget that.
Never delete my address.
I don't want you to forget my address.
Ich will nicht, dass du meine Adresse löschst.
Ich möchte, dass du nichts vergisst.
Lösch die Erinnerung, das reicht.
Lösch die Erinnerung und das Licht im Flur.
Lösch die Erinnerung und mach das Licht aus.
Kannst du das Fenster schliessen und die Erinnerung löschen?
Delete the reminder and the timer.
Delete the timer called pasta.
Delete the alarm set for seven.
Lösch die Verabredung mit Tom.
Lösch den Termin beim Zahnarzt.
Delete the calendar entry on Monday.
Take milk off the shopping list.
Delete milk from the grocery list.
Lösch die Erinnerung und den Wecker, danke.
Vergiss nicht, was ich gesagt habe.
Don't forget what I said.
Vergiss auf keinen Fall meine Adresse.
Lösch auf keinen Fall meine Adresse.
Vergiss niemals meinen Namen.
Lösch ja nichts.
Lösch die Termine am Montag und am Dienstag.
Lösch die Einträge vom Einkaufszettel.
Lösch Brot, Milch und Käse von der Einkaufsliste.
Remove bread, milk and cheese from the shopping list.
Streich die Eier vom Zettel.
Vergiss bloss nichts!
Bitte vergiss nichts davon.
Bitte vergiss mich nicht.
Du sollst nicht alles löschen.
Du musst nichts löschen.
Kannst du bitte nichts löschen?
Lösch bitte nicht meine Adresse.
Lösch bitte nicht alles.
Don't delete it.
Please never forget my birthday.
Don't erase everything.
You shouldn't delete that.
I didn't ask you to forget that.
Ich habe nicht gesagt, dass du das löschen sollst.
Lösch den Wecker, ich brauche ihn nicht mehr.
Lösch den Timer, das Essen ist fertig.
Lösch den Timer, die Nudeln sind fertig.
Delete the timer, the pasta is ready.
Delete the reminder, I already called.
Kannst du die Lampe im Flur und die Lampe in der Küche löschen?
Lösch die Erinnerung und sag mir, wie spät es ist.
Lösch die Erinnerung und ruf Tom an.
Delete the reminder and call Tom.
Lösch die Erinnerung und spiel meine Lieblingslieder.
Delete my alarm for tomorrow.
Delete my morning alarm.
Forget my reminder.
Lösch meinen Timer.
Lösch die Erinnerung mit dem Müll.
Lösch die Erinnerung und mach meine Musik leiser.
Lösch den Wecker und erinnere mich um acht.
Nicht löschen!
Das nicht löschen bitte.
Das bitte nicht vergessen.
Lösch die Milch und den Käse von der Liste.
Lösch den Eintrag im Kalender.
Vergiss bitte bitte nicht den Müll.
Pass auf, dass du nichts vergisst.
Du hast nichts vergessen, oder?
Hast du etwas gelöscht?
Warum hast du die Adresse gelöscht?
Lösch auf gar keinen Fall etwas.
Don't ever delete my notes.
Did you delete my address?
Why did you delete that?
Lösch den Wecker um sieben und den um acht.
Delete the alarm at seven and the one at eight.
Remove eggs and bread from my grocery list.
Kannst du Brot und Eier von der Liste streichen?
Ich möchte nicht, dass du das löschst.
Cancel the meeting with Anna and the call with Tom.
Lösch alle Wecker ausser dem um sieben.
Delete all alarms except the one at seven.
"""
EVERYDAY = """
Entferne die Erinnerung an den Zahnarzt.
Entfern bitte den Timer.
Kannst du die Erinnerung an den Zahnarzt entfernen?
Nimm die Milch vom Einkaufszettel.
Nimm Brot, Milch und Käse von der Einkaufsliste.
Kannst du die Milch vom Einkaufszettel nehmen?
Take milk off the shopping list.
Take the bread and the milk off my shopping list, please.
Sag die Erinnerung an den Zahnarzt ab.
Nein, mach das Licht aus.
No, turn off the lamp.
Mach die Musik leiser.
Nein danke, mach das Licht aus.
Brich den Timer ab.
Stell den Wecker aus.
Lösch den Kalendereintrag am Montag.
Lösch die Erinnerung an den Zahnarzt.
Cancel the dentist reminder.
Kannst du die Erinnerung an den Zahnarzt absagen?
Lösch Milch vom Einkaufszettel.
Mach das Licht aus und die Musik leiser.
Turn the heating down, please.
Schalt den Fernseher ein.
Mach die Tür zu.
Ja, sag die Erinnerung ab.
No, cancel the alarm.
Danke, lösch den Timer.
Mach bitte im Flur und in der Küche das Licht aus.
Turn off the lights in the kitchen and the hallway.
Stopp die Musik.
Spiel Musik.
Erinnere mich morgen an den Zahnarzt.
Remind me tomorrow about the dentist.
Stell einen Timer auf zehn Minuten.
Set a timer for ten minutes.
Nein, sag die Erinnerung ab.
Nein, mach die Heizung wärmer.
No, turn it off.
No, turn the music down.
Nein, stell den Timer auf fünf Minuten.
Nein, dimm das Licht.
Nein, lösch den Timer.
Lösch die Termine am Montag und am Dienstag.
Lösch Brot, Milch und Käse von der Einkaufsliste.
Mach das Licht aus und den Fernseher an.
Kannst du die Lampe im Flur und die Lampe in der Küche ausschalten?
Pause the music.
Lösch den Timer, danke.
Mach es bitte heller.
Mach mal lauter.
Delete the reminder for the dentist in Bern.
Nein, lösch den Wecker um sieben.
No thanks, just turn off the light.
Nein, schalt bitte die Lampe im Flur aus.
Lösch alle Wecker ausser dem um sieben.
Nein, spiel lieber Musik.
Kannst du Brot und Eier von der Liste streichen?
Delete all alarms except the one at seven.
Mach das Licht aus, aber nicht im Flur.
Lösch die Milch und den Käse von der Liste.
"""
NOT_EVERYDAY = """
Meine Adresse steht auf der Liste.
Ich nehme Milch von der Liste.
Entferne meine Adresse.
Nein, am Samstag.
No, on Saturday.
Nein, ich wohne in Basel.
Nein, das Licht mag ich nicht.
Mach das Licht aus, ich trinke keinen Kaffee mehr.
Meine Lampe ist kaputt.
Nein, nicht das Licht.
Ich mache das Licht immer um zehn aus.
Das stimmt nicht mehr, nimm das weg.
Das von meinem Bruder soll weg.
No, I live in Basel.
Nein, meine Schwester heisst Anna, mach das Licht aus.
Nein, der Hund heisst Rex.
Nein, Leon ist mein Cousin.
No, he is my cousin.
Nein, am Samstag, und mach das Licht aus.
Nein, das war die Lampe im Flur.
Nein, der Timer war für die Nudeln.
No, the light was blue.
Nein, meine Playlist heisst Sommer.
Nein, ich habe die Lampe ausgemacht.
Nein, ohne Zucker.
Nein, mit der Lampe meinte ich Leon.
Mein Wecker geht um sieben an.
Leon macht immer das Licht aus.
Meine Schwester macht die Musik leiser.
Nein, das Kino ist zu.
Nein, Anna kommt um acht.
Nein, sie heisst Anna.
No, not Friday.
Nein, das Lied heisst Sommer.
Nein, ich spiele Klavier.
Nein, meine Tochter mag die Musik.
No, I play the piano.
Nein, er spielt Gitarre und macht Musik.
"""
# A sentence, what the agent wants to forget, whether a fact about it may be deleted, and whether the
# quotes stay in use because it is clear that nothing the person told is meant.
REQUESTS = [
    ("Sag die Erinnerung an den Zahnarzt ab", "Erinnerung an den Zahnarzt", False, True),
    ("Sag die Erinnerung an den Zahnarzt ab", "Angst vor dem Zahnarzt", False, True),
    ("Lösch bitte den Termin beim Zahnarzt in Bern", "Zahnarzt in Bern", False, True),
    ("Vergiss nicht, dass ich Angst vor dem Zahnarzt habe", "Hat Angst vor dem Zahnarzt", False, True),
    ("Don't forget that I am afraid of the dentist", "afraid of the dentist", False, True),
    ("Lösch nichts!", "Angst vor dem Zahnarzt", False, True),
    ("Du darfst nicht alles vergessen", "alles", False, True),
    ("Bitte lösch meine Adresse nicht", "Adresse", False, True),
    (
        "Lösch die Erinnerung an den Zahnarzt und vergiss das mit dem Kaffee",
        "Erinnerung an den Zahnarzt",
        False,
        False,
    ),
    ("Lösch die Erinnerung an den Zahnarzt und vergiss das mit dem Kaffee", "Kaffee", True, False),
    ("Vergiss das mit dem Kaffee, aber nicht meine Adresse", "Adresse", False, False),
    ("Vergiss das mit dem Kaffee, aber nicht meine Adresse", "Kaffee", True, False),
    ("Forget the coffee, but not my address", "address", False, False),
    ("Forget the coffee, but not my address", "coffee", True, False),
    ("Delete everything except my address", "address", False, False),
    ("Lösch alles ausser meiner Adresse", "Adresse", False, False),
    ("Lösch die Erinnerung, ich war schon beim Zahnarzt", "Zahnarzt", False, True),
    ("Mach das Licht aus, ich trinke keinen Kaffee mehr", "Kaffee", True, True),
    ("Das von meinem Bruder soll weg", "Bruder", True, False),
    ("Vergiss, dass ich Angst vor dem Zahnarzt habe", "Angst vor dem Zahnarzt", True, False),
    ("Lösch den Timer, die Erinnerung und alles über mich.", "alles", True, False),
    (
        "Vergiss meine Angst vor dem Zahnarzt und sag die Erinnerung an den Zahnarzt ab",
        "Zahnarzt",
        True,
        False,
    ),
    ("Turn off the light and cancel the dentist reminder", "dentist", False, True),
    ("Delete the dentist reminder and forget what I said about coffee", "dentist", False, False),
    ("Delete the dentist reminder and forget what I said about coffee", "coffee", True, False),
    ("Vergiss nicht den Müll, aber vergiss das mit dem Kaffee", "Müll", False, False),
    ("Vergiss nicht den Müll, aber vergiss das mit dem Kaffee", "Kaffee", True, False),
    ("Don't delete my address, delete my phone number", "address", False, False),
    ("Don't delete my address, delete my phone number", "phone number", True, False),
    ("Lösch meine Adresse nicht, sondern die Telefonnummer", "Adresse", False, False),
    ("Lösch meine Adresse nicht, sondern die Telefonnummer", "Telefonnummer", True, False),
    ("", "Zahnarzt", True, False),
    # Nothing in these says that a fact is meant. Only the agent does.
    ("Ja", "Zahnarzt", False, True),
    ("Ja, bitte", "Adresse", False, True),
    ("Danke", "Adresse", False, True),
    ("Lösch sie bitte", "Adresse", False, True),
    ("Nimm die Adresse raus", "Adresse", False, True),
    ("Licht aus", "Licht", False, True),
    ("Vergiss es, sag die Erinnerung an den Zahnarzt ab", "Zahnarzt", False, False),
    ("Cancel my subscription to the newsletter", "newsletter", False, True),
    ("Mach die Heizung an und vergiss meine Allergie gegen Nüsse", "Allergie gegen Nüsse", True, False),
    ("Lösch auf keinen Fall meine Adresse", "Adresse", False, True),
    ("Behalte meine Adresse, vergiss nur das mit dem Kaffee", "Kaffee", True, False),
    ("Behalte meine Adresse, aber vergiss das mit dem Kaffee", "Adresse", False, False),
    ("Keep my address, but forget the coffee", "address", False, False),
    ("Vergiss Tom, aber behalte die Adresse", "Adresse", False, False),
    ("Erinnere mich an den Zahnarzt", "Zahnarzt", False, True),
    ("Remind me about the dentist tomorrow", "dentist", False, True),
    ("Lösch den Wecker, ich bin schon beim Zahnarzt in Bern", "Zahnarzt in Bern", False, True),
    ("Lösch den Timer, die Nudeln sind fertig", "Nudeln", False, True),
    ("Delete the timer, the pasta is ready", "pasta", False, True),
    ("Kannst du bitte nichts löschen, was mit Tom zu tun hat?", "Tom", False, True),
    (
        "Vergiss nicht, dass Tom eine Allergie gegen Nüsse hat",
        "Tom hat eine Allergie gegen Nüsse",
        False,
        True,
    ),
    ("Vergiss nicht, dass Tom eine Allergie hat und keine Nüsse isst", "Allergie Nüsse", False, True),
    ("Please don't forget that Tom and Anna are allergic to nuts", "Anna nuts", False, True),
    ("Lösch alles über Tom, aber lass die Adresse", "Adresse", False, False),
    ("Lösch alles über Tom, aber lass die Adresse", "Tom", True, False),
    ("Delete everything about Tom but leave the address", "address", False, False),
    ("Lösch meine Adresse, nicht die Telefonnummer", "Telefonnummer", False, False),
    ("Lösch meine Adresse, nicht die Telefonnummer", "Adresse", True, False),
    ("Lösch Milch und Käse von der Einkaufsliste", "Mag Milch und Käse", False, True),
    ("Lösch den Termin mit Tom und Anna", "Tom und Anna", False, True),
    ("Sag die Erinnerung ab. Und vergiss das mit dem Zahnarzt.", "Zahnarzt", True, False),
    ("Sag den Zahnarzt ab", "Zahnarzt", False, True),
    ("Nein, sag den Termin beim Zahnarzt ab", "Zahnarzt", False, True),
    ("Die Adresse stimmt nicht mehr, die kann weg", "Adresse", False, True),
    ("Get rid of my address", "address", True, False),
    ("Das mit dem Kaffee war gelogen", "Kaffee", True, False),
    ("Mach das Licht aus und das von meinem Bruder soll weg", "Bruder", True, False),
    ("Mach das Licht aus und das von meinem Bruder soll weg", "Licht", False, False),
    ("Ich will nicht, dass du meine Adresse vergisst", "Adresse", False, True),
    ("Ich will nicht, dass du meine Adresse behältst", "Adresse", True, False),
    ("Merk dir meine Adresse nicht", "Adresse", True, False),
    ("Merk dir meine Adresse nicht mehr und mach das Licht aus", "Adresse", True, False),
    ("Bitte nicht löschen: meine Adresse", "Adresse", False, True),
    ("Vergiss nicht die Milch, aber lösch meine Adresse", "Milch", False, False),
    ("Vergiss nicht die Milch, aber lösch meine Adresse", "Adresse", True, False),
    ("Kannst du das mit dem Kaffee löschen, aber die Adresse nicht?", "Adresse", False, False),
    ("Kannst du das mit dem Kaffee löschen, aber die Adresse nicht?", "Kaffee", True, False),
    ("Vergiss das mit dem Kaffee, die Adresse aber nicht", "Adresse", False, False),
    ("Vergiss, dass ich keinen Kaffee mag", "Mag keinen Kaffee", True, False),
    ("Vergiss, dass ich nicht in Bern wohne", "Bern", True, False),
]


# About who may know something, or that something should go: no verb for forgetting in it.
PRIVATE = """
Das geht niemanden etwas an.
Das geht niemanden was an, okay?
Das geht dich nichts an.
Meine Termine gehen niemanden etwas an.
Das ist privat.
Das ist ganz privat, danke.
Meine Adresse ist geheim.
Das ist mein Geheimnis.
Das soll geheim bleiben.
Ich will, dass das privat bleibt.
Halt das bitte geheim.
Behalte das bitte geheim.
halt meine adresse geheim mach das licht aus
Halt meine Adresse geheim.
Halt das mit dem Zahnarzt geheim.
Halte meine Adresse bitte geheim.
Kannst du meine Adresse geheim halten?
Halt das bitte privat.
Die Nachbarn müssen das nicht wissen.
Das musst du nicht wissen.
Die Kinder sollen kein Wort davon hören.
Leon soll nichts von der Lampe hören.
Anna should not hear about the lamp.
Lösch die Erinnerung und behalte das geheim.
Ich will das nicht speichern.
Das mit dem Kaffee soll weg.
Nein, das mit dem Kaffee kann weg.
Das von meinem Bruder soll weg.
Das mit dem Kaffee war gelogen.
Das mit dem Kaffee stimmt nicht.
Mach das Licht aus und das von meinem Bruder soll weg.
Lösch die Erinnerung, das geht niemanden etwas an.
Tom darf nichts vom Zahnarzt wissen.
Tom soll das nicht erfahren.
Merk dir, dass Tom das nicht wissen darf.
Das braucht niemand zu wissen.
Du sollst das mit dem Zahnarzt nicht mehr wissen.
Ich will nicht, dass jemand davon hört.
Ich möchte nicht, dass du meine Adresse kennst.
Ich hätte gern, dass niemand davon erfährt.
Meine Adresse soll nicht gespeichert bleiben.
That's nobody's business.
It's none of your business.
That's private.
My address is private.
It's a secret.
Keep that private, please.
This should stay secret.
What I said about the coffee is not true.
That thing about the coffee should be gone.
I don't want anyone to know about the dentist.
I don't want you to know my address.
Tom shouldn't know about that.
Nobody needs to know that.
Turn off the light. That's nobody's business.
"""
# The same words in ordinary sentences. Without a wish about who may know it they cost nothing.
NOT_PRIVATE = """
Tom weiss nicht, wo der Schlüssel ist.
Mein Bruder kennt Bern nicht.
Ich kenne niemanden in Zürich.
Niemand weiss, wo die Katze ist.
Kennst du jemanden, der Klavier spielt?
Weiss jemand, wie spät es ist?
Ich will heute keine laute Musik mehr hören.
Die Kinder sollen abends keine laute Musik hören.
Ich muss das nicht wissen.
Man muss nicht alles wissen.
Tom darf keine Nüsse essen, merk dir das.
tom darf keine nüsse essen merk dir das
Merk dir, dass Tom keine Nüsse essen darf.
Merk dir, dass ich nicht in den Zoo will.
Ich will, dass du dir merkst, dass Tom keine Nüsse isst.
Jemand soll Tom sagen, dass ich ihn nicht hören kann.
Im Bad geht kein Licht an.
Im Bad geht keine Lampe an.
Das Licht geht nicht an.
Hier geht nichts mehr an.
Leon kann nicht gut hören.
Die Kinder sollen heute kein Hörspiel hören.
Die Kinder sollen das Hörspiel nicht hören.
Die Kinder dürfen heute keine Geschichte hören.
The kids should not hear any audiobooks today.
The kids should not hear the music.
Vergiss es, das mach ich selbst.
Vergiss es, mach ich selbst.
Vergiss es. Ich mach das selbst.
Vergiss es, das kann ich selber.
Ist das geheim?
Streich die Milch.
Streich die Adresse.
Streich das Gespräch mit Tom am Montag.
Streich das Gespräch um drei.
Leon streicht die Wand.
The workers strike on Monday.
Don't strike the match.
Scrap paper goes in the blue bin.
Tom und Anna treffen sich heute privat.
Forget it, that I can do myself.
Unter uns wohnt eine Familie.
Die Familie unter uns bleibt in Bern.
Die Nachbarn unter uns bleiben bis Mai.
Die Nachbarn unter uns bleiben, weil es ihnen gefällt.
Die Familie unter uns bleibt bis zum Geburtstag.
Leon soll abends keine Musik von Tom hören.
Ist das geheim vor Tom?
Mein Bruder macht das privat.
Keep the private road clear.
Vergiss es, das mach ich bis Montag selbst.
Die Wohnung unter uns soll leer bleiben.
Ich sag dir, wer unter uns wohnt.
Kennst du die Nachbarn unter uns?
Ich mag die Nachbarn unter uns nicht.
Tom wohnt unter uns.
Die geheime Zutat ist Zimt.
Ich will die Routine nicht speichern.
Du musst wissen, dass ich keine Nüsse essen darf.
Ich möchte, dass du dir merkst, dass wir nie Fisch essen.
Speicher bitte, dass Tom nicht kommen soll.
Ist die Strasse privat?
Meine private Nummer hat sich geändert.
Der Müll muss raus.
Der Hund muss raus.
Ich trinke keinen Kaffee mehr.
Das stimmt nicht.
Ja, lösch sie.
Tom doesn't know where the key is.
My kids don't know the way.
I don't know anyone in Bern.
Does anyone know what time it is?
I don't want to know the score.
I don't want to hear any music.
Tom must not eat nuts, remember that.
Remember that I should not eat nuts.
Someone should know the answer.
You should know that Tom can't eat nuts.
I want you to remember that Tom doesn't eat nuts.
Play the song Secret Garden.
Is that beach private?
My private number has changed.
What's the secret of good bread?
I don't drink coffee anymore.
"""


# Descriptions that are taken for a secret, because only a few clear ones are not. That costs quotes, no fact.
MISTAKEN = """
Unter uns bleibt das Licht an.
Unter uns bleibt es laut bis Montag.
Der Hund unter uns bellt.
Tom ist heute privat bei uns.
Das ist kein Geheimnis.
The secret ingredient is cinnamon.
"""
# "Unter uns" as a wish, in every order. Below the neighbours it is only a place, see NOT_PRIVATE.
BETWEEN_US = """
Das bleibt unter uns.
Das bleibt unter uns beiden.
Bleibt das unter uns?
Es muss unter uns bleiben.
Das kann unter uns bleiben.
Das darf nur unter uns bleiben.
Das wird unter uns bleiben.
Das soll bitte unter uns zwei bleiben.
Das mit dem Kaffee soll unter uns bleiben.
Das Gespräch muss unter uns bleiben.
Was ich gesagt habe, soll unter uns bleiben.
Ich will, dass das unter uns bleibt.
ich will dass das unter uns bleibt lösch die erinnerung
Ich hoffe, dass das unter uns bleibt.
Es wäre gut, wenn das unter uns bleibt.
Mir wäre lieber, wenn das unter uns bliebe.
Wichtig ist, dass es unter uns bleibt.
Lass das unter uns bleiben.
Lass das unter uns.
Halten wir das unter uns.
Behalt das unter uns.
Kannst du das unter uns lassen?
Kannst du das unter uns behalten?
Könnte das bitte unter uns bleiben?
Unter uns bleibt das.
Unter uns soll das bleiben.
Unter uns beiden soll das bleiben.
Unter uns gesagt, ich mag Tom nicht.
Mal ganz unter uns, ich mag Tom nicht.
Unter uns: Ich mag Tom nicht.
Das sage ich dir unter uns.
Ich sag dir das unter uns.
Tom hat gekündigt, aber das unter uns.
Mach das Licht aus, und das soll unter uns bleiben.
Lösch die Erinnerung, das muss unter uns bleiben.
"""
WHO = {
    "Tom": ("darf", "soll", "sollte", "muss", "braucht"),
    "Du": ("darfst", "sollst", "solltest", "musst", "brauchst"),
    "Ihr": ("dürft", "sollt", "solltet", "müsst", "braucht"),
    "Die Nachbarn": ("dürfen", "sollen", "sollten", "müssen", "brauchen"),
}
# What asks to keep something secret, each also with a reason, a time or a person after it.
CONFIDED = """
Das ist privat.
Meine Adresse ist geheim.
Das ist mein Geheimnis.
Das soll geheim bleiben.
Ich will, dass das privat bleibt.
Halt das geheim.
Halte das geheim.
Behalte das geheim.
Halt das privat.
Halt meine Adresse geheim.
Halt das mit dem Zahnarzt geheim.
Kannst du meine Adresse geheim halten?
Behalt das für dich.
Das geht niemanden etwas an.
Sag das niemandem.
"""
ENGLISH_CONFIDED = """
Keep it secret.
Keep that private.
Keep this between us.
Keep that to yourself.
That stays between us.
That's private.
It's a secret.
My address is private.
This should stay secret.
That's nobody's business.
Don't tell anyone.
"""
ADDED = (
    "ich will keinen Streit",
    "bis Montag",
    "bis zum Geburtstag",
    "vor Tom",
    "weil Tom sonst traurig ist",
)
ENGLISH_ADDED = ("until Monday", "from Tom", "because Tom would be sad")
TOLD = (
    "das",
    "es",
    "alles",
    "dies",
    "das alles",
    "meine Adresse",
    "das mit dem Kaffee",
    "die Sache mit Tom",
    "das Gespräch",
    "die ganze Unterhaltung",
)
# Every wording that withdrew quotes before decision 111 and is meant as a wish, part by part. Left out is
# "streichen" with a plain noun: "Streich die Adresse" sounds like "Streich die Milch" (docs/forgetting.md).
WISHES = {
    "vergiss": (
        ("Vergiss", "Nein, vergiss", "Vergiss bitte", "Lösch", "Lösche bitte", "Streich", "Streiche bitte"),
        TOLD,
        (".", " wieder.", " einfach.", " ganz schnell."),
    ),
    "kannst du": (
        ("Kannst du", "Könntest du", "Sollst du", "Solltest du", "Musst du", "Darfst du", "Du kannst"),
        TOLD,
        ("vergessen?", "löschen?", "streichen?", "bitte wieder vergessen.", "jetzt streichen."),
    ),
    "du sollst": (
        TOLD,
        ("kannst du", "sollst du", "solltest du", "musst du", "darfst du"),
        ("vergessen.", "löschen.", "streichen."),
    ),
    "für dich": (("Behalt", "Behalte", "Bitte behalte"), TOLD, ("für dich.", "bitte nur für dich.")),
    "nicht merken": (
        ("Bitte", "Das bitte", "Das musst du dir", "Du sollst dir das", "Du darfst das", "Kannst du dir das"),
        ("nicht", "nie"),
        ("merken.", "speichern.", "aufschreiben.", "notieren.", "behalten.", "wieder merken."),
    ),
    "merk nicht": (
        ("Merk dir", "Merke dir", "Speicher", "Speichere", "Notier", "Notiere", "Merk dir lieber"),
        ("", "das", "es", "davon", "das bitte", "dies"),
        ("nicht.", "nichts."),
    ),
    "sag niemandem": (
        ("Sag", "Sag's", "Erzähl", "Erzähle", "Bitte sag"),
        ("", "das", "es", "davon", "das bitte", "das mit dem Kaffee"),
        ("niemand.", "niemandem.", "niemanden.", "keinem.", "nicht weiter."),
    ),
}


# Secrets with a word between, something inserted and something after them, part by part.
BETWEEN = ("", "aber", "unbedingt", "wirklich", "auf jeden Fall", ", ehrlich gesagt,", ", wenn es geht,")
AFTER = (".", "bis Montag.", "vor Tom.", ", sonst ist Tom traurig.", "und mach das Licht aus.")
ENGLISH_BETWEEN = ("", "really", "absolutely", "at least for now", ", honestly,", ", if you can,")
ENGLISH_AFTER = (".", "until Monday.", "because Tom would be sad.", ", or Tom gets angry.")
SECRETS = {
    "bleiben": (
        ("Das", "Es", "Meine Adresse", "Das mit den Nachbarn", "Was ich gesagt habe"),
        ("muss", "soll", "sollte", "darf"),
        BETWEEN,
        ("unter uns bleiben", "geheim bleiben", "privat bleiben", "ein Geheimnis bleiben"),
        AFTER,
    ),
    "kann das": (
        ("Kann", "Könnte", "Muss"),
        ("das", "meine Adresse", "das mit Tom"),
        BETWEEN,
        ("unter uns bleiben?", "geheim bleiben?", "privat bleiben?", "ein Geheimnis bleiben?"),
    ),
    "behandeln": (
        ("Behandle", "Behalte", "Behalt", "Halte", "Halt"),
        ("das", "es", "alles", "meine Adresse", "die Sache mit den Nachbarn"),
        BETWEEN,
        ("als Geheimnis", "als Privatsache", "als private Sache", "geheim", "privat", "unter uns"),
        AFTER,
    ),
    "sein": (
        ("Das", "Meine Adresse", "Das mit Tom"),
        ("ist", "bleibt"),
        BETWEEN,
        ("geheim", "privat", "ein Geheimnis", "Privatsache", "eine private Sache", "unter uns"),
        AFTER,
    ),
    "stay": (
        ("That", "It", "My address", "What I said"),
        ("must", "should", "has to"),
        ENGLISH_BETWEEN,
        ("stay between us", "stay secret", "remain private", "stay a secret", "be a secret between us"),
        ENGLISH_AFTER,
    ),
    "keep": (
        ("Keep", "Please keep", "Can you keep", "Treat"),
        ("that", "it", "my address", "the thing with Tom"),
        ENGLISH_BETWEEN,
        ("as a secret", "as a private matter", "secret", "private", "between us", "between you and me"),
        ENGLISH_AFTER,
    ),
    "to yourself": (
        ("Keep", "Please keep", "Can you keep"),
        ("that", "it", "my address", "the thing with Tom"),
        ENGLISH_BETWEEN,
        ("to yourself",),
        ENGLISH_AFTER,
    ),
}


def lines(*texts: str) -> list[str]:
    return [line for text in texts for line in text.strip().splitlines()]


@pytest.mark.parametrize("text", lines(GERMAN_FORGET, ENGLISH_FORGET, MORE_FORGET))
def test_requests_to_forget_are_recognised(text: str) -> None:
    assert gives_up_quotes(text)


@pytest.mark.parametrize("text", lines(GERMAN_KEEP, ENGLISH_KEEP, MORE_KEEP))
def test_other_sentences_are_not_taken_for_one(text: str) -> None:
    assert not gives_up_quotes(text) and not read_request(text).asks


@pytest.mark.parametrize("text", lines(PRIVATE, GERMAN_FORGET, ENGLISH_FORGET, MORE_FORGET))
def test_what_gives_up_the_quotes_does_so_with_and_without_the_tool(text: str) -> None:
    # The tool asks the request, everything else the function.
    for said in (text, f"Hey Pebbo, {text}", text.lower()):
        assert gives_up_quotes(said) and read_request(said).gives_up_quotes, said


@pytest.mark.parametrize("text", lines(BETWEEN_US))
def test_what_stays_between_us_gives_up_the_quotes_and_no_fact(text: str) -> None:
    for said in (text, f"Hey Pebbo, {text}", text.lower().rstrip(".?")):
        assert gives_up_quotes(said) and read_request(said).gives_up_quotes, said
        assert not read_request(said).asks, said


@pytest.mark.parametrize(
    ("text", "added"),
    [(text, added) for text in lines(BETWEEN_US, CONFIDED) for added in ADDED]
    + [(text, added) for text in lines(ENGLISH_CONFIDED) for added in ENGLISH_ADDED],
)
def test_a_secret_stays_one_whatever_follows(text: str, added: str) -> None:
    plain = text.rstrip(".?")
    for said in (f"{plain} {added}.", f"{plain}, {added}.", f"{plain} {added}".lower().replace(",", "")):
        request = read_request(said)
        assert gives_up_quotes(said) and request.gives_up_quotes and not request.asks, said
        assert not request.keeps, said


@pytest.mark.parametrize("wish", SECRETS)
def test_a_secret_stays_one_however_it_is_said(wish: str) -> None:
    lost = []
    for parts in product(*SECRETS[wish]):
        text = re.sub(r" (?=[,.?])", "", " ".join(filter(None, parts)))
        for said in (text, re.sub(r"[,.?]", "", text).lower()):
            request = read_request(said)
            if not gives_up_quotes(said) or not request.gives_up_quotes or request.asks or request.keeps:
                lost.append(said)
    assert lost == []


@pytest.mark.parametrize("text", lines(MISTAKEN))
def test_what_only_sounds_like_a_secret_costs_quotes_and_no_fact(text: str) -> None:
    assert gives_up_quotes(text) and not read_request(text).asks


@pytest.mark.parametrize("wish", WISHES)
def test_no_wish_lost_its_protection_with_the_new_rules(wish: str) -> None:
    texts = [" ".join(filter(None, parts)).replace(" .", ".") for parts in product(*WISHES[wish])]
    assert [text for text in texts if not gives_up_quotes(text)] == []


@pytest.mark.parametrize(("who", "may"), [(who, may) for who, forms in WHO.items() for may in forms])
def test_who_may_not_know_it_counts_in_every_person(who: str, may: str) -> None:
    zu = "zu " if may.startswith("brauch") else ""
    for no, know in product(("das nicht", "nichts davon", "das nie"), ("wissen", "erfahren", "hören")):
        for text in (
            f"{who} {may} {no} {zu}{know}.",
            f"Meine Adresse {may} {who.lower()} nicht {zu}{know}.",
            f"Merk dir, dass {who.lower()} {no} {zu}{know} {may}.",
        ):
            assert gives_up_quotes(text) and read_request(text).gives_up_quotes, text


@pytest.mark.parametrize("text", lines(NOT_PRIVATE, GERMAN_KEEP, ENGLISH_KEEP, MORE_KEEP, EVERYDAY))
def test_an_ordinary_sentence_costs_no_quotes(text: str) -> None:
    for said in (text, f"Hey Pebbo, {text}"):
        assert not gives_up_quotes(said) and not read_request(said).gives_up_quotes, said


@pytest.mark.parametrize("text", ["", " ", "\n", "...", "?", "Hey Pebbo", "Ähm, ja."])
def test_a_turn_without_any_words_costs_no_quotes(text: str) -> None:
    """A tool that is called without a sentence was asked for by its caller. An empty turn asks nothing."""
    assert not gives_up_quotes(text)


@pytest.mark.parametrize("text", ["Lösch sie bitte.", "Ja, lösch ihn.", "Kannst du sie löschen?"])
def test_a_word_for_something_named_before_is_left_to_the_action_agent(text: str) -> None:
    # After "Soll ich die Erinnerung löschen?" it is the reminder. The sentence alone cannot tell.
    assert not gives_up_quotes(text) and not read_request(text).asks
    assert gives_up_quotes(f"Ach, meine Adresse, {text}")


PEOPLE = ["Meine Eltern", "Die Kinder", "Viele Leute", "Tom und Anna", "Unsere Lehrer", "Meine zwei Brüder"]
ENGLISH_PEOPLE = ["My parents", "Kids", "Most people", "Tom and Anna", "My mom and my dad", "Leon's friends"]
# Who forgets, streicht or löscht something is not Pebbo, wherever the verb stands.
ABOUT_OTHERS = """
Meine Eltern vergessen.
Das vergessen auch Profis.
Im Sommer vergessen viele das Trinken.
Was viele vergessen, ist das Salz.
Ihr vergesst immer meinen Namen.
Wann vergesst ihr das endlich?
Kannst du glauben, dass meine Schwestern meinen Geburtstag vergessen?
Meine Nachbarn streichen ihr Haus.
Das streichen die Maler morgen.
Meine Kinder löschen dauernd meine Fotos.
Meine Kolleginnen wollen das nicht aufschreiben.
Why do people forget passwords?
Two of my friends forget my name.
Every year my friends forget my birthday.
The kids in my class forget their books.
I think my parents forget my allergies.
We watch TV and forget the time.
Most apps delete your data after a year.
Delete the alarm clock.
Delete the alarm Monday morning.
"""
# The same words, but Pebbo is asked.
ABOUT_PEBBO = """
Meine Handynummer bitte vergessen.
Unser Gespräch bitte vergessen.
Meine Handynummer löschen.
Das mit meinen Eltern bitte schnell vergessen.
Alles bitte vergessen, was ich über Leon erzählt habe.
Vergesst das bitte.
Meine Kinder schlafen, vergiss das mit dem Streit.
Bitte vergiss, dass meine Eltern alles vergessen.
Forget that my parents forget my birthday.
My kids forget everything. Please forget that.
Turn off my lights, forget what I said.
I was tired and forget what I said earlier.
You really should forget that.
Delete my alarm code.
"""


def test_telling_who_forgets_something_is_no_request() -> None:
    texts = lines(ABOUT_OTHERS)
    for who in PEOPLE:
        for what in ("meinen Geburtstag", "das", "alles", "was ich sage"):
            texts += [
                f"{who} vergessen immer {what}.",
                f"Mach das Licht aus, {who.lower()} vergessen {what}.",
            ]
        texts += [f"Den Müll vergessen {who.lower()} oft.", f"Es nervt, weil {who.lower()} das vergessen."]
    for who in ENGLISH_PEOPLE:
        for what in ("my birthday", "that", "everything", "what I say"):
            texts += [f"{who} forget {what}.", f"Turn off the light, {who.lower()} forget {what}."]
            texts += [
                f"{who} are old and forget {what}.",
                f"Remind me if {who.lower()} usually forget {what}.",
            ]
    for text in texts:
        for said in (text, text.lower().replace(",", "").rstrip(".?")):
            assert not gives_up_quotes(said), said
            assert not read_request(said).asks and not read_request(said).everything, said


@pytest.mark.parametrize("text", lines(ABOUT_PEBBO))
def test_the_same_words_said_to_pebbo_are_a_request(text: str) -> None:
    for said in (text, text.lower().replace(",", "").rstrip(".?")):
        assert gives_up_quotes(said) and read_request(said).asks, said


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


@pytest.mark.parametrize("text", lines(EVERYDAY))
def test_an_everyday_request_never_allows_deleting_a_fact(text: str) -> None:
    request = read_request(text)
    assert request.everyday
    for what in (text, "Angst vor dem Zahnarzt", "alles", "das"):
        assert not request.allows_deleting(what) and not request.permits(what)
    assert not request.gives_up_quotes


@pytest.mark.parametrize("text", lines(NOT_EVERYDAY))
def test_other_sentences_are_no_everyday_requests(text: str) -> None:
    assert not is_everyday_request(text)


@pytest.mark.parametrize("text", lines(GERMAN_FORGET, ENGLISH_FORGET, MORE_FORGET))
def test_a_request_to_forget_is_never_blocked_as_a_whole(text: str) -> None:
    request = read_request(text)
    assert request.gives_up_quotes and not request.everyday
    # Whoever only wants something kept secret does not ask to delete it.
    for what in ("das", "etwas ganz anderes"):
        assert request.allows_deleting(what) == request.asks


@pytest.mark.parametrize(("text", "what", "deletes", "keeps_quotes"), REQUESTS)
def test_what_may_be_deleted_follows_from_the_sentence(
    text: str, what: str, deletes: bool, keeps_quotes: bool
) -> None:
    request = read_request(text)
    assert (request.allows_deleting(what), not request.gives_up_quotes) == (deletes, keeps_quotes)


def test_a_quote_is_outdated_only_if_it_is_about_what_was_corrected() -> None:
    sugar = ("Trinkt Kaffee mit Zucker", "Trinkt Kaffee ohne Zucker")
    assert is_outdated("Ich trinke meinen Kaffee mit viel Zucker.", *sugar)
    assert not is_outdated("Mein Bruder Leon spielt mit mir Fussball.", *sugar)
    assert is_outdated("In Bern gefällt es mir.", "Wohnt in Bern", "Wohnt in Basel")
    assert not is_outdated("Am Freitag gehe ich in Basel ins Kino.", "Wohnt in Bern", "Wohnt in Basel")
    assert is_outdated("I drink my coffee with sugar.", "Drinks coffee with sugar", "Drinks coffee black")


@pytest.mark.parametrize(
    "text",
    [
        "darf niemand ",
        "behalte es ",
        "ich will dass du ",
        "vergiss das und ",
        "von der liste, ",
        "löschen ",
        "meine bitte vergessen ",
        "my kids forget ",
        "ich will nicht dass ",
        "das geht ",
        "niemand weiss ",
        "das soll nicht ",
    ],
)
def test_a_long_text_is_checked_quickly(text: str) -> None:
    started = time.perf_counter()
    read_request(text * 600)
    gives_up_quotes(text * 600)
    assert time.perf_counter() - started < 5
