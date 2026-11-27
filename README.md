# TheTomTimes

Giornale personale in italiano dedicato a tecnologia, scienza e cultura digitale. La homepage Hugo mostra l’edizione più recente. Nell’archivio puoi consultare le edizioni precedenti tramite il calendario o l’elenco.

## Avvio sul Raspberry Pi con Docker Compose

Dalla radice del repository, su un Raspberry Pi con Raspberry Pi OS o Debian a 64 bit, Docker Engine e il plugin Docker Compose:

```sh
docker compose up --build -d
```

Apri [http://localhost:8080/](http://localhost:8080/). Il servizio `web` del Compose esistente include Hugo, Nginx, Python, yt-dlp con EJS, Node.js, FFmpeg, whisper.cpp e il modello multilingue `base-q5_1`. La prima build scarica il modello e compila Whisper. Le build successive riusano gli strati Docker già disponibili.

Genera il briefing dentro lo stesso container. Il comando usa la data corrente in Europe/Rome e aggiunge gli Shorts con `config/youtube.yaml`.

```sh
docker compose exec -T web briefing
```

Puoi passare `--date AAAA-MM-GG` o `--run-id ID`. Nginx continua a servire l’ultima build valida durante l’aggiornamento. I contenuti delle edizioni, il database SQLite e i log restano nelle cartelle `site/content/daily/`, `data/` e `output/` del repository. Le configurazioni sono montate in sola lettura dal container e puoi modificarle sul Pi. L’avvio di Compose pubblica le edizioni già disponibili. Il comando `briefing` avvia la raccolta per la nuova edizione.

Di default la porta è pubblicata solo su loopback. Per provare il sito da un telefono sulla stessa rete privata, imposta `WEB_HOST` all’indirizzo IP del computer che ospita Docker in un file `.env` nella radice. Puoi impostare anche `WEB_PORT` se la porta 8080 è occupata. Ricrea il container con `docker compose up -d` e apri l’indirizzo del computer dal telefono.

### Verificare il servizio

Dalla radice della copia del repository sul Raspberry Pi:

```sh
docker compose version
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps
curl --fail --silent --show-error --output /dev/null http://127.0.0.1:8080/
```

Con la porta predefinita, puoi provare il sito dal tuo computer tramite SSH, mantenendo la porta di Debian su loopback. Sostituisci `utente@server` con il tuo accesso SSH, esegui `ssh -N -L 8080:127.0.0.1:8080 utente@server` e apri [localhost:8080](http://localhost:8080/) sul tuo computer. Se hai cambiato `WEB_PORT`, usa quella porta nel controllo HTTP e come porta remota del tunnel.

Per arrestare il sito:

```sh
docker compose down
```

## Sviluppo con Hugo

Con Hugo **0.163.3**, dalla radice del repository:

```sh
hugo server --source site --renderToMemory
```

Apri [http://localhost:1313/](http://localhost:1313/). Per generare e verificare la versione statica in `site/public/`:

```sh
hugo --source site --minify --panicOnWarning
```

Le edizioni dimostrative sono in [site/content/daily/](site/content/daily/). Ogni file `YYYY-MM-DD.md` usa la stessa data nel nome e nel campo `date`. Il nome del file determina l’URL `/daily/YYYY-MM-DD/`, mentre la data determina l’ordine in homepage, archivio e calendario. Modifica l’articolo principale in [site/content/laboratorio-in-orbita.md](site/content/laboratorio-in-orbita.md).

## Profilo e parole cercate

Apri **Profilo**, a destra del cambio tema. Puoi aggiungere, rinominare e rimuovere categorie e parole chiave. Una categoria può essere usata da sola. **Salva interessi** conferma la scrittura del profilo e avvia la ricerca online. Puoi ricaricare la pagina dopo la conferma. In **Mostra di più** trovi i termini inclusi, i contrari esclusi, i termini aggiuntivi usati per gli Shorts e le relazioni trovate per ciascuna voce. Il prossimo briefing legge gli interessi salvati.

Il profilo parte da [config/interests.yaml](config/interests.yaml). Dopo il primo salvataggio, categorie e parole chiave sono in `data/interests-profile.json`. Il profilo è unico per l’installazione e può essere modificato da chi ha accesso al sito. Compose pubblica il sito su loopback per impostazione predefinita.

I termini sono cercati online nelle voci di Sapere Virgilio e, quando serve, del Wikizionario e di Treccani. Per le locuzioni inglesi il sistema legge anche le traduzioni italiane e può consultare la versione del Wikizionario pubblicata online da Kaikki. Per esempio, `opensource`, `open-source` e `open source` consultano la stessa voce, che riporta «risorsa aperta» e «disponibile». **Mostra di più** collega le voci consultate e indica quando il risultato è parziale o quando manca una relazione. Vengono inviati alle fonti lessicali i nomi delle categorie e le parole chiave. La cache riusa le risposte valide per 24 ore e riprova prima in caso di errore. Google News usa i sinonimi e le traduzioni come alternative e i contrari come esclusioni. Nel ranking RSS e Shorts, un contrario trovato esclude la corrispondenza per la categoria interessata. [Sapere Virgilio](https://sapere.virgilio.it/parole/sinonimi-e-contrari/esplorazione) · [Wikizionario](https://it.wiktionary.org/wiki/open_source) · [Treccani](https://www.treccani.it/vocabolario/esplorazione_%28Sinonimi-e-Contrari%29/) · [Kaikki](https://kaikki.org/itwiktionary/Inglese/meaning/o/op/open%20source.html)

Il server Hugo locale genera le pagine. Per caricare e salvare il profilo e leggere le graduatorie dal browser, avvia il servizio Docker.

## Generare un’edizione da JSON

Il publisher usa la libreria standard di Python 3.10 o successivo. Dalla radice del repository:

```sh
python3 backend/main.py --date 2026-11-13 --input examples/edition-2026-11-13.json
hugo --source site --minify --panicOnWarning
```

Su Windows puoi usare `python` al posto di `python3`. Modifica il [JSON di esempio](examples/edition-2026-11-13.json) e ripeti il comando per aggiornare la demo. Il publisher scrive `site/content/daily/2026-11-13.md`; a parità di input conserva il file esistente. Per un’altra giornata usa un altro file JSON e passa la stessa data nel JSON e in `--date`. Se usi Docker, esegui il publisher sulla copia del repository prima di `docker compose up --build -d`.

Lo [schema JSON](backend/schemas/edition.schema.json) descrive un oggetto per giornata:

- `date` e `title` indicano la data ISO `YYYY-MM-DD` e il titolo dell’edizione.
- `featured` è la notizia principale. `stories` contiene le altre notizie, nell’ordine in cui appaiono.
- Ogni notizia contiene `title`, `category` e `summary`. L’immagine locale `image` è facoltativa. Il campo facoltativo `slug` collega una pagina già presente in `site/content/<slug>.md`.
- Le notizie RSS aggiungono `source_name`, `original_url` e, quando disponibile, `published_at` in UTC. Le edizioni di questo tipo impostano `kind` a `rss`.
- `videos` è facoltativo. Le clip locali contengono `title`, `category`, `summary`, `image` e `source`. I percorsi sono relativi a `site/static/`. Le schede Shorts usano `title`, `category`, `summary`, `youtube_id` e `source_name`.

Il comando controlla anche che la data esista, gli asset e gli articoli collegati siano presenti e i titoli delle notizie siano distinti. Se la validazione fallisce, restituisce un errore e lascia l’edizione esistente al suo posto. Le edizioni generate usano front matter JSON; Hugo continua a leggere quelle esistenti in TOML.

```sh
python3 -m unittest discover -s tests -p "test_*.py" -v
```

## Raccogliere notizie RSS

Le fonti dirette iniziali sono NASA, ESA e KDE. Modifica [config/sources.json](config/sources.json) oppure passa un altro file con `--sources`. Usa feed RSS 2.0 pubblici in HTTPS sulla porta 443 e inserisci l’URL finale del feed. La raccolta include anche una query Google News per ogni categoria in [config/interests.yaml](config/interests.yaml).

Per leggere gli interessi YAML, installa PyYAML nell’ambiente Python del progetto. Su Debian:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
```

Usa `.venv/bin/python` nei comandi seguenti quando lavori nel virtual environment. Su Windows puoi usare `.venv\Scripts\python.exe`. Per raccogliere con i soli feed diretti, usa `--rss-only`.

Imposta la data del briefing nel formato `YYYY-MM-DD`, quindi esegui in una shell su Debian:

```sh
giorno=$(TZ=Europe/Rome date +%F)
python3 -m backend.collectors.rss --date "$giorno" --output "output/edition-rss-$giorno.json" &&
python3 backend/main.py --date "$giorno" --input "output/edition-rss-$giorno.json" &&
docker compose up --build -d
```

Il secondo comando scrive l’edizione di quella data. Se esiste già, la rigenera. Su Windows usa `python` e passa la data esplicita a entrambi i comandi. Apri quindi `/daily/YYYY-MM-DD/` sul sito.

I feed diretti usano le 24 ore precedenti all’esecuzione, indipendentemente dalla data scelta per il briefing. Il briefing ordina le notizie con data dalla più recente e considera in coda quelle dei feed diretti senza una data valida, fino a dieci elementi. Le card riportano un estratto testuale quando il feed offre una descrizione utile. Con una fonte in errore il comando continua con le altre. Se nessuna produce risultati idonei, il JSON esistente resta disponibile e il comando termina con un errore.

### Configurare la ricerca per interessi

Ogni interesse associa una `category` a una lista di `keywords`. La query cerca le espressioni esatte in alternativa tra loro. `language` e `region` impostano l’edizione di Google News. `window_hours` imposta la finestra delle query da 1 a 168 ore e `max_results_per_query` il massimo da 1 a 100 risultati idonei, prima della deduplicazione. La ricerca richiede una data di pubblicazione valida. Passa `--interests percorso.yaml` per usare un’altra configurazione.

Il log della raccolta e `backend.database inspect` riportano le query, i conteggi per fonte e gli eventuali errori. Le notizie Google News riportano la testata dichiarata nel feed e usano il collegamento fornito dal servizio. Quando lo stesso articolo compare anche in un feed diretto durante la stessa raccolta, la deduplicazione può riconoscerlo dal dominio della testata e dal titolo, e conservare il collegamento diretto.

## Selezionare e pubblicare il briefing

Dalla radice del repository, avvia manualmente la pipeline con Docker Compose attivo e PyYAML installato. Sostituisci la data con quella dell’edizione da pubblicare.

```sh
python3 -m backend.pipeline --date 2026-11-16
```

La pipeline raccoglie i feed, legge l’intera acquisizione da SQLite, salva `output/edition-ranked-2026-11-16.json`, genera la pagina Hugo e aggiorna il servizio `web` con Compose. Apri [l’edizione del 16 novembre](http://localhost:8080/daily/2026-11-16/) o usa la data che hai passato al comando. Su Windows usa `python`. Per provare nuovi pesi su una raccolta già salvata, aggiungi `--run-id ID` con la relativa data del briefing. Il calcolo usa l’ora dell’acquisizione per riprodurre la recenza.

Modifica [config/ranking.yaml](config/ranking.yaml) per scegliere da 10 a 20 notizie, impostare la finestra di recenza, cambiare i pesi e assegnare priorità alle testate. I pesi predefiniti sono 60 per gli interessi, 30 per la recenza e 10 per la fonte. Una parola chiave distinta vale due punti nel titolo o un punto nell’estratto, fino a quattro punti per categoria. La pipeline usa la categoria con più punti e, in caso di parità, preferisce quella rilevata dal feed se coincide. La recenza decresce fino a zero lungo la finestra configurata e vale zero per le notizie senza data. Le priorità delle fonti vanno da 0 a 100.

La selezione esclude le notizie senza parole chiave corrispondenti e quelle che contengono le espressioni in `exclude_keywords`. Riserva un posto alla notizia migliore di ciascuna categoria disponibile, poi riempie i posti rimanenti seguendo il punteggio. Il briefing finale è ordinato per punteggio. Il log elenca punteggio, categoria e titolo per ogni notizia selezionata. Se le notizie pertinenti sono meno del limite configurato, l’edizione contiene solo quelle disponibili.

### Riassunti in italiano con il modello locale

Per abilitare i riassunti, configura [config/summaries.yaml](config/summaries.yaml) e passa il file alla pipeline.

```sh
docker compose exec -T web briefing --summary-config config/summaries.yaml
```

Per un’esecuzione con Python sull’host:

```sh
python3 -m backend.pipeline --date 2026-11-16 --summary-config config/summaries.yaml
```

La configurazione del progetto punta al servizio llama.cpp del Raspberry Pi via Tailscale e imposta un timeout di 1800 secondi (30 minuti) per richiesta. `timeout_seconds` accetta fino a 3600 secondi. Per usare un altro server, imposta `base_url` all’indirizzo raggiungibile dalla macchina che esegue Python. Imposta `model` al nome esposto dal server e `model_revision` alla quantizzazione o al digest del modello installato.

- Con **llama.cpp** usa `provider: llama_cpp`. Il client invia `reasoning_budget_tokens: 0` nella singola richiesta, così il servizio condiviso può usare le proprie impostazioni per le altre richieste. Il server sul Pi espone `granite-4.0-350m-Q4_K_M` per le prove, con un contesto di 4096 token. [Implementazione in llama.cpp b12359](https://github.com/ggml-org/llama.cpp/blob/b12359/tools/server/server-common.cpp#L1480-L1492)
- Con **Ollama** usa `provider: ollama`, l’indirizzo del servizio (ad esempio `http://127.0.0.1:11434`) e il nome esatto mostrato da `ollama list`. La richiesta imposta `think: false` e un contesto di 2048 token. [API di Ollama](https://docs.ollama.com/api/chat)

La pipeline calcola punteggi e categorie, ordina e seleziona gli articoli con lo script della Fase 7. Poi invia al modello il titolo e il testo disponibile di un articolo alla volta. Il collettore conserva fino a 2.400 caratteri dal campo RSS `content:encoded` o dalla descrizione estesa per dare al modello più contesto.

Con `enrich_articles: true`, se serve altro testo, la pipeline legge le pagine pubbliche delle testate via HTTPS. Per i risultati Google News cerca una corrispondenza esatta del titolo nel feed pubblicato dalla testata o tra i link della sua homepage. Se raggiunge la pagina dell’articolo, usa i paragrafi dell’articolo o la descrizione pubblica. Imposta `enrich_articles: false` per usare solo i dati RSS già raccolti.

Le notizie senza testo utile conservano il collegamento originale. Se il modello giudica il testo insufficiente o restituisce una risposta invalida, troncata o con numeri assenti dalla fonte, resta l’estratto iniziale della scheda. Se il server è irraggiungibile o scade `timeout_seconds`, la pipeline usa gli estratti RSS per gli articoli rimanenti e prosegue con la pubblicazione. Lingua e fedeltà alla fonte si valutano nel collaudo editoriale.

Il file `output/edition-summaries-YYYY-MM-DD.json` riporta ID dell’acquisizione, modello, punteggio e esito per articolo. `input_source` e `input_chars` indicano provenienza e quantità del testo inviato. `enrichment` riporta l’esito dell’eventuale recupero. Puoi aggiungere `--run-id ID` per rigenerare e pubblicare un’acquisizione già salvata. Il comando senza `--summary-config` usa gli estratti RSS.

### Shorts YouTube nel briefing

La Fase 9 monitora Breaking Italy, Geopop, Link4Universe, Barbascura X e andreagaleazzi. Modifica [config/youtube.yaml](config/youtube.yaml) per cambiare i canali, gli alias per categoria, la finestra di pubblicazione e i limiti. Per ciascun canale usa handle e ID YouTube. Il collettore verifica entrambi tramite la scheda pubblica Shorts e accetta soltanto le voci restituite come Shorts da quella scheda.

Il servizio Docker include [yt-dlp](https://github.com/yt-dlp/yt-dlp#installation) con `yt-dlp-ejs`, Node.js e FFmpeg. La raccolta usa al massimo otto voci per canale e una finestra di 48 ore. Se YouTube non risponde, usa i dati recenti già in SQLite e prosegue con le notizie RSS.

La pipeline conserva i sottotitoli con timestamp quando disponibili e usa [whisper.cpp](https://github.com/ggml-org/whisper.cpp) con [`ggml-base-q5_1.bin`](https://huggingface.co/ggerganov/whisper.cpp/blob/main/ggml-base-q5_1.bin) come fallback sull’audio accessibile in ordine di pertinenza iniziale. Per impostazione predefinita assegna tre thread, al massimo 600 secondi di audio per briefing e 300 secondi di elaborazione Whisper per singolo Short. Il comando `briefing` serializza la raccolta per contenere il carico sul Pi. Imposta `audio_budget_seconds: 0` per usare metadati e sottotitoli. Puoi aggiungere `--summary-config config/summaries.yaml` per i riassunti RSS con il servizio configurato, dopo la trascrizione degli Shorts.

Il ranking assegna fino a 65 punti alla pertinenza, 15 alle fonti, 15 alla recenza e 5 alla priorità del canale. Un termine distinto vale tre punti nel parlato, due nel titolo o uno nella descrizione. Sei punti per categoria saturano la pertinenza, che con i soli metadati vale al massimo 32,5.

Il collettore apre i link citati e legge il testo disponibile nelle pagine pubbliche HTTPS, seguendo i reindirizzamenti pubblici. Estrae titolo, descrizione e paragrafi dalle pagine HTML e legge anche il testo semplice. Confronta ogni pagina con il titolo, il contesto del link e il parlato dello Short. Quando servono, consulta i titoli equivalenti delle voci Wikipedia per confrontare alcune fonti in altre lingue. Una pagina pertinente vale **7,5 punti**. Un passaggio riscontrato di almeno otto parole consecutive del parlato vale **15 punti**. Conta la fonte con più punti. Link promozionali, pagine non accessibili, formati privi di testo leggibile e pagine senza riscontri pertinenti valgono zero.

Ogni briefing può aprire fino a 32 pagine nuove, in parallelo a gruppi di quattro. SQLite conserva il testo analizzato per riusarlo entro 24 ore. Una rigenerazione con `--run-id` può riusare le pagine già acquisite. I punti misurano la corrispondenza testuale. Il briefing mostra fino a tre Shorts da 55 punti in su, con un massimo di uno per canale. Titoli molto simili o il medesimo articolo citato e riscontrato nello stesso briefing fanno selezionare il candidato con più punti.

Il log `output/edition-shorts-YYYY-MM-DD.json` riporta gli esiti per canale, i riferimenti trovati, i termini abbinati con i relativi timestamp e il motivo di selezione o esclusione. I riferimenti comprendono URL, DOI e attribuzioni a testate riconoscibili nell’acquisizione RSS. Il database conserva il titolo, la descrizione e la trascrizione completa disponibile. Con `--run-id ID` la pipeline usa la cache Shorts per la finestra dell’acquisizione RSS indicata.

```sh
docker compose exec -T web python3 -m backend.shorts --report output/edition-shorts-AAAA-MM-GG.json
docker compose exec -T web python3 -m backend.shorts ID_DEL_VIDEO
```

Sul sito, apri **Graduatoria Shorts** nella sezione **Da guardare** di un’edizione. La pagina mostra tutti i candidati registrati per quella data, anche sotto soglia, con link al video, provenienza del parlato, componenti del punteggio e motivi della decisione. Il dettaglio include timestamp e riferimenti. Per ogni link analizzato mostra la pagina consultata, il testo letto in caratteri, i riscontri e i punti. Le graduatorie archiviate riportano gli esiti acquisiti per la rispettiva edizione.

Per misurare il carico sul Pi, metti un campione WAV mono a 16 kHz in `data/prova.wav`. Puoi ripetere la misura con campioni da uno, cinque e dieci minuti.

```sh
docker compose exec -T web /usr/bin/time -v whisper-cli -ng -t 3 -l it -m models/ggml-base-q5_1.bin -f data/prova.wav
```

## Consultare SQLite e rigenerare un briefing

Il collettore crea `data/news.sqlite3` e applica le migrazioni all’apertura. Il database conserva tutte le notizie idonee e registra per ogni acquisizione l’ora, la data del briefing, le fonti, gli eventuali errori e il numero di articoli nuovi. Il file è locale ed è escluso da Git. Su Debian conserva la cartella `data/` tra un deploy e l’altro o passa un percorso persistente con `--db`.

Per identificare una notizia, il collettore normalizza dominio, porta predefinita e codifica del percorso. Rimuove il frammento e parametri di tracciamento come `utm_*`, `fbclid` e `gclid`, conservando i parametri funzionali e il link originale. Per URL diversi, confronta titoli di lunghezza da 32 a 300 caratteri sullo stesso dominio entro 48 ore. Associa una notizia esistente solo se c’è un unico titolo con almeno il 94% di somiglianza e gli stessi numeri. Il database conserva la prima versione acquisita di ciascuna notizia.

```sh
python3 -m backend.database inspect --date 2026-11-13
python3 -m backend.database inspect --run-id 1
python3 -m backend.database regenerate --date 2026-11-13 --output output/edition-rss-2026-11-13.json
```

Usa una data presente nel tuo storico. `regenerate` usa l’ultima acquisizione con notizie per quella data. Per ricostruirne una specifica, aggiungi `--run-id` con il suo ID. Passa il JSON al publisher e ricostruisci il sito con i comandi già descritti. Per un database alternativo, passa `--db /percorso/news.sqlite3` al collettore e subito prima di `inspect` o `regenerate`.

## Verifica della demo

- Dalla homepage apri **Archivio**. Nel calendario passa da novembre a ottobre 2026 e scegli il 30 ottobre. I giorni con un’edizione sono evidenziati e cliccabili.
- Apri le edizioni precedente e successiva dai link a fondo pagina. L’archivio elenca anche le categorie di ogni edizione.
- Apri la storia in primo piano e torna alla sua edizione con **Torna all’edizione**.
- Passa al tema scuro e ricarica la pagina per verificare che la preferenza venga ricordata.
- Prova le due clip e controlla che le card compaiano in una colonna a 390 px e in tre colonne a 1440 px.

Con il sito avviato, puoi verificare anche URL, calendario, collegamenti e asset via HTTP con Python 3:

```sh
python3 tests/check_site.py http://127.0.0.1:8080/
```

Se usi il server di sviluppo Hugo, passa la porta 1313.

Lo stato delle fasi è in [ROADMAP.md](ROADMAP.md).
