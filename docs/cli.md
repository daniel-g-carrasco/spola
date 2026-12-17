# Spola dalla riga di comando

Usa `bin/spola` dalla copia sorgente, `flatpak run io.github.daniel_g_carrasco.spola` dal Flatpak e `Spola-cli.exe` nella cartella del programma su Windows. Negli esempi il comando si chiama `spola`. Il programma e il terminale devono usare lo stesso profilo e la stessa versione. Il comando `status --json` dice se stai parlando con l’app aperta (`live`). Se il profilo è occupato e il canale non risponde, attendi la fine del comando in corso. Se è ancora aperta una versione precedente, chiudila e avvia quella aggiornata.

`P` indica una coppia per identificativo, nome univoco o cartella locale. Per i nomi duplicati usa l’identificativo. I percorsi di file dentro una coppia sono relativi alla radice. `spola --help` elenca i comandi e `spola COMANDO --help` gli argomenti. Con `--json` prima o dopo il comando si legge un oggetto da stdout. Gli avvisi tecnici possono andare su stderr. Controlla il codice di uscita e l’eventuale campo `error`. Anche una verifica con differenze o una risoluzione parziale esce con 1. Un comando che risponde `accepted` ha consegnato la richiesta. Leggi `status` per seguirla.

In caso di errore imprevisto la risposta JSON contiene anche `"error_code": "command_failed"`. Per gli errori di validazione leggi `error`. Il codice resta invariato quando cambia la lingua.

## Una nuova esclusione

```sh
spola status library --json
spola exclusions library --json
spola exclusions library add '- /games/**' --json
spola status library --json
spola preview library --realign --json
# Controlla il piano. Sostituisci CODICE con il valore di confirm.
spola repair library --confirm CODICE --json
spola status library --json
```

Una modifica effettiva alle regole lascia una coppia già allineata in `needs_repair`, anche al riavvio. I file esclusi rimangono dove sono. `exclusions P [list]` restituisce testo e righe, `add` e `remove` operano su una riga letterale, `replace` sostituisce **tutto**, regole predefinite comprese. Passa `-` come testo per leggerlo dall’ingresso standard. La sintassi è quella dei filtri di rclone.

## Anteprime e conferme

| Operazione | Prima leggi | Poi conferma |
|---|---|---|
| Prima sincronizzazione | `preview P` | `align P --confirm CODICE` |
| Nuovo allineamento | `preview P --realign` | `repair P --confirm CODICE` |
| Soglia superata o link a rischio | `preview P --force` | `sync P --force --confirm CODICE` |
| Riduzione della conservazione | `settings backup_days N` | Se ci sono copie a rischio, ripeti con `--confirm CODICE` |

Controlla tutti i percorsi in `plan`, inclusi `delete_local`, `delete_remote`, `replace_local`, gli spostamenti e i link in `links`. Un nuovo allineamento può riportare file cancellati. Il codice della coppia vale fino a 30 minuti, una volta sola. Una nuova anteprima da confermare sostituisce il codice precedente. Un piano incompleto non dà il codice. La conferma richiede una nuova lettura e un confronto del piano. In caso di rifiuto, rileggi e valuta il nuovo piano. Nessuna anteprima congela i file sui due lati durante il trasferimento. Senza `--json`, `align`, `repair` e `sync --force` mantengono anche la domanda interattiva. Con `--json` non fanno domande. `sync --force` senza codice tenta prima un giro ordinario se possibile.

## Comandi

| Scopo | Sintassi |
|---|---|
| Stato e attività | `status [P]`, `activity`, `log P` (percorso del registro), `diagnostics` |
| Account | `login`, `login --user EMAIL --password-stdin`, `logout`, `quota`. Passa la password per applicazioni solo da stdin. |
| Cartelle | `folders [REMOTA] [--create]`, `add LOCALE REMOTA [--create] [--paused]`, `remove P` (scollega e conserva i file) |
| Koofr Desktop | `koofr-desktop [--disable-login]`, `import-koofr-desktop [--config FILE] [--only LOCALE ...]`. Ripeti `--only` per selezionare più cartelle. Ferma Koofr Desktop prima di importare. |
| Tutte le coppie | `pause-all`, `resume-all`, `sync-all` |
| Una coppia | `pause P`, `resume P`, `stop P`, `sync P [--dry-run]`, `verify P`, `cancel-preview P` |
| Ripresa | `listings P`, `recover P NOME` per riprendere da un elenco salvato, `mkdir P` per ricreare una cartella remota sparita prima di rivedere il piano |
| Conflitti | `conflicts P`, `resolve P newer\|both\|local\|koofr (--path FILE [--date DATA] oppure --all)` |
| Nomi rifiutati | `unsynced P` elenca anche le proposte. `rename P (--path FILE oppure --all)` applica le rinomine proposte. |
| Copie locali | `versions P [FILE]`, `versions P --open ID` (copia in sola lettura con Spola aperta), `versions P --deleted [CARTELLA]`, `restore P ID [--mode copy\|replace]`. Il modo predefinito è copia. |
| Cestino Koofr | `trash P`, `restore-trash P TIMESTAMP PERCORSO ...` con i campi `deleted` e `path` delle voci restituite. `cancel-restore P` ferma il ripristino in corso. |
| Finestra e barra | `spola`, `spola --background`, `show [window\|preferences\|about\|add\|import\|review] [--pair P]`, `open P [FILE] [--koofr]`, `share P [FILE]`, `check-updates` su Windows, `quit` |

Le azioni grafiche richiedono Spola aperta. Su Windows `check-updates` legge la versione disponibile e le note. Con `--install VERSIONE` richiede il download solo della versione più recente appena indicata, con il programma installato e a sincronizzazione ferma. Il dialogo segue il download e verifica la firma prima di avviare il programma di installazione. `forget-windows` è riservato al programma di disinstallazione. Le opzioni grafiche di compatibilità sono `--versions`, `--deleted`, `--share`, `--copy-link`, `--open-on-koofr` seguite dal percorso locale.

## Preferenze

`settings [NOME [VALORE]]` elenca, legge o imposta. Aggiungi `--pair P` per le preferenze di una coppia. Gli interruttori accettano `true`, `false`, `on`, `off`.

* Per coppia sono disponibili `paused`, `max_delete_percent` (0–100), `conflict_rule` (stringa vuota per ereditare, `ask`, `newer`, `both`, `local`, `koofr`).
* Per tutte le coppie ci sono `paused_all`, `pause_on_metered`, `pause_on_power_saver`, `keep_awake`, `autostart`, `backup_days` (1–365), `poll_minutes` e `full_check_minutes` (minimo un minuto). La regola generale `conflict_rule` accetta `ask`, `newer`, `both`. La lingua `conflict_language` accetta `it`, `en` o la stringa vuota per la lingua del sistema.
* `upload_limit_kb` e `download_limit_kb` sono in KiB/s (0–1 000 000, zero senza limite). Si applicano dal prossimo giro.
* Linux offre `tray_icon` e `nautilus_integration`. Dopo un cambio dell’integrazione riavvia il gestore dei file. Windows offre `explorer_status`, `explorer_menu` e `check_updates`. Le integrazioni gestite dall’app si aggiornano all’avvio se è chiusa.

Quando riduci `backup_days`, l’anteprima riporta in `preview.groups` gli identificativi delle coppie, i nomi dei gruppi e i byte. Sono comprese le copie di coppie già rimosse. Ripeti il comando con `--confirm CODICE`. Se cambia la selezione serve una nuova anteprima. Le copie cambiate dopo la conferma restano escluse dalla pulizia immediata. La manutenzione periodica applica la nuova durata.

## Condivisione

Usa `sharing P AZIONE [--path FILE]`. Senza percorso si opera sulla cartella della coppia. `list` distingue accessi diretti ed ereditati. `create` crea il link, `revoke` revoca tutti i link diretti dell’elemento. `copy-link P [FILE]` legge il link attivo e con l’app aperta lo copia negli appunti. I link sono riservati, evita di registrarne l’uscita.

* `edit` accetta `--expires MILLISECONDI` dall’epoca Unix (zero rimuove la scadenza), `--download on|off` e `--password-mode keep|set|remove|reset`. Con `set` la password si legge dall’ingresso standard.
* `invite --email EMAIL`, `update --member ID` e `remove --member ID` agiscono sui membri. Per inviti e modifiche aggiungi `--role viewer|editor|custom`. Il ruolo personalizzato usa `--permissions` con un oggetto JSON di permessi booleani.
