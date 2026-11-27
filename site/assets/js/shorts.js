(() => {
  const status = document.getElementById("shorts-status");
  const date = new URL(window.location.href).searchParams.get("data") || "";
  const numbers = new Intl.NumberFormat("it-IT", { maximumFractionDigits: 2 });
  const reasons = {
    selected: "Selezionato",
    below_threshold: "Sotto soglia",
    excluded_term: "Termine escluso",
    channel_already_selected: "Canale già selezionato",
    similar_story: "Notizia già coperta",
    similar_title: "Titolo simile",
    edition_full: "Posti esauriti",
  };
  const origins = {
    creator: "Sottotitoli del creator",
    automatic: "Sottotitoli automatici",
    whisper: "Trascrizione Whisper",
  };
  const fields = { speech: "parlato", title: "titolo", description: "descrizione" };
  const limits = { relevance: 65, sources: 15, recency: 15, channel: 5 };
  const labels = { relevance: "Pertinenza", sources: "Fonti", recency: "Recenza", channel: "Priorità canale" };
  const sourceResults = {
    corroborated: "Passaggio riscontrato",
    pertinent: "Pagina pertinente",
    not_relevant: "Pagina consultata, pertinenza non riscontrata",
    no_text: "Testo leggibile insufficiente",
    unavailable: "Pagina non raggiungibile o formato non leggibile",
    restricted: "Accesso riservato",
    promotional: "Link promozionale",
    not_checked: "Pagina non consultata",
    name_only: "Fonte nominata senza link",
  };

  function element(tag, text = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function external(text, href) {
    const link = element("a", text);
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  }

  function duration(seconds) {
    const whole = Math.floor(seconds);
    return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
  }

  function renderVideo(video, threshold) {
    const card = element("li", "", "rank-card");
    const heading = element("div", "", "rank-heading");
    const title = element("h2");
    title.append(external(video.title, video.url));
    heading.append(title, element("strong", numbers.format(video.score) + " / 100", "rank-score"));
    const meta = [video.channel, video.matches.length ? video.category : null];
    if (video.duration_seconds != null) meta.push(duration(video.duration_seconds));
    if (video.transcript_words != null) meta.push(numbers.format(video.transcript_words) + " parole");
    meta.push(origins[video.transcript_origin] || "Parlato non disponibile");
    let outcome = reasons[video.reason] || "Escluso";
    if (video.reason === "below_threshold") {
      const gap = threshold - video.score;
      if (gap > 0) outcome += " di " + numbers.format(gap) + " punti";
      if (!video.matches.length) outcome += " · Nessun termine riconosciuto";
    }
    card.append(heading, element("p", meta.filter(Boolean).join(" · "), "rank-meta"),
      element("p", outcome, "rank-outcome"));
    const stats = element("dl", "", "rank-stats");
    for (const [name, label] of Object.entries(labels)) {
      const stat = element("div");
      stat.append(element("dt", label), element("dd", numbers.format(video.components[name]) + " / " + limits[name]));
      stats.append(stat);
    }
    card.append(stats);
    if (video.matches.length || video.exclusions.length || video.sources.length || video.description_chars != null) {
      const details = element("details", "", "rank-evidence");
      details.append(element("summary", "Dettaglio dell’analisi"));
      if (video.description_chars != null) {
        details.append(element("p", "Descrizione · " + numbers.format(video.description_chars) + " caratteri"));
      }
      const evidence = element("ul");
      for (const match of video.matches) {
        const item = element("li", match.term + " · " + fields[match.field]);
        if (match.start != null) {
          const watch = "https://www.youtube.com/watch?v=" + video.id + "&t=" + Math.floor(match.start);
          item.append(" ", external(duration(match.start), watch));
        }
        evidence.append(item);
      }
      for (const exclusion of video.exclusions) {
        evidence.append(element("li", "Escluso «" + exclusion.term + "» in " + exclusion.category));
      }
      for (const source of video.sources) {
        const item = element("li", "Fonte · ");
        const address = source.checked_url || source.url;
        const url = address && URL.canParse(address) ? new URL(address) : null;
        if (url && (url.protocol === "https:" || url.protocol === "http:")) {
          item.append(external(source.page_title || source.name || url.hostname, url.href));
        } else {
          item.append(source.name || "Riferimento");
        }
        item.append(" · " + numbers.format(source.points) + " punti");
        if (sourceResults[source.analysis]) item.append(" · " + sourceResults[source.analysis]);
        if (source.text_chars > 0) item.append(" · " + numbers.format(source.text_chars) + " caratteri letti");
        if (source.matching_terms?.length) item.append(" · " + source.matching_terms.join(", "));
        evidence.append(item);
      }
      if (evidence.children.length) details.append(evidence);
      card.append(details);
    }
    return card;
  }

  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
    status.textContent = "Apri la graduatoria dalla pagina di un’edizione.";
    return;
  }
  const edition = document.getElementById("shorts-edition");
  edition.href = "/daily/" + date + "/";
  edition.textContent = "← Torna all’edizione";
  fetch("/api/shorts/" + date).then(async response => {
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    return result;
  }).then(audit => {
    document.getElementById("shorts-date").textContent = new Intl.DateTimeFormat("it-IT", {
      dateStyle: "long", timeZone: "UTC",
    }).format(new Date(audit.date + "T00:00:00Z"));
    const selected = audit.candidates.filter(video => video.selected).length;
    status.textContent = selected + " selezionati su " + audit.candidates.length + " candidati · Soglia " +
      numbers.format(audit.minimum_score) + " / 100";
    const results = document.getElementById("shorts-results");
    for (const video of audit.candidates) results.append(renderVideo(video, audit.minimum_score));
    if (audit.channels.length) {
      const channels = document.getElementById("shorts-channels");
      const list = channels.querySelector("ul");
      for (const item of audit.channels) {
        const text = item.status === "ok" ? item.listed + " nella scheda, " + item.with_metadata + " nella finestra"
          : item.with_metadata + " dalla cache";
        list.append(element("li", item.channel + " · " + text));
      }
      channels.hidden = false;
    }
  }).catch(error => {
    status.textContent = error.message || "La graduatoria non è disponibile.";
    status.setAttribute("data-error", "");
  });
})();
