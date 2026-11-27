(() => {
  const form = document.getElementById("profile-form");
  const list = document.getElementById("interest-list");
  const status = document.getElementById("profile-status");
  const cardTemplate = document.getElementById("interest-template");
  const keywordTemplate = document.getElementById("keyword-template");
  const addInterest = document.getElementById("add-interest");
  let revision;

  function announce(message, error = false) {
    status.textContent = message;
    status.toggleAttribute("data-error", error);
  }

  function element(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  function changed(card) {
    card.dataset.dirty = "true";
    const terms = card.querySelector(".interest-vocabulary");
    terms.replaceChildren(element("p", "Salva il profilo per aggiornare i termini di ricerca."));
    announce("Modifiche da salvare.");
  }

  function updateButtons() {
    addInterest.disabled = list.children.length >= 12;
    for (const card of list.children) {
      card.querySelector(".remove-interest").disabled = list.children.length === 1;
      card.querySelector(".add-keyword").disabled = card.querySelector(".keywords-list").children.length >= 12;
    }
  }

  function addKeyword(card, keyword = "", focus = false) {
    const row = keywordTemplate.content.firstElementChild.cloneNode(true);
    const input = row.querySelector("input");
    input.value = keyword;
    row.querySelector("button").addEventListener("click", () => {
      row.remove();
      updateButtons();
      changed(card);
      card.querySelector(".add-keyword").focus();
    });
    card.querySelector(".keywords-list").append(row);
    if (focus) input.focus();
  }

  function showTerms(card, interest) {
    const box = card.querySelector(".interest-vocabulary");
    box.replaceChildren();
    if (!interest.terms) {
      const message = card.dataset.dirty
        ? "Salva il profilo per cercare sinonimi e contrari."
        : "Ricerca online in corso…";
      box.append(element("p", message));
      return;
    }
    const addTerms = (label, values) => {
      const line = element("p", "");
      line.append(element("strong", label + " "), document.createTextNode(values.join(", ") || "Nessuno"));
      box.append(line);
    };
    addTerms("Inclusi nella ricerca", interest.include);
    addTerms("Esclusi dalla ricerca", interest.exclude);
    if (interest.shorts_aliases.length) addTerms("Termini aggiuntivi per gli Shorts", interest.shorts_aliases);
    const terms = element("dl", "");
    terms.className = "term-list";
    for (const entry of interest.terms) {
      terms.append(element("dt", entry.term));
      let description = "Nessuna relazione disponibile.";
      if (entry.status === "unavailable") description = "Fonti online momentaneamente non disponibili.";
      if (entry.status === "found" || entry.status === "partial") {
        const synonyms = entry.synonyms.join(", ") || "nessuno";
        const antonyms = entry.antonyms.join(", ") || "nessuno";
        description = "Sinonimi · " + synonyms + " — Contrari · " + antonyms;
        if (entry.status === "partial") description += " · Consultazione online parziale";
      }
      const detail = element("dd", description);
      for (const source of entry.sources || []) {
        const link = element("a", source.name);
        link.href = source.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        detail.append(" · ", link);
      }
      terms.append(detail);
    }
    box.append(terms);
  }

  function addCard(interest, focus = false, open = false) {
    const card = cardTemplate.content.firstElementChild.cloneNode(true);
    if (focus) card.dataset.dirty = "true";
    const category = card.querySelector(".interest-category");
    category.value = interest.category;
    for (const term of interest.keywords) addKeyword(card, term);
    card.querySelector(".add-keyword").addEventListener("click", () => {
      addKeyword(card, "", true);
      updateButtons();
      changed(card);
    });
    card.querySelector(".remove-interest").addEventListener("click", () => {
      const neighbor = card.nextElementSibling || card.previousElementSibling;
      card.remove();
      updateButtons();
      announce("Modifiche da salvare.");
      neighbor?.querySelector(".interest-category").focus();
    });
    card.addEventListener("input", () => changed(card));
    card.querySelector("details").open = open;
    showTerms(card, interest);
    list.append(card);
    if (focus) category.focus();
  }

  function populate(profile, open = []) {
    revision = profile.revision;
    list.replaceChildren();
    profile.interests.forEach((interest, index) => addCard(interest, false, open[index]));
    form.hidden = false;
    updateButtons();
  }

  async function request(path = "/api/interests", options) {
    const response = await fetch(path, { cache: "no-store", ...options });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error);
    return payload;
  }

  async function refreshVocabulary(expected) {
    try {
      const profile = await request();
      if (revision !== expected || profile.revision !== expected) return;
      const interests = new Map(profile.interests.map(interest => [interest.category, interest]));
      for (const card of list.children) {
        const interest = interests.get(card.querySelector(".interest-category").value);
        if (interest && !card.dataset.dirty) showTerms(card, interest);
      }
    } catch {
      if (revision !== expected) return;
      for (const card of list.children) {
        if (!card.dataset.dirty) card.querySelector(".interest-vocabulary").replaceChildren(
          element("p", "Ricerca online non disponibile. Ricarica il profilo per riprovare.")
        );
      }
    }
  }

  addInterest.addEventListener("click", () => {
    addCard({ category: "", keywords: [] }, true);
    updateButtons();
    announce("Modifiche da salvare.");
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const interests = Array.from(list.children, card => ({
      category: card.querySelector(".interest-category").value.trim(),
      keywords: Array.from(card.querySelectorAll(".keywords-list input"), input => input.value.trim()),
    }));
    const open = Array.from(list.querySelectorAll("details"), detail => detail.open);
    const controls = Array.from(form.querySelectorAll("input, button"));
    controls.forEach(control => { control.disabled = true; });
    announce("Salvataggio degli interessi…");
    try {
      const saved = await request("/api/interests", {
        method: "PUT",
        keepalive: true,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision, interests }),
      });
      populate(saved, open);
      announce("Interessi salvati. Ricerca online dei termini avviata.");
      refreshVocabulary(saved.revision);
    } catch (error) {
      announce(error.message || "Salvataggio non riuscito.", true);
    } finally {
      controls.forEach(control => { control.disabled = false; });
      updateButtons();
    }
  });

  request("/api/interests?expand=0").then(profile => {
    populate(profile);
    announce("");
    refreshVocabulary(profile.revision);
  }).catch(() => announce("Il profilo non è disponibile. Ricarica la pagina per riprovare.", true));
})();
