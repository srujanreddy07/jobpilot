// React-select style comboboxes (Greenhouse's new forms) keep the chosen option in a display element,
// not in the <input>; read it so the post-fill audit does not report a filled dropdown as empty.
function comboValue(el) {
  if (el.getAttribute("role") !== "combobox") return "";
  const ctl = el.closest('[class*="value-container" i], [class*="control" i]');
  if (!ctl) return "";
  const shown = ctl.querySelector('[class*="single-value" i], [class*="singleValue" i], [class*="multi-value__label" i], [class*="multiValue" i]');
  return shown ? (shown.textContent || "").trim() : "";
}
// Collects every visible form field on an application page with the question it belongs to.
// Tags each element with data-jp="<id>" so Python can target it precisely afterwards.
() => {
  const txt = (el) => (el ? (el.innerText || el.textContent || "") : "").replace(/\s+/g, " ").trim();
  const visible = (el) => {
    if (el.type === "file") return true; // file inputs are often visually hidden behind a button
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return s.display !== "none" && s.visibility !== "hidden" && (r.width > 0 || r.height > 0);
  };
  const byIds = (ids) => ids.split(/\s+/).map((i) => txt(document.getElementById(i))).filter(Boolean).join(" ");
  function ownLabel(el) {
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && txt(l)) return txt(l);
    }
    if (el.getAttribute("aria-labelledby")) { const t = byIds(el.getAttribute("aria-labelledby")); if (t) return t; }
    if (el.getAttribute("aria-label")) return el.getAttribute("aria-label").trim();
    const wrap = el.closest("label");
    if (wrap && txt(wrap)) return txt(wrap);
    return "";
  }
  let lastQEl = null;   // element the last groupQuestion() text came from (for CSS "required" markers)
  function groupQuestion(el) {
    lastQEl = null;
    const fs = el.closest("fieldset");
    if (fs) { const lg = fs.querySelector("legend"); if (lg && txt(lg)) return txt(lg); }
    const rg = el.closest('[role="radiogroup"], [role="group"]');
    if (rg) {
      if (rg.getAttribute("aria-labelledby")) { const t = byIds(rg.getAttribute("aria-labelledby")); if (t) return t; }
      if (rg.getAttribute("aria-label")) return rg.getAttribute("aria-label").trim();
    }
    // Walk up to the nearest container that has a label-like element not containing this input.
    let p = el.parentElement;
    for (let i = 0; i < 6 && p; i++, p = p.parentElement) {
      const cands = p.querySelectorAll('label, legend, [class*="label" i], [class*="question" i], [class*="title" i]');
      for (const c of cands) {
        if (c.contains(el) || c.querySelector("input,select,textarea,button")) continue;
        // Skip parts of an option's own label (e.g. Ashby "_consentRadioLabel" inside <label><input>…</label>).
        const optLabel = c.closest("label");
        if (optLabel && optLabel !== c && optLabel.querySelector("input,button")) continue;
        if (c.closest("button")) continue;
        // A label that belongs to another control (an option's or another field's own label) is not the question.
        if (c.tagName === "LABEL" && c.htmlFor) {
          const t = document.getElementById(c.htmlFor);
          // (a file input's own label, e.g. "Resume", IS its question; a radio's own label is just its option)
          if (t && /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) && (t !== el || el.type === "radio" || el.type === "checkbox")) continue;
        }
        // The legend/title of a different fieldset is another group's question.
        const ofs = c.closest("fieldset");
        if (ofs && !ofs.contains(el)) continue;
        const t = txt(c);
        if (t && t.length < 400) { lastQEl = c; return t; }
      }
    }
    return "";
  }
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll("input, textarea, select")) {
    if (["hidden", "submit", "button", "image", "reset"].includes(el.type)) continue;
    if (el.closest('[aria-hidden="true"]') && el.type !== "file") continue;
    if (!visible(el)) continue;
    const id = "jp" + n++;
    el.setAttribute("data-jp", id);
    const isChoice = el.type === "radio" || el.type === "checkbox";
    const useGroup = isChoice || el.type === "file";  // file inputs are often just labelled "Attach"
    const own = ownLabel(el);
    const gq = groupQuestion(el);
    const question = useGroup ? gq || own : own || gq || el.placeholder || el.name || "";
    const reqEl = own && !useGroup ? (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || lastQEl : lastQEl;
    out.push({
      jp: id, tag: el.tagName.toLowerCase(), type: el.type || "", name: el.name || "", id: el.id || "",
      question: question.slice(0, 400), option: isChoice ? own.slice(0, 200) : "",
      required: !!(el.required || el.getAttribute("aria-required") === "true" || /[*✱]/.test(question) ||
                   (reqEl && /required/i.test(reqEl.className || ""))),
      role: el.getAttribute("role") || "", accept: el.getAttribute("accept") || "",
      options: el.tagName === "SELECT" ? [...el.options].map((o) => o.text.trim()).filter(Boolean).slice(0, 60) : [],
      // A <select> showing its placeholder ("Select ...") is NOT filled.
      value: el.type === "file" ? (el.files && el.files.length ? "on" : "") : isChoice ? (el.checked ? "on" : "")
        : el.tagName === "SELECT" ? (el.selectedIndex > 0 ? el.value : "") : el.value || comboValue(el),
    });
  }
  // Toggle-button choice groups (e.g. Ashby Yes/No): <button aria-pressed> siblings act like radios.
  for (const b of document.querySelectorAll("button[aria-pressed]")) {
    if (!visible(b) || b.closest('[aria-hidden="true"]')) continue;
    const id = "jp" + n++;
    b.setAttribute("data-jp", id);
    const q = groupQuestion(b);
    out.push({
      jp: id, tag: "button", type: "radio", name: "", id: b.id || "",
      question: q.slice(0, 400), option: txt(b).slice(0, 200),
      required: !!(/[*✱]/.test(q) || (lastQEl && /required/i.test(lastQEl.className || ""))),
      role: "", accept: "", options: [], value: b.getAttribute("aria-pressed") === "true" ? "on" : "",
    });
  }
  // ARIA radios drawn with divs (e.g. Workable YES/NO): <div role="radio" aria-checked> inside a radiogroup.
  for (const r of document.querySelectorAll('[role="radio"]:not(input)')) {
    if (!visible(r) || r.closest('[aria-hidden="true"]') || r.hasAttribute("data-jp")) continue;
    const id = "jp" + n++;
    r.setAttribute("data-jp", id);
    const q = groupQuestion(r);
    const ids = (r.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean);
    const own = ids.length > 1 ? document.getElementById(ids[ids.length - 1]) : null;
    out.push({
      jp: id, tag: "aria", type: "radio", name: "", id: r.id || "",
      question: q.slice(0, 400), option: ((own && txt(own)) || txt(r)).slice(0, 200),
      required: r.getAttribute("aria-required") === "true" || /[*✱]/.test(q),
      role: "radio", accept: "", options: [], value: r.getAttribute("aria-checked") === "true" ? "on" : "",
    });
  }
  return out;
}
