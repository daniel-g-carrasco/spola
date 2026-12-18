# Spola: documento di progetto

Stato: **approvato** il 2026-10-10 (fase 1). Data: 2026-10-10. Nome: **Spola** (scelto il 2026-10-10: "fare la spola", e la spola del telaio che porta il filo da un lato all'altro). App ID `io.github.daniel_g_carrasco.spola`. Koofr compare solo nella descrizione ("Sincronizza le tue cartelle con Koofr", "Non affiliato a Koofr").

Legenda delle fonti: **[V]** verificato (sorgente, documentazione primaria o prova su questa macchina), **[I]** dedotto, da confermare con una prova. Le prove e i comandi sono nell'appendice A.

## 0. In breve

- **Motore: `rclone bisync`**, un processo per ogni esecuzione e per ogni coppia, non un `rclone rcd` di lunga durata. Il motivo principale è la sicurezza: via API rc il limite alle cancellazioni vale 0% se non lo si passa (difetto aperto, PR rclone #10015) e non esiste un arresto pulito del singolo job. rclone è compilato dai sorgenti nel manifest Flatpak (versione minima 1.75.2).
- **Nessun motore scritto da noi.** Lo stato di "sincronizzato" si legge dagli elenchi che bisync stesso scrive.
- **Protezioni a strati**: controllo d'identità della cartella radice prima di ogni giro, limite alle cancellazioni più stretto del default, copie di riserva locali di tutto ciò che viene cancellato o sovrascritto, conflitti sempre con entrambe le versioni conservate, nessun `--resync` automatico, anteprima `--dry-run` obbligatoria per ogni operazione di riparazione o di primo allineamento.
- **App**: Python, GTK 4 + libadwaita, un unico processo `Adw.Application` che resta vivo in background (portale Background, `hold()`), con icona StatusNotifierItem scritta in Python puro e servizio D-Bus per Nautilus.
- **Nautilus**: estensione nautilus-python che risponde solo da una cache in memoria e chiede gli stati al servizio D-Bus per cartella, in modo asincrono. Emblemi sulle cartelle e sui file, con icone nostre (il tema Adwaita 50 non ha emblemi adatti).
- **Flatpak**: runtime GNOME 50, accesso statico alla home (il portale documenti non segnala le modifiche fatte da altri programmi), tray tramite `org.kde.StatusNotifierWatcher`, password nel portachiavi tramite il portale Secret, nessun altro permesso.

## 1. Obiettivi e limiti

Obiettivi: sostituire Koofr Desktop per l'uso quotidiano su Margine OS (GNOME e Lucciola), con sincronizzazione a due vie affidabile, stato leggibile, tray che non disturba Noctalia, emblemi in Nautilus, distribuzione tramite repository Flatpak proprio.

Fuori dal progetto, almeno all'inizio: unità di rete o montaggio virtuale stile "file su richiesta" (rclone mount); account multipli; dispositivi Koofr diversi dallo storage principale (mount Dropbox o Google collegati in Koofr); versioni per Windows o macOS; Flathub.

## 2. Il punto di partenza

**Koofr Desktop oggi** [V]: 16 coppie configurate in `~/.koofr/config.json`, tutte con lo stesso `mountId`, tutte sotto `~/data` più `~/scratch/Elettrico`; una in pausa (`data/imports`). Ogni coppia ha `useTrash: true`, cioè il client tiene un cestino locale `SyncTrash/` dentro la cartella sincronizzata (oggi `data/work/SyncTrash` occupa 8,4 GB in 9.683 voci). Lo stato di Koofr Desktop è in database SQLite in `~/.koofr/syncdb/`.

**Dimensioni** [V], misurate sulle cartelle locali:

| Coppia | Voci | Cartelle | Spazio |
|---|---:|---:|---:|
| data/imports (in pausa) | 213.723 | 22.551 | 628 GB |
| data/work | 59.501 | 8.308 | 172 GB |
| data/projects | 42.442 | 4.275 | 6,5 GB |
| data/media/photos/camera-roll | 9.151 | 12 | 48 GB |
| scratch/Elettrico | 8.157 | 696 | 31 GB |
| le altre 11 insieme | circa 6.700 | circa 900 | circa 59 GB |

Senza `imports`: circa 135.000 voci, circa 15.000 cartelle, circa 330 GB. La cartella singola più affollata è `camera-roll` con 7.752 voci, seguita da una cartella di `data/work` con 1.752. Limite inotify della macchina: 271.718 osservazioni per utente [V], cioè abbastanza anche includendo `imports`. Il filesystem è btrfs.

**Sull'host ci sono già** [V]: rclone 1.74.3, Nautilus 50.3, nautilus-python 4.1.0 (arriva solo come dipendenza di `nautilus-gsconnect`, non è dichiarato dall'immagine di Margine), estensione AppIndicator attiva nella sessione GNOME, gnome-keyring attivo anche sotto niri.

## 3. Architettura

```
 ┌──────────────────────────── Flatpak (sandbox) ─────────────────────────────┐
 │  Processo app (Python, Adw.Application, sempre vivo con hold())             │
 │                                                                             │
 │   Finestra GTK ◄──┐                                                         │
 │                   │        ┌──────────────┐     ┌──────────────────────┐    │
 │   Tray SNI ◄──────┼────────┤ Modello di   │◄────┤ Pianificatore        │    │
 │   (Gio.DBus)      │        │ stato        │     │ (coda, debounce,     │    │
 │                   │        │ (per coppia  │     │  timer, rete, pausa) │    │
 │   Servizio D-Bus ◄┘        │  e percorso) │     └──────────┬───────────┘    │
 │   <app-id>.Sync1           └──────▲───────┘                │ avvia          │
 │                                   │ eventi JSON            ▼                │
 │   Monitor file (inotify) ─────────┘             rclone bisync (figlio,      │
 │   Portachiavi (portale Secret)                   uno per giro)              │
 └───────────────────────────────────────────────────────────┬────────────────┘
        ▲ D-Bus di sessione                                   │ HTTPS
        │                                                     ▼
 Estensione nautilus-python (host)                       API Koofr
```

Un solo processo Python contiene tutto: interfaccia, tray, servizio D-Bus, monitor dei file, pianificatore. rclone gira come processo figlio, uno per esecuzione. La scelta di un processo unico (invece di un demone separato dall'interfaccia) segue lo schema GNOME standard: la finestra si chiude e l'app resta in background, "Esci" la termina davvero. È più semplice da impacchettare e da attivare via D-Bus, e se il processo cade non si perdono dati: rclone ha già i suoi meccanismi di ripresa (`--recover`).

### Moduli previsti

Questa è la tabella del progetto iniziale (ottobre 2026), tenuta com'era. I moduli di oggi, strato per strato, sono nell'**appendice AQ**, che li nomina tutti (la prova `tests/test_progetto_moduli.py` fallisce se un file di `src/spola` non c'è).

Le app esistenti (p7m-extractor, pdf-cropper) sono un file Python unico. Qui le parti sono troppe (motore, stato, D-Bus, tray, interfaccia) e conviene un pacchetto, mantenendo il resto delle convenzioni: nessuna dipendenza Python esterna oltre a PyGObject, gettext con `po/` e `tools/compile_po.py`, test eseguibili con `python tests/...`, CLI accanto alla GUI.

| Modulo | Compito |
|---|---|
| `config.py` | coppie e preferenze in JSON (`$XDG_CONFIG_HOME/<app>/pairs.json`), scrittura atomica |
| `secrets.py` | password per applicazioni nel portachiavi (libsecret) |
| `rclone.py` | costruzione dei comandi (lista di opzioni ammesse, mai quelle vietate), lettura del log JSON, codici d'uscita, SIGINT |
| `preflight.py` | controlli prima di ogni giro e prima di aggiungere una coppia |
| `scheduler.py` | coda globale, debounce, intervalli, pausa per rete a consumo o risparmio energetico |
| `watcher.py` | monitor ricorsivo (un `Gio.FileMonitor` per cartella) |
| `listings.py` | lettura degli elenchi `.lst` di bisync |
| `state.py` | stato per coppia e per percorso, aggregazione sulle cartelle |
| `conflicts.py` | individuazione e risoluzione dei conflitti |
| `dbus_service.py` | interfaccia `<app-id>.Sync1` |
| `tray.py` | StatusNotifierItem e `com.canonical.dbusmenu` in Python puro |
| `portal.py` | portale Background |
| `ui/` | finestra, accesso, aggiunta coppia, conflitti, preferenze |
| `cli.py` | `status`, `pairs`, `sync --dry-run`, utile per prove senza GUI |
| `nautilus/` | l'estensione, file Python separato installato sull'host |

## 4. Scelta del motore

### 4.1 Perché rclone bisync

- bisync è **stabile dalla 1.71** (agosto 2025), non più beta [V, changelog rclone]. Il backend Koofr non compare tra quelli con problemi noti [V].
- Ha già le protezioni che servono: limite percentuale alle cancellazioni, controllo dei file sentinella, cartelle di backup per lato, conflitti con entrambe le versioni, ripresa dopo interruzione (`--recover`), arresto pulito con SIGINT, codice d'uscita 7 per "serve riparazione" [V].
- Il backend Koofr usa la libreria ufficiale di Koofr, ha hash MD5 lato server, date di modifica, link pubblici, quota [V].
- L'esempio negativo è Celeste (GTK4 + rclone): aveva scritto un proprio algoritmo a due vie sopra rclone e ha accumulato segnalazioni di cancellazioni non propagate, file che ricompaiono, modifiche perse; il progetto è archiviato da novembre 2025 [V]. Conferma la regola: niente motori scritti da zero.

### 4.2 Un processo per giro, non `rclone rcd`

| | `rclone bisync` come processo figlio | `rclone rcd` + `sync/bisync` asincrono |
|---|---|---|
| Limite cancellazioni | default documentato (50%), noi lo passiamo sempre | se non passato vale **0%**; anche il dry-run globale viene ignorato (PR #10015 aperta) [V sorgente 1.75.2] |
| Arresto | SIGINT: arresto pulito di quella sola coppia, stato salvato | `job/stop` annulla il contesto: errore critico, elenchi da recuperare; SIGINT ferma tutti i job |
| Avanzamento | log JSON su stderr con l'elenco dei file in trasferimento, ogni secondo | stesse statistiche via `core/stats`, ma il log di bisync arriva solo alla fine, in un'unica stringa |
| Isolamento | un crash tocca una coppia | un crash ferma tutto e lascia più lock |
| Memoria | liberata a fine giro | perdite corrette solo nella 1.75.1 |

Scelta: **processo figlio**. Il costo di avvio (qualche decina di MB e un avvio di rclone per giro) è trascurabile rispetto al tempo di elenco dei file. Un `rcd` piccolo resta un'opzione futura solo per azioni rapide dell'interfaccia (sfogliare il cloud, quota, link), mai per la sincronizzazione.

### 4.3 Come si passa la configurazione

- Il remote si definisce con variabili d'ambiente del solo processo figlio: `RCLONE_CONFIG_KOOFR_TYPE=koofr`, `..._USER`, `..._PASSWORD` (offuscata con `rclone obscure -` via stdin). Mai nella riga di comando, che è leggibile da tutti in `/proc/<pid>/cmdline` [V].
- `--config` punta a un file inesistente dentro i dati dell'app, così rclone non legge mai l'eventuale `~/.config/rclone/rclone.conf` personale, che con l'accesso alla home sarebbe visibile.
- L'offuscamento di rclone è reversibile (chiave nel sorgente) [V]: la protezione vera è il portachiavi. La password per applicazioni di Koofr si può revocare da sola e non può cambiare le impostazioni dell'account.
- Il nome del remote resta sempre `koofr`: bisync lega gli elenchi al nome del remote, rinominarlo li farebbe perdere [V].

### 4.4 Opzioni di base per ogni giro

```
rclone bisync <locale> koofr:<remoto>
  --config <dati-app>/rclone-no.conf
  --workdir <dati-app>/bisync           # non ~/.cache, che può essere svuotata
  --max-delete <N>                      # sempre esplicito, vedi 5.3
  --backup-dir1 <backup locale>/<coppia>
  --conflict-resolve none --conflict-loser num --conflict-suffix conflict
  --suffix-keep-extension
  --compare size,modtime,checksum --slow-hash-sync-only
  --resilient --recover --max-lock 2m
  --filters-file <dati-app>/filters/<coppia>.txt
  --create-empty-src-dirs
  --use-json-log --stats 1s --stats-log-level NOTICE --color NEVER
  -v
```

Opzioni **mai** esposte né usate: `--delete-excluded` (legata a un caso di remote svuotato segnalato a marzo 2026), `--inplace` (lascia file parziali che il giro dopo prende per veri), `--copy-links` (sconsigliata da Koofr), `--force` automatico, `--resync` automatico.

`--compare size,modtime,checksum` con `--slow-hash-sync-only`: l'MD5 lato Koofr è gratuito (lo dà il server), quello locale si calcola solo per i file da copiare, non per tutti i 330 GB a ogni giro. È la combinazione consigliata dalla documentazione; il comportamento esatto con Koofr va provato sulla cartella di test [I].

### 4.5 rclone nel Flatpak

rclone pubblica a ogni versione un archivio ufficiale con tutte le dipendenze Go (`rclone-vX-vendor.tar.gz`, verificato per la 1.75.2) [V]. Il manifest usa due sorgenti `archive` con sha256 fisso e compila senza rete:

```
go build -mod=vendor -trimpath -tags noselfupdate \
  -ldflags "-s -X github.com/rclone/rclone/fs.Version=v1.75.2"
```

Serve Go 1.26 o più recente: l'estensione `org.freedesktop.Sdk.Extension.golang//25.08` ha Go 1.27.1 ed è compatibile con GNOME 50 [V]. Il binario completo pesa circa 60-70 MB [I]; in seguito si può ridurre con un `main.go` che importa solo i backend `koofr` e `local`. Aggiornare rclone sarà un'operazione ricorrente (arrivano spesso correzioni di sicurezza): Renovate o Dependabot possono aprire la PR con i nuovi sha256.

## 5. Flusso di sincronizzazione e sicurezza dei dati

### 5.1 Aggiunta di una coppia

Controlli bloccanti prima di salvare la coppia:

1. La cartella locale esiste, è una cartella vera (non un collegamento simbolico alla radice) e non si sovrappone a un'altra coppia (né dentro né sopra). Stesso controllo sul percorso remoto: niente `koofr:/data` insieme a `koofr:/data/work`.
2. La cartella non è già sincronizzata da Koofr Desktop: l'app legge `~/.koofr/config.json` e, se trova la stessa cartella in una coppia non in pausa, rifiuta. **Due motori sulla stessa cartella sono il modo più rapido per perdere dati.**
3. Nomi che Koofr non accetta [V]: oltre 255 caratteri per nome o 1023 per percorso, caratteri fuori dal piano base Unicode (quasi tutte le emoji), nomi che differiscono solo per maiuscole/minuscole nella stessa cartella (Koofr non distingue maiuscole e minuscole). rclone non li codifica e un file che non si può caricare è un errore critico di bisync, che si ripeterebbe a ogni giro [V/I]. L'app li elenca e propone di escluderli o rinominarli.
4. La radice non è una cartella pericolosa: mai la home stessa, `/`, una cartella di sistema o una che contiene la home; mai dentro o sopra `~/.var`, `~/.local`, `~/.config`, `~/.ssh`, `~/.gnupg`. Con l'accesso a tutta la home (punto 11) è l'unica barriera contro un errore di percorso, quindi è coperta da test.
5. Si registra l'identità della radice: dispositivo e inode della cartella locale, ID della coppia.

### 5.2 Primo allineamento

| Situazione | Cosa succede |
|---|---|
| Entrambe vuote | si scrivono gli elenchi iniziali, nessun trasferimento |
| Solo la locale ha file | `--resync` che carica tutto, dopo un'anteprima |
| Solo la remota ha file | `--resync` che scarica tutto, dopo un'anteprima |
| Entrambe con file | **anteprima obbligatoria** di `--resync --dry-run`: quanti file salgono, quanti scendono, quanti sono diversi e quale versione vince; l'utente conferma |

`--resync` non cancella mai nulla, fa l'unione dei due lati; con la modalità di default il lato locale vince sui file diversi [V]. Proposta: `--resync-mode newer` (vince il più recente) e la versione perdente finisce nel backup locale o resta nelle versioni precedenti di Koofr, così nemmeno qui si perde nulla in silenzio. Da verificare sulla cartella di test che `--backup-dir1` venga usata anche durante il resync [I].

**Rischio specifico di Koofr** [V]: Koofr non permette di cambiare la data di modifica di un file già caricato; rclone in quel caso cancella e ricarica il file. Se le date sul cloud dei file caricati da Koofr Desktop non coincidono con quelle locali, il primo allineamento potrebbe ricaricare centinaia di GB. Prima della migrazione va misurato su un campione (vedi 13, domanda 4).

### 5.3 Giro normale

Ogni giro, in quest'ordine:

1. **Controllo della radice** (nostro, prima di rclone): la cartella locale esiste, ha ancora lo stesso dispositivo e inode registrati, il percorso remoto esiste. Protegge dal caso classico del disco esterno non montato o della cartella rinominata, in cui il lato "vuoto" verrebbe preso per una cancellazione di massa. Se fallisce, la coppia va in errore e non si tocca nulla.
2. **Lock nostro** sulla coppia (`flock`), perché il lock di bisync ha una corsa nota (issue #9793) [V].
3. **rclone bisync** con le opzioni del punto 4.4.
4. **Esito**: 0 tutto bene; 1 errore non critico, si ritenta con attesa crescente; 7 errore critico, la coppia passa in "Riparazione necessaria" e si ferma; superamento di `--max-delete`, la coppia si ferma e chiede conferma.

**Limite alle cancellazioni.** Il default di bisync è 50% per lato [V], troppo largo per `data/work` (vorrebbe dire 30.000 file). Deciso: 10% per lato. Quando il limite scatta, l'app mostra l'elenco delle cancellazioni ottenuto con `--dry-run` e solo dopo una conferma esplicita ripete il giro con `--force`. Il percentuale da solo non basta per le cartelle piccole (in `templates` un solo file è il 33%): sotto le 50 voci il limite si applica in valore assoluto (soglia esatta da tarare con le prove).

**Dove finisce ciò che viene cancellato o sovrascritto:**

- Lato locale: `--backup-dir1` in una cartella di backup dell'app sullo stesso filesystem (spostamento istantaneo su btrfs). Pulizia automatica dopo 30 giorni, con dimensione visibile nelle preferenze. Per coppie su dischi esterni il backup va sullo stesso disco.
- Lato Koofr: Koofr ha il cestino (7 giorni gratis, 30 a pagamento) e le versioni precedenti (120 giorni gratis, 2 anni a pagamento, esclusi i file oltre 5 GB) [V, documentazione Koofr]. **Non è verificato che le cancellazioni fatte tramite API finiscano nel cestino**: va provato sulla cartella di test. Se non ci finiscono, si attiva `--backup-dir2` in una cartella nascosta su Koofr, a costo di spazio.

**Interruzioni.** Chiusura dell'app, logout o pausa mandano SIGINT: rclone smette di accodare, aspetta fino a 30 secondi i trasferimenti in corso e salva lo stato [V]. Un secondo segnale o la sospensione del computer a metà giro si recuperano con `--recover`. Sotto niri non si può impedire la sospensione (il portale Inhibit sotto niri gestisce solo l'inattività) [V], per questo ogni giro deve essere riprendibile; sotto GNOME l'app chiede di non sospendere durante un giro attivo.

**Riparazione.** Mai `--resync` automatico. "Ripara" esegue `--resync --dry-run`, mostra il riepilogo, chiede conferma, poi esegue il resync vero. Esiste anche "Verifica" (`--check-sync only`), che confronta gli elenchi senza trasferire nulla.

### 5.4 Quando parte un giro

- **Modifiche locali**: monitor inotify ricorsivo (un `Gio.FileMonitor` per cartella, aggiornato quando nascono o spariscono cartelle). Debounce: il giro parte dopo 10 secondi senza nuove modifiche, o al massimo dopo 2 minuti di modifiche continue. Le modifiche fatte da rclone stesso durante il giro vengono ignorate.
- **Modifiche remote** (aggiornato il 2026-10-10, vedi Appendice D): Spola interroga ogni minuto l'elenco delle attività di Koofr (`/api/v2.1/user/activity`) e sincronizza solo le coppie toccate; i giri fatti da Spola stessa si riconoscono dallo user agent di rclone, che contiene un identificativo dell'installazione. Con il feed funzionante il giro completo di sicurezza è ogni 60 minuti; se il feed non risponde si torna da soli al giro ogni 10 minuti. Provato su Koofr: un file caricato da fuori è arrivato in 56 secondi, i caricamenti di Spola non fanno ripartire giri.
- **Modifiche remote, prima versione del progetto**: rclone non ha un canale di notifiche per Koofr e il backend non ha elenchi ricorsivi rapidi (`ListR` assente) [V]. Si fa un giro periodico, proposta ogni 10 minuti, più uno all'avvio, al ritorno della rete e alla ripresa dalla sospensione. Ogni giro elenca entrambi i lati per intero: va misurato quanto costa elencare `data/work` su Koofr (domanda aperta 3).
- **Coda**: un giro alla volta su tutto l'account nell'MVP. In seguito al massimo due coppie in parallelo, mai sovrapposte.
- **Pausa automatica** su rete a consumo e in risparmio energetico (`Gio.NetworkMonitor` e `Gio.PowerProfileMonitor` funzionano via portale anche sotto niri) [V], disattivabile.

### 5.5 Esclusioni

Un file di filtri per coppia, nella sintassi di rclone. Valori di partenza: file temporanei (`~$*`, `.~lock.*#`, `*.part`, `*.crdownload`, `.goutputstream-*`, `*.swp`), `.Trash-*/`, `SyncTrash/` di Koofr Desktop, i file `.conflictN` in corso di risoluzione. Proposte da valutare: `node_modules/` (in `data/projects` ce ne sono 2).

bisync registra un'impronta del file dei filtri e, se il file cambia, pretende un resync [V]: è voluto, perché altrimenti i file appena esclusi sembrerebbero cancellati. L'interfaccia, quando si cambiano le esclusioni, avvia direttamente il percorso di riparazione con anteprima. I file esclusi non vengono mai cancellati né da una parte né dall'altra.

I collegamenti simbolici non vengono seguiti né sincronizzati (`--skip-links` lato locale) e in Nautilus appaiono come esclusi. Da confermare come si comporta oggi Koofr Desktop con i link [I].

### 5.6 Conflitti

Un conflitto è un file cambiato su entrambi i lati dall'ultimo giro. Con `--conflict-resolve none` bisync conserva entrambe le versioni su entrambi i lati, come `nome.conflict1.ext` (locale) e `nome.conflict2.ext` (remota) [V]. L'app:

- riconosce i conflitti dal log del giro e dai nomi dei file;
- li mostra in una vista dedicata: le due versioni con dimensione, data, provenienza, pulsanti per aprirle;
- permette di scegliere: tenere la locale, tenere la remota, tenere entrambe con nomi distinti;
- la versione scartata va nel cestino locale (`Gio.File.trash`) o nel cestino di Koofr, mai cancellata in modo definitivo;
- manda una notifica con azioni ("Mostra", "Tieni entrambe"), una sola per giro e non una per file.

## 6. Modello di stato

**Per coppia**, dal più grave al meno grave:

| Stato | Significato |
|---|---|
| Riparazione necessaria | errore critico di bisync o limite cancellazioni superato: ferma finché l'utente non decide |
| Errore | errore ripetibile (rete, autenticazione, radice mancante), con messaggio leggibile |
| Conflitti | ultimo giro riuscito ma con N conflitti aperti |
| In sincronizzazione | giro in corso: file, byte, velocità, file in trasferimento |
| In attesa | modifiche locali rilevate, giro in coda |
| In pausa | dall'utente, per rete a consumo, risparmio energetico, assenza di rete |
| Aggiornato | ultimo giro riuscito, con l'orario |

Lo stato globale (tray, titolo della finestra) è il più grave tra quelli delle coppie attive.

**Per percorso** (per gli emblemi), con priorità errore > conflitto > in sincronizzazione > in attesa > sincronizzato:

- *sincronizzato*: presente in entrambi gli elenchi dell'ultimo giro riuscito e non cambiato da allora;
- *in attesa*: segnalato dal monitor dopo l'ultimo giro;
- *in sincronizzazione*: tra i file del giro in corso (righe "queue copy" del log) o in trasferimento;
- *errore*: citato in un errore del giro;
- *conflitto*: ha un `.conflictN` aperto;
- *escluso*: corrisponde ai filtri o è un collegamento simbolico.

Gli elenchi di bisync (`*.path1.lst`) sono la fonte del "sincronizzato": nessun database nostro da tenere coerente. Il loro formato è interno a rclone, quindi è fissato dalla versione inclusa nel Flatpak e coperto da un test; un aggiornamento di rclone che lo cambia fa fallire la CI, non i dati. Lo stato delle cartelle si calcola nel processo dell'app, tenendo per ogni cartella i contatori degli stati dei figli (albero dei prefissi), così il calcolo è incrementale.

## 7. Interfaccia D-Bus

Il nome sul bus è l'app ID, che `Gio.Application` possiede già; un'app Flatpak può possedere il proprio ID e i sottonomi senza permessi aggiuntivi, e i processi dell'host possono chiamarla liberamente [V].

```
Nome:      <app-id>
Oggetto:   /io/github/daniel_g_carrasco/<app>/Sync
Interfaccia: <app-id>.Sync1

GetVersion() -> (u api)
GetRoots() -> a(ss)                     # (URI radice locale, ID coppia)
GetFolderStates(s dir_uri) -> a{su}     # nome figlio -> stato, una chiamata per cartella
GetStates(as uris) -> a{su}
SyncNow(s uri)
GetWebUrl(s uri) -> s                   # "Apri su Koofr"
CreateShareLink(s uri) -> s             # "Copia link di condivisione"
ShowWindow(s page)

signal StatesChanged(a{su})             # raggruppato, al massimo ogni 300 ms, include le cartelle madri
signal RootsChanged()
```

Gli stati sono interi (enumerazione documentata). Il numero di versione nel nome dell'interfaccia permette di cambiarla senza rompere un'estensione più vecchia. Il Flatpak esporta un file di attivazione D-Bus: "Sincronizza ora" dal menu di Nautilus può avviare l'app, mentre la semplice navigazione no (le chiamate per gli emblemi usano `DO_NOT_AUTO_START`).

## 8. Integrazione con Nautilus

### 8.1 Come Nautilus 50 mostra gli emblemi

[V, sorgente di Nautilus 50.3]: gli emblemi sono tornati con GNOME 43 come icone separate, non più sovrapposte all'icona del file. In vista a griglia stanno in una colonna larga 18 px accanto all'icona; in vista a elenco dopo il nome. Sono sempre a 16 px e attenuati. Non compaiono nella barra laterale né nella barra del percorso. Ne entrano 2-4 a seconda dello zoom, condivisi con quelli di Nautilus (preferiti, sola lettura, collegamento): **un solo emblema per file**.

`FileInfo.add_emblem` resta l'unica API, non deprecata. Il tema Adwaita 50 non ha emblemi simbolici utili (ha solo `important` e `system`; `emblem-synchronizing-symbolic` non esiste su questa macchina) [V]. Quindi icone nostre: SVG simbolici a 16 px che riempiono tutta la superficie (gli emblemi a "badge d'angolo" di Nextcloud risultano minuscoli), con le classi `success`/`warning`/`error` per il colore.

Emblemi previsti: sincronizzato (spunta discreta), in sincronizzazione (frecce circolari), in attesa (orologio), errore, conflitto, escluso (cerchio barrato). Da decidere se lo stato "sincronizzato" si mostra con la spunta o con nessun emblema (domanda aperta 6).

### 8.2 Prestazioni: perché si può fare anche sui file

[V, sorgente]: Nautilus chiama `update_file_info` per **tutti** i file della cartella aperta, uno alla volta, nel thread principale. Se la funzione aspetta qualcosa, Nautilus si blocca (caso MEGA); se usa la variante asincrona, in nautilus-python è difettosa (handle non inizializzato, issue #19 e #20 aperte). Il caso Insync (15.000 file, oltre un minuto per aprire la cartella) è il risultato di un'estensione lenta.

Il disegno che evita il problema:

1. `update_file_info` lavora solo in memoria: controlla se l'URI è sotto una radice, cerca nella cache, se c'è aggiunge un emblema, se non c'è annota la cartella e ritorna subito. Niente `stat`, niente `realpath`, niente D-Bus, mai `IN_PROGRESS`.
2. Alla prima assenza in una cartella parte **una** chiamata asincrona `GetFolderStates(cartella)`; alla risposta si riempie la cache e si chiama `invalidate_extension_info()` solo sui file che Nautilus ha davvero (`FileInfo.lookup_for_uri`). Il secondo passaggio trova tutto in cache.
3. Il segnale `StatesChanged` aggiorna la cache e invalida solo i file visibili.
4. La cache contiene stringhe, non oggetti `FileInfo` (Nextcloud tiene gli oggetti e la memoria cresce), con limite LRU per cartelle.
5. Se l'app non è in esecuzione l'estensione non mostra nulla e non rallenta nulla.

Stima [I]: per una cartella di 10.000 file, 0,2-0,5 secondi di lavoro distribuiti, e solo alla prima apertura. Va misurato su `camera-roll` (7.752 voci). **Se la misura risultasse cattiva**, la riserva è: emblemi solo sulle cartelle e sui file con stato diverso da "sincronizzato" (errore, conflitto, in corso), che sono pochi.

### 8.3 Menu contestuale

`get_file_items` e `get_background_items` costruiscono le voci dalla cache, solo dentro le radici: "Sincronizza ora", "Apri su Koofr", "Copia link di condivisione". Le azioni chiamano il servizio in modo asincrono. Il link viene messo negli appunti dall'estensione stessa, perché sotto Wayland l'app in background non ha il focus [I]. Attenzione: `rclone link` su Koofr ignora scadenza e revoca [V], quindi la revoca di un link va fatta dal sito di Koofr (o con una chiamata API diretta, più avanti). Il formato dell'URL per "Apri su Koofr" va verificato.

### 8.4 Installazione dell'estensione

L'estensione è un file Python che parla solo D-Bus. Proposta: la fornisce l'app stessa e, quando l'utente attiva "Integrazione con Nautilus" nelle preferenze, la copia in `~/.local/share/nautilus-python/extensions/` insieme alle icone degli emblemi in `~/.local/share/icons/hicolor/scalable/emblems/`, poi propone di riavviare Nautilus (`nautilus -q`). Così l'estensione è sempre allineata alla versione dell'app e funziona su qualunque distribuzione con nautilus-python.

L'immagine di Margine **non** deve installare anche lei l'estensione: nautilus-python 4.1.0 registra due volte un'estensione presente in due cartelle (corretto solo nella 4.2.0) [V]. All'immagine si chiede solo di dichiarare nautilus-python in modo esplicito, perché oggi c'è solo come dipendenza di GSConnect e sparirebbe con lui (per esempio al cambio di base). La modifica sarà una PR separata su `margine-image`, preparata nella fase 4.

Altri file manager (Nemo, Dolphin): da valutare dopo, come previsto.

## 9. Tray, background, notifiche

**Icona di stato** [V]: StatusNotifierItem scritto in Python con `Gio.DBusConnection` (non c'è libappindicator per GTK 4, e la libreria Ayatana nuova esporta i menu in un formato che Noctalia non legge). L'oggetto si registra sul nome univoco della connessione con `RegisterStatusNotifierItem("/StatusNotifierItem")`, che sia l'estensione AppIndicator di GNOME sia Noctalia accettano; così non serve possedere nomi `org.kde.*`. Quando il servizio del tray si riavvia (Noctalia ricaricato), l'app si registra di nuovo.

La lezione di Koofr Desktop, trasformata in regole e in un test:

- `IconName` usa icone dell'app installate nel Flatpak con nomi che iniziano con l'app ID (`<app-id>-synced-symbolic`, `-syncing-`, `-paused-`, `-error-`), che Flatpak esporta all'host e Noctalia ricolora. Niente file temporanei, niente pixmap rigenerati.
- `NewIcon` si emette **solo quando l'icona cambia davvero**, al massimo una volta ogni 500 ms. Il suggerimento con l'avanzamento (`NewToolTip`) al massimo ogni 2 secondi.
- Stato sempre `Active`: con `Passive` l'estensione AppIndicator nasconde l'icona.
- Test automatico: un minuto di inattività e un giro di sincronizzazione finto, contando i segnali sul bus; zero `NewIcon` a riposo.

Menu del tray: in cima lo stato e l'avanzamento (le stesse righe del suggerimento al passaggio del mouse), poi i sottomenu dei file in trasferimento e dei sincronizzati di recente, "Sincronizza ora", "Metti in pausa"/"Riprendi", "Apri Spola", "Esci".

**Background e avvio** [V]: `org.freedesktop.portal.Background.RequestBackground` con avvio automatico e riga di comando con `--background`. Il portale stesso scrive `~/.config/autostart/<app-id>.desktop`, sia sotto GNOME sia sotto niri. libportal non è nel runtime GNOME 50, quindi la chiamata si fa con `Gio.DBusProxy`. L'app fa `hold()` e offre l'azione `app.quit`, che GNOME usa per il pulsante di chiusura delle app in background e che ferma rclone in modo pulito. `SetStatus` (il messaggio sotto il nome nelle app in background di GNOME) sotto niri fallisce: si chiama e si ignora l'errore.

**Notifiche** [V]: `Gio.Notification` passa dal portale; sotto niri arrivano a Noctalia, ma va provato se Noctalia mostra i pulsanti. Solo per eventi che chiedono qualcosa: conflitti, riparazione necessaria, credenziali non valide, radice sparita. Nessuna notifica per i giri riusciti.

## 10. Credenziali

Accesso con indirizzo e password per applicazioni di Koofr (si crea da impostazioni dell'account, sezione password). La finestra di accesso spiega dove crearla e la verifica subito con `rclone about koofr:` (quota). La password va nel portachiavi con `Secret.password_store`. Dentro il Flatpak libsecret usa da sola il portale Secret: salva in un portachiavi cifrato dell'app in `~/.var/app/<app-id>/data/keyrings/`, la cui chiave sta in gnome-keyring sull'host [V]. Funziona anche sotto niri (gnome-keyring attivo, portale Secret configurato in `niri-portals.conf`) [V]. Non serve il permesso `org.freedesktop.secrets`.

Il token OAuth di Koofr Desktop non è riutilizzabile: per migrare serve comunque creare una password per applicazioni.

## 11. Permessi Flatpak

| Permesso | Perché |
|---|---|
| `--share=network` | rclone parla con Koofr; serve anche al portale che segnala la rete a consumo |
| `--socket=wayland` | finestra GTK |
| `--socket=fallback-x11`, `--share=ipc` | solo dove manca Wayland |
| `--device=dri` | rendering GTK 4 |
| `--talk-name=org.kde.StatusNotifierWatcher` | registrare l'icona del tray, senza possedere nomi altrui |
| `--filesystem=home` | vedi sotto |
| `--filesystem=/run/media` | coppie su dischi rimovibili (facoltativo) |

Non servono: `org.freedesktop.secrets` (portale Secret), `org.freedesktop.Notifications` (portale), `xdg-config/autostart` (lo scrive il portale Background), nessun `--own-name` (l'app ID è già concesso), nessun accesso a `org.freedesktop.Flatpak` (sarebbe un'uscita dalla sandbox).

**Il compromesso sulla home.** La soluzione ideale sarebbe concedere solo le cartelle scelte dall'utente tramite il portale documenti. Non funziona per un client di sincronizzazione [V]: sui percorsi del portale (`/run/user/1000/doc/...`, un filesystem FUSE) le modifiche fatte da altri programmi non generano eventi inotify (issue xdg-desktop-portal #567, aperta), ogni accesso passa dal demone del portale (lento su 100.000 file) e i percorsi non coincidono con quelli che vede Nautilus. Con un permesso statico, invece, inotify funziona e i percorsi sono identici a quelli dell'host (provato). Tutti i client di sincronizzazione su Flathub usano permessi statici: Nextcloud `host`, Dropbox `home`, Syncthing Tray `home`.

Scelta proposta: `--filesystem=home`. Serve anche a leggere `~/.koofr/config.json` per la migrazione e a installare l'estensione e le icone in `~/.local/share`. Chi vuole restringere può farlo con `flatpak override --user --nofilesystem=home --filesystem=~/data <app-id>`; l'app se ne accorge e segnala le coppie non raggiungibili invece di trattarle come vuote (è lo stesso controllo della radice del punto 5.3). Effetto collaterale da tenere presente: con la home visibile l'app vedrebbe anche `~/.config/rclone`, ed è il motivo per cui `--config` punta sempre a un file proprio.

**Cosa implica, provato** (sandbox del runtime GNOME 50 con `--filesystem=home`): l'app può leggere e scrivere tutta la home, compresi `~/.ssh`, `~/.gnupg`, `~/.local/share/keyrings` (file cifrati), `~/.koofr` con i token di Koofr Desktop e `~/.var/app` con i dati delle altre app Flatpak. Restano protetti `~/.local/share/flatpak` (vuota vista da dentro), tutto ciò che sta fuori dalla home (`/run/media` e `/mnt` non ci sono senza permesso apposito), i programmi dell'host (niente `flatpak-spawn --host`) e il bus di sessione, filtrato. Per i file, quindi, la sandbox non protegge più; protegge ancora per il resto. Rispetto a oggi è comunque un passo avanti: Koofr Desktop gira fuori da ogni sandbox, vede tutto il disco e parla liberamente col bus. Contromisure: radici pericolose vietate (punto 5.1), percorsi sempre assoluti e normalizzati prima di arrivare a rclone, test sulla costruzione dei comandi, nessuna operazione di cancellazione fatta dall'app fuori da rclone tranne lo spostamento nel cestino delle versioni scartate nei conflitti.

Deciso il 2026-10-10: `--filesystem=home`, con la possibilità di restringere a mano dopo.

## 12. Repository, test, distribuzione

Struttura, sul modello di p7m-extractor e pdf-cropper:

```
README.md, LICENSE (GPL-3.0-or-later dalla versione dopo la 0.3.47; MIT fino alla 0.3.47, come rclone)
src/<pacchetto>/          codice dell'app, in quattro strati dal 10/11/2026 (appendice AQ):
  core/                   la logica pura
  data/                   i formati non di Spola (gli elenchi di bisync)
  app/                    i servizi senza finestra (motore, rclone, Koofr, impostazioni, Windows)
  gui/                    le finestre e il tray
nautilus/                 estensione per Nautilus
data/                     .desktop, metainfo, icone app, icone di stato, emblemi, servizio D-Bus
po/                       traduzioni (sorgenti in inglese, italiano completo)
tests/                    test della logica e d'integrazione
tools/                    compile_po.py, flatpak_repo_files.py, make_sync_icons.py, make_icons.py
build-aux/flatpak/        manifest (rclone dai sorgenti + app)
site/                     sito del progetto (Cloudflare Pages, come pdf-cropper)
.github/workflows/        build.yml (test, flatpak), windows.yml (Windows), release.yml (il rilascio firmato, appendice BC),
                          test.yml, security.yml, rclone-advisories.yml
docs/                     questo documento e le note tecniche
```

**Test automatici:**

- Logica pura: costruzione dei comandi (le opzioni vietate non compaiono mai, `--max-delete` c'è sempre, la password non è mai negli argomenti), lettura del log JSON da registrazioni reali, lettura degli elenchi, aggregazione degli stati, controlli di `preflight` (sovrapposizioni, nomi con emoji, collisioni di maiuscole), debounce del pianificatore.
- Integrazione senza rete, in CI: bisync tra due cartelle locali con il rclone del progetto, scenari scritti apposta (modifica da un lato, cancellazione, conflitto, cancellazione di massa che deve fermarsi, disco "non montato", interruzione a metà con SIGINT, cambio dei filtri).
- Tray e D-Bus: un bus di sessione privato (`dbus-run-session`) per contare i segnali e provare l'interfaccia.
- Prova vera su Koofr, a mano: una cartella dedicata sul cloud (per esempio `/spola-test`) e una locale (`~/scratch/spola-test`), sempre prima in `--dry-run`.

**Distribuzione** (fase 6, dopo il via): repository Flatpak su GitHub Pages con lo stesso workflow e le stesse correzioni delle altre app (cartelle vuote di ostree ricreate dopo il clone), chiave GPG dedicata in `~/.config/<app>-flatpak/`, sito su Cloudflare Pages.

## 13. Rischi e domande aperte

### Rischi

| Rischio | Mitigazione |
|---|---|
| Cancellazione di massa per radice non montata o rinominata | controllo d'identità della radice prima di ogni giro, `--max-delete` stretto, backup locale |
| Due motori sulla stessa cartella (Koofr Desktop ancora attivo) | rifiuto della coppia se Koofr Desktop la sincronizza; migrazione che mette in pausa le coppie di Koofr Desktop |
| Ricaricamento completo per date diverse su Koofr | misura su un campione prima della migrazione; per le cartelle grandi eventuale `--compare size,checksum` |
| Nomi non accettati da Koofr che bloccano il giro | controllo preventivo e proposta di esclusione o rinomina |
| Elenchi di bisync rovinati da un crash o da una sospensione | `--recover`, riparazione sempre con anteprima, mai resync automatico |
| Formato degli elenchi cambiato da un nuovo rclone | versione di rclone fissata nel Flatpak, test in CI |
| Difetti di rclone (correzioni frequenti, anche di sicurezza) | aggiornamenti guidati da Renovate, scenari di integrazione a ogni aggiornamento |
| Nautilus rallentato dall'estensione | cache in memoria, misura su `camera-roll`, riserva con emblemi solo sulle cartelle |
| Cancellazioni via API non nel cestino di Koofr | prova sulla cartella di test; in caso, `--backup-dir2` su Koofr |
| Qualunque programma dell'utente può chiedere `CreateShareLink` via D-Bus | stesso utente, che potrebbe comunque leggere i file; si valuta una conferma nell'app per i link |
| Elenchi completi a ogni giro lenti sulle cartelle grandi | misura su `data/work`; intervallo remoto adattivo per coppia |

### Domande aperte

Decisioni da prendere:

Risposte del 2026-10-10: **sì a tutte** (la 1 dopo la spiegazione delle implicazioni, ora nel punto 11). Restano qui come promemoria di cosa è stato deciso.

1. **Accesso alla home** (`--filesystem=home`) con la spiegazione del punto 11: va bene, o si preferisce un insieme più stretto (`~/data`, `~/scratch` più le cartelle per estensione e icone) a costo di funzionare solo per queste cartelle?
2. **Limite alle cancellazioni**: 10% per lato, più una soglia assoluta per le cartelle piccole, va bene?
3. **Intervallo del controllo remoto**: 10 minuti come punto di partenza?
4. **Migrazione da Koofr Desktop**: si parte con una o due coppie piccole e poco importanti, `data/imports` resta per ultima. La misura delle date (punto 5.2) richiede di **leggere**, senza modificarli, i metadati di una cartella vera già sincronizzata (`rclone lsl`, sola lettura): serve il via esplicito.
5. **Remoto in caso di cancellazioni**: se le cancellazioni via API non finiscono nel cestino di Koofr, va bene una cartella di backup nascosta su Koofr che occupa spazio, con pulizia dopo 30 giorni?
6. **Emblema "sincronizzato"**: spunta discreta su tutto, o nessun emblema quando è tutto a posto (più pulito, meno rassicurante)?
7. **Cestino locale `SyncTrash/` di Koofr Desktop** (8,4 GB in `data/work`): escluso dalla sincronizzazione e lasciato lì da svuotare a mano, va bene?

Da verificare con prove, senza decisioni:

8. Comportamento di `--compare size,modtime,checksum --slow-hash-sync-only` con Koofr; uso di `--backup-dir1` durante il resync.
9. Tempo per elencare `data/work` su Koofr (solo lettura, rientra nel via del punto 4).
10. Formato dell'URL per "Apri su Koofr".
11. Pulsanti delle notifiche in Noctalia; icone di stato del tray in Noctalia e nell'estensione AppIndicator.
12. Emblemi con nomi esportati dal Flatpak al posto delle icone copiate in `~/.local/share/icons` (eviterebbe una copia).

Cosa serve da parte tua, alla fine della fase 3: creare una password per applicazioni di Koofr dedicata alle prove e decidere il nome della cartella di test sul cloud.

## Appendice A. Verifiche fatte

Comandi eseguiti su questa macchina (Lucciola 44, sessione niri), tutti in sola lettura:

| Cosa | Comando | Esito |
|---|---|---|
| Versione rclone | `rclone version` | v1.74.3 (l'ultima è la 1.75.2 del 2026-10-09) |
| Pacchetti Nautilus | `rpm -q nautilus nautilus-python` | nautilus-50.3, nautilus-python-4.1.0 |
| Origine di nautilus-python | `rpm -q --whatrequires nautilus-python` | solo `nautilus-gsconnect` |
| Emblemi nel tema | `find /usr/share/icons -iname 'emblem-*'` | Adwaita 50: solo `important` e `system` simbolici; niente `synchronizing-symbolic` |
| Runtime | `flatpak run --command=sh org.gnome.Platform//50 ...` | Python 3.13.15, libsecret 0.21.8 con typelib, nessun libportal |
| Estensione Go | `flatpak remote-ls flathub` | `Sdk.Extension.golang` 25.08 con Go 1.27.1 |
| Coppie di Koofr Desktop | lettura di `~/.koofr/config.json` con segreti oscurati | 16 coppie, 1 in pausa, `useTrash: true` |
| Dimensioni | `find` e `du` sulle cartelle | tabella del punto 2 |
| Limite inotify | `/proc/sys/fs/inotify/max_user_watches` | 271.718 |
| Estensione AppIndicator | `git grep` in `margine-image` | attiva nei default GNOME |
| inotify con permesso statico | `GFileMonitor` dentro una sandbox di prova con `--filesystem=<dir>` | eventi ricevuti, percorsi identici all'host |
| Portale Background sotto niri | `busctl` su `GetAppState` e `SetStatus` | `RequestBackground` ok, `SetStatus` fallisce |
| Portale Secret sotto niri | `busctl --user list`, `niri-portals.conf` | gnome-keyring attivo, portale configurato |
| Tray da Flatpak | `busctl` sul Watcher | EasyEffects (Flatpak, solo `--talk-name` del Watcher) registrato come `:1.78/StatusNotifierItem` |
| Rete e risparmio energetico | portale NetworkMonitor | risponde anche sotto niri |

Nessun comando ha toccato il cloud Koofr, `~/.config/rclone` o le cartelle sincronizzate (solo lettura di nomi e dimensioni).

## Appendice B. Fonti principali

- rclone bisync: https://rclone.org/bisync/ ; changelog https://rclone.org/changelog/ ; PR #10015, issue #9793, #9824, #9248; segnalazione forum di marzo 2026 sul remote svuotato.
- Backend Koofr: https://rclone.org/koofr/ e la tabella https://rclone.org/overview/ ; aiuto Koofr su nomi, cestino e versioni (koofr.eu/help).
- Nautilus 50.3: MR !870 (ritorno degli emblemi), !1490, !1983; nautilus-python issue #19, #20, MR !14 e !18.
- Flatpak e portali: docs.flatpak.org (conventions, sandbox-permissions, desktop-integration); xdg-desktop-portal 1.22.1 (`background.c`, issue #567); gnome-shell 50 `backgroundApps.js`; libsecret `secret-backend.c`.
- Esempi: Nextcloud `syncstate.py`, nautilus-dropbox, MEGA shell extension, Celeste, Rclone Shuttle (manifest Flathub).

## Appendice C. Fase 3 (MVP): cosa è verificato

Prove automatiche con rclone 1.74.3 tra due cartelle locali (`tests/test_bisync_integration.py`, `tests/test_engine.py`), quindi valide per la logica di bisync e di Spola ma non ancora per il backend Koofr:

- il primo allineamento in modalità `newer` copia ciò che manca da ciascuna parte, fa vincere la versione più recente e mette quella locale sostituita in `--backup-dir1` (la domanda 8 è confermata per il lato locale);
- i conflitti conservano entrambe le versioni con l'estensione al suo posto (`doc.conflict1.odt`, `doc.conflict2.odt`) grazie a `--suffix-keep-extension`;
- un file cancellato su Koofr finisce nel backup locale, in una cartella per ogni giro (un file sostituito due volte conserva entrambe le copie);
- cancellare il 25% dei file ferma il giro senza toccare nulla; i giri automatici restano fermi finché l'utente non conferma l'anteprima, poi il giro con `--force` applica le cancellazioni;
- bisync ha anche una protezione sua quando cambiano **tutti** i file di un lato ("all files changed"): Spola la tratta come il limite alle cancellazioni;
- un lato svuotato produce un errore critico (codice 7, "Riparazione necessaria"), mai una cancellazione dall'altra parte;
- una cartella sostituita (eliminata e ricreata, come un disco non montato) viene fermata da Spola prima di avviare rclone;
- due giri della stessa coppia non partono mai insieme (lock nostro);
- un giro interrotto con SIGINT si riprende al giro successivo senza riparazione;
- l'icona del tray non emette `NewIcon` a riposo e riduce 40 cambi rapidi a pochi segnali (`tests/test_tray.py`, bus D-Bus privato).

Misura su Koofr vero, in sola lettura (2026-10-10, `data/technology`, cartella sincronizzata da Koofr Desktop): 287 file su entrambi i lati, nessuna differenza di dimensione né di MD5, date di modifica uguali entro 1 ms su tutti i file. Koofr Desktop conserva quindi le date, e il primo allineamento di una cartella già sincronizzata non dovrebbe ricaricare nulla. L'elenco completo su Koofr ha richiesto 2,0 secondi per 112 cartelle: senza elenco ricorsivo rapido il tempo cresce con il numero di cartelle, quindi va misurato su `data/work` (8.308 cartelle) prima di fissare l'intervallo del controllo remoto.

Prove su Koofr vero, cartella di test `/spola-test` ⇄ `~/scratch/spola-test` (2026-10-10, rclone 1.74.3, riga di comando di Spola):

- accesso con password per applicazioni, verificato con la quota; password nel portachiavi;
- primo allineamento con anteprima: 23 file caricati, 2 scaricati, la versione locale più vecchia di `comune.txt` sostituita da quella su Koofr e conservata nel backup; poi `rclone check`: 0 differenze;
- giro normale con modifiche da entrambe le parti, una cancellazione locale propagata; 0 differenze;
- conflitto: restano entrambe le versioni su entrambi i lati (`appunti.conflict1.txt` locale, `appunti.conflict2.txt` di Koofr);
- 10 file su 30 cancellati da Koofr: il giro si ferma (limite al 17% per le cartelle piccole), nessun file locale toccato; dopo l'anteprima e la conferma i 10 file locali vanno nel backup;
- **un file con un'emoji nel nome, creato dopo l'aggiunta della coppia, faceva fallire tutto il giro**: Koofr risponde 400, rclone non applica nemmeno le cancellazioni di quel giro ("not deleting files as there were IO errors") e bisync dichiara un errore critico. Correzione: prima di ogni giro Spola cerca i nomi che Koofr rifiuta (emoji, percorsi oltre 1023 caratteri, nomi che differiscono solo per maiuscole) e li esclude da quel giro con `--exclude-from`, un file separato da `--filters-file` perché bisync non pretenda un nuovo allineamento; nella finestra la coppia mostra "Alcuni file non si possono sincronizzare". Verificato su Koofr: il giro riesce, il resto passa, il file resta solo in locale. Costo della ricerca: 0,25 s per le 50.000 voci di `data/work`. Nelle 16 cartelle di Koofr Desktop c'è un solo caso, una collisione di maiuscole in `data/imports`;
- **interruzione del primo giro dopo un allineamento**: circa una volta su sette il giro successivo chiedeva una riparazione, perché dopo un resync bisync non ha ancora la copia `.lst-old` su cui si basa `--recover`. Correzione: ogni allineamento e ogni riparazione sono seguiti subito da un giro normale che la crea. 32 interruzioni su 32 si sono poi riprese da sole;
- dopo un errore critico `--recover` torna a uno stato di due giri prima: le cancellazioni già confermate risultano di nuovo da confermare. Nessuna perdita di dati, solo una conferma ripetuta.

Misura dell'elenco di `data/work` su Koofr (sola lettura): 49.876 voci in 5.610 cartelle, 95 s con 8 richieste parallele (il default di rclone), 49 s con 16. Ogni giro di bisync elenca tutto il lato Koofr: per le cartelle grandi conviene alzare `--checkers` e non scendere sotto i 10 minuti tra un controllo e l'altro, salvo un canale di notifiche dal lato Koofr (lo studio di Koofr Desktop è in corso).

Da verificare con Koofr vero, sulla cartella di test: accesso con password per applicazioni, date di modifica e hash MD5 sul lato Koofr, cestino di Koofr per le cancellazioni fatte da rclone, formato del link "Apri su Koofr" (oggi `https://app.koofr.net/app/storage/?path=...`, da controllare), tempi di elenco; icona del tray in Noctalia e nell'estensione AppIndicator con l'app avviata dai sorgenti.

## Appendice D. Studio di Koofr Desktop (2026-10-10)

Koofr Desktop è chiuso: lo studio è stato fatto in sola lettura, a fini di interoperabilità, su ciò che si vede senza eseguirlo (informazioni di build e simboli dei binari Go, tipi DWARF, copie dei suoi database SQLite, log, `/proc`, sorgenti pubblici di Koofr su GitHub). Nessuna chiamata di rete a Koofr.

**Come funziona.** Un processo `storagegui` (interfaccia web locale su `127.0.0.1:27001`, tray) avvia un processo `storagesync` per coppia. Modifiche locali: inotify su ogni cartella, eventi raggruppati ogni secondo, scansione completa ogni ora, dopo una sospensione (lo capisce da un salto dell'orologio controllato ogni 60 s) e al ritorno della rete. Modifiche remote: un **websocket di eventi** (`wss://…/events`, eventi `fileCreated`, `fileRemoved`, `fileMoved`, `fileCopied` per cartella registrata) più la scansione oraria; quando elenca il remoto usa un endpoint privato **`/content/api/v2/mounts/{id}/files/listrecursive`** (JSON a righe, in streaming): circa 40 s per `data/work`, contro i 95 s di rclone con 8 richieste parallele e i 49 s con 16. Stato per file in SQLite: percorso, mtime locale e remota, MD5, dimensione, inode.

**Cosa fa meglio di Spola, oggi:** latenza sulle modifiche remote (evento quasi immediato invece del controllo periodico); caricamenti e cancellazioni condizionati (riscrive solo se il file remoto è ancora quello atteso), dove rclone invece sovrascrive senza condizioni (rischio basso, perché Koofr conserva le versioni precedenti); nomi dei conflitti leggibili (`nome (host's conflicted copy 2026-07-03).ext`); rilevamento della sospensione dal salto dell'orologio, che funziona anche nella sandbox e sotto niri.

**Cosa fa peggio:** **nessuna protezione dalle cancellazioni di massa** (nei log 2.035 cancellazioni locali in un'ora su `data/work` il 2026-10-07, senza nessuna conferma; protegge solo `SyncTrash`, 30 giorni); controllo della radice solo sull'esistenza (una cartella vuota al posto di un disco non montato sembrerebbe una cancellazione totale); un errore di rete letto come "cartella remota inesistente", con processi che escono e si riavviano in ciclo (158 volte); un crash dell'interfaccia ferma tutte le sincronizzazioni; il websocket cade spesso (6.039 riconnessioni) e circa due terzi delle volte non segue un controllo di recupero; segue i collegamenti simbolici di cartella dentro la radice, duplicandone il contenuto; il cestino `SyncTrash` sta dentro la cartella sincronizzata ed è osservato da inotify (2.700 osservazioni in più su `data/work`); icona del tray reimpostata ogni secondo (confermato il difetto aggirato in Margine); server di debug Go **pprof aperto su `127.0.0.1:6060`**, da cui qualunque programma locale può scaricare la memoria del processo, token compresi; Go 1.18 e librerie di rete del 2021.

**Dati utili per la migrazione:** nei database di Koofr Desktop 104.805 file su 104.807 hanno la stessa data di modifica sui due lati al millisecondo, e tutti hanno l'MD5: il primo allineamento non dovrebbe ricaricare nulla (conferma la misura su `data/technology`, va comunque verificato con l'anteprima). Nelle cartelle ci sono 85 copie di conflitto di Koofr (`… conflicted copy …`) da far vedere prima della migrazione, e in ogni radice una cartella `.cache/` vuota di Koofr. In `data/projects` 41.912 voci su circa 42.400 sono dentro due cartelle `node_modules`.

**Esclusioni predefinite di Koofr** (24 regole): `desktop.ini`, `Thumbs.db`, `.DS_Store`, `Icon\r`, `~$*`, `.~*`, `~*.tmp`, `*.part`, `.part-*`, `*.crdownload`, `*.lnk`, `*.ffs_tmp`, `*.syncState`, `$RECYCLE.BIN/`, `System Volume Information/`, `.Spotlight-V100/`, `.fseventsd/`, `.Trashes/`, `SyncTrash/`, `.cache/`, `.syncignore` e varianti.

**Canali remoti pubblici o semipubblici:** `GET /api/v2.1/user/activity?sinceTime=…&mountId=…` (usato dal progetto terzo koofr-watch con autenticazione Basic), non documentato; `GET /api/v2/mounts/{id}/files/tree` nel client Go pubblico di Koofr. Nessuno dei due è usato da rclone. Da provare se accettano la password per applicazioni.

**Verifiche sulle API di Koofr con la password per applicazioni (2026-10-10, sola lettura):**

- **Cestino:** `GET /api/v2/trash` (paginato con `cursor`, `retentionDays: 30` su questo account) contiene tutte le 13 cancellazioni fatte da rclone nella cartella di test, ciascuna con un `versionId`. Le cancellazioni di Spola su Koofr sono quindi recuperabili dal cestino per il periodo del piano: `--backup-dir2` non serve.
- **Attività:** `GET /api/v2.1/user/activity?limit=…&sinceTime=…&mountId=…` risponde in 0,2 s e riporta ogni caricamento, cancellazione, spostamento e creazione di cartella con percorso, orario e `user_agent` (rclone si presenta come `rclone/v1.74.3`; con `--user-agent` Spola può avere un'identità propria e riconoscere i propri giri). È il candidato per sapere quali coppie sono cambiate su Koofr senza elencarle tutte, con un giro completo di sicurezza a intervalli lunghi. L'API non è documentata: va sempre affiancata dal giro completo periodico.

## Appendice E. Interfaccia dopo le prove di Daniel (2026-10-10)

Dalle prove sulla finestra vera: la riga della coppia che segnala conflitti o file lasciati fuori si apre con un clic (riga, pulsante "Controlla…" o notifica) sulla vista corrispondente; i conflitti si risolvono da lì (tieni la versione di questo computer, quella di Koofr, o entrambe rinominate; la scartata va nel cestino locale e, al giro dopo, nel cestino di Koofr; mai sovrascritto un file esistente; rifiutato durante un giro in corso). Il riepilogo dell'ultimo giro è nella riga ("3 file su Koofr, 1 eliminato"), con una barra di avanzamento durante i giri e un toast di risposta a "Sincronizza ora". Finestra **Preferenze**: pausa su rete a consumo e in risparmio energetico, avvio all'accesso (portale Background nel Flatpak, file in `~/.config/autostart` fuori), giorni di conservazione dei backup, lingua dei nomi delle copie in conflitto (le copie si riconoscono comunque in tutte le lingue). **Esclusioni** per coppia dal menu della riga: testo in sintassi rclone, con riallineamento mostrato in anteprima quando cambiano. La finestra ricorda le proprie dimensioni.

Difetto trovato dai test di questa parte: un'anteprima (giro di prova) azzerava lo stato "da riparare" o "da confermare" della coppia, e i giri automatici sarebbero ripartiti; corretto, l'anteprima non decide nulla.

Della fase 5 resta solo il limite di banda per coppia.

## Appendice F. Migrazione da Koofr Desktop (2026-10-10)

Koofr Desktop fermato (`systemctl --user stop koofr.service`) e il suo avvio automatico messo da parte (`~/.config/autostart/koofr.desktop.disabled-by-spola`); `ujust install-koofr launchers` lo ricreerebbe. Nuovo comando `spola import-koofr-desktop`: legge `~/.koofr/config.json` e crea le coppie con gli stessi percorsi, in pausa se lo erano, da allineare; rifiuta di partire se Koofr Desktop gira o è impostato per avviarsi all'accesso (il controllo sulle cartelle di Koofr Desktop vale solo in quel caso). Importate 16 coppie. Anteprime del primo allineamento: 14 coppie su 15 "niente da fare" (conferma che Koofr Desktop conserva date e contenuti), allineate in pochi secondi l'una senza trasferimenti.

**`data/work`**: l'anteprima voleva scaricare 49 file da Koofr, tutti sotto `freelance-admin/00-index/`, che in locale è una cartella di soli collegamenti simbolici verso altre cartelle (`../invoices`, `../clients/example/invoicing`, `../business-profile`, `../business-registration`, più alcune verso `data/personal`). Koofr Desktop seguiva i collegamenti interni alla radice e aveva caricato su Koofr copie duplicate di quelle cartelle; Spola (`--skip-links`) non li segue, quindi su Koofr i duplicati risultano file mancanti in locale. Scaricarli scriverebbe attraverso i collegamenti sopra i file veri: allineamento **non confermato**, in attesa di decidere se cancellare i duplicati su Koofr (vanno nel cestino di Koofr) o escludere `freelance-admin/00-index/**`. Lezione generale per la migrazione: prima del primo allineamento cercare i collegamenti simbolici a cartelle dentro la radice e confrontarli con ciò che Koofr Desktop ha caricato.

## Appendice G. Fase 4: Nautilus (2026-10-10)

Realizzata come previsto al punto 8. Nel processo di Spola: `states.py` tiene per coppia l'elenco dell'ultimo giro (sincronizzato) più gli insiemi piccoli di ciò che sta succedendo (in attesa dal monitor, in trasferimento dai messaggi di coda di rclone, errori, conflitti, nomi rifiutati); una cartella prende lo stato più grave trovato sotto di sé guardando solo quegli insiemi, quindi costa nulla anche con 50.000 voci. `dbus_service.py` espone `io.github.daniel_g_carrasco.spola.Sync1`: `GetRoots`, `GetFolderStates` (una chiamata per cartella, stati di tutti i figli), `GetStates`, `SyncNow`, `GetWebUrl`, `CreateShareLink` (rclone link in un thread), `ShowWindow`; segnali `StatesChanged` raggruppati ogni 300 ms e `RootChanged` a fine giro.

L'estensione (`nautilus/spola-nautilus.py`, un solo file) risponde a `update_file_info` solo dalla cache e ritorna subito, mai `IN_PROGRESS`; alla prima assenza chiede la cartella intera in modo asincrono e poi invalida i soli file che Nautilus ha (`FileInfo.lookup_for_uri`); cache a stringhe limitata a 400 cartelle; con Spola spenta non fa nulla. Emblemi propri `emblem-spola-<stato>-symbolic` (il tema non ne ha), un solo emblema per file, con le classi di colore `success`, `warning`, `error`. Menu: "Sincronizza ora con Koofr", "Apri su Koofr", "Copia il link di condivisione Koofr" (solo su un elemento). L'installazione la fa Spola dalle Preferenze ("Mostra lo stato di sincronizzazione in File"): copia estensione, emblemi e catalogo delle traduzioni in `~/.local/share`, e all'avvio tiene aggiornata la copia; mai nell'immagine di Margine, perché nautilus-python 4.1.0 caricherebbe due volte un'estensione presente in due cartelle. Banco di prova `tools/nautilus_smoke.sh`: Nautilus vero su display Broadway con bus privato e home temporanea, estensione che registra su file cosa fa.

Gotcha confermato di nautilus-python 4.1.0: costruisce il percorso di Python dal primo `python3` nel PATH; con un virtualenv davanti (uv, venv) nessuna estensione si carica ("nautilus_python_init_python failed"). Corretto in nautilus-python 4.2.0; nel banco di prova il PATH è ripulito.

Proposta per `margine-image`: ramo locale `feat/nautilus-python` (commit 7cc9742), che dichiara `nautilus-python` in `gnome_tools` e lo aggiunge ai pacchetti che `15-devstack` reinstalla se mancano; oggi è nell'immagine solo come dipendenza di gsconnect. Da aprire come PR dopo il via.

**Esito per `work` (2026-10-10, sera):** i 49 duplicati su Koofr sono stati confrontati hash per hash con gli originali indicati dai collegamenti (`rclone check --one-way`, 0 differenze in tutte e quattro le cartelle) e poi cancellati (cestino di Koofr, 30 giorni); `00-index` su Koofr è rimasta vuota. La nuova anteprima del primo allineamento era "niente da fare" e la coppia è stata allineata. Tutte le 16 coppie di Koofr Desktop sono ora in Spola: 15 attive e allineate, `imports` in pausa com'era. La PR per `margine-image` è la #474.

## Appendice H. Fasi 5, 6 e 7 (2026-10-10, sera)

**Fase 5, chiusa:** limiti di velocità in caricamento e scaricamento nelle Preferenze (KB/s, passati a rclone come `--bwlimit up:down`). Conflitti, esclusioni, pausa e coppie multiple erano già fatti.

**Fase 6, pronta in locale, in attesa del repository su GitHub:** manifest `build-aux/flatpak/io.github.daniel_g_carrasco.spola.yaml` (runtime GNOME 50, rclone 1.75.2 compilato dagli archivi ufficiali sorgente e vendor con somme di controllo fisse, Go dall'estensione `golang//25.08`, `CGO_ENABLED=0`; permessi come al punto 11 più `/media`). Compilato in locale con flatpak-builder: Go 1.27.1, `rclone version` e `spola --version` funzionano nella sandbox, bundle da 19,7 MB; le traduzioni finiscono nell'estensione `.Locale`, che il repository installa da solo. Workflow `build.yml` (test con rclone scaricato, validazioni, Flatpak, release con bundle sui tag) e `flatpak-repo.yml` (repository firmato su GitHub Pages a ogni tag, copia di quello delle altre app con l'estensione Go in più). Chiave GPG dedicata RSA 4096 "Spola Flatpak repository <code@danielgrasso.com>", impronta `DFE782B97EA0ED33B6A2C0F2BFB2EC997FDBC5B1`, privata in `~/.config/spola-flatpak/private-key.asc` (600): se si perde, i client installati rifiutano gli aggiornamenti. Sito in `site/` per Cloudflare Pages (`spola.neistar.com`, progetto da creare dal pannello). Da fare al via: repository GitHub, segreto `FLATPAK_GPG_PRIVATE_KEY` e variabile `FLATPAK_GPG_KEY_ID`, Pages dal ramo `gh-pages`, tag `v0.1.0`.

**Fase 7, pronta in locale:** ramo `feat/ujust-spola` in `margine-image` con `ujust install-spola [install|migrate|remove]` (`migrate` ferma Koofr Desktop, rileva le coppie con `spola import-koofr-desktop`, riavvia Spola; l'allineamento resta nella finestra, con anteprima). Da aprire come PR quando il repository Flatpak è pubblicato, perché la ricetta installa da lì.

Incidente da ricordare: le sessioni D-Bus private dei banchi di prova avviavano un secondo portale documenti che montava `/run/user/1000/doc` sopra quello della sessione vera; dopo la fine della prova le app Flatpak non partivano più ("bwrap: Can't find source path .../doc/by-app"). Rimedio: `systemctl --user restart xdg-document-portal.service`; prevenzione: i banchi di prova usano un `XDG_RUNTIME_DIR` privato.

## Appendice I. Pubblicazione (2026-10-10, sera)

- Repository pubblico https://github.com/daniel-g-carrasco/spola (25 commit locali caricati, poi le correzioni del CI).
- Repository Flatpak firmato su GitHub Pages: https://daniel-g-carrasco.github.io/spola/spola.flatpakref, pubblicato dal workflow al tag `v0.1.0`; installazione verificata da un client (firma accettata, estensione `.Locale`, `rclone` e `spola` funzionanti nella sandbox). Flatpak scarica solo le lingue configurate: con la sessione in inglese il catalogo italiano non c'è (`flatpak config --user --set languages "en;it"`).
- GitHub Pages attivato dal ramo `gh-pages`. Sito: progetto Cloudflare Pages da creare dal pannello (cartella `site`), dominio `spola.neistar.com`.
- PR per Margine: #474 (nautilus-python dichiarato) unita; #477 (`ujust install-spola`) aperta con i check verdi.
- Il CI ha trovato un difetto reale che su btrfs non si vede: su ext4 una cartella cancellata e ricreata può riavere lo stesso inode, e il controllo d'identità della radice basato su dispositivo e inode non la riconosceva. Ora ogni radice sincronizzata contiene un file nascosto `.spola-root` con l'ID della coppia (escluso dalla sincronizzazione dalla regola `.spola-*`); se manca, la coppia si ferma. Alle coppie di prima il marcatore viene scritto al primo controllo, solo se dispositivo e inode coincidono e almeno una voce dell'ultimo elenco è ancora al suo posto. La chiave della firma, l'impronta e la posizione del privato sono nell'Appendice H.

Sul laptop Spola gira ancora dai sorgenti (`~/dev/spola`, unità `spola.service` e avvio automatico): il passaggio al Flatpak richiede di copiare configurazione e stato in `~/.var/app/io.github.daniel_g_carrasco.spola/` e un nuovo accesso (il portachiavi del Flatpak è separato); da fare con calma, non è urgente.

## Appendice J. Versione 0.2: finestra, aggiunta delle cartelle, Flatpak sul laptop (2026-10-11)

- Finestra secondo le linee guida GNOME: navigazione a pagine; in cima una scheda con lo stato complessivo, ad altezza fissa (la barra di avanzamento ha sempre il suo spazio, i testi stanno su una riga) perché la lista sotto non salti; cartelle raggruppate per cartella madre, e una cartella da sola sale nel gruppo superiore con il percorso relativo (`photos/camera-roll` sotto `~/data/media`); righe tutte uguali; una pagina per cartella; l'account passa nelle preferenze.
- Aggiungi cartella: suggerimenti (stesso percorso relativo alla home, stesso nome nei primi due livelli di Koofr) e navigazione delle cartelle con `GET /api/v2/mounts/{id}/files/list`, creazione con `POST /api/v2/mounts/{id}/files/folder`. bisync rifiuta una cartella Koofr che non esiste (`Bisync critical error: directory not found`): una cartella suggerita che manca si crea solo al clic su Aggiungi, dopo tutti i controlli. I confronti ignorano maiuscole e minuscole, come Koofr.
- Tray: sottomenu dei file in trasferimento e dei cinque sincronizzati di recente (in `recent.json` nella cartella di stato), "_" raddoppiato nelle etichette (in dbusmenu è un mnemonico: l'estensione AppIndicator lo toglie), aggiornamenti del menu limitati. Colori: neutro quando è tutto aggiornato o in pausa, azzurro durante la sincronizzazione, arancio quando c'è da guardare, rosso sugli errori. Sono icone a colori senza suffisso `-symbolic`: le classi simboliche di GTK e di GNOME Shell hanno verde, arancio e rosso ma non l'azzurro. Le frecce hanno punte isosceli: la punta sta sulla tangente alla fine dell'arco, non sul suo cerchio.
- Difetti emersi con il passaggio al Flatpak sul laptop: l'estensione di Nautilus finiva nella cartella dati della sandbox, dove File non guarda; dopo un riavvio di Spola File restava senza emblemi, perché l'applicazione prende il nome sul bus un attimo prima che esista l'oggetto del servizio (ora il servizio annuncia "radici cambiate" appena è pronto, e l'estensione riprova e rinfresca i file già mostrati); una coppia in pausa mai allineata risultava "da allineare", e una sola coppia in pausa faceva dire "in pausa" a tutto il tray.
- Migrazione del laptop al Flatpak: configurazione, stato (226 MB di liste e log) e backup copiati in `~/.var/app/io.github.daniel_g_carrasco.spola/`, password per applicazioni passata al portachiavi del Flatpak con una pipe, vecchie cartelle rinominate `*.migrated-to-flatpak-2026-10-11` come via di ritorno. Le 16 coppie attive sono ripartite dalle liste copiate: 33 giri riusciti, nessun riallineamento, nessuna copia né cancellazione.

## Appendice K. Gli altri file manager (2026-10-12)

- Nemo e Caja sono derivati da Nautilus e ne hanno conservato l'interfaccia per le estensioni (`InfoProvider.update_file_info`, `FileInfo.lookup_for_uri`, `invalidate_extension_info`, `add_emblem`, `MenuProvider`; cambia solo la firma dei menu, che ha la finestra in più): una sola estensione Python, `extensions/spola-files.py`, copiata da Spola nella cartella di ciascuno con `FILE_MANAGER` impostato (`Nautilus`, `Nemo`, `Caja`). Le estensioni utente stanno in `~/.local/share/{nautilus,nemo,caja}-python/extensions/`. Nemo e Caja disegnano gli emblemi con i colori scritti nel file SVG, non con le classi simboliche: gli emblemi hanno ora anche i colori letterali (verde, azzurro, grigio, rosso, arancio), che GTK 4 e GNOME Shell ignorano.
- Dolphin: il menu contestuale è un service menu KIO (`~/.local/share/kio/servicemenus/`, eseguibile perché Plasma 6 non esegue quelli che non lo sono), le icone sovrapposte un plugin C++ `KOverlayIconPlugin` (`extensions/dolphin/`) che segue le stesse regole dell'estensione Python (cache, una richiesta asincrona per cartella, segnali, nuovo tentativo quando Spola compare). Va compilato contro le KDE Frameworks del sistema: né l'app né il Flatpak possono installarlo, le istruzioni sono nel README della cartella. Installato per l'utente finisce in `~/.local/lib64/plugins/kf6/overlayicon/` e serve `QT_PLUGIN_PATH`.
- Thunar non ha un'interfaccia per gli emblemi delle estensioni e `thunarx-python` non c'è in Fedora 44: solo il menu, come azioni personalizzate aggiunte a `~/.config/Thunar/uca.xml` (Thunar lo crea al primo avvio copiando i suoi esempi; Spola tocca solo un file esistente e solo le proprie azioni, `unique-id` con prefisso `spola-`).
- I menu di Dolphin e Thunar possono solo lanciare un comando: `gdbus call` con il percorso del file. Il servizio D-Bus accetta quindi anche percorsi semplici e ha due azioni complete, `OpenOnKoofr` (Spola apre il browser) e `ShowShareLink` (Spola crea il link e lo mostra con un pulsante Copia: su Wayland un'app in secondo piano non può scrivere negli appunti); fuori dalle cartelle sincronizzate risponde con una notifica.
- Quali file manager: quelli che hanno lasciato le loro cartelle (`~/.config/nemo`, `~/.config/caja`, `~/.config/dolphinrc`, `uca.xml`), Files sempre; uno installato dopo viene preparato al successivo avvio di Spola.
- Verifica: `tools/file_managers_smoke.sh` avvia ciascun file manager in un container Fedora 44 (`tools/file-managers.Containerfile`) con una home finta, Spola dai sorgenti e uno schermo X virtuale, e ne salva le schermate; per Dolphin compila e installa il plugin come dice il README e lancia i comandi del menu. Nel container serve seccomp non confinato: i caricatori di immagini di glycin aprono una propria sandbox bwrap.

## Appendice L. Versione 0.3.1: Koofr Desktop, l'elenco dei file, l'avanzamento nel tray (2026-10-12)

- Incidente: sul laptop Koofr Desktop girava ancora accanto a Spola. `ujust install-spola migrate` l'aveva disattivato rinominando `~/.config/autostart/koofr.desktop` in `koofr.desktop.disabled-by-spola`; gnome-session legge solo i `*.desktop`, ma sotto niri le voci di avvio automatico le avvia il generatore `xdg-autostart` di systemd, che esegue qualsiasi file della cartella, qualunque nome abbia. In un paio di minuti Koofr Desktop ha caricato su Koofr i marcatori `.spola-root` di 15 cartelle e alcuni file `.partial` di rclone (vuoti), e ha cancellato su Koofr un file appena scaricato da Spola. Recupero: il file è tornato dal cestino di Koofr con `POST /api/v2/trash/undelete` e l'elenco esplicito `{"files": [{"mountId", "path"}]}` (attenzione: con l'elenco vuoto Koofr ripristina tutto il cestino; il job si segue con `GET /api/v2/jobs/{id}`), i marcatori caricati sono stati cancellati, le cartelle `SyncTrash` di Koofr Desktop pure. margine-image (#498) ora sposta la voce fuori dalla cartella di avvio e ferma le unità `app-koofr*@autostart.service`.
- Guardia: prima di ogni giro, anteprime e allineamenti compresi, `jobs.prepare` chiama `preflight.check_koofr_desktop`, che rifiuta se gira un processo di Koofr Desktop (`storagegui`, `storagesync`), se nella cartella di avvio automatico dell'host c'è un file che inizia con "koofr", lancia `storagegui` e non ha `Hidden=true`, o se i log in `~/.koofr/log` sono stati scritti negli ultimi 15 minuti. Nel Flatpak la cartella dell'host si trova con `HOST_XDG_CONFIG_HOME` o `~/.config`. Koofr Desktop su altri computer non c'entra: è il normale uso da più dispositivi.
- Align e Review lasciavano la finestra ferma qualche secondo: la preparazione di un giro (controlli, nomi che Koofr rifiuta: 5 secondi su una cartella con migliaia di foto) avveniva nel thread principale. Ora avviene in un thread: il posto in coda si prende subito, con lo stato "Preparazione…", e il giro parte nel ciclo principale quando è pronto; Ferma durante la preparazione lo annulla.
- Elenco dei file sotto lo stato (`activity.RunActivity`), dagli eventi di bisync: "Queue copy to Path1/Path2" e "Queue delete" (il lato dice la direzione), le statistiche "transferring" di rclone (l'avanzamento di ciascun file), "Copied", "Deleted" e lo spostamento nel backup. Un primo allineamento non accoda nulla: le sue copie si conoscono solo dalle statistiche e da "Copied". Un "Deleted" su questo computer arriva anche quando la vecchia versione va nel backup prima di scaricare la nuova: chiude solo una cancellazione. Quattro righe fisse (la finestra non cambia altezza): prima quelle in corso, poi le ultime finite, poi quelle in attesa. Icone di Adwaita: `folder-download-symbolic`, `send-to-symbolic`, `user-trash-symbolic`, `dialog-warning-symbolic`.
- Tray: il suggerimento e le prime voci del menu dicono quale cartella si sincronizza, la percentuale, quanto resta e il tempo stimato. Se cambiano solo le etichette il menu manda `ItemsPropertiesUpdated` invece di `LayoutUpdated`, così un menu aperto non si ricostruisce, al massimo ogni 2 secondi; corretta la firma delle proprietà tolte (`a(ias)`).
- Rete a consumo: se la preferenza è attiva, un giro automatico in corso si ferma quando la rete diventa a consumo; quelli avviati a mano e quelli confermati (allineamenti, riparazioni) proseguono. Quando la rete torna normale si riparte con `sync_all`, e un giro interrotto riprende con il recupero di bisync.
- Colori di Noctalia nel Flatpak: Noctalia scrive `~/.config/gtk-4.0/gtk.css`, che importa `noctalia.css`; nel Flatpak GTK legge `$XDG_CONFIG_HOME/gtk-4.0`, dentro `~/.var/app`. Con `--filesystem=xdg-config/gtk-4.0:ro` Flatpak monta lì la cartella dell'host, in sola lettura.

## Appendice M. Versione 0.3.2: conflitti in blocco, regola automatica, nomi da rinominare (2026-10-12)

- Prima una verifica: se un file cambia da tutte e due le parti in modo identico, bisync non crea un conflitto (provato con rclone 1.75.2 e `--compare size,modtime,checksum`). I conflitti che Spola mostra sono quindi sempre due versioni diverse, e scegliere vuol dire scartarne una: per questo niente decide senza mostrare prima cosa succede, e la versione scartata va sempre nel cestino.
- Regole (`conflicts.decide`): la più recente (data di modifica; sotto i 2 secondi di differenza non decide, perché FAT e alcuni server tengono i tempi a 2 secondi), quella di questo computer, quella di Koofr, entrambe rinominate. Ogni decisione porta il suo motivo ("più recente di 25 minuti"); quello che la regola non sa decidere (stessa data, una versione sparita) resta all'utente.
- "Risolvi tutti…" nella finestra Conflitti: si sceglie la regola, sotto compare per ogni file la versione che resta e perché; il pulsante diventa rosso se qualcosa va nel cestino. `Engine.resolve_conflicts` applica le decisioni e chiede un solo giro alla fine.
- Regola automatica: generale nelle Preferenze (Chiedimelo, la più recente, entrambe) e per cartella (in più "questo computer" e "Koofr", utile per una cartella che si modifica da una parte sola). Vale solo per i conflitti nuovi, trovati dal giro appena finito, e dell'ultimo conflitto di ogni file; quelli già presenti restano a "Risolvi tutti". Una notifica dice quanti ne ha risolti; quelli rimasti arrivano con la notifica di sempre. Predefinito: chiedere.
- Nomi rifiutati (`preflight.rename_plan`): le emoji si tolgono dal nome (con il selettore di variante e il joiner che le accompagnano; un nome rimasto vuoto diventa "Senza nome"), di due nomi che differiscono solo per maiuscole quello lasciato fuori diventa "nome (2)". Ogni proposta è controllata contro i nomi della stessa cartella, maiuscole a parte, e contro le altre proposte; per un percorso troppo lungo non c'è proposta. La rinomina è solo locale (`Engine.rename_refused`), il giro dopo carica i file. Dalla finestra "File non sincronizzati" e dall'anteprima del primo allineamento, che dopo la rinomina si rifà da sola.
- Nell'anteprima un clic su un file lo mostra nel gestore di file, o apre la sua cartella su Koofr se per ora sta solo lì (il sito di Koofr non sa evidenziare un singolo file).
- Prove: le regole e i nomi proposti con test unitari; con rclone vero, un conflitto risolto dalla regola della cartella e portato su Koofr, due conflitti lasciati all'utente e poi risolti in blocco, due nomi rinominati e caricati. Le finestre nuove fotografate su Broadway con `SCENE_MORE=1` e `SPOLA_DEV_OPEN_DIALOG=resolve-all|rename`.

## Appendice N. Versione 0.3.3: gli spostamenti restano spostamenti (2026-10-13)

- Prima, riordinare una cartella voleva dire cancellare su Koofr ogni file spostato e caricarlo di nuovo. Con `--track-renames` bisync riconosce un file spostato o rinominato (stessa dimensione e stesso MD5, che Koofr dà nell'elenco; dalla 0.3.31 anche la stessa data, perché fra copie identiche sceglieva a caso: appendice AM) e lo sposta dall'altra parte: su Koofr con `FilesMove` sul server, qui con una rinomina. Non si usa nei primi allineamenti, che non cancellano mai: rclone lo ignorerebbe con una riga di errore. Uno spostamento conta comunque come cancellazione per il limite del 10%, quindi una riorganizzazione grossa si ferma e chiede conferma come prima.
- Provato su Koofr vero, in `/spola-test/.Trash-spola-probe` (esclusa dalla coppia di prova dalla regola `.Trash-*/**`, poi cancellata): una rinomina fatta qui diventa uno spostamento sul server con dimensione, data e MD5 identici. Una rinomina fatta su Koofr diventa uno spostamento qui, ma il giro successivo ricaricava il file: rclone, spostando il file qui, annota nel suo elenco la data di Koofr (al millisecondo) mentre il file conserva la sua (al nanosecondo), e la differenza di una frazione di millisecondo sembrava una modifica. Rimedio: `--modify-window 1ms` in tutti i giri, provato sullo stesso caso. Senza `--track-renames` il problema non c'era, perché un download imposta la data del file.
- Riconoscere gli spostamenti nel log: "Moved (server-side) to: nuovo" (oggetto: il vecchio nome) o, in anteprima, il campo `"skipped": "move to nuovo"`; bisync usa la stessa riga per rinominare le copie di un conflitto, quindi conta solo uno spostamento confermato dalla riga "Renamed from", che `--track-renames` scrive per i suoi. La direzione viene dalla fase ("Do queued copies to Path2" o "Path1"). Uno spostamento esce dalle copie e dalle cancellazioni del piano ed entra in `moved_remote` (spostato qui, poi su Koofr) o `moved_local` (il contrario).
- Nell'anteprima un gruppo "Spostati o rinominati", con il nome nuovo e quello vecchio; nella conferma dopo un arresto di sicurezza una riga spiega che gli spostamenti contano come cancellazioni ma non lo sono. Nell'elenco dei file del giro la cancellazione e la copia di uno spostamento diventano una riga sola. Gli spostamenti fatti da rclone qui non vanno presi per modifiche dell'utente: senza saperlo, il motore faceva partire un giro in più (c'è un test).
- Fixture registrate su Koofr vero (`tests/fixtures/koofr-renames*.jsonl`, `koofr-renamed-there*.jsonl`): due rinomine qui (una in una cartella nuova), un file nuovo, uno cancellato e un conflitto; poi una rinomina su Koofr. Anteprima e giro vero danno lo stesso piano.
- Costo misurato: per riconoscere una rinomina rclone calcola l'MD5 di ogni file nuovo di questo computer prima di caricarlo. Con un file nuovo da 1 GiB il giro passa da 1,8 a 2,9 secondi (tra due cartelle locali); il caricamento su Koofr dello stesso file dura minuti, quindi è circa l'1%. Le cancellazioni non costano niente in più.

## Appendice O. Lo stato e ciò che aspetta l'utente, separati (2026-10-13)

- La scheda in cima mostrava per prima la cartella che aspettava l'utente: con `imports` da allineare, "“imports” is waiting for its first alig…" (troncato) copriva le altre cartelle che intanto si sincronizzavano. Ora sono due cose distinte, come nei client di altri servizi cloud e come le linee guida GNOME usano i banner (un messaggio persistente legato alla vista, con l'azione che lo risolve): la scheda dice cosa fa Spola (sincronizzazione con avanzamento, aggiornato, in pausa), un `Adw.Banner` sotto la barra del titolo dice cosa aspetta l'utente (allineamento, conferma, riparazione, conflitti, nomi rifiutati, errore) con Rivedi o Riprova. Il banner resta visibile scorrendo e il testo va a capo invece di essere troncato.
- A riposo, se qualcosa aspetta l'utente, la scheda dice "Tutto il resto è aggiornato" e conta solo le altre cartelle, per non contraddire il banner; se aspettano tutte, "Serve una tua scelta" con i nomi. Con più cartelle in attesa, il banner ne dice il numero e Rivedi apre la più seria (riparazione, conferma, errore, conflitti, nomi, allineamento).
- `Adw.Banner` non si può estendere (è un tipo final): la classe `AttentionBanner` lo contiene.

## Appendice P. Le anteprime non bloccano più niente (2026-10-13)

- Prima: un'anteprima era un giro di rclone come gli altri, uno alla volta per tutto l'account, messo in testa alla coda. Su `imports` (643.000 voci tra le due parti) rclone impiegava 35-45 secondi solo per gli elenchi, e intanto nessun'altra cartella si sincronizzava; se un caricamento era in corso, l'anteprima aspettava la sua fine; il dialogo bloccava la finestra e Annulla lo chiudeva ma l'anteprima continuava fino in fondo, tenendo ferma la coda.
- Due corsie nel motore: `active` per i giri veri, `previewing` per un'anteprima, che legge e basta. Possono girare insieme, mai due cose sulla stessa cartella (una cartella occupata aspetta nell'altra corsia). Un'anteprima non cambia più lo stato della cartella.
- `Preview`: l'anteprima conservata per cartella, con risultato, avanzamento (le statistiche di rclone, "listed"), spazio libero su Koofr (`rclone about`, letto durante la preparazione) e chi aspetta il risultato. Chiudere il dialogo la lascia andare (e se era una revisione chiesta dall'utente arriva una notifica quando è pronta); Annulla la ferma davvero, in coda, in preparazione o in esecuzione; riaprire mostra subito il risultato se ha meno di 30 minuti e nulla è cambiato (modifiche locali, attività su Koofr, un giro della cartella, esclusioni, rinomine, conflitti risolti), con l'ora e Aggiorna se ha più di un minuto.
- Preparata in anticipo: una cartella che aspetta l'utente (primo allineamento, riparazione, conferma) ha la sua anteprima dopo un minuto di quiete, mai su rete a consumo, in risparmio energetico, in pausa; quelle preparate così si fermano se le condizioni cambiano. La riga della cartella dice già cosa farà ("189.902 file verso Koofr · 664,8 GB · spazio insufficiente su Koofr").
- Riepilogo: i byte per direzione vengono dai `"skipped": "copy"` della prova a secco, che portano la dimensione (in un primo allineamento sono esatti; in un giro normale le copie dei conflitti non compaiono). Se quanto va su Koofr supera lo spazio libero, un avviso in cima e Allinea non più evidenziato.
- Trovato misurando: un'anteprima grande bloccava la finestra fino a quasi un secondo. rclone scrive una riga per file (150.000 in pochi secondi) e ognuna arrivava al ciclo principale come un `idle_add` a sé; GLib le esegue a blocchi interi senza tornare a disegnare. Ora le righe passano da una coda smaltita a fette di 8 ms (con la fine del giro in coda, perché l'ordine resti quello di rclone), e un'anteprima manda solo le statistiche. Caso peggiore misurato con 150.000 file: da 955 a 101 ms, lo stesso livello di un allineamento vero.

## Appendice Q. "Apri Spola" che chiudeva Spola (2026-10-13)

- Spola si è chiuso due volte da solo, alle 01:02 e alle 10:20, con codice di uscita 0 e senza errori: un'uscita ordinata, cioè l'azione Esci (alle 10:20 un minuto dopo la richiesta, il tempo di fermare rclone su camera-roll). Esclusi crash, memoria, sospensione e l'aggiornamento del Flatpak, che era avvenuto poco prima ma per coincidenza: la vecchia versione restava in `.removed/` con i suoi file.
- La causa: le voci del menu del tray erano numerate per posizione, contando anche le voci dei sottomenu (file in trasferimento, file recenti). Durante un giro la posizione cambia di continuo: un file finito, la riga di avanzamento che sparisce a fine giro. Un pannello (Noctalia) che mostra il menu di un attimo prima manda, al clic, il numero vecchio; con la numerazione per posizione "Apri Spola" diventava "Esci", "Sincronizza ora" diventava "Pausa". Riprodotto con il codice vero del tray e in un test (con la vecchia numerazione registra "quit" al posto di "open").
- Rimedio (`tray.Ids`): una voce che fa qualcosa ha un nome (dato dall'app, o l'etichetta) e tiene lo stesso numero ovunque si sposti; un numero dato a una voce non va mai a un'altra, quindi un numero vecchio porta alla voce giusta o a nessuna. Le righe di solo testo tengono il numero del loro posto, perché un testo che cambia ogni secondo si aggiorni sul posto (ItemsPropertiesUpdated) e non ricostruisca il menu. I file hanno come nome coppia e percorso.

## Appendice R. Conflitti che non lo erano (2026-10-13)

- La conferma di camera-roll, dopo una riorganizzazione interrotta a metà (9.866 file, 9.140 spariti dai vecchi percorsi), contava 6.370 conflitti. bisync scrive "New or changed in both paths" per ogni file nuovo o cambiato da tutte e due le parti, poi lo confronta: 6.355 erano identici ("Files are equal! Skipping") e 15 erano cartelle per anno create dalle due parti, che non hanno seguito. Un conflitto vero è quello di cui bisync rinomina le due copie ("Renaming Path1 copy", in anteprima `"skipped": "rename"` sul file): ora il piano e l'elenco dei file contano solo quelli. Senza la correzione un giro vero avrebbe mandato una notifica di migliaia di conflitti inesistenti.
- Nello stesso log, i percorsi Koofr avevano il prefisso `koofr{kFw_7}:`: rclone marca un remoto con opzioni cambiate con un codice in base64 per URL, che può contenere `_` e `-`, e l'espressione che lo toglie accettava solo lettere e cifre. I percorsi restavano lunghi e gli spostamenti non uscivano dai caricamenti e dalle cancellazioni.
- Con le due correzioni la conferma di camera-roll dice: 2.756 spostati, 4.019 file verso Koofr (19,9 GB), 28 cancellati, nessun conflitto. I 28 sono copie vecchie di file che esistono ancora, rinominati per data o spostati in un'altra cartella sincronizzata.

## Appendice S. Un giro che sembrava fermo (2026-10-13)

- Su `data/work`, dopo una riorganizzazione, il giro è durato 22 minuti: 1.937 copie finite in 7 minuti, poi 7.468 cancellazioni su Koofr (una chiamata ciascuna, 11 minuti) e 1.331 cartelle rimaste vuote tolte una ogni mezzo secondo (10 minuti). L'avanzamento restava fermo su "1937 of 1937 files" e le righe delle cancellazioni non si chiudevano: sembrava bloccato.
- Le statistiche di rclone contano già entrambe le cose (`deletes`, `deletedDirs`) e bisync annuncia ogni cancellazione ("Queue delete"): finite le copie, l'avanzamento (`progress.py`, senza GTK) dice "Eliminazione: 2.000 di 8.148" con la barra che avanza, poi "Rimozione delle cartelle vuote: 1.331". Una riga "Removing directory", che non dice da quale parte, chiude la cancellazione della cartella da qualunque parte sia.
- Le righe dei file non si chiudevano anche per il prefisso `koofr{kFw_7}` (appendice R).

## Appendice T. Lo spazio su Koofr, solo quando conta (2026-10-13)

- Scelta: niente account e spazio fissi in cima alla finestra, che resta su cosa fa Spola e sulle cartelle. Spola legge lo spazio su Koofr (`rclone about`, in un thread) all'accesso, dopo un giro che ha caricato o cancellato qualcosa (al massimo una volta al minuto) e ogni ora; quando ne resta meno del 10% il banner dice "Lo spazio su Koofr sta finendo: restano 40 GB su 1,1 TB" con Apri Koofr. Le cartelle che aspettano l'utente hanno la precedenza nel banner. L'anteprima avverte già quando un caricamento non ci starebbe (appendice P), e il dettaglio resta nelle Preferenze, alla voce Account.

## Appendice U. Una conferma che sembrava persa (2026-10-14)

- Confermate le revisioni di camera-roll e technology, la finestra non cambiava: le due cartelle restavano "In attesa della tua conferma". Le conferme non erano perse. C'è una sola corsia per i giri veri, e personal (confermata un attimo prima) stava facendo 2.662 spostamenti su Koofr, circa 5 minuti; le due confermate aspettavano in coda e sono partite dopo, con `--force`. Il difetto era che `confirm()` cambiava lo stato senza dirlo alla finestra.
- Ora una cartella confermata che aspetta il suo turno è "Confermata · parte dopo la sincronizzazione in corso", subito, e un avviso nella finestra lo dice quando un'altra cartella sta sincronizzando. Le conferme partono nell'ordine in cui sono state date (prima ogni conferma era messa in testa, quindi l'ultima passava davanti), prima dei giri automatici. Un giro automatico della stessa cartella non si accoda più dietro a quello confermato e non cambia quello che la cartella dice (su rete a consumo diventava "In pausa" mentre il giro confermato partiva comunque). Confermare ferma l'anteprima della stessa cartella ancora in corso.
- Un giro confermato non interrompe quello in corso: fermarlo a metà è sicuro (bisync riprende), ma una riorganizzazione lasciata a metà fa più danni di qualche minuto di attesa.
- Anteprima in background: chiuso il dialogo con Continua in background, il banner dice "Preparo l'anteprima di “technology”…" con Mostra, e quando è pronta "L'anteprima di “technology” è pronta" con Controlla, finché non la si guarda. Se la finestra è davanti, al posto della notifica di sistema compare un avviso nella finestra con Controlla.

## Appendice V. Rinomine che cambiano solo le maiuscole (2026-10-14)

- Su data/media/video la riorganizzazione ha rinominato `Screencasts` in `screencasts` e spostato dentro i file di `00. Screen` e `Kooha`. L'anteprima diceva 38 eliminazioni su Koofr, comprese quelle dei file di `Screencasts`, che in locale ci sono ancora sotto `screencasts`.
- Provato nella cartella di prova su Koofr con i flag di Spola. Koofr non distingue "Screencasts" da "screencasts", e bisync pianifica sia l'eliminazione sia il caricamento degli stessi file. Nel giro vero non fa né l'una né l'altro, quindi non si perde niente. Però gli spostamenti verso `screencasts/` finiscono in `Screencasts`, che è il nome rimasto su Koofr, mentre bisync annota `screencasts`. Il giro dopo vede su Koofr file "spariti" e "nuovi", li sposta anche in locale in una seconda cartella `Screencasts` e si ferma chiedendo una riparazione. Nessuna perdita, ma due cartelle in locale e la coppia bloccata.
- Koofr fa la rinomina di sole maiuscole sul server (`rclone moveto`, una cartella in un colpo, un file passando da un nome provvisorio). Ora, prima di un giro vero, Spola confronta l'ultimo elenco di questo computer con la cartella com'è adesso. Un nome sparito, con al suo posto un solo nome uguale a meno delle maiuscole, è una rinomina (`preflight.case_renames`). Spola la ripete su Koofr, prima la cartella e poi quello che contiene, e bisync trova le due parti già uguali. Koofr viene interrogato prima di ogni rinomina, così un giro fermato dal controllo delle eliminazioni dopo la rinomina la trova già fatta. L'anteprima, che non rinomina niente, conta la rinomina come uno spostamento e toglie le finte eliminazioni e i finti caricamenti (`rclone.fold_case_renames`). Verificato su Koofr: dopo la correzione, `screencasts/` con tutti i file e un giro successivo senza niente da fare.
- La rinomina avviene anche in un giro che poi si ferma per le troppe eliminazioni (bisync conta comunque i vecchi nomi come eliminati in locale): è una rinomina, non elimina niente.
- Nello stesso controllo, templates: la cartella locale è vuota (dalle 20:42 del 13), su Koofr c'è ancora `00-readme.md`. bisync rifiuta di sincronizzare verso un elenco vuoto ("Empty current Path1 listing"), una protezione da tenere.

## Appendice W. Una cartella eliminata su Koofr per sbaglio, e il ripristino dal cestino (2026-10-14)

- Alle 16:53 la cartella `data` è stata eliminata su Koofr dall'app web. Spola era in pausa: in locale non è successo niente. Koofr elimina sul server una cartella alla volta (circa 40 minuti per 320 GB); nel cestino finisce un file per voce, tutti con la stessa ora, e nessuna cartella.
- Ripristino: solo le voci di quell'eliminazione (87.999 file, 320,7 GB). Un elenco vuoto chiede a Koofr di ripristinare tutto il cestino, comprese le eliminazioni volute della mattina. Koofr fa circa 500 file in 85 secondi per lavoro, e ne regge quattro insieme. Un 404 vuol dire "non è più nel cestino". Tre file risultavano ripristinati dal lavoro ma erano ancora nel cestino: il cestino va riletto alla fine. Le cartelle rimaste vuote non tornano (266 in `work`) e vanno ricreate, altrimenti bisync le toglierebbe anche in locale.
- Il problema vero: Koofr dà a ogni file ripristinato la data di oggi e permette di cambiarla solo ricaricando il file (nessuna API la cambia; le versioni non conservano quella originale). Spola, ripartendo, avrebbe visto 88.000 file "cambiati su Koofr" e li avrebbe riscaricati sopra quelli identici, con le copie locali nel backup. Correggere solo l'elenco di Koofr non basta: a fine giro bisync confronta i due elenchi (`check-sync`) e le date diverse fanno chiedere una riparazione, che in modalità "newer" avrebbe riscaricato tutto. La strada giusta: in entrambi gli elenchi la data che Koofr ha ora, per i file identici (stessa dimensione, invariati qui). Il giro dopo li vede cambiati qui e li ricarica con la loro data; a fine giro i due elenchi coincidono. Se cambiano tutti i file di una cartella, bisync si ferma per la conferma.
- Diventa la funzione "Ripristina dal cestino di Koofr" nella pagina di ogni cartella (`trash.py`, `Engine.restore_from_trash`, `listings.retime`): le eliminazioni della cartella ancora nel cestino, raggruppate per momento, con numero di file, dimensione e cartelle toccate; si sceglie quale ripristinare; nessun giro della cartella durante il ripristino; poi cartelle vuote ricreate, date sistemate negli elenchi, giro che ricarica.

## Appendice X. Mai una copia su Koofr eliminata prima del suo caricamento (2026-10-15)

- Durante il ricaricamento di `work` (le date originali da rimettere dopo il ripristino dal cestino), il laptop si è sospeso alle 8:22: al risveglio 10.020 file mancavano su Koofr, intatti qui. Causa, nel codice di rclone (`operations.equal`): Koofr non sa cambiare la data di un file (`SetModTime` risponde "non senza eliminarlo"), quindi per un file cambiato solo nella data rclone elimina la copia su Koofr già mentre confronta, e la carica dopo; il confronto corre fino a 10.000 file avanti ai caricamenti (`--max-backlog`). Interrotto il giro, i file eliminati e non ancora caricati restano solo nel cestino. Succede a ogni giro con molti file cambiati solo nella data (un backup rimesso, un checkout), non solo dopo un ripristino.
- Il giro dopo non ha eliminato niente qui (la modifica qui vince sull'eliminazione su Koofr, e il limite del 10% ha fermato tutto), ma per quel tempo i file mancano su Koofr, e un altro computer sincronizzato sulla stessa cartella potrebbe eliminarli da sé.
- Provato su Koofr, 60 file cambiati solo nella data, giro fermato dopo 6 secondi: così com'era mancavano 51 file; con `--max-backlog 4`, 21; con `--backup-dir2`, 44 (rclone sposta in anticipo anche lì); con `--ignore-times`, 0. Con `--ignore-times` rclone copia i file che bisync gli passa senza chiedersi prima se l'altra parte li ha già, e su Koofr un file viene sovrascritto (`ForceOverwrite`) solo quando parte il suo caricamento. bisync passa solo i file cambiati e riconosce a modo suo quelli uguali dalle due parti: conflitti, file uguali, spostamenti sul server e rinomine su Koofr provati, come prima. Solo nei giri normali: in un riallineamento (`--resync`) copierebbe tutto.

## Appendice Y. L'anteprima di un grande allineamento, ad albero (2026-10-16)

- La conferma di `work` dopo l'eliminazione voluta di una cartella di progetto elencava 20.772 percorsi completi uno sotto l'altro, fermandosi a 300 con "…e altri N": non si capiva quali progetti fossero toccati. Ora ogni tipo di modifica dell'anteprima (copiati su Koofr, eliminati qui...) è una riga con numero di file e dimensione, che apre una pagina con l'albero delle cartelle: cartelle prima dei file, in ordine naturale ("old-2" prima di "old-10"), ognuna con quanti file contiene e quanto pesano, aperte e chiuse a piacere; una catena di cartelle con una sola sottocartella sta su una riga ("electrical-design / 10-clients / example"), come nei gestori di file.
- Le dimensioni vengono dalla prova a secco stessa: per ogni file che copierebbe, eliminerebbe o sposterebbe rclone dice quanti byte ha; le cartelle sono quelle che direbbe di togliere o creare, o che contengono altri percorsi (`Plan.sizes`, `Plan.folders`, `filetree.py`, senza GTK, con i suoi test). La pagina (`plan_tree.py`) è una `Gtk.ListView` su un `Gtk.TreeListModel` con `Gtk.TreeExpander`: costruisce solo le righe visibili e i figli di una cartella solo quando si apre, quindi ventimila file restano immediati (l'albero di 7.000 file si costruisce in 30 ms) e nessuno resta fuori dall'elenco. Le icone dei trasferimenti sono quelle del tema per scaricare e inviare: le frecce di Adwaita sono a forma di "V" e accanto alla freccia della riga sembrerebbero "espandi".
- Percentuale (0.3.17): sotto ogni cartella dell'albero, quanta parte ne tocca la modifica ("tutta la cartella", "il 31% della cartella"), e lo stesso per l'intera cartella sincronizzata nella riga di ogni tipo di modifica. La base sono i file dell'ultimo giro riuscito, dagli elenchi di bisync del lato giusto (computer per ciò che parte da qui o vi viene eliminato, Koofr per il resto), più i file nuovi: una cartella nuova è "tutta la cartella". Leggere i due elenchi di `work` (42.000 voci) costa circa due secondi: lo fa il motore nel thread che prepara l'anteprima (`jobs.listed_files`, `Preview.bases`), non la finestra. Mai "100%" finché resta un file, mai "0%": sotto l'1% è "meno dell'1%".

## Appendice Z. Una cartella sparita o svuotata da una parte (2026-10-17)

- `spola-test` chiedeva una riparazione: la cartella su Koofr era stata eliminata la mattina del 16, quasi certamente dal PC Windows insieme alle cartelle del progetto. bisync si ferma quando un lato non ha niente ("Empty current Path2 listing"), per non svuotare l'altro: giusto, ma "Ripara" non poteva funzionare (il riallineamento cerca la cartella e risponde "directory not found").
- Ora Spola riconosce il caso dal log (`Outcome.empty_side`, `Outcome.root_missing`), chiede a Koofr in un thread se la cartella c'è ancora (`rclone lsjson --stat`, `jobs.koofr_folder_exists`) e lo dice: "non c'è più su Koofr", "è vuota su Koofr", "è vuota su questo computer" (`PairRuntime.gone`). La revisione apre un avviso con le scelte che hanno senso: ripristinare dal cestino di Koofr, ricaricare i file di questo computer (ricreando la cartella se serve, poi con la solita anteprima), copiare qui di nuovo i file di Koofr, smettere di sincronizzare (nessun file eliminato). Nessuna anteprima preparata in anticipo per una cartella che non c'è; una riuscita o un ripristino dal cestino tolgono lo stato.
- Trovato lungo la strada: `Adw.Banner` mostra il titolo come testo semplice se non gli si chiede il markup, mentre Spola lo passava già con i caratteri speciali convertiti: un apostrofo diventava "&apos;". Ora il banner interpreta il markup.

## Appendice AA. Analisi di affidabilità e le correzioni a rischio più alto (2026-10-17)

- L'analisi completa (tre revisioni indipendenti del codice più prove dirette) è in `~/scratch/spola-analisi-2026-10-17.md` fuori dal repository; qui le correzioni fatte.
- **La conferma vale quanto l'anteprima.** Prima: `confirm()` accodava un giro con `--force`, che in bisync toglie ogni limite alle eliminazioni, senza controllare che l'anteprima esistesse ancora; il dialogo aperto ignorava l'invalidazione. Provato con rclone: anteprima con 3 eliminazioni su 20, poi 18 su 20 prima della conferma: `--force` le applica tutte; con `--max-delete 16` bisync si ferma e chiede di nuovo. Ora `confirm()` accetta solo l'anteprima conservata per quella domanda, finita, fresca e non superata da una modifica (altrimenti risponde False e il dialogo la rifà); il giro confermato passa `--max-delete` pari alla quota di eliminazioni dell'anteprima (spostamenti compresi, come li conta bisync; `confirmed_max_delete`, margine 2 punti) sulle voci degli elenchi (`listings.counts`), mai `--force`. bisync controlla prima le eliminazioni e solo dopo "tutti i file cambiati" (verificato): se il giro confermato si ferma per quello, le eliminazioni sono appena state verificate entro il limite e il giro viene ripetuto subito con `--force`. Il dialogo, a ogni `pair-changed` e ogni 30 s, se l'anteprima mostrata non è più quella del motore o è scaduta, disattiva Conferma e mostra "Qualcosa è cambiato dopo questa anteprima" con Aggiorna. La CLI fa lo stesso.
- **Tre confini resi robusti.** Il thread che prepara un giro catturava solo `Busy`, `NotReady`, `OSError`: un `ValueError` di `listings.load` (elenco corrotto) saltava `_start_prepared` e lasciava corsia e coppia prese per sempre. La pompa degli eventi (`_drain_events`) senza try/except: un'eccezione toglieva la sorgente idle lasciando `_events_scheduled` a True, nessun evento più smaltito, Esci appeso. Il lettore di rclone chiamava `on_exit` fuori dal `finally`: un log non scrivibile lasciava rclone congelato sulla pipe. Ora: catch-all nei tre punti con l'errore detto (`log.complain`, sullo stderr, cioè nel journal) e riportato come esito della coppia; le conseguenze della fine di un giro in un `finally` (`_lane_freed`); un log non scrivibile viene saltato e il giro va avanti; un lettore che fallisce uccide rclone e produce un esito di fallimento. Lo spegnimento aspetta anche un task in preparazione nell'altra corsia e dopo due SIGINT ha uno stadio con SIGKILL. Il file di esclusione per giro è scritto in modo atomico.
- **Sospensione.** `Gtk.Application.inhibit` passa dal portale Inhibit, che su niri (backend gnome/gtk, senza gnome-session) risponde senza inibire niente: verificato con `systemd-inhibit --list`, nessun inibitore; su GNOME funzionerebbe. Ora `sleep.py` chiede a logind sul bus di sistema un lock "sleep" in modo "block" per la durata di un giro vero (`--system-talk-name=org.freedesktop.login1` nel manifest; il descrittore passa dal proxy, verificato nel sandbox), con il portale come ripiego, e ascolta `PrepareForSleep`: se la macchina dorme comunque (sospensione privilegiata, batteria critica) il giro si ferma in modo graduale e riparte al risveglio. Preferenza "Tieni sveglio il computer durante la sincronizzazione", accesa.
- **CI.** I test in un workflow riutilizzabile (`test.yml`) richiesto da Build e dal repository Flatpak, che prima pubblicava a ogni tag senza test né controllo tag == versione; il pacchetto Windows dipende dal suo job di test; i test dei dialoghi GTK, che in CI venivano saltati in silenzio, girano su Ubuntu 26.04 sotto xvfb con un controllo che non siano stati saltati.

## Appendice AB. Lotto A dell'analisi: le correzioni di affidabilità (2026-10-17)

- **Richiesta persa durante un giro:** `_enqueue` segnava una richiesta arrivata a giro in corso con il segnaposto `""` in `changed_during_run`; `_follow_up` scartava ciò che sta in `parents` dei file toccati, e `dirname("a.txt") == ""`: bastava un file scaricato nella radice e la richiesta spariva fino al giro orario. Ora una bandiera `rerun_requested`, onorata dopo un giro riuscito o annullato.
- **Lock lasciato da un crash:** "prior lock file found" arriva come avviso, non come errore, quindi il messaggio restava vuoto e la cartella diceva "fermata con un errore"; ora è riconosciuto, detto in parole ("una sincronizzazione precedente è stata interrotta: riprovo tra 3 min") e ritentato dopo i 2 minuti del lock senza contare come fallimento.
- **Giro che non parte:** `fail()` in `_start_prepared` metteva ERROR senza riprova e `_idle_status` lo faceva decadere ad "Aggiornata" al primo cambio di condizioni; ora `last_failure` tiene l'errore finché un giro parte, con una riprova dopo un minuto. Pausa annulla anche un task in preparazione (`task.cancelled`). Una conferma ricorda cosa stava rispondendo (`before_run`), così Stop o Pausa durante la preparazione riportano "in attesa della tua conferma", non "aggiornata".
- **Esclusioni cambiate durante un giro:** `set_filters` impostava lo stato senza emetterlo e l'esito OK lo azzerava (bisync rifiutava comunque il giro dopo); ora la bandiera `filters_changed` produce la riparazione a fine giro, anche quando è bisync stesso ad accorgersene ("filters file has changed"), con il messaggio di Spola.
- **Sigillo dopo un giro trasformato in riallineamento:** le "due cartelle vuote" trasformano un SYNC in `--resync` in `jobs.prepare`, e il motore non accodava il sigillo (niente `.lst-old` per il recupero); ora `rt.ran_resync` lo fa, ma mai per un sigillo che a sua volta si è trasformato (con entrambi i lati vuoti sarebbe un ciclo infinito: trovato dai test).
- **Nomi con virgolette o barra rovesciata:** bisync li scrive tra virgolette alla Go nelle righe di delta e di coda; `parse_line` ora li scioglie (`go_unquote`). Un nome con a capo in un file rifiutato spezzava il file di esclusione in due regole sbagliate (verificato): i caratteri di controllo diventano `?` nel pattern (un carattere qualsiasi; verificato con rclone).
- **Anteprima illeggibile rifiutata:** `summarize` riconosce un riallineamento dalla frase di fase di bisync; se un rclone futuro la cambiasse, l'anteprima direbbe "niente da fare" mentre il giro vero sovrascrive. Ora un piano vuoto con statistiche attive (trasferimenti, eliminazioni, rinomine) è un errore, mai "niente da fare". `FORBIDDEN_FLAGS` copre anche `--size-only`, `--ignore-checksum`, `--immutable`, `--backup-dir`, `--suffix` e i valori pericolosi (`--conflict-loser delete`, `--conflict-resolve` diverso da none).
- **Ripristino dal cestino:** le date venivano riscritte confrontando solo le dimensioni; ora anche la data locale (quella dell'elenco, entro il millisecondo di Koofr) e l'MD5 di Koofr del file ripristinato (`lsjson --hash`) contro l'hash dell'elenco; un file cambiato qui nel frattempo resta a bisync, che lo risolve con i suoi backup o come conflitto.
- **Memoria:** il lettore teneva ogni evento, compresa una statistica al secondo con l'elenco dei trasferimenti (86.000 in 24 ore); ora le statistiche consecutive si fondono nell'ultima.
- **Monitor delle cartelle:** le esclusioni della coppia (`- pattern` nei filtri) non consumano più watch (`excluded_by`, generalizzazione di `default_excluded`); l'overflow (`TreeWatcher.overflow`) è detto nel dettaglio dello stato. Feed attività: qualunque eccezione nel thread fa tornare al controllo periodico (prima solo `ApiError`: un `KeyError` lasciava il feed morto in silenzio). Anteprima anticipata preparata una volta sola finché non cambia qualcosa; niente "anteprima pronta" per una già superata. CLI: `sync` e `preview` rifiutati mentre l'app gira (condividerebbero elenchi e file di esclusione). Abbassare i giorni di backup chiede conferma dicendo quanti backup e quanti byte vanno, e applica la potatura in un thread. `_post_json` usa il contesto TLS con i certificati inclusi (Windows).

## Appendice AC. Lotto B dell'analisi: le due soglie che mancavano (2026-10-17)

Due buchi nelle protezioni, rilevati dall'analisi del 17 ottobre (punti 2 e 3 della lista "a rischio alto" non ancora coperti).

- **Un tetto assoluto alle eliminazioni.** Il limite di `--max-delete` è una percentuale (10% di default) con un pavimento di 5 file per le cartelle piccole, ma senza tetto: su `/data/photos` (42.579 file) il 10% sono 4.257 file eliminabili senza chiedere. Ora `effective_max_delete` abbassa la percentuale finché il 10% non supera `MAX_FREE_DELETES` (500 file): su 42.579 file diventa il 2% (851 file: la percentuale è intera, quindi "il più basso che copra il tetto"), su 60.000 l'1%. Il pavimento di 5 file resta. Una conferma continua a passare per `confirmed_max_delete`, che il tetto non tocca: chi ha visto l'anteprima può eliminare quanto ha visto.
- **Una soglia sulle sovrascritture di massa.** bisync ferma le eliminazioni oltre il limite e il "tutto cambiato" (tutti i file di un lato cambiati), ma niente fermava una cartella con *molti* file cambiati qui tutti insieme: uno snapshot rimesso al suo posto, un programma che riscrive una libreria intera, un ripristino da backup. Ogni file sarebbe salito su Koofr sopra la sua copia, e Koofr tiene sì la versione precedente, ma per file, a mano. La soglia non può essere di bisync (non ne ha una per i trasferimenti); e fermare il giro a metà, dopo un conteggio sulle righe di delta, lascerebbe metà delle copie sostituite. Quindi la contiamo *prima* del giro: `jobs.changed_here(root, previous)` confronta i file dell'ultimo elenco locale (`path1.lst`) con lo stato di adesso, per dimensione o data oltre il millisecondo (lo stesso `--modify-window` di bisync), una `stat` per file (un secondo o due su 40.000 file, nel thread di preparazione). Oltre `allowed_changes(percent, n)` (la percentuale della coppia applicata ai file dell'elenco, mai meno di `MIN_FREE_CHANGES` = 50 né più di `MAX_FREE_CHANGES` = 500) `prepare` solleva `TooManyChanges` e il giro non parte: la cartella passa in NEEDS_CONFIRMATION con `rt.safety = "changes"` e il messaggio "N file su T cambiati su questo computer tutti insieme"; l'anteprima li mostra tra i caricamenti, la conferma li fa salire. La conferma porta con sé `confirmed_max_changes` (i file del piano già presenti nell'elenco, più il 2% o 2): se nel frattempo ne cambiano altri oltre quel margine, il giro si ferma di nuovo e chiede ancora, come per le eliminazioni. Solo i giri SYNC veri (non anteprime, non riallineamenti, non confermati con la loro soglia) la applicano; i file nuovi, non nell'elenco, non contano (non sovrascrivono nulla); un file sparito è un'eliminazione, già coperta. La CLI rifiuta `sync` allo stesso modo e indica `preview --force` e `sync --force`; il `--force` passa la soglia della sua anteprima e la porta anche nel secondo giro dopo un "tutto cambiato".
- **Verificato con i test:** 10 di 30 file riscritti in pausa con la soglia abbassata a 3: NEEDS_CONFIRMATION senza che nulla salga, anche al controllo periodico; anteprima con 10 caricamenti; durante la preparazione del giro confermato ne cambiano altri 15: ferma di nuovo con "25 of 30"; nuova anteprima e conferma: tutto su Koofr e OK. Il vecchio test che accettava 6.000 file eliminabili su 60.000 è stato corretto nel senso opposto.

## Appendice AD. Lotto C dell'analisi: impostazioni robuste, diagnostica, disco locale (2026-10-17)

- **Impostazioni (punto 12 dell'analisi).** `config.load` catturava solo `FileNotFoundError`: un JSON troncato (un crash altrui a metà scrittura, un disco pieno altrove) impediva l'avvio senza una parola, e `CONFIG_VERSION` era scritto ma mai letto. Ora `save` conserva il file precedente come `config.json.bak` (hard link quando il disco lo permette, altrimenti copia: mai un istante senza file), e `load` prova il file, poi il `.bak`, poi parte da zero; il file guasto è messo da parte come `config.json.broken-<data>`, e ciò che è successo è in `cfg.notices` (`Notice`: `recovered`, `fresh`, `missing`, `newer`), che l'app dice con una notifica all'avvio e la CLI su stderr. Un valore del tipo sbagliato (`"poll_minutes": "10"`, `"paused_all": 1`, un `id` numerico) conta come danno: meglio il salvataggio precedente che un crash più tardi. La versione del formato è letta: più vecchia passa per `MIGRATIONS` (gancio pronto, oggi vuoto, testato con un passo finto; senza passo è danno), più nuova (uno Spola retrocesso) è letta per ciò che si conosce e riscritta intera: le chiavi sconosciute vivono in `Config.extra` e `Pair.extra` e tornano nel JSON al salvataggio. Un salvataggio che fallisce non è più silenzioso: `engine.save_config` lo dice (`complain` + segnale `attention` di tipo `settings`, notifica "Impossibile salvare le impostazioni"), la CLI esce con il messaggio.
- **Diagnostica (punto 5 della lista "cosa manca").** Nuovo modulo `diagnostics`: `summary(engine)` (versioni, percorsi, account con e-mail abbreviata, condizioni, preferenze, ogni coppia con stato, messaggio, sicurezza, elenchi, ultimo esito) e `storage(paths, rclone)` (versione di rclone, file e byte di log, elenchi e backup: la parte lenta, in un thread). La finestra Informazioni li mostra sotto "Risoluzione dei problemi" con il pulsante Salva di libadwaita (`set_debug_info`, file `spola-debug-info.txt`). La pagina della coppia ha la riga "Log dell'ultima sincronizzazione" (`runner.newest_log`), che apre il file con l'app predefinita o, in mancanza, la cartella con il file selezionato. I log hanno un tetto: oltre `MAX_LOG_BYTES` (50 MiB) le righe di statistica (una al secondo per ore: erano il grosso del log da 122 MB) non vengono più scritte, con una riga che lo dice; le righe sui file, gli errori e l'esito continuano. A fine giro, dopo `on_exit`, `_tidy_logs` elimina i log oltre `KEEP_LOGS` e comprime in gzip tutti gli altri tranne il più recente, che resta leggibile per la riga della pagina (`.gz.tmp` finché non è completo; un residuo di una compressione interrotta è rimosso al giro dopo). `wait()` ora attende anche la fine del thread lettore, così la CLI riordina i log prima di uscire e i test non hanno corse.
- **Disco locale (punto "nessuna guardia sul disco locale").** Spola controllava lo spazio su Koofr per i caricamenti, non quello del disco per gli scaricamenti: rclone si sarebbe fermato a metà con "no space left on device". Ora `local_space_problem(local, state, downloads)` è valutato nel thread di preparazione di ogni giro vero: se un'anteprima fresca dello stesso tipo dice quanto scende (`plan.download_bytes`), il disco della cartella deve contenerlo più `MIN_FREE_LOCAL` (200 MiB); altrimenti basta che non sia sotto quel margine; e il disco dei file di Spola (gli elenchi, scritti a fine giro: un giro che non può scriverli finisce in riparazione) non deve essere sotto `MIN_FREE_STATE` (50 MiB). Il giro non parte e la cartella dice perché, con la riprova del minuto dopo come per ogni giro che non parte. Se rclone incontra comunque il disco pieno, `summarize` traduce "no space left on device" in parole chiare.
- **Verificato con i test:** 14 test della configurazione (danno con e senza `.bak`, file mancante, tipi sbagliati, formato più nuovo che sopravvive al giro completo, migrazione finta, assenza di passo), 2 del runner con un finto rclone (tetto con statistiche escluse ma errori e file conservati; 25 log vecchi più un residuo `.gz.tmp` → 20, uno solo in chiaro, il più vecchio compresso leggibile; secondo giro), 2 di `diagnostics`, uno del motore (10 MB liberi → ERROR "nearly full" senza caricare nulla; anteprima da 100 MB sparsi e 250 MB liberi → ERROR "would download"; con il disco a posto il giro riparte e scarica).

## Appendice AE. Lotto D dell'analisi: verifica dei due lati, backup visibili, elenchi conservati (2026-10-17)

- **Verifica dei due lati (punto 1 della lista "cosa manca").** `Mode.CHECK` esisteva (`--check-sync only`, mai usato); ora è un `rclone check` vero: `verify.check_args` confronta la cartella con quella di Koofr per dimensione e checksum (Koofr ha l'MD5 di ogni file; qui si legge ogni file per calcolarlo: su una cartella grande ci vuole tempo, niente viene cambiato), con i filtri e le esclusioni della coppia, `--skip-links`, e il rapporto `--combined` in `workdir/verify.txt` (`= + - * !`: uguale, solo qui, solo su Koofr, diverso, non confrontabile). `verify.summarize_check` lo trasforma in un `Outcome` (`plan.upload` = solo qui, `plan.download` = solo su Koofr, `plan.conflicts` = diversi, `plan.error_paths` = non confrontabili, `identical` = gli uguali; exit 1 di rclone è "differenze trovate", non un errore). Il motore lo esegue come anteprima di un suo tipo (`engine.verify` = `preview(Mode.CHECK)`, motivo `verify` o `after-align`): corsia delle anteprime, mai in parallelo a un giro della stessa coppia, annullabile, esito tenuto 30 minuti; `BisyncRun` accetta la funzione di riepilogo (`summarize=`), `_handle_outcome` ignora un CHECK. Dopo ogni allineamento confermato (prima, riparazione, "carica di nuovo") parte una verifica automatica; una sincronizzazione richiesta nel frattempo la annulla (`_enqueue`), perché i file dell'utente vengono prima; l'esito arriva come avviso `verify` solo se ci sono differenze. La pagina della coppia ha "Verifica i due lati" (sottotitolo: ora e esito dell'ultima), il dialogo `VerifyDialog` con progresso ("N file confrontati") e, per ogni tipo, la pagina ad albero; una verifica chiesta con la coppia in pausa parte lo stesso (motivo `verify` tra quelli ammessi). CLI: `spola verify <id>` (exit 1 con differenze). Verificato con rclone vero fra due cartelle locali (symlink saltato senza errore, stesso contenuto/dimensione ma MD5 diverso trovato) e con il motore (29 uguali, 1 diverso, 1 solo qui, 1 solo su Koofr: niente toccato).
- **Backup locali visibili (punto 3).** `jobs.backup_runs` (per giro: data, file, byte, con una camminata di stat in un thread), `backup_files`, `restore_backup` (il file torna al suo posto; quello che c'è ora finisce prima in un giro di backup nuovo `<adesso>/`, così niente si perde; il backup resta, un ripristino non è uno spostamento; la prossima sincronizzazione lo carica su Koofr), `delete_backup_run`; i nomi sono validati (solo cartelle `%Y%m%d-%H%M%S`, mai `..`). Il dialogo `BackupsDialog` dalla riga "Backup locali" della pagina della coppia: una riga per giro con la quantità, cestino per eliminarlo, "Elimina tutti" in testata, e ogni giro si apre ad albero (`PlanTreePage`, un clic su un file chiede "Rimetterlo al suo posto?"). I 73 GB della cartella di progetto sono così raggiungibili e liberabili dall'app.
- **Elenchi conservati (punto 4).** Dopo ogni giro vero riuscito `jobs.keep_listings` copia i due `.lst` correnti e l'`.md5` dei filtri in `workdir/kept/<ora>/` (gli ultimi `KEPT_LISTINGS` = 3). `jobs.restore_listings` rimette una copia al posto degli elenchi correnti, spostando prima in `kept/replaced-<ora>/` tutto ciò che c'era (`.lst`, `-old`, `-err`, lock). Il motore espone `kept_listings` (quelle non ancora provate in questa sessione, `rt.tried_listings`) e `restore_listings` (rifiutato con un giro in corso; poi PENDING "Sincronizzazione dallo stato noto alle HH:MM" e un giro normale). La revisione di una coppia in NEEDS_REPAIR (non "sparita") con una copia disponibile apre prima `ask_repair`: "Torna a quello stato" (suggerito) o "Nuovo allineamento…" (l'anteprima di sempre). È la strada sicura: lo stato dopo l'ultimo giro riuscito è esattamente ciò che gli elenchi dicevano, e il giro normale da lì vede solo le modifiche successive, con tutte le protezioni; un riallineamento invece fa vincere il più nuovo senza chiedere. Trovato nel farlo: un elenco danneggiato (`ValueError` in `listings.parse`) finiva in ERROR con riprova ogni minuto per sempre; ora `jobs.DamagedListings` → NEEDS_REPAIR "il registro dell'ultimo stato sincronizzato è danneggiato", con `complain` del dettaglio.
- **Verificato con i test:** `test_verify` (rapporto → esito; check vero), 4 test di backup ed elenchi (giri e file, ripristino con il file corrente messo da parte, validazioni, eliminazione; 5 giri conservati → 3, ripristino con il danneggiato messo da parte e l'`.md5` rimesso), 3 del motore (verifica che non cambia nulla e trova le tre differenze + avviso; verifica automatica che cede a una sincronizzazione; elenco danneggiato → NEEDS_REPAIR → ripristino → OK con la modifica caricata e la copia non più offerta).

## Appendice AF. Lotto E: gli ultimi punti dell'analisi (2026-10-17)

- **Lettura dell'elenco fuori dal main loop.** `_update_conflicts` rileggeva l'ultimo elenco locale sul main loop all'avvio (per ogni coppia) e dopo ogni giro riuscito: misurato su `/data/archive` (34.096 voci, 5 MB) il parsing costa 727 ms, quindi all'avvio con 15 coppie erano secondi di finestra bloccata e dopo ogni giro grande un blocco di quasi un secondo. Ora `_refresh_listing` legge in un thread e applica sul main loop (conflitti, percorsi sincronizzati per il gestore di file, poi `run_finished`, `root-changed` e i nuovi conflitti nella continuazione); un numero di serie per coppia fa valere solo la lettura più recente, e una coppia rimossa nel frattempo non viene toccata. Un elenco danneggiato all'avvio non fa più cadere il motore (`ValueError` detto con `complain`, elenco considerato vuoto: il giro successivo chiede la riparazione, con la copia conservata a portata di mano).
- **Rinomine di sole maiuscole annidate su Koofr (sonda del 17 ottobre, cartella di prova `/spola-test/.rename-probe-<ora>/`, poi cancellata).** `rename_on_koofr` con cinque rinomine in ordine (`File.txt`, `Screencasts`, `Screencasts/Old.mp4`, `Screencasts/Deeper`, `Screencasts/Deeper/Clip.mp4`, ciascuna con il nome che il padre ha in quel momento, come le produce `case_renames`): nomi esatti su Koofr alla fine, contenuti intatti, 7,9 s in tutto (due chiamate rclone per rinomina), seconda esecuzione senza lavoro. Il listato di una cartella appena rinominata per maiuscole risponde con il nuovo nome. Niente da correggere. La cartella `/spola-test` vuota rimasta è stata rimossa.
- **Chiavi e firme (documentazione, nessun cambiamento di codice).** *Repository Flatpak:* la chiave GPG è una sola (Appendice H) e i client l'hanno importata dal `.flatpakref` al momento dell'installazione; una rotazione va fatta in due tempi: (1) generare la nuova chiave e firmare il repository con entrambe (`flatpak build-update-repo --gpg-sign=<vecchia> --gpg-sign=<nuova>`: ostree accetta più firme per commit), pubblicare la nuova chiave pubblica nel `.flatpakref` e nel sito e chiedere agli utenti già installati `flatpak remote-modify --user --gpg-import=spola-new.gpg spola` (un comando solo, da mettere nella pagina di installazione e nella nota di rilascio); (2) dopo un tempo ragionevole (una release almeno) togliere la vecchia. Se la chiave privata fosse compromessa, lo stesso procedimento senza il tempo di grazia, più una release che dice di reimportare. Il privato resta in `~/.config/spola-flatpak/` e nel segreto `FLATPAK_GPG_PRIVATE_KEY`; conviene una copia cifrata fuori dal laptop (oggi non c'è: se si perde, i client rifiutano gli aggiornamenti e serve reinstallare). *Installer Windows:* oggi `updates.py` verifica origine, nome, dimensione e il digest SHA-256 dell'asset dalla stessa risposta dell'API di GitHub: un asset sostituito con il suo digest passerebbe, e SmartScreen avverte a ogni installazione. Le strade: SignPath Foundation (certificato gratuito per progetti open source, firma in CI tramite la loro integrazione, con revisione del progetto) o Azure Trusted Signing (a pagamento, per persone fisiche serve una verifica d'identità); in entrambi i casi l'app verificherebbe la firma Authenticode e l'editore prima di eseguire (`WinVerifyTrust`). Nel frattempo, una firma di Spola propria: una chiave Ed25519 (minisign) nel codice, un file `.sig` tra gli asset della release prodotto in CI da un segreto, e `updates.py` che verifica la firma del file scaricato oltre al digest. È il passo più economico e indipendente da terzi; da fare con l'altra sessione, che cura il ramo Windows. Materiale pronto il 18 ottobre: chiave minisign senza password (key id `440F2327E9BC1227`, pubblica `RWQnErzpJyMPROWGTtWUJRvxMHh8hdPaJU+NhzmlE7SNKlnpn8tGNYH3`, privata in `~/.config/spola-minisign/minisign.key`, 600, copia fuori dal laptop da fare), segreto `MINISIGN_SECRET_KEY` nel repo; il brief con i passi per `windows.yml` e `updates.py` è in `~/scratch/spola-windows-signing-brief.md`.

## Appendice AG. Il file di stato e il plugin per Noctalia (2026-10-17)

Su Lucciola (niri + Noctalia 5) l'icona SNI nell'area di notifica è l'unica presenza di Spola nella shell, e il tray di Noctalia ha il difetto #4537. Noctalia 5 ha un sistema di plugin in Luau (niente più QML): voci di barra con glifo, testo e tooltip, pannelli con UI dichiarativa `ui.*`, tile del centro di controllo, provider del launcher, servizi in sottofondo; API con processi (`runAsync` con argv), file, HTTP, stato condiviso fra le voci, traduzioni; niente D-Bus diretto né watch dei file. Modello: il plugin `keep_awake` di Lucciola.

- **Spola scrive `status.json`** (`status.py`, `StatusFile` agganciato ai segnali del motore in `app.py`, dal 10/11/2026 `gui/application.py`): nella cartella di stato, atomico, al massimo uno al secondo, e comunque ogni minuto come battito; rimosso all'uscita. Solo dati, niente parole: stati con i nomi del motore (il lettore traduce), messaggi già nella lingua dell'utente, avanzamento (frazione, byte, trasferimenti, ETA, eliminazioni in coda), spazio su Koofr, chi attende l'utente. Il pid è quello della sandbox, inutile fuori: un lettore prende per spento uno Spola il cui file ha più di tre minuti. Preferenza "Icona nell'area di notifica" (`tray_icon`, solo Linux): spenta, `app.apply_tray` ferma il tray; accesa, lo ricrea.
- **Plugin `noctalia/spola/`** (id `daniel-g-carrasco/spola`, `plugin_api` 24 come `keep_awake`): `service.luau` guarda la data del file ogni 2 s (`fileInfo`), lo rilegge quando cambia (`readFileAsync`) e pubblica `spola.data` (JSON) e `spola.running`; le azioni arrivano su `spola.cmd` e diventano una chiamata `gdbus` ciascuna: `ShowWindow` e `SyncNow` dell'interfaccia `Sync1` già esistente, `ActivateAction` (`sync-all`, `pause-all`) e `Activate` (avvio via attivazione D-Bus) di `org.freedesktop.Application`. `indicator.luau`: nuvola Tabler per stato (`cloud-check`, `cloud-up` acceso in `primary`, `cloud-exclamation` in `tertiary` o `error`, `cloud-pause`, `cloud-off`), testo con percentuale o nome della cartella (impostazione), tooltip con una riga per cartella; clic apre il pannello, destro sincronizza tutto, centrale pausa/ripresa. `panel.luau`: intestazione con stato, spazio Koofr e pulsanti, una riga per cartella con barra di avanzamento e Sincronizza ora / Apri in Spola (Rivedi per chi attende l'utente). `tile.luau`: pausa e ripresa di tutto. `launcher.luau`: `/spola`, cartelle e azioni, parole nella ricerca globale. Traduzioni en/it; `noctalia plugins lint` pulito. Installazione: copia in `~/.local/share/noctalia/plugins/spola/` e un file TOML con il widget nella barra (README del plugin); da far seminare a Lucciola quando sarà stabile.

## Appendice AH. Il primo allineamento senza nulla da fare parte da solo (2026-10-17)

Domanda dell'utente: perché, se l'anteprima del primo allineamento non trova nulla, bisogna comunque confermare? Il motore preparava l'anteprima in anticipo (`_preview_ahead`, dopo 60 s di quiete) e la teneva per il dialogo; la conferma era sempre dell'utente. Ora `_preview_finished`, per un'anteprima preparata in anticipo di un riallineamento (`RESYNC`, senza `--force`) di una coppia non ancora inizializzata, con esito OK e piano vuoto (niente da copiare né da sostituire, nessun nome rifiutato, nessun errore), non stantia, coppia non in pausa e condizioni non bloccanti, chiama `confirm` da sola: il riallineamento scrive gli elenchi e la coppia passa ad "aggiornata" senza una parola. Con qualcosa da copiare, anche un solo file, resta la conferma. Vale solo per il primo allineamento: una riparazione, anche vuota, continua a chiedere (oggi con la scelta fra lo stato conservato e il nuovo allineamento), perché arriva dopo un errore che l'utente deve vedere. Test: due cartelle identiche (copie con la stessa data) → OK e `initialized` senza conferma e senza notifica; una coppia con cinque file solo qui → NEEDS_SETUP con l'anteprima pronta.

## Appendice AI. Versioni precedenti dalle copie conservate (2026-10-18)

Richiesta: rendere visibili e ripristinabili, dal gestore di file e dalla finestra, le copie che Spola già conserva in locale; non un programma di backup (niente versioni sul cloud, niente pianificazioni, niente seconda password; per lo storico lungo Déjà Dup, detto nelle Preferenze).

- **Cosa ho verificato prima (rclone 1.75.2, argomenti veri del motore).** Ogni giro ha `--backup-dir1 <backup_dir(coppia)>/<AAAAMMGG-HHMMSS>` (ora di preparazione del giro); rclone ci sposta, con il suo percorso relativo e **il suo nome** (nessun suffisso: `--suffix-keep-extension` non agisce senza `--suffix`), ogni file di questo computer che il giro sostituisce con la versione di Koofr o elimina perché eliminato su Koofr. Una copia per percorso per giro. Nel log, una sostituzione dà `Queue copy to Path1` e un solo `Moved (server-side)`; un'eliminazione `Queue delete`, `Moved (server-side)` e `Moved into backup dir`. Le copie di conflitto non passavano dalle copie conservate: restavano entrambe con il loro nome, e la risoluzione mandava quella scartata nel cestino di sistema. Un file eliminato dall'utente qui non ha copia locale: va nel cestino di sistema e, al giro dopo, in quello di Koofr. Da URI a coppia: `SyncService.locate` per prefisso su `pair.local`, dopo aver normalizzato `/home` in `/var/home`; il percorso relativo coincide con quello dentro la cartella del giro.
- **Nucleo `versions.py`, senza GTK.** `scan` legge tutte le copie di una coppia (una stat per file, in un thread); `Index` risponde a `of(rel)`, `deleted_under(cartella)`, `names_in(cartella)`, `by_id`, `summary`. Accanto a ogni cartella di giro un manifesto `<giro>.spola.json` (motivi: `replaced`, `deleted`, `realigned`, `conflict`, `restored`), scritto in modo atomico (temporaneo, fsync, rename) e unito a quello che c'è; il motore lo scrive a fine di ogni giro vero, qualunque l'esito, dai `delete_local` del piano e dal tipo di giro. Senza manifesto (giri vecchi) il motivo si ricava dallo stato: file al suo posto = sostituito, altrimenti eliminato; è solo un'etichetta. `restore(..., "copy")` scrive accanto al file `relazione (versione del 2026-10-17 12.30).odt` (lingua delle copie di conflitto, nome libero con `(2)`), `"replace"` mette prima da parte il file attuale in un giro nuovo con motivo `restored` (nome nel formato standard, unico: la pulizia lo tratta come gli altri), così la sostituzione si annulla dallo stesso elenco; un file che non c'è più torna semplicemente al suo posto. La copia di partenza resta sempre dov'è; la scrittura passa da un temporaneo nella stessa cartella. `open_copy` apre una copia in sola lettura nella cache, mai l'originale.
- **Nessuna eliminazione fuori dalla pulizia.** `jobs.prune_backups` è l'unico punto che cancella copie: ora elimina anche il manifesto del giro e i manifesti orfani o i temporanei interrotti, così l'indice non vede giri fantasma. Tolti `jobs.delete_backup_run` e i pulsanti "Elimina questo backup" ed "Elimina tutti" del dialogo della 0.3.24 (scritto nel CHANGELOG). Un test lo controlla anche staticamente: nessun `rmtree(` su `backup_dir` fuori da `jobs.py` e `paths.py`.
- **Conflitti.** La copia non tenuta va tra le copie conservate, sotto il nome del file originale e con motivo `conflict` (`Engine._keep_discarded`); `engine.trash` resta un gancio per i test.
- **Motore.** `refresh_versions(pair)` in un thread all'avvio, dopo ogni giro (dopo il manifesto), dopo una risoluzione di conflitti e dopo la pulizia; segnale `versions-changed`. `restore_version(pair, id, mode)` ripristina, rilegge l'indice, invalida l'anteprima e chiede un giro (motivo `restored`, quindi rispetta le pause).
- **D-Bus `Sync1` versione 2.** `GetFolderVersions(cartella) -> as` (i nomi con copie, per i menu), `ListVersions(uri)` e `ListDeleted(cartella)` (`aa{sv}`: id, path, time, size, reason, expires), `RestoreVersion(uri, id, mode) -> s`, `ShowVersions(uri)` (file: le versioni; cartella: i file eliminati), `ShowDeleted(uri)` e il segnale `VersionsChanged(radice)`. Tutto risponde dalla memoria. I metodi della versione 1 non cambiano.
- **Gestori di file.** L'estensione unica (Nautilus, Nemo, Caja) chiede `GetVersion`; con la 2 chiede `GetFolderVersions` insieme a `GetFolderStates` e mostra "Versioni precedenti…" solo sui file che hanno copie, "File eliminati di recente…" sulle cartelle (lì Spola guarda anche il cestino di Koofr, che non si può sapere in anticipo). Con uno Spola più vecchio non mostra nulla di nuovo. Dolphin e Thunar non possono chiedere prima: le voci ci sono sempre (Thunar: versioni solo sui file, eliminati solo sulle cartelle), e la finestra dice esplicitamente quando non c'è nessuna copia.
- **Finestra.** `VersionsDialog` (file: copie con data, motivo, dimensione, "copia locale, conservata fino al…", Apri una copia; clic su una riga: "Ripristina come copia" suggerito, "Sostituisci il file attuale", con la frase che il giro dopo porta la modifica su Koofr; eliminati: le copie locali e, sotto, il cestino di Koofr della cartella con "nel cestino di Koofr fino al…", ricerca per nome, e la riga sul buco tra cancellazione locale e giro successivo). Sezione "Copie conservate" nella pagina della coppia (quante, quanto spazio, da quando, cosa succede allo scadere) con `KeptCopiesDialog` e la ricerca. Preferenze: la frase sulla conservazione e Déjà Dup.
- **Verificato:** test del nucleo con una prova reale rclone da `jobs.prepare` (disposizione e motivi), test del motore sui criteri di accettazione (sovrascritto da Koofr → copia → ripristino come copia → su Koofr al giro dopo; eliminato su Koofr → ritrovato dalla cartella e rimesso al suo posto; sostituzione annullabile; nessuna copia persa), conflitto scartato tra le copie, D-Bus versione 2, estensione con uno Spola vecchio e nuovo, menu di Dolphin e Thunar, pulizia con manifesti; prova in un Nautilus vero con `tools/nautilus_smoke.sh` (il percorso delle versioni per D-Bus, fino al file su Koofr); screenshot dei dialoghi.

## Appendice AJ. Il cestino di Koofr letto una volta, pagina per pagina (2026-10-18)

Primo uso reale di "File eliminati di recente" su una sottocartella di `work`: lunga attesa, poi "Koofr's trash could not be read: /api/v2/trash: The read operation timed out". Misura (solo lettura): le copie locali si leggono in 0,3 s e si filtrano in centesimi; il cestino di Koofr invece non si può chiedere per cartella, solo per account, e oggi ha 86.917 voci in 87 pagine da 1.000: 78 s, e una pagina può andare in timeout, il che faceva fallire tutto. Ora `Engine.trash_entries(listener)` legge il cestino in un thread condiviso da tutte le finestre (`TrashRead`): consegna ogni pagina appena arriva (`done=False`, prima le cancellazioni più recenti), riprova una pagina fallita fino a `TRASH_TRIES` volte, e se una continua a fallire chiude con l'errore e tiene ciò che ha letto; una lettura completa serve per `TRASH_TTL_S` (5 minuti), invalidata dopo un ripristino dal cestino, dopo un giro che ha eliminato o spostato su Koofr e al cambio di account. `trash_deletions` (il dialogo "Ripristina dal cestino di Koofr") usa la stessa lettura. Il dialogo dei file eliminati mostra le voci della cartella man mano, con "N file dell'account letti finora"; una pagina che non aggiunge nulla per la cartella aggiorna solo il contatore. Prova sul cestino vero: prime 1.000 voci dopo 3,3 s, lettura completa in 79 s senza errori, seconda apertura immediata.


## Appendice AK. Su Windows quel che mancava delle versioni 0.3.16-0.3.28 (2026-10-19)

Revisione dei commit fatti su `main` mentre il port viveva sul ramo `windows`, ora unito e cancellato: il CI Windows gira su ogni push a `main` e i suoi test bloccano il pacchetto. Tre funzioni non arrivavano su Windows, e lo Spola installato usava troppa memoria.

- **Sospensione forzata.** Su Linux logind avvisa prima di una sospensione che ignora il blocco (`SleepWatch`), e il motore ferma il giro reale con `before_sleep` e lo riprende con `after_sleep`. Su Windows la richiesta di restare sveglio (`Gtk.Application.inhibit`) funziona, ma chiudere il coperchio o la batteria scarica sospendono comunque. Ora la finestra nascosta dell'icona (`wintray.py`, una finestra di primo livello: riceve i broadcast) gestisce `WM_POWERBROADCAST`: `PBT_APMSUSPEND` chiama `before_sleep` subito (Windows sospende poco dopo la risposta), `PBT_APMRESUMEAUTOMATIC` chiama `after_sleep` dal main loop.
- **Versioni precedenti in Esplora file.** I verbi di `explorer.py` sono quattro: ai due esistenti si aggiungono "Versioni precedenti…" sui file (`*`) e "File eliminati di recente…" sulle cartelle (`Directory`), con `Spola.exe --versions` e `--deleted`, che lo Spola in esecuzione riceve e apre come la chiamata D-Bus `ShowVersions`/`ShowDeleted`. La condizione `AppliesTo` non può sapere quali file hanno copie, quindi la voce è su ogni file della coppia e la finestra dice quando non ce ne sono. Il disinstallatore toglie anche le due chiavi nuove. Il consiglio di un programma di backup nomina la Cronologia file di Windows invece di Déjà Dup.
- **Firma minisign dell'installer** (preparata il 18 ottobre, Appendice AF). Il job `release` di `windows.yml`, l'unico che vede `MINISIGN_SECRET_KEY`, installa minisign da apt, firma installer e zip portabile con un commento fidato `timestamp:… file:<nome> hashed`, verifica con la chiave pubblica e carica i `.minisig` accanto ai file. `minisign.py` verifica con la sola libreria standard: Ed25519 dalla verifica di riferimento della RFC 8032 (circa 9 ms), la forma prehashed `ED` su BLAKE2b-512 e la firma globale sul commento. `updates.py` offre l'aggiornamento solo con installer, digest e `.minisig` tra gli asset della release, calcola BLAKE2b insieme allo SHA-256 durante lo scaricamento e avvia l'installer solo se la firma è della chiave di Spola e il commento nomina proprio quel file (un installer firmato di un'altra versione non passa). Provato con minisign 0.12 (MSYS2): firme vere accettate, file, commento e chiave alterati rifiutati; il passo del CI provato in locale con una chiave di prova, con il segreto come file intero o come sola riga base64. Un test controlla che la chiave pubblica del CI sia quella di `updates.py`.
- **Memoria: un monitor per tutto l'albero.** Lo Spola installato occupava 1,49 GB di memoria privata e 5.722 handle con le coppie `work` ed `Elettrico`. Misura isolata: 500 `Gio.FileMonitor` di cartelle costano 259 MB, 531 KB ciascuno (`GWin32FileMonitor` alloca un buffer di `FILE_NOTIFY_INFORMATION` di circa mezzo MB per monitor), quindi il watcher con un monitor per cartella e un tetto di 4.096 arrivava a 2 GB. Su Windows `TreeWatcher` è ora `WinTreeWatcher` (`winwatch.py`): un solo `ReadDirectoryChangesW` ricorsivo per coppia, overlapped, in un thread, con buffer da 64 KB, filtro su nomi, dimensioni e scritture (non sugli attributi: gli stati di sincronizzazione che Spola scrive per Esplora file sono attributi e tornerebbero come modifiche), consegna subito sul main loop con priorità `PRIORITY_DEFAULT`, raggruppando i nomi arrivati mentre il main loop era occupato. Il primo tentativo li consegnava a lotti dopo 200 ms, e `test_a_move_from_koofr_is_not_taken_for_a_change_here` lo ha preso: la rinomina fatta da rclone arrivava dopo la fine del giro (che il runner comunica con `idle_add`) e partiva un secondo giro per niente; consegnati subito e con priorità più alta di `idle_add`, arrivano prima, come con Gio. Misura: circa 120 KB e pochi handle per coppia, qualunque sia il numero di cartelle. Un buffer traboccato (0 byte o `ERROR_NOTIFY_ENUM_DIR`) comunica la radice `""`, quindi un giro che guarda tutto; `stop()` sveglia il thread con un evento e annulla la lettura (`CancelIoEx`), e la cartella si può cancellare subito dopo. I percorsi arrivano con "/": il watcher Gio su Windows li passava con "\", per cui le esclusioni (`excluded_by` divide su "/") e gli stati in attesa non riconoscevano i file nelle sottocartelle. Test: 300 cartelle con un aumento di al massimo 4 handle una volta avviato il processo, file annidato, rinomina, cartella cancellata, file escluso, trabocco con un buffer di 16 byte, arresto.
- **Avvio al login senza la chiave Run.** Il primo CI Windows con i test bloccanti (su `ac72f6e`) è fallito su `test_autostart.WindowsTest.test_run_key`: `set_autostart` apriva `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` per scriverci, e il profilo del runner non ha la chiave. Lo stesso succede a un profilo che non ha mai avuto un programma all'avvio. Ora la chiave si crea quando c'è un comando da scrivere (`CreateKeyEx`); senza comando, una chiave mancante non ha niente da togliere. Il test prima falliva in silenzio, quando i test Windows non bloccavano.

## Appendice AL. Rete, icona, stati e carattere su Windows (2026-10-19, 0.3.30)

- **"In pausa, non in linea" con la rete funzionante.** Dopo il giro della riorganizzazione di `/data/work` Elettrico restava fermo su "Non in linea". `Gio.NetworkMonitor` (su Windows `GWin32NetworkMonitor`) nello Spola in esecuzione diceva "nessuna rete", un processo nuovo con lo stesso monitor diceva "disponibile, connettività piena": il monitor si era fermato su un cambio di rete (Ethernet e Wi-Fi sullo stesso router) senza più riprendersi. Su Windows `Engine.network_available()` ora chiede alla Network List Manager (`INetworkListManager::GetConnectivity`, slot 13 della vtable, lo stesso oggetto COM già usato per il costo della connessione): conta come rete una sottorete, una rete locale o internet, IPv4 o IPv6; "nessun traffico" da solo no. Letta ogni 15 s con le altre condizioni (`winconditions.Conditions.connected`), un cambio richiama il motore; se Windows non risponde, si torna a GLib. La diagnostica mostra entrambe.
- **Icona della barra del titolo.** GTK dà a Windows un'icona da 48 px per ogni finestra (`WM_GETICON` letto: 48×48 piccola e grande) e la barra la riduce a 16 senza filtro; in più a 16 px gli archi dell'icona sono larghi un pixel. `build-aux/windows/spola-small.svg` è l'icona ridisegnata per 16-24 px (archi di 2 px a 16, pallini più grandi, lo stesso disco con lo spessore); `make_ico.py`, copia di quello del modello, la usa per 16, 20 e 24 e chiude la vista sul disco (`16 16 480 480`), così sulla barra delle applicazioni l'icona arriva al bordo come le altre. `app.native_windows()` osserva `Gtk.Window.get_toplevels()` e a ogni finestra che si mappa (anche i dialoghi, che con la barra di sistema sono finestre a sé) applica la barra scura o chiara e manda `WM_SETICON` piccola e grande con l'icona di Spola.exe alle misure di `GetSystemMetricsForDpi(SM_CXSMICON/SM_CXICON)` (`PrivateExtractIconsW`). Prima solo la finestra principale seguiva il tema scuro. Provato con una finestra GTK di prova: icona piccola 16×16, grande 32×32. Lo stesso nelle tre app gemelle, che però hanno icone a riquadro colorato leggibili a 16 px: lì basta l'icona giusta e il .ico con anche i 20 px.
- **Icone di stato invertite.** Nell'area di notifica Windows non ricolora le icone, e Spola usa i dischi colorati (`status_badge`); nella finestra c'erano le simboliche nel colore del testo, che con il tema scuro diventano un disco chiaro con il segno scuro, il negativo. Su Windows anche la finestra usa i dischi colorati; su Linux restano le simboliche.
- **Carattere.** A 100% (due Full HD) il testo sembrava sfocato: la scala di sistema era 96 DPI, quindi nessun ridimensionamento di Windows, ma GTK prende Segoe UI 9 e libadwaita è disegnato per 11 punti, e sottotitoli e didascalie diventavano minuscoli. Su Windows `larger_system_font()` porta `gtk-font-name` a 7/6 di quello di Windows, al mezzo punto (9 → 10,5), e lo rifà se Windows lo cambia. Scelta dell'utente fra 9, 10 e 10,5 su un confronto disegnato.

## Appendice AM. La verifica indipendente del 20/10/2026 (0.3.31)

Una sessione separata, senza il contesto di questo lavoro ("white room"), ha verificato la 0.3.30: integrità dei dati come priorità, poi sicurezza, ridondanza, velocità e qualità. Rapporto, prove (18 script con rclone vero fra cartelle locali, una sul Koofr vero dentro `/spola-test`, poi rimossa), misure e patch stanno nel rapporto di audit esterno al repository. Esito: nessun percorso che perda o corrompa un file (kill a metà giro, conflitti, spostamenti, due computer sulla stessa cartella, junction, percorsi lunghi, nomi NFD, file in scrittura, ripristini); il primo pericolo trovato è uno stallo, non una perdita. Finding: un Alto (A-01, plausibile), undici Medi, diciotto Bassi.

Integrato nella 0.3.31 (tre commit del branch `audit/2026-10`, portati su `main` in fast-forward):

- **M-01, gemelli spostati insieme:** `--track-renames-strategy hash,modtime`. rclone abbinava gli spostamenti per sola dimensione e MD5 e, fra copie identiche, prendeva il primo candidato di una mappa (ordine casuale); bisync scriveva nel listing la data del sorgente: il gemello sbagliato arrivava con la data dell'altro e il giro dopo era "modificato" (i 737 file del 19/10). Con la data fra i criteri: 0 errori su 80 in locale, 0 su 6 sul Koofr vero; se nessuna data combacia rclone copia e cancella (sicuro, più lento).
- **M-02 e M-03, conferme senza uscita:** bisync conta per `--max-delete` anche i file spariti da entrambi i lati, che l'anteprima non elenca, e `changed_here` conta anche i file in conflitto o cambiati allo stesso modo: il limite del giro confermato, preso dalla sola anteprima, lo fermava di nuovo a ogni conferma. Ora `Outcome.excess` (letto dalla riga di abort di bisync) e `PairRuntime.safety_changed` entrano in `confirmed_max_delete` e `confirmed_max_changes`, anche nella CLI.
- **M-11:** lo stato si ricalcola quando la lettura del listing dopo un giro porta (o toglie) conflitti; prima restava "aggiornata" fino al giro successivo.
- **M-06:** la pulizia dei backup scaduti dai timer di `start()` va in un thread (`prune_now`): un `rmtree` di 20.000 file fermava la finestra per 2 s.
- **B-05:** il motivo di uno stop di sicurezza in parole di Spola (`safety_message`), non la riga di bisync.
- **M-04 e A-01, aggiornamenti:** l'installer accettato è solo quello con il nome della versione del tag (`installer_name`), contro un ritorno a un installer vecchio ma firmato; quello verificato resta aperto in sola lettura senza condivisione di scrittura fino all'uscita di Spola (`hold`), così nessun processo dell'utente lo sostituisce prima che Setup lo legga (anche elevato, nelle installazioni per tutti gli utenti); `/CURRENTUSER` per le installazioni per utente. Il test della patch usa `whoami.exe`; che Inno Setup legga il proprio installer tenuto così lo prova il CI Windows, che nel passo dell'aggiornamento sopra uno Spola in esecuzione ora tiene aperto l'installer con la stessa condivisione.
- **M-05, CI:** token in sola lettura nei job di test di `flatpak-repo.yml` (scrittura solo in `publish`), `persist-credentials: false` in `test.yml`, SHA-256 di rclone verificato anche nei job di test.

Fatti subito dopo, nella stessa versione:

- **B-16, il test intermittente (appendice 6 del rapporto):** `test_previous_versions_kept_found_and_restored` cadeva ogni tanto nella suite completa, mai da solo, con un ERROR. `restore_version` non rifiutava i ripristini durante un giro (a differenza di `resolve_conflict`): nella suite, più lenta, un giro di seguito (gli eventi del monitor sui file scritti dal giro) poteva essere in corso al momento del ripristino, e su Windows `keep_aside` non può spostare un file che rclone tiene aperto. Ora il ripristino durante un giro vero è rifiutato con "Wait for the current sync to finish." (`ValueError`, che finestra e D-Bus già mostrano); le anteprime non lo bloccano. Il test aspetta che non ci siano giri prima di ogni ripristino, e un test nuovo prova il rifiuto.
- **M-08:** su Windows "Apri una copia" non apre una copia che Windows eseguirebbe (programmi, script, installatori, collegamenti, file `.reg`, `.url`...: elenco fisso in `win32.RUNS_WHEN_OPENED` più `AssocIsDangerous` di shlwapi, che segue le policy del sistema; conta l'ultima estensione, come per Windows: `Fattura.pdf.exe` è un programma): la mostra nella sua cartella e lo dice.

Restano, in quest'ordine: M-10 (copie delle versioni sovrascritte su Koofr: scelto "solo nei giri a rischio"), i Bassi rapidi (B-01 frammenti `.partial`, B-02 junction nei walk, B-03 monitor di Windows che non riparte, B-04, B-06, B-09, B-10, B-11, B-12, B-13), poi gli strutturali: M-07 (lavoro pesante sul main loop della finestra) e un modulo unico per i percorsi (B-07, B-08); M-09 (nomi non UTF-8 su D-Bus).

## Appendice AN. I Bassi della verifica, e niente copie su Koofr (2026-10-20, 0.3.32)

**M-10, copie su Koofr: provato e tolto.** La verifica proponeva `--backup-dir2` perché "Koofr non ha versioni dei file". Fatto "solo nei giri a rischio" (primo allineamento, riparazione, giro confermato dopo molti file cambiati qui; copie in `/.spola-copie/<percorso su Koofr>/<giro>`, fuori da ogni cartella sincronizzata, con la stessa retention dei backup), è stato tolto prima del rilascio, per due ragioni.

- Il presupposto è sbagliato: Koofr tiene da sé le versioni precedenti di un file sovrascritto, 120 giorni con l'account gratuito e fino a 2 anni con quelli a pagamento, fino a cinque versioni, esclusi i file oltre 5 GB (help center di Koofr, come già nel punto sui backup [V]); le eliminazioni vanno nel cestino, da cui Spola ripristina.
- `--backup-dir` di rclone sposta nella cartella di backup il file da sostituire quando lo controlla, e il nuovo arriva solo quando tocca a lui fra i trasferimenti. Misurato fra due cartelle locali (40 file da 256 KB sostituiti, `--transfers 2`, `--bwlimit 2M`): con `--backup-dir2` mancavano dal secondo lato tutti e 40 insieme, per circa 5 secondi; senza, mai nessuno. Su Koofr, in una riparazione, i file sostituiti mancherebbero per tutta la durata dei caricamenti, e l'altro computer che sincronizza la stessa cartella li vedrebbe eliminati: li cancella (nel suo backup) e poi li riscarica, oppure si ferma al controllo delle troppe eliminazioni. Se n'era accorto da solo un test del motore, che a metà giro non trovava il file su "Koofr".

Lo stesso succede da sempre qui con `--backup-dir1`, per la stessa ragione: durante un giro che sostituisce file su questo computer, quei file mancano finché non sono scaricati. Lo vede solo chi apre un file a metà giro, e il monitor lo prende per un cambiamento durante il giro (un giro in più alla fine). Il testo del primo allineamento torna a dire "nel backup di Spola o nelle versioni precedenti di Koofr".

**I Bassi rapidi:**

- **B-01:** i frammenti `<nome>.<8 cifre esadecimali>.partial` di un download interrotto (forma verificata con rclone 1.75.2) si rimuovono dopo un giorno, con la pulizia giornaliera nel thread di `prune_now`: solo quella forma, solo file normali, non nelle cartelle escluse né dentro link e junction.
- **B-02:** `local_files`, `being_written`, `scan_names` e `refused_paths` non entrano nelle junction NTFS, come rclone (`--skip-links`).
- **B-03:** il monitor di Windows che perde la cartella (unità tolta) riprova con attese crescenti (5, 15, 30, 60 s) e, quando la cartella torna, segnala la radice: un giro di controllo.
- **B-04:** i file in scrittura lasciati fuori da un giro passano da `exclude_lines` come i nomi rifiutati: un carattere di controllo diventa `?`.
- **B-06:** nel CI `-W default -W ignore::DeprecationWarning:gi.events` (PyGObject su Python 3.14 avvisava a ogni giro del main loop: 34.000 righe). Un filtro in `tests/_setup.py` non basterebbe: senza opzioni `-W`, `unittest` rimette `default` davanti a tutti i filtri quando parte. I due test che fanno lamentare Spola apposta catturano lo stderr e controllano che lo dica.
- **B-09:** password, voci di Esplora file, estensione del file manager, esclusioni e Sign Out dicono cosa non va (stderr o un toast); le esclusioni si scrivono intere o niente (file temporaneo e `os.replace`).
- **B-10:** "Later" dopo l'ultimo chunk non avvia l'installer; la verifica chiusa durante il giro lascia il listener, e torna la notifica "uguali"; le Preferenze chiuse prima degli 800 ms applicano i giorni, con la domanda sulla finestra; i conflitti si ricostruiscono solo quando cambiano (un menu aperto non si chiude più da solo); un sign-out durante la lettura del cestino lo dice una volta sola e ferma la lettura; niente cookie 0 da rilasciare; "Link copiato" anche su Linux. Non fatto: `scan_names` nell'importazione da Koofr Desktop, perché i nomi rifiutati restano fuori a ogni giro e la cartella li elenca comunque.
- **B-11:** `remove` della CLI prende il lock della coppia (`take_pair_lock`, lo stesso dei giri); senza bus di sessione la CLI guarda il file di stato, che l'app riscrive ogni minuto (non su Windows), e altrimenti dice che non può saperlo.
- **B-12:** la password segue un redirect solo verso lo stesso host e in https (`_PasswordStaysHome`); un aggiornamento non legge più byte di quelli dichiarati dalla release (512 MB al massimo se non li dichiara) né più di 1 MB della risposta di GitHub.
- **B-13:** azioni pinnate a SHA in Build, Test e Flatpak repository (controllati con `gh api` contro v7.0.1, v7.0.2 e v8.0.2, gli stessi di Windows); Build in sola lettura tranne il job della release; nel build di Windows `find_rclone` usa solo il `rclone.exe` incluso (il CI avvia già l'app congelata senza `SPOLA_RCLONE`); Setup toglie `{app}\_internal` prima di copiare la versione nuova. Restano la firma del bundle `.flatpak` allegato alla release e un piano di rotazione della chiave minisign.
- **B-18:** commenti e documentazione corretti (`--track-renames` con la data, `wintray`, `prune_now`).

Restano gli strutturali: M-07 (lavoro pesante sul main loop della finestra), un modulo unico per i percorsi (B-07, B-08) e M-09 (nomi non UTF-8 su D-Bus); B-14, B-15 e B-17 sono teorici o voluti.

## Appendice AO. Gli strutturali della verifica, e le versioni di Koofr provate (2026-10-20, 0.3.33)

**Le versioni di Koofr, provate.** Dentro `/spola-test/versions-20261020`, poi rimossa: un file caricato con rclone e sovrascritto con rclone; `GET /api/v2/mounts/{mount}/files/versions?path=` (risponde anche la v2.1) elenca la versione precedente (`{"versions": [{"id", "type", "modified", "size", "contentType", "tags"}]}`, la dimensione era quella del primo contenuto). Quindi Koofr tiene le versioni anche dei file che sostituisce Spola, e i due testi delle copie conservate che dicevano il contrario sono corretti. L'endpoint non è documentato da Koofr: se un giorno servisse mostrare quelle versioni in Spola, si parte da qui.

**M-07, lavoro pesante fuori dal main loop:**

- anteprima: i file per cartella dell'ultimo giro (`filetree.folder_counts`) si contano una volta nel thread che prepara l'anteprima (`Preview.base_counts`), non fino a nove volte sul main loop; `build` e `whole` lavorano solo su ciò che la lista contiene;
- ripristino di una copia e "Apri una copia" in un thread; durante la copia nessun giro della coppia parte (`PairRuntime.copying_back`, controllato da `_pair_free`); il ripristino è rifiutato anche con un giro vero in preparazione; D-Bus risponde a `RestoreVersion` a copia fatta;
- giorni di backup ridotti: il conto dei backup da cancellare in un thread; se fallisce, i giorni tornano come prima;
- "Informazioni": i listing letti nella parte lenta, in thread, con gli errori detti;
- pagina della coppia: esclusioni, log e conflitti riletti solo quando possono essere cambiati (`stat` del file delle esclusioni, la tupla dei conflitti, il log una volta che c'è);
- "File eliminati di recente": ogni pagina del cestino guardata una volta, il disco interrogato una volta per percorso, ricostruito solo il gruppo del cestino e solo quando cambiano le righe mostrate;
- Linux: le cartelle da sorvegliare trovate sul main loop per 50 ms al massimo, il resto in un thread e aggiunto a blocchi di 200 (un albero piccolo resta immediato, come i test si aspettano). `tests/test_watcher.py` gira anche su Windows, dove i monitor di Gio esistono.

**B-07 e B-08, un modulo per i percorsi:** `places.py` (dentro/fuori in locale e su Koofr, la coppia di un percorso, "~", il nome libero). Su Windows il confronto è senza maiuscole come in NTFS, lettera per lettera (`lower()`, non `casefold()`: "ß" non è "ss"). Uniti anche `rclone.share_link`, `listings.count` su `counts`, `window.show_in_pair` e `rclone.MODIFY_WINDOW_NS`.

**M-09:** i nomi non UTF-8 restano fuori dalle risposte D-Bus (`sendable`); le estensioni, dopo una risposta fallita, considerano la cartella nota per 30 secondi invece di chiedere a ogni ridisegno.

Della verifica restano B-14, B-15 e B-17 (teorici o voluti), la firma del bundle `.flatpak` e un piano di rotazione della chiave minisign.

## Appendice AP. La verifica del lavoro di Codex (2026-10-30, 0.3.38)

Le versioni dalla 0.3.34 alla 0.3.37 le ha scritte Codex il 29/10 (conferma della review di `work`, impostazioni su Windows, cestino di Koofr, condivisione; specifiche in `docs/superpowers/`). Verificate il 30/10 contro le richieste di Daniel e le specifiche, con due revisori indipendenti sul codice: nessun difetto che tocchi i file, le regole di sicurezza della conferma intatte (stesso `changed_here` del giro vero, tetti e margine invariati, anteprima superata ancora invalidata). Di procedura: v0.3.35 taggata su un build rosso (ritirata di fatto, mai pubblicata, ora detta nel CHANGELOG); la 0.3.36 è arrivata a Linux mentre Windows falliva, allineata dalla 0.3.37.

**Il cestino, misurato** (lettura di sola consultazione dalla sandbox, con il via di Daniel): 88 pagine, 87.790 voci, quasi tutte sotto 1 s, la prima 9,8 s, l'ultima 14,9 s; l'elenco finisce con una pagina piena senza cursore. Il `TRASH_TIMEOUT` di 10 s della 0.3.34 avrebbe fatto fallire l'ultima pagina a ogni tentativo: ora 40 s. Una pagina vuota o un cursore che non avanza sono la fine dell'elenco (com'era prima), non un errore. Una lettura fermata si riprende entro `TRASH_TTL_S`; più tardi riparte dalla prima pagina, perché le eliminazioni più recenti stanno in testa.

**La condivisione:** il bundle di Koofr nomina un solo link per elemento, ma `GET /mounts/{id}/links` li ha tutti, e le versioni prima della 0.3.36 ne creavano uno a ogni "Copy Koofr Share Link": lo snapshot ha `other_links`, la finestra dice quanti sono e Revoke Link (`revoke_links`) li toglie tutti. Il link di una cartella superiore è descritto come quello proprio (`_link_description`: password, scadenza, pulsante download). I percorsi si confrontano senza maiuscole (`_same`, come `places.py`). Voce di menu "Share on Koofr…". Tolto `rclone.share_link`, `app._show_link`, `explorer.link_error`: nulla li usava più.

Restano dalla verifica, non fatti: i limiti del piano Koofr in parole generiche (`passwordRequiredReason` non usato); un invito fallito lascia una condivisione vuota su Koofr; una pagina `/bundle` per livello all'apertura; "Request files" e la panoramica delle condivisioni (seconda consegna).

## Appendice AQ. Il codice in quattro strati (2026-11-10)

Daniel sta dando la stessa struttura a tutti i suoi programmi (Meridiana, il modello GTK, P7M Extractor, PDF Cropper, Cartiglio): quattro cartelle con gli import in un verso solo. **Il core non sa che esiste una finestra, la finestra non fa conti.** Spola è arrivata per ultima perché è la più grande: 55 moduli spostati, nessuna riga di logica cambiata.

| Strato | Cosa contiene | Può importare |
|---|---|---|
| `core/` | `activity`, `filetree`, `filters`, `grouping`, `places`, `progress`, `states`: da valori a valori | `core`, `i18n` |
| `data/` | `listings` (gli elenchi che scrive rclone bisync), `atomic` (file scritti interi o per niente) | `data`, `i18n` |
| `app/` | i servizi senza finestra: `commands`, `control`, `command_errors`, `preferences`, `engine` con le sue parti `trash_service` (cestino di Koofr e ripristini), `conflict_service` (conflitti e nomi rifiutati) e `pair_status` (lo stato di una cartella); `plan_text` (le parole di un'anteprima, per la finestra e per la riga di comando); `rclone`, `runner`, `bisync_lock`, `jobs`, `preflight`, `config`, `paths`, `storage`, `services`, `koofr_api`, `sharing`, `trash`, `versions`, `conflicts`, `verify`, `account`, `migrate`, `recent`, `remote_folders`, `status`, `updates`, `minisign`, `diagnostics`, `report`, `log`, `errorlog`, `autostart`, `portal`, `secrets`, `sleep`, `watcher`, `dbus_service`, `file_managers`, e per Windows `win32`, `winsys`, `winwatch`, `winconditions`, `wintoast`, `explorer`, `explorer_status`, `cloudfiles` | `app`, `core`, `data`, i nomi del pacchetto |
| `gui/` | `application` (era `app.py`), `window`, `ui`, i dialoghi in file propri (`add_folder`, `import_dialog`, `sharing_dialog`, `update_dialog`, `preview_dialog`, `verify_dialog`, `conflicts_dialog`, `rename_dialog`, `path_list`), i componenti condivisi `about_widgets`, `input_style`, `release_dialog`, `secondaries`, `sizing` e `update_widgets`, le misure generate in `style_values`, `plan_tree`, `trash_search`, `tray`, `wintray`, `winquirks` | tutto |
| radice | `__init__` (i nomi e `PACKAGE_DIR`), `__main__`, `cli` (un ingresso come la finestra), `i18n` | |

Un modulo è stato messo dove dice ciò che fa, non ciò che importa oggi: il motore usa il ciclo principale di GLib ma non è una finestra, quindi sta in `app/`.

**La prova**: `tests/test_strati.py`, lo stesso file degli altri programmi. Legge gli import con l'AST e fallisce con file, riga e regola. Nessun import va contro il verso degli strati.

**La tabella è completa** (dal 06/12/2026): `tests/test_progetto_moduli.py` legge le righe della tabella e fallisce se un file di `src/spola` non è nominato nella riga del suo strato. Un modulo nuovo si aggiunge qui nello stesso commit.

**GLib e Gio in `app/`** (decisione di Daniel, 10/11/2026). La regola generale dice che il toolkit si importa solo in `gui/`. Ma `gi` non porta solo le finestre: porta anche GLib (il ciclo principale, i timer), GObject (i segnali), Gio (D-Bus, i monitor dei file) e libsecret (il portachiavi), e i servizi di Spola vivono lì sopra: il motore, il servizio per i file manager, il portale, logind, il monitor delle cartelle, la password. Riscrivere il motore che decide cosa succede ai file dell'utente per toglierli non porterebbe nulla. Quindi in Spola `app/` può importare ciò che non mostra nulla: l'elenco è `WINDOWLESS` nella prova (`GLib`, `Gio`, `GObject`, `Secret`). Restano vietati Gtk, Adw e Gdk fuori da `gui/`, e qualsiasi `gi` in `core/`. Il prezzo: i servizi di Spola restano legati a GLib e non si portano così come sono in un programma Qt.

Restano **3 debiti**, una chiamata ciascuno, scritti nell'elenco `DEBTS` della prova, che può solo accorciarsi:

1. `core/progress`: `GLib.format_size` per le dimensioni; in `core/` serve una funzione propria con le stesse parole.
2. `app/diagnostics`: le versioni di GLib, GTK e libadwaita; gliele passa `gui/`, come nel modello.
3. `cli`: una chiamata D-Bus per sapere se l'app sta girando; va in un servizio di `app/`.

**Come è stato fatto**: uno script sposta i moduli con `git mv` e riscrive solo gli import (`tools/strati/move_flat_package.py` e `plan_spola.py` nel modello `app-template`), un secondo fa le sei correzioni a mano (`apply_spola.py`): i due moduli che trovavano il checkout dal proprio posto ora lo chiedono al pacchetto (`PACKAGE_DIR`), un import dentro una stringa di una prova, una prova che leggeva i sorgenti per percorso, gli import nascosti di PyInstaller, l'elenco dei sorgenti di `compile_po.py`, i commenti di posizione di `it.po`.

**Cosa è stato verificato** è nella tabella del modello (`app-template/docs/allineamento.md`).

## Appendice AR. Da fare (registrato l'11/11/2026, nulla di implementato)

In ordine di priorità. Il lavoro parte solo su richiesta.

**1. FATTO nella 0.3.45 (appendice AS). Bug: rinominare una cartella condivisa distrugge il link pubblico di Koofr.** L'11/11/2026, coppia `community` (`~/data/community` e `/data/community`, 179 voci): `libera/events/2026-10-20-non-è-altrove` rinominata in locale in `2026-11-20-non-è-altrove` (50 file); sulla vecchia c'era un link pubblico già aperto 4 volte. Al giro delle 16:26 su Koofr è comparsa la cartella nuova e la vecchia è sparita (per un minuto circa entrambe), senza "too many deletes"; il link dava 404 ed era sparito da `GET /api/v2/mounts/{id}/links` (da 3 a 2). Ipotesi da verificare: con `--track-renames` rclone sposta i file uno per uno e poi toglie la cartella vecchia, che lato server non viene mai rinominata. Da fare: una cartella intera rinominata o spostata in locale si rinomina su Koofr come cartella, in una sola operazione (verificare prima se così il link resta); se il link non si può conservare, accorgersene prima di togliere un percorso remoto che ha un link, avvisare, proporre di ricrearlo sul percorso nuovo dicendo che l'indirizzo cambia. Mai un link perso in silenzio. File probabili: `jobs.py`, `activity.py`, `koofr_api.py`, `rclone.py`.

**2. FATTO nella 0.3.45 per un elemento solo (appendice AS); il caso di più elementi aspetta la scelta del punto 3. La finestra di condivisione, da rifare.** Secondo le linee guida GNOME attuali (HIG, libadwaita): gerarchia chiara, un'azione principale evidente, righe e controlli standard, niente fatto a mano dove esiste il widget giusto. Bug: all'apertura la prima riga di testo risulta selezionata da sola; nessun testo selezionato finché non lo fa l'utente. Deve reggere anche più elementi (punto 3) e funzionare su Windows. File probabile: `sharing_dialog.py`.

**4. FATTO nella 0.3.45 (appendice AS). La finestra dell'aggiornamento, da rifare** (chiesto il 13/11/2026). Una finestrella fatta meglio di quella attuale, con una UX decente, secondo le regole di GNOME. File: `gui/update_dialog.py`.

**3. FATTO nella 0.3.46, con la scelta D di Daniel del 14/11/2026 (un elemento alla volta, detto): vedi in fondo all'appendice AS. Condivisione con selezione multipla.** Più file, o file e cartelle insieme, e la voce di condivisione del file manager: oggi il caso non è gestito bene. Prima del codice, proporre le alternative con pro e contro (per esempio un link per elemento, in elenco, con "copia" per ciascuno e "copia tutti"). File probabili: `file_managers.py`, `extensions/spola-files.py`, `dbus_service.py`, `sharing_dialog.py`.

## Appendice AS. La cartella rinominata e i link pubblici (2026-11-13, 0.3.45)

**Provato su Koofr vero** (cartella usa e getta fuori da ogni coppia, link revocati e cartella tolta alla fine):

| Cosa | Esito |
|---|---|
| cartella con link, spostata lato server in un'operazione (`rclone moveto`, "Server side directory move") | il link resta: stesso id, stesso indirizzo, percorso aggiornato, risponde 200 |
| la stessa, dentro cartelle che su Koofr non esistono ancora | come sopra |
| i file spostati uno per uno in una cartella nuova, poi `rmdir` della vecchia (quello che fa bisync) | il link sparisce da `GET /mounts/{id}/links` e dà 404 |
| un file con link, spostato lato server (quello che fa `--track-renames`) | il link segue il file, anche in un'altra cartella |
| date e MD5 dei file dopo lo spostamento della cartella | identici |

L'ipotesi dell'11/11 era giusta: bisync non rinomina mai una cartella, sposta ciò che contiene.

**Cosa fa Spola ora**, prima di ogni giro (`jobs.renames_here`, nel thread che prepara):

1. `preflight.news`: ciò che dell'ultimo elenco non c'è più qui e, solo in quel caso, una passata della cartella per ciò che è nuovo.
2. `preflight.folder_moves`: una cartella dell'elenco sparita e **una sola** cartella nuova che tiene almeno metà dei suoi file, con lo stesso nome dentro, la stessa dimensione e la stessa data; su Koofr la vecchia c'è ancora e la nuova no. Solo la cartella più in alto. Oltre 20 cartelle sparite o 400 nuove è una riorganizzazione: resta a bisync e ai suoi controlli.
3. `jobs.rename_on_koofr` la sposta su Koofr con `rclone moveto` (lo stesso passo delle rinomine per sole maiuscole, `CaseRename.target`). Se dove deve andare c'è già qualcosa, o Koofr rifiuta, resta a bisync.
4. `jobs.record_moves` scrive lo spostamento nei due elenchi dell'ultimo stato sincronizzato (`listings.rename`). **Serve**: senza, bisync vede i file spariti da entrambi i lati e li conta per il controllo delle eliminazioni (provato: 7 voci su 37 fermavano il giro; i 50 file su 179 dell'11/11 l'avrebbero fermato). Solo per uno spostamento fatto in questo giro e riuscito: un elenco che nomina file che Koofr non ha si leggerebbe come eliminazioni fatte là. Entrambi gli elenchi sono preparati prima di sostituirne uno; se una riga non si ricostruisce identica restano com'erano. Controllato in sola lettura sui 126 elenchi veri del laptop: sono ordinati per byte come li riscrive, e ogni nome si rilegge identico.

**Il controllo sui link** (`jobs.links_at_risk`): se qualcosa dell'elenco non c'è più qui, Spola chiede a Koofr tutti i link del mount (una richiesta, solo in quel caso, dopo gli spostamenti: un link che ha seguito la sua cartella è già al posto nuovo). A rischio è un link verso qualcosa che era sincronizzato qui e non c'è più. Non lo è un file spostato qui (stessa dimensione, stessa data e lo stesso MD5 che l'elenco di Koofr ha per il vecchio posto: rclone lo sposta lato server e il link lo segue). Con un link a rischio il giro non parte: `NEEDS_CONFIRMATION`, `rt.safety == "links"`; l'anteprima nomina i link, quante volte sono stati aperti e, se una cartella nuova tiene la maggior parte dei file, dove sembrano essere ora; la conferma vale per i link che l'anteprima ha mostrato (`Task.links_ok`). Dopo il giro confermato, una notifica per link con "Share Again…" quando il posto nuovo è uno solo. Se Koofr non risponde sui link il giro non parte e si riprova.

Dove l'elenco di Koofr non ha il checksum (un file non più sincronizzato dopo un primo allineamento: 73.275 file su 314.418 negli elenchi veri) lo si chiede a Koofr (`sharing.Client.file_md5`, `GET /mounts/{id}/files/info`), una richiesta per link di file a rischio.

**La prova da capo a fondo su Koofr vero** (il codice del checkout con l'rclone e il portachiavi della sandbox, una coppia usa e getta con configurazione, stato e dati propri, tutto tolto alla fine): primo allineamento, un link sulla cartella e uno su un file, cartella e file rinominati qui. Il giro finisce senza chiedere, con due spostamenti nel piano e nulla caricato né eliminato; i due link hanno seguito, stesso indirizzo. Poi la cartella eliminata qui: il giro si ferma (`safety == "links"`), su Koofr non è stato tolto nulla, l'anteprima nomina il link, la conferma lo toglie e la notifica lo dice. La prima passata aveva trovato il difetto del checksum mancante, che i test con una cartella locale al posto di Koofr non potevano vedere.

**Non fatto:** la riga di comando (`spola sync`) non sposta le cartelle né controlla i link; i link persi non restano elencati nella pagina della cartella dopo la notifica.

**La finestra di condivisione** (`gui/sharing_dialog.py`), con i widget di libadwaita al posto di quelli fatti a mano: uno `Gtk.Stack` con una pagina di lettura (`Adw.StatusPage` con `Adw.Spinner`), una di errore con "Try Again", e le impostazioni; un `Adw.Banner` per ciò che un cambiamento ha lasciato in sospeso. Il link pubblico per primo: senza link un `Adw.ButtonRow` "Create Public Link" in evidenza; con il link la riga dell'indirizzo con "Copy Link" in evidenza e quante volte è stato aperto, la password come riga di proprietà (puntini, mostra, copia: non un campo, non c'è nulla da scrivere), la scadenza, "Link Settings". Le persone con `Adw.Avatar`, il ruolo a destra, "Add People…" come ultima riga. "Revoke Link…" in fondo, in un gruppo suo, distruttivo. Il bug della prima riga selezionata: era un `Gtk.Label` selezionabile (il percorso) che prendeva il focus all'apertura; ora nessuna etichetta è selezionabile, non c'è alcun campo di testo, e il focus va all'azione principale (prova: `test_nothing_can_be_found_selected_when_the_window_opens`). I dialoghi di modifica restano dialoghi con Cancel e Save in alto; l'errore dei valori è un banner, "Remove Access…" una riga-pulsante. Su Windows resta ridimensionabile come prima.

**La finestra dell'aggiornamento** (`gui/update_dialog.py`, solo Windows la usa): "Later" e "Install Update" nella barra, `Adw.StatusPage` compatta con l'icona, la versione e cosa succede, le novità come righe sotto i titoli del changelog (`updates.notes_sections`), il download come barra in una lista sua, l'errore in un banner. Le note: `gh release create --generate-notes` dava una riga sola con un link, e la finestra mostrava quella in un riquadro. Ora `tools/release_notes.py` estrae da `CHANGELOG.md` la sezione della versione e `build.yml` la mette nella release (`--notes-file`, e `gh release edit` se la release c'è già); `tests/test_release_notes.py` fallisce se la versione in `__init__.py` non ha la sua sezione nel changelog e nel metainfo, quindi una release senza note non parte (la 0.3.35 era uscita così).

Le due finestre sono state guardate su Broadway con risposte finte, in ogni stato; non su Windows.

**La selezione multipla (0.3.46).** Le alternative proposte: (A) una finestra-elenco con un link per elemento, "copia" per ciascuno e "copia tutti"; (B) un link solo, mettendo gli elementi in una cartella nuova; (C) condividere la cartella che li contiene; (D) dire che si condivide un elemento alla volta. Daniel ha scelto la D. I file manager chiedono una volta per elemento, una richiesta dopo l'altra: Esplora file e Dolphin avviano il comando per ciascuno, l'estensione di Nautilus, Nemo e Caja e l'azione di Thunar (`sh -c ... sh %F`) chiedono per i primi due. `application._share` riconosce due richieste per percorsi diversi a meno di `SHARE_BURST_S` (1,5 s): chiude la finestra appena aperta per il primo, non ne apre altre e lo dice una volta con una notifica. Il servizio D-Bus è alla versione 4: l'estensione mostra la voce su una selezione solo con uno Spola che la capisce. Non provato dal vivo in Dolphin né su Windows.

## Appendice AT. Le finestre dei dialoghi su Windows (2026-11-14, 0.3.47)

Segnalato da Daniel sulla 0.3.46: la finestra «Condividi» ha un doppio bordo in alto; scelta dal menu di Esplora file resta nascosta; le finestre secondarie si ridimensionano male, peggio dagli angoli.

**Cosa sono quelle finestre.** Su Windows la finestra principale è una `Gtk.ApplicationWindow` con la barra del titolo di sistema (`GTK_CSD=0`), non una finestra di libadwaita: un `Adw.Dialog` non ha dove aprirsi dentro e libadwaita gli crea una finestra sua, con una barra del titolo vuota. Misurato sulla 0.3.46 (finestra vera di Daniel e controfigura): classe `csd dialog-window`, stile Windows `0x14020000` (né `WS_CAPTION` né `WS_THICKFRAME`), 36 px di ombra disegnata da GTK per lato. Quindi cornice, ombra e bordi di ridimensionamento sono di GTK, e sposta e ridimensiona GDK a mano.

| Sintomo | Causa | Rimedio |
|---|---|---|
| doppio bordo in alto | la lineetta della 0.3.43 (`window.system-titlebar headerbar`, pensata per stare sotto la barra del titolo di sistema) cadeva subito sotto il bordo della finestra, che la barra di sistema non l'aveva | la finestra del dialogo ha la barra di sistema: la lineetta torna al suo posto |
| ridimensionamento a scatti, peggio dagli angoli | il ridimensionamento fatto da GDK per le finestre senza cornice di sistema | cornice di Windows (`WS_THICKFRAME`): ridimensiona Windows, come per la finestra principale |
| finestra nascosta dal menu di Esplora file | Windows lascia portare in primo piano una finestra solo al processo che è in primo piano o a chi ne ha avuto il permesso; lo Spola già aperto, che riceve la richiesta, non lo è | il secondo `Spola.exe`, avviato dal clic, chiama `AllowSetForegroundWindow` prima di passare la richiesta; lo Spola aperto chiama `SetForegroundWindow` sulla finestra che apre |
| finestra nell'angolo dello schermo | GDK non centra la finestra sul genitore se questo è stato mostrato nello stesso momento (misurato: a 0,0) | al primo `map`, centrata sul genitore dentro l'area di lavoro del suo schermo |

**Come.** `gui/winquirks.py`: `watch_dialog` (agganciato a ogni finestra nuova da `native_windows`) toglie la barra del titolo vuota appena libadwaita mette il dialogo nella finestra (`notify::child`), prima che la finestra esista per Windows; al `map` toglie i pulsanti di finestra dalle `Adw.HeaderBar` (il chiudi è nella barra di sistema), toglie il pulsante di riduzione a icona (un dialogo ridotto lascerebbe il genitore fermo dietro) e centra. Le domande (`Adw.AlertDialog`) restano com'erano, solo centrate: non hanno barra né ridimensionamento. `allow_front` in `application.main`, `to_front` in `_share` e `_show_versions`. Su Linux non cambia nulla.

**Verificato** su Windows con finestre vere, senza input simulati (controfigura della finestra principale, dati inventati, Spola non avviata): stile `0x14cd0000` per i dialoghi ridimensionabili (Condividi, Preferenze) e `0x14c80000` per quelli fissi (Aggiornamento); centrati sul genitore al pixel; 40 passi di ridimensionamento su due assi seguiti da GTK, 45 ms di mediana e 66 ms al peggio; cinque prove nuove in `tests/test_winquirks.py`. Schermate in `spola-prove` (`condividi-0346-windows.png` prima, `condividi-cornice-sistema-2.png` dopo).

**Non verificato**: il trascinamento vero di un angolo con il puntatore e il primo piano dal menu di Esplora file (servono un clic vero e lo Spola installato): li prova Daniel. Il titolo non è ripetuto (`title_once`): la barra del dialogo che direbbe da sola il titolo della finestra non lo mostra, e quella con titolo e seconda riga («Condividi» e il nome del file) tiene solo la seconda.


## Appendice AU. Il modello unico: le copie comuni e la GPL (2026-11-16, dopo la 0.3.47)

Daniel ha deciso il 16/11/2026 un modello unico per le sue app (`app-template`, cartella `comune\`, documenti 14-16): i moduli che ogni programma ha uguali sono **copie identiche byte per byte** del modello, con l'impronta in `impronte/comune.json` e la prova `tests/test_impronte.py`. **Non si cambiano qui**: la modifica si fa nel modello e torna con `tools\impronte.py --target <Spola> --apply`, in un commit di Spola.

| Copie del modello (modello 5722529) | Di Spola, intorno |
|---|---|
| `i18n.py`, `app/paths.py`, `app/log.py`, `app/errorlog.py`, `app/updates.py`, `app/minisign.py`, `app/diagnostics.py`, `app/win32.py`, `app/wintoast.py`, `data/atomic.py`; le loro prove; `tests/test_strati.py`, `tests/_userfolders.py`, `tests/_ceilings.py`, `tools/run_tests.py` | `app/services.py` (i nomi di Spola ai moduli comuni), `app/storage.py` (i file di ogni coppia nelle cartelle comuni), `app/winsys.py` (lock, arresto gentile di rclone, Gestione credenziali, avvio al login, Koofr Desktop), `app/report.py` (il testo di Informazioni), `tests/_setup.py`, `tests/_strati.py`, `tools/run_tests_config.py` |

Che cosa cambia per chi usa Spola: il controllo degli aggiornamenti su Windows ogni 4 ore al massimo, all'avvio e quando la finestra torna, e nulla proposto durante una sincronizzazione; gli errori della finestra anche in `errors.log` nella cartella dello stato; il salvataggio delle impostazioni ritentato per un istante se Windows rifiuta il rename. Le cartelle di Spola restano quelle di prima.

**Licenza**: con file GPL dentro, Spola è GPL-3.0-or-later dalla prossima versione (sezione 9 del documento 14 del modello); fino alla 0.3.47 resta MIT. Estensioni di Files e Dolphin e plugin di Noctalia: la stessa licenza.

**Prove sul PC di Daniel**: con Spola installata e aperta, la guardia delle cartelle vede le sue scritture (elenchi, registri): si lancia con `SPOLA_TESTS_USER_FOLDERS=warn` e si guarda l'elenco. Le prove del registro di Windows usano chiavi proprie (`Software\SpolaTest-<pid>`), salvo `ShellTest` di `test_explorer.py`, che scrive e toglie un verbo di prova sotto `Software\Classes\*\shell` (la shell lo legge solo lì), e la prova della Gestione credenziali, con un utente di prova. La serie intera va lanciata in primo piano: in un processo senza console molte prove che avviano rclone falliscono con 0xC0000142.

**Rilascio 0.3.48 (16/11/2026).** È la prima versione GPL. Il testo della licenza viaggia con il programma: `spola.spec` copia `LICENSE` come `LICENSE.txt` accanto a `Spola.exe` (quindi nell'installer e nello zip portabile; il CI lo confronta con `cmp`), la ricetta Flatpak lo installa in `/app/share/licenses/io.github.daniel_g_carrasco.spola/`. L'installer non mostra una pagina da accettare: la GPL non chiede di accettarla per usare il programma, e gli aggiornamenti silenziosi non devono fermarsi.


## Appendice AV. Le esclusioni scritte a mano e l'elenco dei nomi rifiutati (2026-11-21, 0.3.49)

Trovato da Daniel il 21/11/2026 sul portatile (Flatpak): la coppia `audio` ha nel file dei filtri una riga aggiunta a mano, `- /music/**`; in `music/` c'era un file con un'emoji nel nome. La coppia diceva «1 file lasciato fuori» e chiedeva un controllo; rinominato il file, l'elenco restava com'era e «Sincronizza ora» non dava risposta.

**Causa, una sola per i due difetti.** «Questo percorso è escluso?» aveva tre risposte diverse:

| Chi chiedeva | Che cosa leggeva (0.3.48) | Effetto |
|---|---|---|
| rclone (il giro) | il file dei filtri vero | `music/` mai sincronizzata: giusto |
| la ricerca dei nomi rifiutati (`jobs.prepare`) | solo le esclusioni predefinite (`default_excluded`) | entrava in `music/` e trovava il file con l'emoji: coppia «saltati» |
| il sorvegliante delle cartelle (`engine._start_watcher`) | predefinite più le righe `- ` della coppia, lette con `fnmatch` (`excluded_by`), una volta all'avvio | `music/` non sorvegliata: la rinomina non faceva partire nulla, e l'elenco cambiava solo alla fine di un giro |
| gli stati per i gestori di file (`PathStates`) | solo le predefinite | tutto `music/` «in attesa» per sempre |

Quindi il file veniva cercato dove nessuno guardava i cambiamenti. In una cartella sincronizzata la rinomina faceva già ripartire il giro (provato sul codice della 0.3.48).

**Rimedio.** `core/filters.py`, `Filters`: l'unico lettore del file dei filtri (prima stava in `app/explorer.py`, usato solo dalla condivisione). `jobs.excluded_for(paths, pair)` dà la funzione «è escluso?» della coppia, riletta quando il file cambia (dimensione e data); la usano la ricerca dei nomi rifiutati, i file ancora in scrittura, il conto dei file locali, il sorvegliante, gli stati, la pulizia dei `.partial`, i segni di Esplora file su Windows. `engine._follow_filters`, prima di ogni giro e dopo `set_filters`, fa ripartire il sorvegliante se il file è cambiato e toglie dall'elenco i rifiutati ora esclusi.

**Quale sintassi di rclone è letta** (confrontata con `rclone lsf --filter-from` in `tests/test_filters.py`, rclone 1.75.2): righe `- ` e `+ `, la prima che corrisponde vince, chi non corrisponde a nessuna è incluso; commenti `#` e `;`; `!`; `/` iniziale = dalla radice della coppia, altrimenti a ogni profondità; `*`, `**`, `?`; `/` finale = cartella con tutto il contenuto; una regola `+` fa entrare le cartelle che portano a lei; una cartella esclusa porta con sé il contenuto. **Non letti**: classi `[a-z]`, alternative `{a,b}`, sequenze con `\`, espressioni regolari `{{...}}`, righe che non sono regole. Con una riga non letta: un percorso è escluso solo se lo dice una regola letta che viene prima di ogni regola non letta; se la sua sorte dipende da una riga non letta conta come incluso (com'era per tutto prima di questo lavoro: al peggio un nome rifiutato segnalato in più, mai un file ignorato in silenzio). La condivisione resta severa: con una riga non letta rifiuta, come prima.

**L'elenco dei rifiutati segue il disco.** `engine._on_local_change` toglie subito la voce il cui file non c'è più; `engine.recheck_refused` (chiamata da «Controlla…» e dal «Sincronizza ora» della finestra dei file non sincronizzati) confronta l'elenco con il disco e con i filtri e, se qualcosa è uscito, chiede un giro.

**«Sincronizza ora» risponde sempre.** `engine.request_sync` restituisce, per una richiesta dell'utente, perché nessun giro parte (pausa, primo allineamento, conferma, riparazione); `engine.sync_now` aggiunge il caso del giro in coda dietro un'altra cartella (`waits_behind`: se ne sincronizza una alla volta). Un giro chiesto dall'utente finisce con il motivo `manual` anche se era già in coda o in corso (`Task.asked`). La finestra risponde con un avviso in basso (uno solo per «Sincronizza tutto»), nella finestra aperta sopra se ce n'è una; con la finestra non in primo piano risponde l'applicazione con una notifica. Nello stato «saltati» (e con conflitti) la pagina ha, accanto a «Controlla…», un pulsante con la sola icona di aggiornamento e il suggerimento «Sincronizza ora», e la finestra dei file non sincronizzati una riga «Sincronizza ora» sotto l'elenco: due pulsanti con il testo, in italiano, non lasciavano posto allo stato nella pagina né al titolo nella finestra (visto nelle schermate a 480 px). Lo stato «Modifiche in attesa» di una cartella in coda dice «Parte appena finisce la sincronizzazione in corso» (`ui.status_detail`): riprodotto con le cartelle finte, è con ogni probabilità quello che Daniel ha visto come «Sincronizza ora» muto.

**Verificato** sul portatile (Linux, rclone 1.75.2 del Flatpak, cartelle temporanee, «Koofr» una cartella locale): `tests/test_filters.py`, `tests/test_pair_exclusions.py` (il caso di Daniel con `- /esclusa/**` e un file con l'emoji, poi rinominato come fa rsync), `tests/test_sync_answers.py`; sul codice della 0.3.48 dodici di quelle prove davano 8 fallimenti e 2 errori. Schermate con dati finti della pagina e della finestra dei file non sincronizzati.

**Non verificato**: Windows (i segni di Esplora file e il sorvegliante di Windows usano la stessa funzione, ma lì le prove le fa l'automazione al push); il caso vero della notte del 21/11 non si può più riprodurre com'era (il file è stato rinominato, il programma riavviato). **Trovato e non toccato**: `tools/nautilus_smoke.sh`, `tools/file_managers_scene.sh` e una riga di `tools/screenshots.sh` importano ancora `spola.file_managers` (dal passaggio a strati è `spola.app.file_managers`); in `tools/screenshots.sh` corretti solo i due import che servivano alle schermate di questo lavoro. Con una cartella di lavoro dal percorso molto lungo bisync fallisce (il nome dei suoi elenchi supera i 255 caratteri) e `spola align` esce con 1 senza dire perché.

**`root_dev` diverso da quello della cartella** (tre coppie di Daniel: 61 e 48 contro 58, stesso inode): su btrfs il numero di dispositivo di un sottovolume è anonimo e cambia tra un avvio e l'altro; decide il segnaposto `.spola-root`, e `root_dev`/`root_ino` servono solo se il segnaposto manca. Non va tolto; andrebbe rinfrescato da solo ogni volta che il segnaposto conferma la cartella (non fatto: da decidere).


## Appendice AW. Una sincronizzazione interrotta e il turno perso (2026-12-06, 0.3.52)

Visto da Daniel il 06/12/2026 sul portatile: la cartella `camera-roll` in «Errore, A previous sync was interrupted: trying again in 3 min», più di un'ora dopo, e nessun modo di uscirne.

**Cosa è successo** (giornale di systemd, registri di rclone, lucchetto di bisync, in sola lettura):

| Ora | Fatto |
|---|---|
| 10:36:24 | parte un giro di `camera-roll`: 13 GiB da caricare |
| 10:44:24 | ultimo rinnovo del lucchetto di bisync (`--max-lock 2m`: scade alle 10:46:24) |
| 10:45:00 | la sessione si chiude: systemd ferma Spola e rclone in un secondo, il lucchetto resta |
| 10:46:00 | nuova sessione, Spola riparte |
| 10:46:15 | primo giro di `camera-roll`: «Valid lock file found... (9s from now)», «prior lock file found»; errore, nuovo tentativo tra 3 minuti |
| dalle 10:46 | `archive` prende il turno: 35 GB, ore di caricamento |
| 10:49 in poi | il nuovo tentativo di `camera-roll` è in coda dietro `archive`; la pagina resta su «Errore... tra 3 min»; «Sincronizza ora» lo mette in coda allo stesso posto |

**Cause**, in `src/spola/app/engine.py` della 0.3.51:

- il lucchetto di un giro finito male, ancora valido per pochi secondi, faceva fallire il giro (ramo `locked` di `_handle_outcome`), e il turno passava alla cartella dopo;
- un nuovo tentativo messo in coda lasciava lo stato `ERROR` con il messaggio dei minuti (`_enqueue`, `_idle_status`);
- «Sincronizza ora» si metteva in fondo alla coda, dietro i giri automatici.

**Rimedio.**
- `jobs.bisync_lock_expires` legge la scadenza del lucchetto di bisync (JSON con `TimeExpires`, nanosecondi di Go).
- `engine._outwait_bisync_lock`, nel thread che prepara il giro, aspetta quella scadenza se arriva entro `jobs.LOCK_WAIT_MAX_S` (150 s), tenendo il turno; lo stato dice «Picking up an interrupted sync…». Non cancella il lucchetto: lo lascia scadere come vuole rclone, perché un rclone ancora vivo (riga di comando, processo rimasto) lo rinnova, e allora il giro fallisce e riprova come prima. Il lucchetto di Spola non lo dimostra: è `O_CLOEXEC`, non passa a rclone.
- `_enqueue` toglie il timer del nuovo tentativo quando un giro della cartella entra in coda e porta lo stato da `ERROR` a `PENDING`; `_idle_status` fa lo stesso.
- Un giro chiesto con «Sincronizza ora» va subito dopo quelli chiesti o confermati prima, davanti ai giri automatici (`_next_in_line`).
- La pagina dice il nome della cartella che si sta aspettando (`ui.status_detail`: «Parte appena finisce «archive».»).

**Verificato** sul portatile con rclone 1.75.2 del Flatpak, cartelle temporanee e «Koofr» locale: `tests/test_interrupted_sync.py`, con il lucchetto scritto come lo scrive bisync. Sul codice della 0.3.51 le cinque prove danno 4 fallimenti e 1 errore, e la prima riproduce lo stesso messaggio visto da Daniel.

**Fine della sessione (seconda parte, stesso giorno, 0.3.52).** Prove fatte sul portatile, con rclone 1.75.2 del Flatpak e cartelle temporanee:

| Cosa | Esito |
|---|---|
| tempo concesso da systemd a un'app Flatpak dopo il SIGTERM | 5 s (`TimeoutStopSec=5s` in `app-flatpak-.scope.d/override.conf` di gnome-session, quindi su ogni sistema che lo installa) |
| ordine alle 10:45 (giornale) | SIGTERM all'unità di Spola alle 10:45:00.961; Umbriel si chiude alle 10:45:01.159 (0,2 s dopo); unità ferma alle 10:45:01.615 |
| GTK quando il compositore sparisce | chiude il processo all'istante: visto con Broadway ("Unable to read from broadway server: eof"); con Wayland GTK fa lo stesso (`_exit` nel suo codice, non provato qui) |
| rclone quando chi legge il suo stderr muore | esce subito per SIGPIPE (codice -13) e lascia il lucchetto: è il guasto delle 10:45, riprodotto |
| rclone e SIGTERM | stop con garbo come per SIGINT: con un trasferimento in corso aspetta 30 s, poi annulla e salva (32 s in tutto); un secondo segnale non lo accorcia |
| stop con garbo con file scritti in locale (prova tra due cartelle locali, come uno scaricamento) | in una prova su cinque ha tolto i `.partial` dei trasferimenti ancora aperti e ha chiuso con "Bisync critical error ... Must run --resync": la cartella da riparare |
| rclone lasciato vivo senza chi legge (registro su un descrittore ereditato) | chiude in 1 s ma con gli elenchi in `.lst-err`: ogni giro dopo dice "critical error" |
| rclone ucciso di colpo (SIGPIPE, SIGKILL) | il giro dopo riprende con `--recover` e finisce bene |

Quindi lo stop con garbo di rclone non serve alla fine della sessione: non ci sta nei 5 s e può lasciare la cartella da riparare. Lo stop netto invece si recupera sempre.

**Rimedio.** `application._on_terminate` intercetta SIGTERM (`GLib.unix_signal_add`, solo Linux) e chiama `_quit(hurry=True)`: `engine.shutdown(done, hurry=True)` uccide subito rclone (`_kill_stuck`); il runner, visto finire il processo, toglie il lucchetto di bisync che porta il suo PID (`bisync_lock.remove_dead`, prima di lasciare il lucchetto della coppia, così nessun altro giro della coppia parte in mezzo) e scrive una nota nel registro; poi Spola esce, prima che il compositore si chiuda. Lo stesso vale quando rclone si chiude male da solo con Spola viva. `_quit` non si ferma più su un bus di sessione già chiuso: lo stop dei giri viene prima, gli avvisi a tray e finestra sono protetti, e ogni passo finale è a parte; i segnali D-Bus del tray (`tray._signal`) e del servizio per i gestori di file (`dbus_service._emit`) passano da un punto solo che ignora un bus chiuso. «Esci» dal menu resta lo stop con garbo di prima (fino a 95 s, poi secondo segnale e uccisione). La lettura del lucchetto sta in `app/bisync_lock.py` (scadenza, attesa massima, rimozione).

**Verificato** con una prova vera in un'unità systemd con `TimeoutStopSec=5s`, Spola dai sorgenti con bus privato e Broadway come compositore, fuori dall'unità e chiuso 0,2 s dopo l'arresto, durante un caricamento lento: codice 0.3.51, unità ferma in 0,8 s, un lucchetto rimasto, al riavvio «A previous sync was interrupted: trying again in 3 min»; codice nuovo, unità ferma in 0,2 s, nessun lucchetto, al riavvio caricamento finito senza attese. Prove automatiche in `tests/test_interrupted_sync.py`, `tests/test_engine.py`, `tests/test_terminate.py`.

**Resta aperto**: Windows non cambia (la chiusura della sessione lì passa da altri messaggi). Se il compositore si chiudesse prima del SIGTERM a Spola, GTK la chiuderebbe ancora di colpo: il lucchetto resterebbe e il giro dopo lo aspetterebbe (prima parte). Un giro lungo di un'altra cartella tiene comunque il turno: si sincronizza una cartella alla volta, e «Sincronizza ora» mette in testa alla coda, non interrompe il giro in corso.


## Appendice AX. Correzioni degli audit del 06/12/2026: rclone e CI

Dagli audit di sicurezza e di manutenzione sulla 0.3.52 (rilievi S-01, S-02 per la parte dei workflow, S-10, MN-02, MN-05, MN-06, MN-07).

**rclone 1.76.0.** Il 06/11/2026 rclone ha pubblicato nel proprio repository sette avvisi che comprendono la 1.75.2, corretti nella 1.76.0 (GHSA-66qv-66mg-9h74 «high», sei «medium»): riguardano `serve`, `rcd`, backend che Spola non usa e `--links --metadata`, che Spola rifiuta; nessuno è raggiungibile da ciò che Spola esegue, ma il binario contiene tutto rclone. Due intervalli sono scritti male: GHSA-66qv dice «>= 1.51.0, <= 1.76.0» e GHSA-r5wv «>= 1.59.0», entrambi corretti in 1.76.0; il codice della v1.76.0 lo conferma (`generateCacheKey` con il tipo di credenziale in `cmd/serve/proxy/proxy.go`, scrittura degli xattr attraverso `os.Root` in `backend/local/xattr.go`). Le note della 1.76.0 per bisync (`--max-delete` sopra 100 rifiutato, ripiego su `--download` senza checksum, correzioni degli elenchi) non toccano Spola: il suo `--max-delete` non supera mai 100. Le esclusioni di Spola non leggono le classi di caratteri, quindi il cambio di `[!...]` nei filtri non le riguarda. La versione resta scritta in tre posti (`test.yml`, `windows.yml`, manifest Flatpak, che non legge variabili); `tests/test_rclone_pins.py` li legge con la stessa funzione del controllo degli avvisi (`pins()` in `tools/check_rclone_advisories.py`) e fallisce se differiscono o se un indirizzo di scaricamento non segue la sua versione. File e checksum presi da `SHA256SUMS` della release (firma PGP di Nick Craig-Wood verificata) e ricontrollati scaricando i file e con i digest dell'API di GitHub.

**Controllo degli avvisi.** OSV non conosceva quei sette avvisi (non sono nell'archivio globale di GitHub). `tools/check_rclone_advisories.py` ora legge anche `repos/rclone/rclone/security-advisories` (con `GITHUB_TOKEN` in sola lettura se c'è), confronta la versione fissata con l'intervallo e con la versione corretta di ogni avviso (una versione pari o successiva a quella corretta non è coperta: così gli intervalli scritti male non danno falsi allarmi), fallisce con i GHSA, segnala un avviso che non sa leggere e dice quando esiste un rclone più nuovo. Il workflow gira ogni settimana e anche su `main` quando cambia un pin. Prove con la risposta vera del 06/12/2026 in `tests/fixtures/rclone-advisories-2026-12-06.json`: con 1.75.2 fallisce sui sette, con 1.76.0 passa.

**CI.** Il lavoro `gtk` di `test.yml` fa girare tutta la serie sotto xvfb e fallisce se una prova è saltata per mancanza di GTK, di uno schermo o di rclone (l'elenco a mano aveva perso `test_about`, `test_font`, `test_update_banner`). ruff è installato alla versione e all'hash di `security.yml`, con le regole del modello in `tools/ruff.toml` (copia del file comune `comune/tools/ruff.toml`, identica: la prossima adozione delle copie comuni la registra come già allineata). L'immagine del contenitore Flatpak è fissata per digest; il checkout di `flatpak-repo.yml` `publish` non tiene il token; minisign e gpg si installano in un passo senza chiave. Il `.flatpak` della release ha la sua firma minisign (chiusura di B-13 dell'appendice AN) e la release si pubblica solo con anche quella; firma tutto uno script, `tools/minisign_sign.sh`, che verifica con la chiave pubblica di `src/spola/__init__.py`. I tre lavori che hanno una chiave (`build.yml` `release`, `windows.yml` `release`, `flatpak-repo.yml` `publish`) dichiarano `environment: release` (dal 07/12/2026 un lavoro solo, appendice BC); l'ambiente con il revisore e i segreti va creato nelle impostazioni del repository (non fatto da qui). `security.yml` gira anche sui push a `main`. Le regole stanno in `tests/test_workflows.py`.

**Prove.** Tre script di `tools/` importavano `spola.file_managers` (ora `spola.app.file_managers`): corretti, e `tests/test_tools_imports.py` controlla ogni import di Spola scritto in `tools/`. Le prove che leggono l'italiano saltano con «run tools/compile_po.py first» se il catalogo non è compilato (`_setup.needs_catalogue`); il README lo dice.

**Resta aperto**: l'ambiente `release`, le regole su `main` e sui tag `v*` (S-02) si fanno nelle impostazioni di GitHub; `security.yml` è uguale nel modello, che deve prendere la stessa modifica; il flusso di rilascio del modello (una sola esecuzione per tag, inventari) non è adottato.

## Appendice AY. Correzioni degli audit del 06/12/2026: guardie e motore

Rilievi degli audit di sicurezza (S-nn) e di manutenzione (MN-nn) fatti sulla 0.3.52, rapporti in `~/scratch/spola/audit-2026-12-06/`. Ogni correzione ha una prova che fallisce sul codice della 0.3.52.

**Guardie delle scritture nella cartella dell'utente.**
- S-03: `Engine.rename_refused` passa da `preflight.check_write_target` per il nome vecchio e per quello nuovo, come ripristini e conflitti; con la cartella (o una sottocartella) sostituita da un link o da un'altra cartella non rinomina nulla e restituisce il motivo fra gli errori.
- S-04: `jobs.remove_stale_partials(pair, ...)` riceve la coppia e non tocca nulla se `check_root_identity` dà problemi (lo stesso criterio dei giri). I frammenti di rclone si tolgono, non si mettono da parte: sono metà di uno scaricamento abbandonato, non una versione, e fra le copie sarebbero un file rotto che occupa spazio per tutta la conservazione. Ogni frammento tolto è scritto nel registro (`log.note`).
- S-08: una sola lista, `preflight.PROTECTED_FOLDERS`, in minuscolo, per Linux e Windows, con in più `.gnupg` su Windows e `.aws`, `.azure`, `.kube`, `.docker`, `.minikube`, `.oci`, `.password-store`, `.thunderbird` su entrambi; il confronto (in `_in_home`) è in minuscolo anche su Linux. Vale all'aggiunta di una cartella: le coppie esistenti non si ricontrollano.
- S-13: `Config.from_json` lascia fuori una coppia con `id` che non ha la forma di `Pair.new_id` (12 esadecimali, `Pair.valid_id`) o con `local` non assoluto, lo scrive nel registro e la tiene in `Config.left_out`, che `to_json` riscrive com'era: un errore fatto a mano si corregge, non si perde. Un valore del tipo sbagliato resta un file danneggiato (si usa il salvataggio precedente).
- S-11: l'estensione dei gestori di file apre l'indirizzo di `GetWebUrl` solo se comincia con `KOOFR_WEB + "/"`; la costante è copiata da `spola.KOOFR_WEB` (l'estensione gira nel Python del gestore di file, senza Spola) e una prova le confronta.
- S-07: `versions.open_copy` riapre la copia già fatta se è uguale (dimensione e data: una copia tenuta non cambia; vale anche con il file aperto da un programma che lo blocca, come Word su Windows); se è diversa la sostituisce per intero (`_copy_in(..., read_only=True)`: temporaneo a sola lettura, poi `os.replace`, togliendo prima la sola lettura al vecchio perché Windows non sostituisce un file a sola lettura).

**Ripetizioni del motore.**
- MN-01: `core.progress.progress_fraction` è la frazione di `progress_text`; la usano `status.json` (il widget di Noctalia), la finestra e il tray. Prima `status._progress` contava solo le copie e restava al 100 % durante le cancellazioni.
- MN-09: `jobs.dev_remote()` legge `SPOLA_DEV_REMOTE` (motore e riga di comando) e `jobs.remote_root(pair, dev_remote)` dà la cartella di Koofr per rclone (`koofr:...` o la cartella locale di prova); il motore la passa a ogni funzione di `jobs`, che senza indicazione usano `remote_root(pair)`. `path2_override` resta per le prove e gli strumenti che danno una cartella qualsiasi.
- MN-12: `explorer_status` scrive gli errori con `log.complain` (quindi in `errors.log`, che il rapporto include); `explorer.log` non esiste più.
- MN-14: tolti `ui.NEEDS_LOOK`, `ui.ATTENTION`, l'alias `jobs._run_time` (si chiama `versions.run_time`) e `PathStates.run_started`, sostituito dai metodi che il motore usa davvero (`mark_syncing`, `mark_error`, `run_ended`). Tolto `Engine.trash_deletions`, usato solo dalle prove, che ripeteva il filtro della finestra: il filtro di una cartella nel cestino dell'account sta in `trash.in_folder`/`trash.folder_deletions` (usati da `trash.read`, dalla finestra e dalle prove). Restano: `engine.app`, che l'audit dava per mai letto ma che le preferenze leggono (`window._set_tray`, `_set_explorer_menu`, `_set_explorer_status`, `_set_autostart`); `koofr_api.share_page`, usata solo da una prova dal 30/10/2026, da togliere con il pacchetto che lavora su `koofr_api.py`.

## Appendice AZ. La riga di comando sul motore (06/12/2026)

Rilievo MN-08 dell'audit di manutenzione del 06/12/2026 (rapporto in `~/scratch/spola/audit-2026-12-06/manutenzione.md`). `cli.py` rifaceva a mano la preparazione di un giro (`_run`: `jobs.prepare`, la scelta fra `verify.check_args` e `bisync_args`, `BisyncRun`) e la conferma (`sync --force`: i limiti di `confirmed_max_delete`/`confirmed_max_changes` calcolati a modo suo, il secondo giro dopo "tutto cambiato"), senza le protezioni di `Engine._prepare`: i link pubblici che il giro toglierebbe su Koofr, le cartelle spostate e le rinomine di sole maiuscole fatte prima su Koofr, il controllo dello spazio. Mancava anche il lavoro dopo un giro: il manifesto delle copie tenute (`_record_run`), gli elenchi conservati per una riparazione (`keep_listings`), la regola dei conflitti. Nessuna prova importava `spola.cli`. Il caso del link pubblico, che l'audit aveva solo letto, è riprodotto: sul codice di partenza `spola sync` toglie su Koofr la cartella condivisa senza chiedere (`tests/test_cli.py`: sulla 0.3.52 con le correzioni di AY 6 prove su 12 falliscono per le protezioni o il lavoro mancanti, una settima perché `cli.Driver` non c'è).

**Scelta: la riga di comando guida il motore (via a dell'audit).** La via b (la preparazione estratta in una funzione senza GLib che motore e riga di comando chiamano) avrebbe messo in un punto solo la preparazione, ma non la conferma né il lavoro dopo il giro, che stanno nel motore (`confirm`, `_handle_outcome`, `_on_exit`) e dipendono dal suo stato (l'esito del giro fermato, l'anteprima conservata): la riga di comando ne avrebbe tenuta una copia, o il motore avrebbe dovuto spezzarsi in più funzioni, proprio mentre altri pacchetti lo dividono. Con la via a non resta nessuna copia: la riga di comando è uno strumento per l'utente (è nel README) e fa ciò che fa la finestra, con le stesse chiamate.

**Come.** `cli.Driver` crea un `Engine` senza finestra e senza sorveglianza delle cartelle (`Engine.watch_folders = False`, l'unica riga cambiata nel motore: su Windows il sorvegliante è un thread che non finisce, e la riga di comando non ha cartelle da seguire). Le credenziali si danno con `engine.creds`, non con `set_credentials`, che farebbe partire un giro di ogni cartella come all'accesso. Ogni comando chiama l'API del motore e fa girare il ciclo principale di GLib (`context.iteration`, con un risveglio ogni 100 ms per vedere Ctrl+C) finché c'è la risposta e il motore è quieto: coda vuota, corsie libere, nessun evento in attesa, nessun thread nato dopo il motore ancora vivo (il manifesto, la rilettura dell'elenco, la regola dei conflitti, lo spazio su Koofr).
- `preview` e `sync --dry-run`: `Engine.preview`; si stampano i link a rischio (percorso, quante volte aperto, dove sembrano essere ora i file) con le parole della finestra, poi il piano, ora anche con gli spostamenti.
- `align` e `repair`: `preview(RESYNC)`, la domanda, `confirm(RESYNC)`. Il motore segna la coppia come allineata e salva le impostazioni, fa il giro che sigilla l'allineamento e il confronto per somme di controllo (`after-align`); la riga di comando aspetta anche quello e stampa le differenze, se ce ne sono.
- `sync`: `request_sync(..., "manual")`, cioè "Sincronizza ora". Se il giro non parte (link pubblici, troppi file cambiati, disco quasi pieno, una cartella in pausa) si stampa il messaggio della coppia (`rt.message`) e cosa fare; l'esito del giro arriva con `run-finished`.
- `sync --force`: lo stesso giro; se un controllo lo ferma, come la revisione della finestra: `preview(SYNC, force=True)`, i link e il piano, la domanda, `confirm(SYNC, True)`. I limiti della conferma vengono dall'anteprima e dall'esito del giro fermato, nel motore; il secondo giro dopo "tutto cambiato" è quello del motore. Se nessun controllo ferma il giro, `--force` non chiede nulla: è un giro normale.
- `verify`: `Engine.verify`.
- Ctrl+C: `Engine.shutdown`, cioè l'arresto con calma di rclone; un secondo Ctrl+C lo ferma subito (`hurry`).
- Le notifiche del motore (`attention`) che la riga di comando ripete così come sono: link persi, conflitti nuovi o risolti dalla regola, lato vuoto o sparito, impostazioni non salvate, differenze dopo l'allineamento (`cli.SAID`); il resto lo dice con il piano e lo stato.

Restano come prima `login`, `logout`, `status`, `add`, `remove`, `import-koofr-desktop`, `forget-windows` (non preparano né confermano un giro) e il rifiuto dei comandi che cambiano lo stato mentre l'app gira (`_app_running`, ora con una prova).

**Prove** (`tests/test_cli.py`, rclone vero e la cartella locale come Koofr): aggiunta, allineamento (e un no che non cambia nulla), anteprima, `sync --dry-run`, sincronizzazione, verifica; 20 cancellazioni fermate e confermate con `--force`; tutti i file cambiati, fermati e caricati con `--force` (con il secondo giro dopo "tutto cambiato"); una cartella spostata qui spostata su Koofr come cartella (stesso inode); una rinomina di sole maiuscole fatta prima su Koofr; il link pubblico (elenco finto come nelle prove del motore): il giro si ferma, `--force` nomina il link e le sue aperture, un no lascia tutto, un sì toglie la cartella e dice che il link non funziona più; il disco quasi pieno (`MIN_FREE_LOCAL` alzato nella prova); gli elenchi conservati e il manifesto delle copie dopo un giro; Ctrl+C che ferma il giro con calma e il giro dopo che riparte pulito (non su Windows); i comandi rifiutati mentre l'app gira; `remove`; nessun giro proprio della riga di comando (`_run`, `BisyncRun`, `bisync_args`, i limiti della conferma non ci sono più).

**Cambia per chi usa il terminale.** `spola sync` su una cartella in pausa risponde come "Sincronizza ora" (prima la sincronizzava); `spola sync --force` chiede solo se un controllo ferma il giro; `spola align` aspetta il confronto dopo l'allineamento. **Non verificato:** Windows (il codice è lo stesso, le prove girano nell'automazione al push, tranne quella di Ctrl+C); la riga di comando con un Koofr vero (link e somme di controllo veri: le prove usano un elenco finto, come quelle del motore).

## Appendice BA. Le copie comuni del 06/12/2026 e le varianti

Pacchetto W4 delle correzioni degli audit del 06/12/2026 (rapporti in `~/scratch/spola/audit-2026-12-06/`). Ogni correzione ha una prova che fallisce sul codice di prima.

**Copie comuni al modello `54c1985`.** `tools/impronte.py --target <Spola> --apply` ha portato le 16 copie indietro (nessun conflitto): `app/updates.py`, `app/diagnostics.py`, `app/paths.py`, `data/atomic.py`, `i18n.py`, `tools/run_tests.py` e le loro prove. Che cosa cambia in Spola:
- `updates.py` (S-14 e S-05): `parse_release` controlla i tipi della risposta di GitHub e `latest_release` cattura anche `http.client.HTTPException`: una risposta malformata o tagliata è un `UpdateError` (il messaggio solito), mai un'eccezione del thread (`test_updates_spola.MalformedAnswerTest`). L'installer si verifica sul file già trattenuto (`hold`), non prima. `Release.tag` e le note in italiano: `application.check_updates` chiama `with_localized_notes` nel thread del controllo; le release di Spola oggi non hanno `release-notes.it.md`, quindi in italiano la finestra mostra le note inglesi con la riga «Note in inglese» (`update_dialog.py`), senza scaricare nulla. Per avere le note italiane servono `CHANGELOG.it.md` e `tools/release_notes.py --italian-output` in `build.yml` (non fatto qui).
- `i18n.setup(..., toolkit=True)` in `__main__.py`, prima di caricare GTK: su Windows, senza variabili di lingua, `LANGUAGE` prende la lingua dell'interfaccia di Windows, così GTK e i processi figli parlano la lingua del catalogo di Spola. Su Linux non cambia nulla (le variabili ci sono già).
- `diagnostics.Preferences`, `atomic.write_json(backup_ok=...)`, `atomic.staged_bytes`, `paths.config_name`: compatibili, Spola non li usa (il rapporto passa a `diagnostics.summary` un oggetto con `notices`, che `Preferences` non ha).

**Varianti di `tools/` (§5.2 dell'audit di manutenzione).** `compile_po.py`, `release_notes.py` e `flatpak_repo_files.py` erano copie del modello cambiate senza dichiararlo. Ora sono le copie del modello, sotto impronta in `impronte/comune.json` con le loro prove (`test_tool_compile_po.py`, `test_tool_release_notes.py`, `test_tool_flatpak_repo_files.py`); nessuna variante dichiarata, `impronte/locali.json` non serve. Prove fatte prima di sceglierle: con le regole di Spola in `tools/po_messages.py` (`extensions/*.py`, la parola chiave `tr`), `--update` dà lo stesso `it.po` e il `.mo` è identico byte per byte, anche compilato nel GNOME SDK 50 come nella ricetta Flatpak; `release_notes.py 0.3.52` dà lo stesso testo (stessa riga di comando di `build.yml`); `flatpak_repo_files.py` dà la stessa pagina e gli stessi file, salvo la descrizione del remoto, che ora è la prima frase del metainfo invece di due frasi scritte nello strumento. In più `compile_po.py --check` (cataloghi in ordine, segnaposto, voci non usate): oggi verde.

**MN-10, un contesto TLS.** `koofr_api._open` usa `updates.ssl_context()` (copia comune: il pacchetto di certificati della build Windows congelata); `koofr_api._ssl_context` è tolta. Tolta anche `koofr_api.share_page` con la sua prova: nessuno la chiamava dal 30/10/2026 (i link si chiedono all'API di Koofr in `sharing.py`).

**MN-11 e S-06, il rapporto di Informazioni.** `report.summary` parte da `diagnostics.summary` (versione, «Flatpak» o «host, from the sources» o «frozen», cartelle, `errors.log`, preferenze comuni e le note del file delle impostazioni) e aggiunge le righe di Spola; `report.storage` aggiunge le sue a `diagnostics.storage`. Tutto il testo passa da `report.Redactor`: la home come `~` (anche nella forma `/var/home` ↔ `/home` di Fedora Atomic), le cartelle abbinate come `folder-1`, `folder-2`… nell'ordine delle righe della finestra (`core.grouping.group_pairs`: è lì che l'utente vede quale è quale), «in ~» o «outside ~» al posto del percorso, il nome dell'utente mai; nei messaggi dei giri (`message`, `last_failure`, l'esito) nessun nome di file o cartella: la forma di rclone `ERROR : <path>: ...`, i nomi fra virgolette “ ” di Spola, i percorsi con radice fino a «: », quelli relativi di tre parti o con estensione. Niente e-mail, nemmeno accorciata (`masked` è tolta), niente id dell'istanza. Nessuna scelta «rapporto completo»: Spola non l'aveva. Limite: un nome di file con spazi, relativo, senza radice e fuori dalla forma di rclone può restare in parte. Prove: `test_report.NothingOfTheUserTest` (il caso `p6.py` dell'audit: né `Acme`, né `mario`, né `offerta`).

**MN-13, le scritture intere.** Passano da `data/atomic.py` (che ritenta il rename su Windows): `jobs.write_filters` (con gli a capo del file di testo di prima, `\r\n` su Windows: bisync confronta la somma del file), `versions.write_manifest`, `recent.Recent._save` (l'errore ora va nel registro con `complain`) e `file_managers._write_uca` (Thunar, solo Linux: per avere una regola sola e nessun `.spola-tmp` lasciato da un'interruzione). `runner.compress` comprime in streaming come prima e usa solo `atomic.replace_patiently`. Restano a mano, con il motivo: `status.write` (solo Linux, riscritto fino a una volta al secondo durante i giri, file usa e getta: un fsync al secondo non serve, e `atomic` non ha una scrittura senza fsync), il file di esclusione della preparazione di un giro in `jobs.py` (campo del pacchetto della riga di comando, W6) e le copie di `versions._copy_in` (un file copiato in streaming, non dati in memoria). Prova: `tests/test_atomic_writes.py`, con `os.replace` che rifiuta due volte.

## Appendice BB. Finestre: prove e divisione (06/12/2026)

Rilievi MN-03, MN-04, MN-15, MN-16 e MN-17 dell'audit di manutenzione del 06/12/2026 (rapporto in `~/scratch/spola/audit-2026-12-06/manutenzione.md`), le ripetizioni del piano trovate con la riga di comando sul motore (appendice AZ) e il gettone di attivazione del tray, portato dal modello. Il verbale con le prove prima e dopo è `~/scratch/spola/lavori-2026-12-06/W5.md`.

**Le finestre nelle prove (MN-03).** `tests/test_window.py` costruisce la finestra principale con un motore vero (non avviato, rclone vero, una cartella locale al posto di Koofr, il cestino di Koofr finto) e apre e usa ogni dialogo di una cartella: anteprima (primo allineamento, annullata, solo per vedere, superata da un'anteprima nuova), pagina della cartella, conflitti uno per uno e tutti insieme, verifica, copie conservate, file esclusi e nomi da rinominare, esclusioni, banner dell'attenzione, stato generale. I dialoghi aperti si contano con `Adw.Dialog.present` sostituito nelle prove, perché su Windows la finestra non ha `get_visible_dialog`. La mutazione dell'audit (un `raise` all'inizio del costruttore della classe) prima sopravviveva in tutte e undici le classi, ora è rilevata in tutte; la copertura delle righe va dal 71,7 % di `MainWindow` al 98,6 % di `OverallStatus`.

**La fine della sessione con lo Spola vero (MN-04).** `tests/test_session_end.py` avvia lo Spola vero (la `SpolaApp` con il tray) in un processo figlio, su un bus di sessione privato, e lo termina con SIGTERM e chiudendo il bus: deve uscire subito ("quit in a hurry") con lo stato salvato e codice 0. Fallisce se manca la registrazione del SIGTERM o se il tray non tollera il bus chiuso. Su Windows la prova salta.

**Il clic sul tray su Wayland.** `gui/tray.py` è di nuovo la copia del modello (`extras/spola/tray.py`): risponde a `ProvideXdgActivationToken`, il metodo con cui un pannello passa il gettone di attivazione del clic, e `SpolaApp._from_tray` lo dà alla finestra (`set_startup_id`) prima di presentarla. Senza gettone il compositore può lasciare la finestra dov'è (Umbriel lo fa). Prove: `tests/test_tray.py` (il gettone memorizzato e consegnato una volta) e `TrayClickTest` in `test_session_end.py` (il gettone arriva alla finestra dello Spola vero). **Non provato sul vero Umbriel**: dopo il rilascio, sul portatile, Spola su uno spazio di lavoro, clic sull'icona da un altro; con un pannello che passa il gettone la finestra viene avanti. Noctalia oggi non lo passa: lì serve ancora la regola `focus_on_activate` del compositore.

**Le barre d'intestazione (MN-15).** Diciotto costruzioni dirette di `Adw.HeaderBar` con quattro forme diverse sono ora `ui.header_bar(close=True, page=False)`: un dialogo con il pulsante di chiusura, o senza quando ha Annulla e un pulsante che conferma; una pagina della finestra con i pulsanti della finestra, nessuno su Windows. `tests/test_header_bars.py` cerca con l'AST le costruzioni dirette fuori da `ui.header_bar`. Differenza visibile solo con una disposizione dei pulsanti che mette la chiusura a sinistra: l'anteprima solo informativa ora la mostra anche lì, la pagina delle cartelle di Koofr (che ha Annulla) non la mostra più nemmeno lì.

**Le parole di un'anteprima.** `app/plan_text.py` (senza Gtk) dà le sezioni di un piano nell'ordine, con titolo e lato, e i testi dei link a rischio; li usano la riga di comando, l'anteprima della finestra, il dialogo dei link e il motore. L'ordine della riga di comando è ora quello della finestra. `tests/test_plan_text.py` fallisce se un testo di `plan_text` ricompare scritto in un altro file.

**La divisione (MN-16).** Tre estrazioni, una per commit, ciascuna con la serie completa:
1. il cestino di Koofr, i ripristini e le copie conservate in `app/trash_service.py`; lo stato di una cartella (`Status`) in `app/pair_status.py`, perché motore e parti lo usano tutti (`engine.Status` resta lo stesso oggetto);
2. i conflitti e i nomi rifiutati in `app/conflict_service.py`; un lato rimasto vuoto passa in `trash_service.py`;
3. anteprima, verifica, conflitti e nomi da rinominare in `gui/preview_dialog.py`, `verify_dialog.py`, `conflicts_dialog.py` e `rename_dialog.py`; ciò che condividono con la finestra (`tell`, `show_in_pair`, `PREVIEW_LIMIT`) in `gui/ui.py`.

Le parti del motore sono classi da cui `Engine` eredita (`class Engine(TrashService, ConflictService, GObject.Object)`): i metodi restano del motore, lo stato resta in `Engine` e in `PairRuntime`, e nessun chiamante cambia. Il centro del motore (code, giri, anteprime, conferme, esiti) non è stato toccato. `engine.py` passa da 2632 a 1960 righe, `window.py` da 2767 a 2083.

**L'elenco dei moduli (MN-17).** L'appendice AQ nomina ogni file di `src/spola` nella riga del suo strato (ne mancavano sedici) e la §3 dice che la sua tabella è quella del progetto iniziale. `tests/test_progetto_moduli.py` fallisce se un file manca.

**Non verificato:** Windows (le prove nuove girano nell'automazione al push; `test_session_end` salta); `test_window`, `test_session_end` e `test_header_bars` non sono ancora nell'elenco delle prove con GTK dell'automazione (`.github/workflows/test.yml`), da aggiungere con il rilievo MN-05.

## Appendice BC. Una sola firma per release (07/12/2026)

Dal 06/12/2026 i lavori con le chiavi di firma girano nell'ambiente GitHub `release`, che chiede l'approvazione di Daniel. Erano tre (`build.yml` `release`, `windows.yml` `release`, `flatpak-repo.yml` `publish`), quindi tre approvazioni per ogni release. Daniel ha scelto una sola approvazione, come nel modello: le costruzioni preparano i file senza chiavi e un solo lavoro finale li firma e li pubblica. Il verbale con le prove è `~/scratch/spola/lavori-2026-12-06/W9.md`.

**Il flusso.** Su un tag `v*` parte soltanto `release.yml`. Richiama `build.yml` (prove, plugin di Dolphin, Flatpak) e `windows.yml` (prove su Windows, installer, zip) come flussi riusabili (`workflow_call`): non ricevono segreti e hanno il token in sola lettura. Gli artefatti dei flussi richiamati appartengono allo stesso giro, quindi il lavoro finale li scarica per nome senza `workflow_run`. Sulle PR, su `main` e a mano `build.yml` e `windows.yml` girano da soli come prima, con gli stessi nomi dei controlli (`test / core`, `test / gtk`, `flatpak`, `dolphin-plugin`, `probe`). Il lavoro finale `release` di `release.yml` è l'unico con `environment: release`, con `contents: write` e con `MINISIGN_SECRET_KEY` e `FLATPAK_GPG_PRIVATE_KEY`. Parte solo dopo entrambe le costruzioni e chiede l'approvazione una volta. In ordine:

1. installa minisign, flatpak e ostree (passo senza chiavi), raccoglie in `release/` il Flatpak, l'installer e lo zip del tag e controlla che il repository della build contenga il ref dell'app;
2. firma i tre file con `tools/minisign_sign.sh`, che verifica ogni firma con la chiave di `src/spola/__init__.py` prima di qualunque caricamento;
3. crea la bozza se non c'è, scrive le note (`tools/release_notes.py`, inglese nel corpo e `release-notes.it.md` allegato) e carica tutto. Se la release è già pubblicata non tocca nulla: le release sono immutabili e un lavoro rilanciato non deve fallire lì;
4. pubblica la bozza solo se ci sono i tre file, le loro firme e le note italiane. Se manca qualcosa la bozza resta tale e il lavoro **fallisce**: in un lavoro unico un file mancante è un errore, e il repository Flatpak non si aggiorna;
5. aggiorna il repository Flatpak su `gh-pages`. `build.yml` sul tag allega come artefatto il repository ostree non firmato da cui ha fatto il bundle (`spola-flatpak-repo`, un tar). Il lavoro finale lo porta nel repository pubblicato con `flatpak build-commit-from`: un commit nuovo per ogni ref (l'app e il suo `.Locale`), sopra quello pubblicato e firmato GPG. Poi `flatpak build-update-repo` firma il sommario e i rami appstream, crea i delta e pota come prima. Seguono i file `.flatpakref`, `.flatpakrepo` e la pagina, e il push.

**Cosa cambia rispetto a prima.**
- Il repository Flatpak e il bundle vengono dalla **stessa build**. Prima `flatpak-repo.yml` ricostruiva l'app per conto suo, con la chiave GPG già importata, e scaricava nello stesso lavoro l'estensione Go. Ora il lavoro con le chiavi non costruisce nulla e non installa nulla dopo il passo iniziale senza chiavi: scarica solo gli artefatti del giro e il ramo `gh-pages`.
- Le prove girano una volta per tag (prima due: `build.yml` e `flatpak-repo.yml`).
- Il passo che pubblica la release è in un punto solo: prima era copiato parola per parola in due workflow. Tra i file richiesti ora ci sono anche le note italiane.
- Il lavoro finale gira su `ubuntu-24.04` con flatpak di Ubuntu (1.14) e non più nel contenitore GNOME 50: per gestire il repository bastano `build-commit-from` e `build-update-repo`, e servono `gh` e minisign, che il contenitore non porta.
- `flatpak-repo.yml` non c'è più. Il suo `workflow_dispatch` non pubblicava nulla, perché il lavoro `publish` girava solo sui tag. Un giro interrotto si riprende con «Re-run failed jobs» sul giro di `release.yml`.
- I lavori in sola lettura e la scrittura solo nel lavoro finale sono controllati da `tests/test_workflows.py`. La prova controlla anche che `environment: release` stia in un solo lavoro e che le chiavi non compaiano altrove.

**Resta uguale:** SHA-256 di rclone e di Inno Setup, firma minisign di installer, zip e `.flatpak`, note di rilascio, bozza pubblicata solo quando è completa, repository firmato GPG con le sue verifiche, tag uguale a `__version__` (in `test.yml` `core` e in `windows.yml` `package`), azioni per SHA, `persist-credentials: false`, immagine del contenitore per digest.

**Prove fatte qui.** La serie completa e ruff, actionlint e il parse YAML. In più, in `~/scratch`, una simulazione che esegue in ordine la shell di ogni passo del lavoro finale. Usa chiavi di prova, un `gh` finto e un repository git locale al posto di GitHub. Ha coperto quattro casi: release nuova, bozza già presente, lavoro rilanciato dopo la pubblicazione e firma persa al caricamento. Poi un client ostree che prende la chiave dal `.flatpakref` scarica il repository pubblicato verificando le firme dei commit e del sommario, e senza la chiave lo rifiuta. **Non provato:** il giro vero su GitHub (primo tag 0.3.55), compresi gli artefatti tra flussi richiamati, l'attesa dell'approvazione e flatpak 1.14 di Ubuntu sul repository vero.

## Appendice BD. Comandi per l’istanza aperta (17/12/2026)

La [guida ai comandi](cli.md) descrive l’interfaccia attuale e sostituisce il limite dell’appendice AZ. Il modello GTK inoltra gli argomenti con `GApplication` e la variante Qt usa un blocco e un canale locale per profilo. Spola mantiene `GApplication` per aprire la finestra e ricevere le richieste di Esplora file. Per il terminale occorrono risposte anche dopo un lavoro asincrono, da un processo senza GTK e sullo stesso profilo anche quando manca il bus di sessione.

**Centralizzazione.** `app/control.py` riusa il blocco del motore a livello di profilo prima della lettura della configurazione e lo mantiene fino alla chiusura. Se è già preso, il terminale invia la richiesta al proprietario e non carica la configurazione. Il canale usa socket Unix su Linux e pipe con nome su Windows. `multiprocessing.connection` autentica entrambe le estremità con una chiave casuale rinnovata a ogni avvio, conservata nel profilo privato. Il protocollo scambia byte JSON, senza deserializzare oggetti Python. Se il canale manca o il programma è ancora in avvio il comando fallisce e suggerisce di riprovare. Resta il controllo del bus per riconoscere una versione precedente senza blocco. Su Windows la distribuzione include `Spola-cli.exe` con console accanto a `Spola.exe`, con gli stessi moduli e le stesse dipendenze. La versione grafica resta senza console.

Il lettore del canale passa la richiesta al ciclo GLib. `app/commands.py` usa lo stesso motore aperto oppure quello temporaneo di `cli.Driver`. `app/preferences.py` descrive i valori modificabili e gli effetti. Il motore conserva `needs_realign` dopo un cambio delle esclusioni e lo toglie al successo dell’allineamento. La conferma usa una ricevuta monouso per coppia con la stessa durata dell’anteprima. Per confermare si ripete il confronto, si controllano la completezza, i percorsi e le azioni, le dimensioni riportate, i link a rischio, i filtri, la modalità, l’account e i limiti. Solo allora si chiama `Engine.confirm`. Un piano non è un’istantanea dei contenuti. Restano le protezioni di rclone durante il giro e la verifica dopo l’allineamento. La riduzione dei giorni di conservazione richiede un controllo separato se comporta la rimozione di copie.

**Armonizzazione.** Nessun file comune modificato. Candidati per il modello GTK sono il blocco e il canale locale autenticato con risposta asincrona, più la coppia di eseguibili Windows con e senza console. Le regole di sincronizzazione e le ricevute restano specifiche di Spola.

## Appendice BE. Controlli di sicurezza della 0.3.57 (17/12/2026)

**Condivisione.** `app/sharing.Session` conserva la generazione di accesso del motore, le credenziali in memoria e il volume di partenza. Finestra, D-Bus e comandi ricontrollano questa identità prima di consegnare una risposta. Il client la verifica prima di ogni richiesta. Dopo un cambio di account si interrompono anche le operazioni composte. Una richiesta che Koofr ha già ricevuto può comunque avere effetto.

**Conservazione.** `app/jobs.expiry` prepara per la finestra e il terminale la stessa selezione ordinata dei gruppi scaduti, anche per coppie rimosse. La ricevuta comprende la durata precedente, quella proposta, i nomi e un’impronta delle identità e dei metadati dei file. I contenuti dei file non vengono riletti. In caso di errore di lettura non si presume che la selezione sia vuota. Prima della conferma si ricalcola la selezione. `app/preferences` richiede il piano per accorciare la durata. Se il salvataggio fallisce si ripristina la durata precedente. `jobs.prune_backups` ricontrolla ciascun gruppo prima della rimozione immediata, saltando quelli cambiati. La manutenzione giornaliera resta separata e usa la durata salvata.

**Comandi.** Quando il terminale avvia un motore temporaneo, le notifiche su rete e alimentazione non possono avviare una sincronizzazione automatica delle altre cartelle. Nell’app aperta resta la ripresa automatica. `app/command_errors.failure` traduce le eccezioni al confine tra il servizio e il terminale. Le risposte previste conservano i messaggi di validazione. Per le eccezioni impreviste il terminale riceve `command_failed` e un messaggio tradotto. Nel registro restano il codice e il tipo dell’errore, senza argomenti, catena delle eccezioni o contenuto della richiesta.

**Distribuzione.** La versione di rclone è fissata nelle due automazioni e nel manifesto Flatpak. `tools/check_rclone_advisories.py` verifica che coincidano. Il controllo settimanale viene eseguito anche su ogni tag dopo entrambe le compilazioni, con token in sola lettura. Una nuova versione disponibile è informativa. Avvisi OSV o GitHub applicabili, intervalli non interpretabili e controlli incompleti fermano il rilascio. Occorre correggere la dipendenza o chiarire l’intervallo e ripetere il controllo. Non sono previste deroghe automatiche.

`tools/spola_inventory.py` legge la versione, l’impronta SHA-256, il compilatore e i moduli Go direttamente da rclone. L’inventario JSON comprende le versioni di Python, PyGObject, GLib, GTK e libadwaita. Su Windows `Spola/spola-inventory.json` distingue l’ambiente di compilazione MSYS2 dai binari inclusi. Nel Flatpak `/app/share/spola/spola-inventory.json` riporta anche il ramo del runtime GNOME. L’inventario serve a identificare i componenti. La ricerca automatica degli avvisi riguarda rclone. Il controllo di installazione Windows confronta l’inventario e rclone con quelli preparati per lo zip. Prima della firma la distribuzione verifica la corrispondenza tra Flatpak e repository e confronta versione e impronta dei binari estratti dagli archivi con gli inventari e la versione controllata, senza eseguirli.

**Centralizzazione e armonizzazione.** Le regole relative alle copie e a Koofr restano in Spola. Al modello si propongono la gestione uniforme degli errori del canale locale, il controllo dell’identità per i risultati asincroni e la verifica delle dipendenze prima della firma. I file comuni restano invariati.

## Appendice BF. Dialoghi e componenti GTK (18/12/2026)

**Cartelle senza accesso.** `gui/path_list.py` elenca i percorsi in una pagina con una sola area di scorrimento. Il pulsante di ogni riga mostra il percorso nel gestore dei file. Il primo percorso riceve il focus senza attivare azioni con Invio o Spazio. «Copia percorsi» conserva aperto il dialogo, conferma la copia e comprende anche gli eventuali percorsi oltre il limite di visualizzazione. L’avviso di riparazione continua a mostrare le due alternative e mantiene «Non ora» come risposta predefinita e di chiusura.

**Preferenze.** Se la lettura delle copie fallisce o il piano cambia, Spola ripristina i giorni precedenti e spiega nel dialogo come riprovare. Rilegge ancora la selezione dopo «Elimina». `app/preferences.py` conserva il valore precedente degli interruttori se il salvataggio fallisce e impedisce l’avvio dei servizi associati. `PreferencesDialog` ripristina il valore effettivo senza ripetere la scrittura. Per il gestore dei file conta lo stato dell’estensione installata.

**Avvio e accesso.** `SpolaApp._take_profile` distingue il profilo occupato dall’impossibilità di acquisire il blocco. Segnala il motivo ed esce prima di leggere la configurazione. Se Koofr rifiuta la password salvata, Spola indica l’account delle coppie esistenti e porta il focus sulla nuova password. Un’anteprima incompleta offre una sola azione per riprovare. Durante la preparazione in background restano visibili la fase e il conteggio.

**Centralizzazione.** `gui/ui.py` gestisce le aperture locali per finestra, icona e comandi e conclude le richieste asincrone. `copy_text` serve a elenco, condivisione e comando di copia. `app/command_errors.py` raccoglie i messaggi per le conferme scadute e le azioni indisponibili. Le operazioni inviate a `complain` usano etichette fisse e il registro omette il testo dell’eccezione.

**Armonizzazione.** Le impronte alla revisione `ad2b990` coprono 42 copie comuni, compreso lo strumento che legge gli inventari, e le 18 copie del gruppo GTK. Campi, finestre secondarie, Preferenze, menu diagnostico e aggiornamenti si basano sui componenti del modello. Le spaziature sono in `style/tokens.toml`, verificate da `python tools/make_style.py --check`. Il dialogo di aggiornamento ricontrolla lo stato del motore anche a download completato. Spola mantiene i dati di diagnostica di rclone e delle copie conservate, la gestione del focus alla chiusura degli editor su Windows e l’inventario specifico di rclone. Per rigenerare tutte le icone si usa `python tools/make_sync_icons.py`. Il programma produce i simboli di Spola e richiama `tools/make_icons.py` del modello per i PNG. L’adozione delle librerie di distribuzione non cambia le automazioni di pubblicazione.
