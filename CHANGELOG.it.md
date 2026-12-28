# Note di versione

Le modifiche di Spola in italiano, dalla versione più recente: le stesse
voci di CHANGELOG.md, scritte per chi usa il programma. La finestra
dell'aggiornamento le mostra quando la lingua è l'italiano (dalla 0.3.54;
per le versioni precedenti fa fede CHANGELOG.md, in inglese).

## [Unreleased]

## [0.3.59] - 2026-12-29

### Modifiche

- Il collegamento al sito in Spola e nel plugin per Noctalia apre spola.neitela.com.

## [0.3.58] - 2026-12-19

### Correzioni
- Le cartelle che una sincronizzazione non riesce a leggere sono elencate una per riga. Ogni riga ha un pulsante per aprire la cartella superiore. «Copia percorsi» conferma la copia e lascia aperto l’elenco.
- Quando riduci i giorni di conservazione, le Preferenze dicono se le copie conservate sono cambiate nel frattempo o se non è stato possibile leggerle. Il messaggio compare nelle Preferenze.
- Spola avvisa con una notifica quando non può avviarsi perché un comando sta ancora lavorando sul suo profilo, o perché la cartella delle impostazioni non può essere riservata. Prima si chiudeva senza dire nulla.
- Quando Koofr non accetta più la password per applicazioni salvata, la pagina di accesso nomina l’account e chiede solo una nuova password per applicazioni.
- Spola segnala quando il gestore dei file non si apre, invece di ignorarlo.
- Un’anteprima incompleta ha una sola azione «Riprova».

### Modifiche
- Puoi aprire il registro degli errori dal menu principale. Per gli errori gestiti, Spola registra l’operazione e il tipo di errore senza il testo dell’eccezione.
- Su Windows le Preferenze si adattano allo spazio disponibile e Spola impedisce l’installazione degli aggiornamenti mentre sincronizza.
- Se una modifica fallisce, l’interruttore nelle Preferenze torna al valore effettivo.
- Durante la preparazione di un’anteprima, la pagina della cartella mostra la rotellina e il conteggio, senza una seconda barra di avanzamento.
- Su Windows, prima di scaricare un aggiornamento Spola controlla la dimensione dichiarata e lo spazio libero sul disco.

## [0.3.57] - 2026-12-17

### Correzioni
- Con Spola chiusa, un cambio di rete durante un comando non avvia più la sincronizzazione delle altre cartelle.
- Quando cambi account Koofr, Spola scarta le risposte tardive sulla condivisione e ferma le richieste successive della sessione precedente.
- Se riduci i giorni di conservazione, Spola verifica quali copie hai esaminato prima di rimuoverle.
- Spola protegge i dettagli degli errori imprevisti dei comandi nell’uscita del terminale e nei registri. Gli script possono riconoscerli dal codice `command_failed`.

### Sicurezza
- Spola include rclone 1.76.1. Prima della firma vengono controllati gli avvisi di sicurezza e i binari inclusi. Entrambi i pacchetti contengono un inventario dei componenti.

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
