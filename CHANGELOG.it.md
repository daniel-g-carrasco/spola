# Note di versione

Le modifiche di Spola in italiano, dalla versione più recente: le stesse
voci di CHANGELOG.md, scritte per chi usa il programma. La finestra
dell'aggiornamento le mostra quando la lingua è l'italiano (dalla 0.3.54;
per le versioni precedenti fa fede CHANGELOG.md, in inglese).

## [Unreleased]

## [0.3.56] - 2026-12-17

### Aggiunte
- Puoi usare il terminale mentre Spola resta aperta. Controlla lo stato in tempo reale, modifica esclusioni e preferenze, risolvi i conflitti e gestisci copie conservate, link condivisi e accessi alle cartelle. Per gli script usa `--json`. Su Windows trovi `Spola-cli.exe` accanto a `Spola.exe`.
- Usa `preview` per esaminare un allineamento o una sincronizzazione fermata dai controlli di sicurezza. Passa il codice monouso con `--confirm`. Spola ricontrolla il piano e si ferma se è cambiato.

### Correzioni
- Dopo una modifica alle esclusioni, Spola ricorda anche al riavvio che la cartella richiede un nuovo allineamento. In questo caso evita di proporre la ripresa da un vecchio elenco di file.

## [0.3.55] - 2026-12-16

### Correzioni
- Se Spola non riesce a leggere una cartella locale, elenca i percorsi bloccati e li ricontrolla in background. Le altre coppie possono continuare a sincronizzarsi. La sincronizzazione ordinaria riprende quando torna l’accesso e i controlli di sicurezza lo consentono.
- Spola verifica il rifiuto dell’accesso al conto prima di chiedere una nuova password per applicazioni. Se Koofr nega l’accesso a una cartella, Spola riprova le operazioni sicure a intervalli crescenti.
- Un’anteprima incompleta non si può confermare. Se la verifica fallisce, Spola non segnala più che tutti i file coincidono.

### Modifiche
- La scheda della cartella mostra l’avanzamento dell’anteprima in background. «Mostra anteprima» riapre lo stesso confronto. Durante l’anteprima i file restano invariati.
- La finestra di riparazione mostra entrambe le possibilità e spiega quando potrebbero tornare i file eliminati. Il tasto Invio seleziona «Non ora».

## [0.3.54] - 2026-12-07

### Correzioni

- Il testo per le segnalazioni non mostra più il nome della cartella home in nessuna delle sue forme.
- Un clic sull'icona di Spola nel pannello porta la finestra davanti anche su Wayland, quando è su un altro spazio di lavoro o dietro altre finestre.

### Modifiche

- La finestra dell'aggiornamento mostra in italiano le note della nuova versione quando la lingua è l'italiano: da questa versione la release le porta con sé.
- La riga di comando elenca ciò che farebbe una sincronizzazione nello stesso ordine e con le stesse parole del riepilogo della finestra: prima i caricamenti e gli scaricamenti, poi gli spostamenti e le eliminazioni.
