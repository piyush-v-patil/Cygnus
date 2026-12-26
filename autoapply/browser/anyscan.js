// Read any application page: its questions, its buttons, its errors. One pass over one
// document (a frame), through open shadow roots, for the sites in ats/sites.py.
//
// The questions come back in the shape fields.js uses, each control stamped with
// data-aa-key (and data-aa-opt for the choices of a group) so Python can address it;
// Playwright's selectors look into open shadow roots by themselves. `arg`:
//   container  CSS of one question block, "" when not known
//   taken      keys already used in other frames of the page
(arg) => {
  const norm = (t) => (t || "").replace(/[\s\u200b\u00a0]+/g, " ").trim();
  const OURS = ".simplify-jobs-shadow-root, [data-aa-ignore]";
  const CAPTCHA = "[class*=captcha i], [id*=captcha i]";
  const CONTROL = "input, textarea, select, [contenteditable=true][role=textbox], [contenteditable=true][aria-label], " +
    "[role=radio], [role=checkbox], [role=switch], [role=combobox], button[aria-haspopup=listbox]";

  // ---- the page as one tree, shadow roots included
  const all = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll("*")) {
      if (el.matches(OURS)) continue;
      all.push(el);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  // keys of an earlier reading: a question that went away must not answer for a new one
  for (const el of all) if (el.hasAttribute("data-aa-key")) { el.removeAttribute("data-aa-key"); el.removeAttribute("data-aa-opt"); }
  const up = (el) => el.assignedSlot || el.parentElement || (el.getRootNode() instanceof ShadowRoot ? el.getRootNode().host : null);
  const near = (el, sel) => { for (let e = el; e; e = up(e)) if (e.matches(sel)) return e; return null; };
  const holds = (box, el) => { for (let e = el; e; e = up(e)) if (e === box) return true; return false; };
  const byId = (el, id) => el.getRootNode().getElementById ? el.getRootNode().getElementById(id) : document.getElementById(id);

  const seen = new WeakMap();
  const visible = (el) => {
    if (!el) return false;
    if (seen.has(el)) return seen.get(el);
    let ok = true;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden" || r.width < 2 || r.height < 2) ok = false;
    // a trap for robots is parked off the page, or has no opacity
    else if (r.right + scrollX < 0 || r.bottom + scrollY < 0) ok = false;
    else for (let e = el, n = 0; e && n < 12; e = up(e), n++) {
      const s = e === el ? st : getComputedStyle(e);
      if (s.opacity === "0" || (n && s.display === "none") || (n && e.getAttribute("aria-hidden") === "true" && !e.matches("svg *"))) { ok = false; break; }
    }
    seen.set(el, ok);
    return ok;
  };
  const DROP = "input,select,textarea,button,svg,style,script,[role=listbox],[role=option],[role=alert],[class*=error i],[class*=tooltip i]";
  const textOf = (el) => {
    if (!el) return "";
    const c = el.cloneNode(true);
    c.querySelectorAll(DROP).forEach((x) => x.remove());
    let t = norm(c.textContent);
    if (!t && el.shadowRoot) t = norm([...el.shadowRoot.children].filter((x) => !x.matches("style")).map((x) => x.textContent).join(" "));
    return t;
  };

  // ---- labels
  const BUTTONISH = /^(attach|upload|browse|choose|select|drop|drag|add)\b.{0,40}(file|here|resume|cv|computer|device)?s?$|^(attach|upload|browse|select|choose|search|yes|no)$/i;
  const PAPER = /\b(resume|cv|cover letter|transcript)\b/i;
  const LABELISH = "label, legend, [class*=label i], [class*=question i], [class*=title i], h2, h3, h4, h5, dt, th, strong";
  const own = (el) => {
    const refs = (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean);
    const byRef = norm(refs.map((i) => textOf(byId(el, i))).join(" "));
    if (byRef) return byRef;
    if (el.id) {
      const l = el.getRootNode().querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && textOf(l)) return textOf(l);
    }
    const w = near(el, "label");
    if (w && textOf(w)) return textOf(w);
    const al = norm(el.getAttribute("aria-label"));
    if (al) return al;
    // a web component carries its label on itself: <spl-input label="First name">
    for (let e = up(el), n = 0; e && n < 6; e = up(e), n++) {
      if (!e.tagName.includes("-")) continue;
      const t = norm(e.getAttribute("label") || e.getAttribute("aria-label"));
      if (t) return t;
    }
    return "";
  };
  // the question next to a control or a group: outwards, the first block that holds no other
  // question, and in it the label-like text (or the plain text) before the control
  const around = (els, optionTexts) => {
    const first = els[0];
    for (let c = up(first), n = 0; c && n < 9 && c !== document.body; c = up(c), n++) {
      if (!els.every((e) => holds(c, e))) continue;
      const others = [...c.querySelectorAll(CONTROL)].filter((x) => !els.includes(x) && !els.some((e) => holds(e, x)) && visible(x) &&
        (x.type || "") !== "hidden");
      if (others.length) return "";
      const before = (x) => x.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING;
      const good = (t) => t && t.length < 600 && !optionTexts.has(t.toLowerCase()) && !BUTTONISH.test(t);
      const lab = [...c.querySelectorAll(LABELISH)].filter((x) => before(x) && !els.some((e) => holds(x, e)))
        .map(textOf).find(good);
      if (lab) return lab;
      const plain = norm([...c.childNodes].filter((x) => (x.nodeType === 3 || (x.nodeType === 1 && !els.some((e) => holds(x, e)) && !x.matches(DROP))) &&
        before(x)).map((x) => x.nodeType === 3 ? x.textContent : textOf(x)).join(" "));
      if (good(plain)) return plain;
    }
    return "";
  };
  const human = (el) => norm((el.getAttribute("placeholder") || el.name || el.id || "").replace(/[_\-.\[\]]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2"));
  const labelOf = (el) => {
    const t = own(el);
    if (t && !BUTTONISH.test(t)) return t;
    const a = around([el], new Set());
    // Oracle: "Drop Resume Here", "Or", [Upload Resume]: the button names it, not the "Or"
    if (el.type === "file" && (/^or$/i.test(a) || PAPER.test(t) && !PAPER.test(a))) return t || human(el);
    return a || t || human(el);
  };
  // a name typed under "E-Signature" signs the application
  const signs = (el, label) => {
    const SIGN = /\b(e-?|electronic(ally)? |digital(ly)? |your )?(signature|sign(ed)? (by|here))\b/i;
    if (SIGN.test(label)) return true;
    for (let e = up(el), n = 0; e && n < 10; e = up(e), n++) {
      if ([...e.querySelectorAll(CONTROL)].filter(visible).length > 3) return false;
      const h = [...e.querySelectorAll("h1, h2, h3, h4, legend")].filter(visible).map(textOf);
      if (h.length) return h.some((t) => t.length < 60 && SIGN.test(t));
    }
    return false;
  };
  const block = (el) => (arg.container && near(el, arg.container)) || near(el, "fieldset, .field, .form-group, [class*=form-field i], [class*=form-item i], [class*=question i], [class*=input-row i]") || up(el);
  const needed = (els, label) => {
    if (els.some((e) => e.required || e.getAttribute("aria-required") === "true")) return true;
    for (let e = up(els[0]), n = 0; e && n < 6; e = up(e), n++) {
      if (e.tagName.includes("-") && (e.hasAttribute("required") || e.getAttribute("aria-required") === "true")) return true;
      if (/^(radiogroup|group)$/.test(e.getAttribute("role") || "") && e.getAttribute("aria-required") === "true") return true;
    }
    if (/\(optional\)|^optional\b/i.test(label)) return false;
    if (/[*\u2731\uFF0A]/.test(label) || /\brequired\b/i.test(label)) return true;
    const b = block(els[0]);
    if (!b || [...b.querySelectorAll(CONTROL)].filter((x) => visible(x) && !els.includes(x)).length) return false;
    if (b.querySelector(".required, [class*=required i]:not([class*=not-required i]):not([class*=error i]), .asterisk, abbr[title*=required i]")) return true;
    return [...b.querySelectorAll("label, legend, span")].some((x) => /^[*\u2731]$/.test(norm(x.textContent)));
  };
  const cleanLabel = (t) => norm(t.replace(/\s*[*\u2731\uFF0A]\s*(required)?\s*$/i, " *").replace(/^\s*[*\u2731]\s*/, ""));

  // ---- keys: the same field gets the same key on a fresh page
  const used = new Map((arg.taken || []).map((k) => [k, 1]));
  const keyFor = (el, label, prefix = "") => {
    const stable = el.id && !/^(react-select|:r|radix-|headlessui|mui-|ember\d|input-?\d+$|oj-|ui-id|«|_r_)|[0-9a-f]{8}-[0-9a-f]{4}-|\d{6,}/i.test(el.id) &&
      !/[_-](?=[a-z]*[A-Z0-9])(?=[A-Z0-9]*[a-z])(?=\w*\d)[A-Za-z0-9]{12,}$/.test(el.id);             // ..._VUNrCinLtehQsQJ8
    const base = prefix + (stable ? `id:${el.id}` : el.name ? `name:${el.name}` : `label:${label.toLowerCase().slice(0, 80)}`);
    const n = (used.get(base) || 0) + 1;
    used.set(base, n);
    return n === 1 ? base : `${base}#${n}`;
  };

  const inPageFurniture = (el) => {
    if (near(el, "nav, [role=search], [role=navigation], [role=contentinfo], [id*=onetrust i], [class*=cookie i], [id*=cookie i]")) return true;
    // the page's own header and footer; a form's footer holds its Next button (Oracle)
    const f = near(el, "header, footer");
    return !!f && !near(up(f), "form, main, [role=main], dialog, [role=dialog], [role=form]");
  };
  const isSearch = (el) => el.type === "search" || el.getAttribute("role") === "searchbox" ||
    /^(q|query|search|keywords?)$/i.test(el.name || "") || /^search\b/i.test(el.placeholder || el.getAttribute("aria-label") || "");
  const EMPTY_CHOICE = /^(\W*|(please )?(select|choose|pick)\b.*|--.*|none selected|no selection)$/i;
  const picked = (el) => {                     // what a custom dropdown shows as chosen
    const v = norm(el.value || "");
    if (v) return v;
    const SV = "[class*=single-value i], [class*=singleValue], [class*=multi-value__label], [class*=selected-item i], [class*=selection-item i]";
    for (let c = up(el), n = 0; c && n < 5; c = up(c), n++) {
      const got = [...c.querySelectorAll(SV)].map((x) => norm(x.textContent)).filter((t) => t && !EMPTY_CHOICE.test(t));
      if (got.length) return norm(got.join("; "));
      if (c.querySelectorAll(CONTROL).length > 2) break;
    }
    if (el.tagName !== "INPUT") { const t = norm(el.textContent); return EMPTY_CHOICE.test(t) ? "" : t; }
    return "";
  };

  const fields = [];
  const grouped = new Set();
  let passwords = 0;
  const add = (f) => fields.push({ options: [], value: "", input_type: "", accept: "", max_length: null, ...f, label: cleanLabel(f.label) });
  const isOn = (e) => e.checked === true || e.getAttribute("aria-checked") === "true";
  const optionLabel = (e) => {
    // <div role=radio>Yes</div> names itself; an <input> is named by its label
    return (e.tagName !== "INPUT" && !e.getAttribute("aria-labelledby") && norm(e.textContent)) || own(e) || norm(e.value);
  };

  const controls = all.filter((e) => e.matches(CONTROL));
  for (const el of controls) {
    if (grouped.has(el) || near(el, CAPTCHA) || /captcha-response/.test(el.name || "")) continue;
    const tag = el.tagName;
    const role = el.getAttribute("role") || "";
    const type = tag === "INPUT" ? (el.type || "text") : "";
    if (["hidden", "submit", "button", "reset", "image"].includes(type)) continue;
    if (type === "password") { if (visible(el)) passwords++; continue; }
    if (type !== "file" && (isSearch(el) || inPageFurniture(el))) continue;
    if (/honey-?_?pot/i.test(`${el.name} ${el.id} ${el.className}`)) continue;                      // a trap for robots
    if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;

    const box = type === "checkbox" || role === "checkbox" || role === "switch";
    const radio = type === "radio" || role === "radio";
    if (box || radio) {
      if (tag !== "INPUT" && el.querySelector("input[type=radio], input[type=checkbox]")) continue;      // the input inside counts
      // its group: same name, else the smallest block that has several and nothing else
      let group = [el];
      if (type === "radio" && el.name) group = controls.filter((x) => x.type === "radio" && x.name === el.name && x.form === el.form && x.getRootNode() === el.getRootNode());
      if (group.length < 2) {
        const same = (x) => radio ? (x.type === "radio" || x.getAttribute("role") === "radio") : (x.type === "checkbox" || ["checkbox", "switch"].includes(x.getAttribute("role")));
        for (let c = up(el), n = 0; c && n < 8 && c !== document.body; c = up(c), n++) {
          const inside = controls.filter((x) => holds(c, x) && (x.type || "") !== "hidden");
          if (inside.some((x) => !same(x) && visible(x))) break;
          const mine = inside.filter(same);
          if (mine.length > 1 && (radio || c.matches("fieldset, [role=group], ul, ol") || (el.name && mine.every((x) => x.name === el.name)))) { group = mine; break; }
        }
      }
      if (group.length > 1) {
        group.forEach((x) => grouped.add(x));
        const options = group.map(optionLabel);
        const set = new Set(options.map((o) => o.toLowerCase()));
        const g = near(up(el), "[role=radiogroup], [role=group], fieldset");
        let label = "";
        if (g && group.every((x) => holds(g, x))) {
          const lg = g.querySelector("legend");
          label = (lg && textOf(lg)) || (g.getAttribute("aria-labelledby") || g.getAttribute("aria-label") ? own(g) : "");
        }
        label = label || around(group, set) || human(el);
        const key = keyFor(el.name ? { name: el.name } : {}, label, radio ? "radio:" : "checks:");
        group.forEach((x, i) => { x.setAttribute("data-aa-key", key); x.setAttribute("data-aa-opt", String(i)); });
        const on = group.map((x, i) => isOn(x) ? options[i] : null).filter((x) => x !== null);
        add({ key, label, kind: radio ? "radio" : "checkbox_group", options, required: needed(group, label), value: on.join("; "),
          visible: group.some((x) => visible(x) || visible(near(x, "label")) || (x.id && visible(x.getRootNode().querySelector(`label[for="${CSS.escape(x.id)}"]`)))) });
        continue;
      }
      const label = labelOf(el);
      const key = keyFor(el, label, "check:");
      el.setAttribute("data-aa-key", key);
      const lab = near(el, "label") || (el.id && el.getRootNode().querySelector(`label[for="${CSS.escape(el.id)}"]`));
      add({ key, label, kind: "checkbox", required: needed([el], label), value: isOn(el) ? "true" : "", visible: visible(el) || visible(lab) });
      continue;
    }

    const popup = /^(listbox|grid|menu|tree|dialog|true)$/.test(el.getAttribute("aria-haspopup") || "");
    let kind = tag === "TEXTAREA" ? "textarea" : tag === "SELECT" ? "select" : "text";
    if (type === "file") kind = "file";
    else if (tag !== "SELECT" && (role === "combobox" || (tag === "INPUT" && popup && type !== "date") || (tag === "BUTTON" && popup))) kind = "combobox";
    else if (el.getAttribute("contenteditable") === "true") kind = "textarea";
    if (kind === "combobox" && tag !== "INPUT") {
      if (el.querySelector("input:not([type=hidden])")) continue;                 // the input inside counts
      if (tag === "BUTTON" && !near(el, "form, [role=form], fieldset, [class*=question i], [class*=field i]")) continue;
    }
    let label = labelOf(el);
    if (/^honey ?pot\b/i.test(label)) continue;
    if (kind === "file") label = norm(label.replace(/\b(choose|select|browse|upload)( a)?( files?)?( or drag.*)?$/i, "")) || label;
    const key = keyFor(el, label);
    el.setAttribute("data-aa-key", key);
    const f = { key, label, kind, input_type: tag === "INPUT" ? type : tag === "BUTTON" || (kind === "combobox" && tag !== "INPUT") ? "button" : "",
      required: needed([el], label), visible: visible(el), max_length: el.maxLength > 0 ? el.maxLength : null,
      accept: el.getAttribute("accept") || "", autocomplete: el.getAttribute("autocomplete") || "" };
    if (kind === "text") f.signature = signs(el, label);
    if (kind === "select") {
      f.options = [...el.options].filter((o) => o.value !== "" && !EMPTY_CHOICE.test(norm(o.text))).map((o) => norm(o.text));
      const o = el.selectedOptions[0];
      f.value = o && o.value !== "" && !EMPTY_CHOICE.test(norm(o.text)) ? norm(o.text) : "";
      if (el.multiple) f.value = [...el.selectedOptions].map((x) => norm(x.text)).join("; ");
      if (!f.visible) f.visible = visible(up(el)) && !![...(up(el).children || [])].find((x) => x !== el && /select|chosen|dropdown/i.test(x.className || ""));
    } else if (kind === "combobox") {
      f.value = picked(el);
      if (el.readOnly) f.input_type = "button";
    } else if (kind === "file") {
      // the input itself is usually hidden behind a styled button; its section must not be
      const p = up(el), rendered = (e) => !!e && !e.closest("[hidden]") && (e.checkVisibility ? e.checkVisibility() : visible(e));
      f.visible = visible(el) || rendered(p) || (!!p && rendered(up(p)) && getComputedStyle(up(p)).display !== "none");
      const b = block(el);
      const shown = b && [...b.querySelectorAll("a, span, div, p, li")].map((x) => norm(x.textContent)).find((t) => t.length < 120 && /\.(pdf|docx?|rtf|txt)\b/i.test(t) && !/accepted|supported|format|max/i.test(t));
      f.value = el.files && el.files.length ? [...el.files].map((x) => x.name).join("; ") : shown || "";
    } else f.value = norm(tag === "INPUT" || tag === "TEXTAREA" ? el.value : el.innerText);
    add(f);
  }

  // ---- questions answered with buttons: <ul aria-label="..."><li><button>Yes</button>...
  const toggles = new Map();
  for (const b of all) {
    if (b.tagName !== "BUTTON" || !visible(b) || inPageFurniture(b)) continue;
    if (!b.hasAttribute("aria-pressed") && !/(^|[\s_-])(pill|chip|toggle|choice|option)/i.test(b.className || "")) continue;
    if (b.getAttribute("aria-haspopup") || near(b, "[role=radiogroup], [role=listbox]")) continue;
    let g = up(b);
    for (let n = 0; g && n < 3 && g.querySelectorAll("button").length < 2; n++) g = up(g);
    if (!g || g.querySelectorAll("button").length < 2 || g.querySelectorAll("button").length > 12) continue;
    if (!toggles.has(g)) toggles.set(g, []);
    toggles.get(g).push(b);
  }
  for (const [g, btns] of toggles) {
    if (btns.length < 2) continue;
    const options = btns.map((b) => norm(b.textContent) || norm(b.getAttribute("aria-label")));
    const set = new Set(options.map((o) => o.toLowerCase()));
    const label = own(g) || around(btns, set);
    if (!label) continue;
    const key = keyFor(g, label, "buttons:");
    btns.forEach((b, i) => { b.setAttribute("data-aa-key", key); b.setAttribute("data-aa-opt", String(i)); });
    const on = btns.findIndex((b) => b.getAttribute("aria-pressed") === "true" || /(^|[\s_-])(selected|active|checked)(\s|$)/i.test(b.className || ""));
    add({ key, label, kind: "buttons", options, required: needed(btns, label), value: on >= 0 ? options[on] : "", visible: true });
  }

  // ---- what the page marked as wrong, by field
  const errors = {};
  const ERR = "[role=alert], [class*=error i], [id*=error i], [class*=invalid-feedback i], [class*=validation i]" + (arg.error ? `, ${arg.error}` : "");
  const pageErrors = [];
  const taken = new Set();
  for (const f of fields) {
    const els = all.filter((e) => e.getAttribute("data-aa-key") === f.key);
    if (!els.length) continue;
    const b = block(els[0]);
    const alone = b && !controls.some((x) => holds(b, x) && !els.includes(x) && visible(x) && !els.some((e) => holds(e, x)));
    const msgs = alone ? [...b.querySelectorAll(ERR)].filter((x) => visible(x) && !els.includes(x) && textOf2(x)) : [];
    msgs.forEach((m) => taken.add(m));
    const bad = els.some((e) => e.getAttribute("aria-invalid") === "true");
    if (msgs.length || bad) errors[f.key] = (msgs.length ? textOf2(msgs[0]) : "the site marked this field as wrong").slice(0, 200);
  }
  function textOf2(x) { return norm(x.innerText || x.textContent); }
  for (const x of all) if (x.matches(ERR) && visible(x) && !taken.has(x) && !inPageFurniture(x)) {
    const t = textOf2(x);
    if (t && t.length < 300 && !x.matches("label, input, select, textarea") && !x.querySelector(CONTROL) && !pageErrors.includes(t)) pageErrors.push(t);
  }

  // a notice over the page with nothing to fill in or agree to: "Before you apply ... [OK]"
  const inNotice = (el) => {
    const d = near(el, "dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true]");
    return !!d && visible(d) && !all.some((x) => x.matches(CONTROL) && holds(d, x) && visible(x));
  };
  const aboutCookies = (el) => {
    for (let e = up(el), n = 0; e && n < 6 && e !== document.body; e = up(e), n++) {
      const t = e.innerText || "";
      if (t.length > 2500) return false;
      if (/\bcookies?\b/i.test(t)) return true;
    }
    return false;
  };

  // ---- buttons, in page order
  const buttons = [];
  const numbered = new Set();
  for (const el of all) {
    if (!el.matches("button, [role=button], a[href], a[class*=btn i], a[class*=button i], input[type=submit], input[type=button]")) continue;
    if (el.hasAttribute("data-aa-key") || !visible(el)) continue;
    const text = norm(el.innerText || el.value || (el.shadowRoot ? textOf(el) : "")) || norm(el.getAttribute("aria-label") || el.title);
    if (!text || text.length > 60) continue;
    const link = el.tagName === "A" && !/btn|button/i.test(el.className || "") && el.getAttribute("role") !== "button";
    // a button keeps its number for as long as the page lives, and no number is used twice:
    // a click decided on one reading can never land on another button after the next one
    let n = el.getAttribute("data-aa-btn");
    if (!n || numbered.has(n)) { n = String(window.__aaButtons = (window.__aaButtons || 0) + 1); el.setAttribute("data-aa-btn", n); }
    numbered.add(n);
    const box = near(el, "form, [role=form], dialog, [role=dialog]");
    const cookies = /^(reject|decline|refuse|deny|only|accept|allow|use|strictly|necessary|essential|required)\b/i.test(text) && aboutCookies(el);
    buttons.push({ n, text, link, furniture: cookies || inPageFurniture(el), notice: !cookies && inNotice(el),
      form: !!box && all.some((x) => x.matches(CONTROL) && holds(box, x) && visible(x)), href: el.tagName === "A" ? el.getAttribute("href") || "" : "",
      off: !!el.disabled || el.getAttribute("aria-disabled") === "true" });
  }
  const heads = all.filter((e) => e.matches("h1, h2, h3, [role=heading], [role=status], [role=alert], [class*=confirmation i], [class*=success i]") && visible(e))
    .map(textOf2).filter((t) => t && t.length < 400).slice(0, 12);
  const step = all.find((e) => e.matches("[aria-current=step], [aria-current=true], [class*=step i][class*=active i], [class*=step i][class*=current i]") && visible(e));
  return { fields, errors, page_errors: pageErrors.slice(0, 6), buttons, heads, step: step ? textOf2(step).slice(0, 80) : "", passwords,
    text: (document.body ? document.body.innerText : "").length };
}
