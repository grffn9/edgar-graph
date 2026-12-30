"use strict";

// EDGAR Graph: a static site that reads the JSON written by `edgar-graph export`.
// Filing text comes from filers, so it is only ever inserted as text, never as HTML.
(() => {
  const app = document.getElementById("app");
  const input = document.getElementById("q");
  const results = document.getElementById("results");
  const SVG_NS = "http://www.w3.org/2000/svg";
  const KIND = { company: "Company", person: "Person", organization: "Fund or organization" };
  const cache = new Map();
  let codes = {};
  let index = null;
  let shown = [];
  let active = -1;

  const fmtCount = new Intl.NumberFormat("en-US");
  const fmtShares = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  const fmtPrice = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 4,
  });
  const fmtMoney = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    notation: "compact",
    maximumFractionDigits: 1,
  });

  // ---------- helpers ----------

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value == null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child == null || child === false || child === "") continue;
      node.append(child instanceof Node ? child : String(child));
    }
    return node;
  }

  function svgEl(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
    if (text != null) node.textContent = text;
    return node;
  }

  function getJSON(path) {
    if (!cache.has(path)) {
      const request = fetch(path).then((response) => {
        if (!response.ok) throw new Error(`${response.status} ${path}`);
        return response.json();
      });
      request.catch(() => cache.delete(path));
      cache.set(path, request);
    }
    return cache.get(path);
  }

  const plural = (n, one, many = `${one}s`) => `${fmtCount.format(n)} ${n === 1 ? one : many}`;
  const shares = (v) => (v == null ? "" : fmtShares.format(v));
  const price = (v) => (v ? fmtPrice.format(v) : "");
  const money = (v) => (v ? fmtMoney.format(v) : "");
  const cut = (text, n) => (text.length > n ? `${text.slice(0, n - 1)}…` : text);
  const href = (cik) => `#/e/${cik}`;
  const joined = (nodes, sep = ", ") => nodes.flatMap((node, i) => (i ? [sep, node] : [node]));
  const listWords = (words) =>
    words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`;
  const external = (url, text, title) =>
    el("a", { href: url, target: "_blank", rel: "noopener", title }, text);

  function entityLink([cik, display, , ticker]) {
    return el("a", { href: href(cik) }, display, ticker ? el("span", { class: "tick" }, ticker) : null);
  }

  function section(title, blurb, ...body) {
    return el(
      "section",
      { class: "block" },
      el("h2", {}, title),
      blurb ? el("p", { class: "muted" }, blurb) : null,
      body,
    );
  }

  function setView(...nodes) {
    app.replaceChildren(...nodes.filter(Boolean));
    app.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }

  // Points the page head at the entity's RSS feed, so browsers and readers can find it.
  function setFeedLink(path, title) {
    document.head.querySelector('link[rel="alternate"][type="application/rss+xml"]')?.remove();
    if (path) document.head.append(el("link", { rel: "alternate", type: "application/rss+xml", title, href: path }));
  }

  // ---------- transactions ----------

  function codeCell(t) {
    const info = codes[t.code];
    return el(
      "span",
      { class: `code code-${info ? info.category : "other"}`, title: info ? info.description : null },
      el("b", {}, t.code || "?"),
      " ",
      info ? info.label : "Not reported",
      t.deriv && t.security ? el("span", { class: "security" }, t.security) : null,
    );
  }

  function ownersCell(owners) {
    if (!owners.length) return "";
    const more = owners.length - 1;
    return el(
      "span",
      {},
      entityLink(owners[0]),
      more ? el("span", { class: "muted small" }, ` +${more} joint filer${more > 1 ? "s" : ""}`) : null,
    );
  }

  function notes(t) {
    const tags = [];
    const tag = (text, title) => tags.push(el("span", { class: "tag", title }, text));
    if (t.plan === 1) {
      tag("10b5-1 plan", "The filer ticked the box saying this was made under a pre-arranged Rule 10b5-1 trading plan.");
    }
    if (t.form.endsWith("/A")) tag("amended", "From an amended filing that corrects an earlier one.");
    if (t.deriv) tag("derivative", `A derivative security: ${t.security || "an option, warrant or similar"}.`);
    if (t.own === "I") tag("indirect", "Held indirectly, for example through a trust, family member or fund.");
    if (t.odd) {
      tag(
        "unusual price",
        "This price is far from what other insiders of this company reported, so it may be a typing error in the filing. Check the source filing.",
      );
    }
    return tags;
  }

  function signedShares(t) {
    if (t.shares == null) return "";
    const sign = t.ad === "D" ? "−" : t.ad === "A" ? "+" : "";
    return el("span", { class: t.ad === "D" ? "neg" : "pos" }, `${sign}${shares(t.shares)}`);
  }

  const TRADE_COLUMNS = {
    date: ["Date", (t) => t.date || "—"],
    owner: ["Insider", (t) => ownersCell(t.owners)],
    issuer: ["Company", (t) => entityLink(t.issuer)],
    code: ["Transaction", codeCell],
    shares: ["Shares", signedShares, "num"],
    price: ["Price", (t) => price(t.price), "num"],
    value: ["Value", (t) => money(t.value), "num"],
    after: ["Owned after", (t) => shares(t.after), "num"],
    notes: ["Notes", notes],
    source: ["Source", (t) => external(t.url, `Form ${t.form}`, `SEC filing ${t.acc}`), "src"],
  };

  // A company event (Form 8-K item) as a row of the same table. The wording states what was filed
  // and when, and nothing about the transactions around it.
  function eventRow(event, items, width) {
    const what = event.items.map((item) =>
      el("div", { title: items[item]?.title }, `${items[item]?.label || "Reported item"} (item ${item})`),
    );
    return el(
      "tr",
      { class: "event" },
      el("td", {}, event.date),
      el("td", { colspan: width - 3 }, what, el("span", { class: "muted small" }, `Company event, filed ${event.filed}`)),
      el("td", {}, event.form.endsWith("/A") ? el("span", { class: "tag", title: "An amendment to an earlier 8-K." }, "amended") : null),
      el("td", { class: "src" }, external(event.url, `Form ${event.form}`, `SEC filing ${event.acc}`)),
    );
  }

  // Rows are transactions, plus company events when `items` says what their item numbers mean.
  function tradeTable(trades, columns, items) {
    const cols = columns.map((key) => TRADE_COLUMNS[key]);
    return el(
      "div",
      { class: "table-wrap" },
      el(
        "table",
        {},
        el("thead", {}, el("tr", {}, cols.map(([title, , cls]) => el("th", { scope: "col", class: cls }, title)))),
        el(
          "tbody",
          {},
          trades.map((t) =>
            items && t.items
              ? eventRow(t, items, cols.length)
              : el("tr", {}, cols.map(([, render, cls]) => el("td", { class: cls }, render(t)))),
          ),
        ),
      ),
    );
  }

  // ---------- home ----------

  function feedTable(trades, cols) {
    if (trades.length) return tradeTable(trades, cols);
    return el("p", { class: "muted" }, "No trades in the loaded filings passed the price check.");
  }

  function directorsList(rows) {
    if (!rows.length) {
      return el("p", { class: "muted" }, "No one in the loaded filings reported as a director at more than one company.");
    }
    return el(
      "ol",
      { class: "directors" },
      rows.map(({ person, companies }) =>
        el(
          "li",
          {},
          entityLink(person),
          el("span", { class: "muted" }, ` — ${companies.length} boards: `),
          joined(companies.map(entityLink)),
        ),
      ),
    );
  }

  async function renderHome() {
    const [meta, feed] = await Promise.all([getJSON("data/meta.json"), getJSON("data/feed.json")]);
    document.title = "EDGAR Graph";
    const stat = (n, label) => el("li", {}, el("strong", {}, fmtCount.format(n)), ` ${label}`);
    const cols = ["date", "owner", "issuer", "shares", "price", "value", "notes", "source"];
    setView(
      el(
        "section",
        { class: "hero" },
        el("h1", {}, "Who runs public companies, and what they do with their own stock"),
        el(
          "p",
          { class: "lede" },
          "Every director, officer and 10% owner of a US public company must report their trades in its stock " +
            `to the SEC. This site links ${fmtCount.format(meta.filings)} of those filings (Forms 3, 4 and 5, ` +
            `filed ${meta.first_filed} to ${meta.last_filed}) into one map of companies and the people and ` +
            "funds behind them. Every row links to the original filing on sec.gov.",
        ),
        el(
          "ul",
          { class: "stats" },
          stat(meta.companies, "companies"),
          stat(meta.people, "people"),
          stat(meta.organizations, "funds and other organizations"),
          stat(meta.transactions, "transactions"),
        ),
      ),
      section(
        "Largest purchases",
        "Insiders buying their own company's stock on the market or in a private deal (code P), by dollar value. " +
          "Only trades whose price matches what other insiders of the company reported are listed (see About).",
        feedTable(feed.purchases, cols),
      ),
      section(
        "Largest sales",
        "Insider sales by dollar value (code S), checked the same way. Sales made under a pre-arranged 10b5-1 plan are marked.",
        feedTable(feed.sales, cols),
      ),
      section(
        "Directors on the most boards",
        "People who reported as a director at more than one company. Shared insiders are what tie companies together " +
          "in the graph. Fund families often share one board across many funds, so their directors lead this list.",
        directorsList(feed.directors),
      ),
    );
  }

  // ---------- entity ----------

  function summary(e, insiders, insiderOf) {
    const parts = [];
    if (insiders.length) {
      const roles = [
        ["Director", "director"],
        ["Officer", "officer"],
        ["10% owner", "10% owner"],
        ["Other insider", "other insider"],
      ]
        .map(([role, word]) => [insiders.filter((l) => l.roles.includes(role)).length, word])
        .filter(([count]) => count);
      const overlap = roles.reduce((sum, [count]) => sum + count, 0) > insiders.length;
      parts.push(
        `${plural(insiders.length, "insider")} reported on this company in the loaded filings ` +
          `(${roles.map(([count, word]) => plural(count, word)).join(", ")}` +
          `${overlap ? "; some hold more than one role" : ""}).`,
      );
    }
    if (insiderOf.length) {
      const roles = [...new Set(insiderOf.flatMap((l) => l.roles))].map((r) => r.toLowerCase());
      parts.push(`Reported as ${listWords(roles) || "an insider"} at ${plural(insiderOf.length, "company", "companies")}.`);
    }
    parts.push(`${plural(e.tx_total, "transaction")} reported.`);
    return parts.join(" ");
  }

  function linkTable(links) {
    const head = [["Name"], ["Role"], ["Title"], ["First filed"], ["Latest filed"], ["Filings", "num"]];
    return el(
      "div",
      { class: "table-wrap" },
      el(
        "table",
        {},
        el("thead", {}, el("tr", {}, head.map(([title, cls]) => el("th", { scope: "col", class: cls }, title)))),
        el(
          "tbody",
          {},
          links.map((l) =>
            el(
              "tr",
              {},
              el("td", {}, entityLink(l.ent)),
              el("td", {}, l.roles.join(", ") || "—"),
              el("td", {}, l.title || ""),
              el("td", {}, l.first),
              el("td", {}, l.last),
              el("td", { class: "num" }, fmtCount.format(l.filings)),
            ),
          ),
        ),
      ),
    );
  }

  function transactionSection(e, cols, items) {
    const count = (list, total, word) =>
      total > list.length ? `The latest ${fmtCount.format(list.length)} of ${plural(total, word)}. ` : "";
    if (!e.events) {
      return section(
        "Transactions",
        count(e.tx, e.tx_total, "transaction"),
        e.tx.length
          ? tradeTable(e.tx, cols)
          : el("p", { class: "muted" }, "No transactions in the loaded filings. A Form 3 lists holdings only."),
      );
    }
    // Newest first. The sort keeps the exported order within a day, so transactions stay as they were.
    const rows = [...e.tx, ...e.events].sort((a, b) => (b.date || "").localeCompare(a.date || ""));
    return section(
      "Transactions and company events",
      "Insider transactions by trade date, and events the company reported on Form 8-K by event date. They are " +
        "listed together by date only: being close in time doesn't mean that one led to the other. Events can go " +
        "back further than the insider filings loaded here. " +
        count(e.tx, e.tx_total, "transaction") +
        count(e.events, e.events_total, "event filing"),
      tradeTable(rows, cols, items),
    );
  }

  async function renderEntity(cik) {
    const e = await getJSON(`data/e/${cik}.json`);
    const eventItems = e.events ? (await getJSON("data/meta.json")).events.items : null;
    document.title = `${e.display} · EDGAR Graph`;
    setFeedLink(e.feed, `${e.display}: insider filings`);
    const insiders = e.links.filter((l) => l.dir === "insider");
    const insiderOf = e.links.filter((l) => l.dir === "insider_of");
    const cols = [
      "date",
      ...(insiderOf.length ? ["issuer"] : []),
      ...(insiders.length ? ["owner"] : []),
      "code",
      "shares",
      "price",
      "value",
      "after",
      "notes",
      "source",
    ];
    setView(
      el(
        "header",
        { class: "entity-head" },
        el("p", { class: `kind kind-${e.kind}` }, KIND[e.kind] || e.kind),
        el("h1", {}, e.display, e.ticker ? el("span", { class: "tick big" }, e.ticker) : null),
        e.name !== e.display ? el("p", { class: "muted" }, `Name as filed: ${e.name}`) : null,
        el("p", { class: "summary" }, summary(e, insiders, insiderOf)),
        el(
          "p",
          { class: "muted small" },
          `SEC CIK ${e.cik} · `,
          external(e.edgar, "All of its filings on sec.gov"),
          e.feed ? [" · ", el("a", { href: e.feed }, "RSS feed of new insider filings")] : null,
        ),
      ),
      companyDetails(e.profile),
      annualFigures(e.financials),
      outsideFacts(e.outside),
      connections(e),
      insiders.length
        ? section(
            "Insiders",
            "Directors, officers, 10% owners and other insiders who filed Forms 3, 4 or 5 about this company.",
            linkTable(insiders),
          )
        : null,
      insiderOf.length
        ? section(
            "Insider of",
            "Companies this filer reported on as a director, officer, 10% owner or other insider.",
            linkTable(insiderOf),
          )
        : null,
      offeringSection(e),
      transactionSection(e, cols, eventItems),
    );
  }

  // ---------- facts in a two-column table ----------

  function factRow(label, ...value) {
    return el("tr", {}, el("th", { scope: "row" }, label), el("td", {}, value));
  }

  function factTable(...rows) {
    return el("div", { class: "table-wrap facts" }, el("table", {}, el("tbody", {}, rows)));
  }

  // ---------- company details (from the SEC's submissions file) ----------

  function companyDetails(profile) {
    if (!profile) return null;
    const { sic, industry, listings, former } = profile;
    const listed = listings.map(([ticker, exchange]) => (exchange ? `${ticker} (${exchange})` : ticker));
    const rows = [
      industry || sic ? factRow("Industry", industry || "Not described", sic ? ` (SIC code ${sic})` : null) : null,
      listed.length ? factRow("Listed as", listed.join(", ")) : null,
      former.length
        ? factRow(
            former.length > 1 ? "Former names" : "Former name",
            former.map(([name, first, last]) =>
              el("div", {}, name, el("span", { class: "muted small" }, ` ${first || "?"} to ${last || "?"}`)),
            ),
          )
        : null,
    ].filter(Boolean);
    if (!rows.length) return null;
    return section(
      "Company details",
      "From the SEC's own record of the company, not from insider filings. Dates are the ones the SEC gives for each name.",
      factTable(rows),
    );
  }

  // ---------- annual figures (from the SEC's company facts file) ----------

  function annualFigures(rows) {
    if (!rows) return null;
    const amount = (value, unit) => `${fmtShares.format(value)} ${unit}`;
    const source = (f) => external(f.url, `Form ${f.form}`, `SEC filing ${f.acc}`);
    const head = [["Figure"], ["Period"], ["Amount", "num"], ["Source"], ["Notes"]];
    return section(
      "Annual figures",
      "From the company's annual reports, as filed. Each number comes from the latest report that gives it. " +
        "Companies label these figures differently, so the label each one used is shown under its name.",
      el(
        "div",
        { class: "table-wrap" },
        el(
          "table",
          {},
          el("thead", {}, el("tr", {}, head.map(([title, cls]) => el("th", { scope: "col", class: cls }, title)))),
          el(
            "tbody",
            {},
            rows.map((f) =>
              el(
                "tr",
                {},
                el("td", {}, f.label, el("div", { class: "muted small" }, f.tag)),
                el("td", {}, f.start ? `${f.start} to ${f.end}` : f.end),
                el("td", { class: "num" }, amount(f.value, f.unit)),
                el("td", {}, `${f.filed} · `, source(f)),
                el(
                  "td",
                  {},
                  f.earlier
                    ? [`An earlier filing gave ${amount(f.earlier.value, f.unit)} (${f.earlier.filed} · `, source(f.earlier), ")"]
                    : "",
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  // ---------- Wikidata and GLEIF ----------

  function outsideFacts(facts) {
    if (!facts) return null;
    const { item, lei, parents } = facts;
    const link = ([id, url]) => external(url, id);
    const from = (source) => el("span", { class: "muted small" }, ` from ${source}`);
    return section(
      "From outside the SEC",
      "Matched by SEC CIK only, never by name. These facts are not part of any SEC filing and may be out of date.",
      factTable(
        factRow("Wikidata item", link(item)),
        lei ? factRow("Legal entity ID (LEI)", link(lei), from("Wikidata")) : null,
        parents.map((p) =>
          factRow(
            p.relation === "direct" ? "Direct parent" : "Ultimate parent",
            p.ent ? [entityLink(p.ent), ", LEI "] : "LEI ",
            link(p.lei),
            from("GLEIF"),
          ),
        ),
      ),
    );
  }

  // ---------- private offerings (Form D) ----------

  function offeringSection(e) {
    if (!e.offerings) return null;
    const total = e.offerings_total;
    const source = (n) => external(n.url, `Form ${n.form}`, `SEC filing ${n.acc}`);
    const person = ([name, roles, note]) =>
      el("li", {}, name, el("span", { class: "muted" }, ` — ${[...roles, note].filter(Boolean).join(", ") || "role not given"}`));
    const card = (o) => {
      const goal = o.indefinite ? "Indefinite" : o.amount == null ? "Not given" : fmtMoney.format(o.amount);
      const people = el("ul", { class: "people" }, o.people.map(person));
      return factTable(
        factRow("Latest notice", `${o.filed} · `, source(o)),
        factRow("Amount offered", goal),
        factRow("Sold so far", o.sold == null ? "Not given" : fmtMoney.format(o.sold)),
        factRow("First sale", o.first_sale || (o.yet ? "Yet to occur" : "Not given")),
        o.investors != null ? factRow("Investors so far", fmtCount.format(o.investors)) : null,
        o.minimum ? factRow("Minimum investment", fmtMoney.format(o.minimum)) : null,
        o.industry ? factRow("Industry or fund type", o.industry) : null,
        o.securities.length ? factRow("Securities", o.securities.join(", ")) : null,
        o.exemptions.length ? factRow("Exemption claimed", o.exemptions.join(", ")) : null,
        o.with.length ? factRow("Issued with", joined(o.with.map(entityLink))) : null,
        o.people.length
          ? factRow(
              "Related persons",
              o.people.length > 8
                ? el("details", {}, el("summary", {}, plural(o.people.length, "name")), people)
                : people,
            )
          : null,
        o.earlier.length
          ? factRow("Earlier notices", joined(o.earlier.map((n) => el("span", {}, `${n.filed} · `, source(n)))))
          : null,
      );
    };
    return section(
      "Private offerings",
      "Fundraises reported on Form D, from the latest loaded notice of each. Related persons are the executives, " +
        "directors and promoters the notice names. The SEC's data gives no ID for them, so they are shown as text " +
        "and are not matched to anyone else on this site." +
        (total > e.offerings.length
          ? ` Showing the latest ${fmtCount.format(e.offerings.length)} of ${fmtCount.format(total)}.`
          : ""),
      e.offerings.map(card),
    );
  }

  // ---------- connections map ----------

  function spread(list, gap) {
    // Nudge angles apart until neighbours are at least `gap` radians apart.
    if (list.length < 2) return;
    list.sort((p, q) => p.a - q.a);
    for (let pass = 0; pass < 60; pass += 1) {
      let moved = false;
      for (let i = 0; i < list.length; i += 1) {
        const p = list[i];
        const q = list[(i + 1) % list.length];
        const diff = i === list.length - 1 ? q.a + 2 * Math.PI - p.a : q.a - p.a;
        if (diff < gap - 1e-6) {
          const push = (gap - diff) / 2;
          p.a -= push;
          q.a += push;
          moved = true;
        }
      }
      if (!moved) break;
    }
  }

  function shape(n) {
    const size = n.ring === 0 ? 12 : n.ring === 1 ? 8 : 6;
    if (n.kind === "person") return svgEl("circle", { cx: n.x, cy: n.y, r: size, class: "shape" });
    if (n.kind === "company") {
      return svgEl("rect", { x: n.x - size, y: n.y - size, width: 2 * size, height: 2 * size, rx: 3, class: "shape" });
    }
    const d = size * 1.3;
    const points = `${n.x},${n.y - d} ${n.x + d},${n.y} ${n.x},${n.y + d} ${n.x - d},${n.y}`;
    return svgEl("polygon", { points, class: "shape" });
  }

  function nodeLabel(n, visible) {
    const cls = visible ? "lbl" : "lbl hover-only";
    if (n.ring === 0) {
      return svgEl("text", { x: n.x, y: n.y + 32, "text-anchor": "middle", class: `${cls} lbl-center` }, cut(n.label, 40));
    }
    const cos = Math.cos(n.a);
    const sin = Math.sin(n.a);
    const gap = n.ring === 1 ? 13 : 11;
    const anchor = Math.abs(cos) < 0.05 ? "middle" : cos > 0 ? "start" : "end";
    const dy = Math.abs(cos) > 0.3 ? 4 : sin > 0 ? 16 : -10;
    const text = cut(n.label, n.ring === 1 ? 16 : 22);
    return svgEl("text", { x: n.x + cos * gap, y: n.y + sin * gap + dy, "text-anchor": anchor, class: cls }, text);
  }

  function connections(e) {
    const { nodes, edges, left_out: leftOut } = e.graph;
    if (nodes.length < 2) return null;
    const W = 840;
    const H = 620;
    const byId = new Map(nodes.map((n) => [n.id, { ...n }]));
    const place = (n, r) => {
      n.x = W / 2 + r * Math.cos(n.a);
      n.y = H / 2 + r * Math.sin(n.a);
    };
    const center = byId.get(e.cik);
    Object.assign(center, { x: W / 2, y: H / 2, a: 0 });
    const ring1 = [...byId.values()].filter((n) => n.ring === 1);
    const ring2 = [...byId.values()].filter((n) => n.ring === 2);
    ring1.forEach((n, i) => {
      n.a = -Math.PI / 2 + (2 * Math.PI * i) / ring1.length;
      place(n, 125);
    });
    const parentAngles = new Map();
    for (const [a, b] of edges) {
      const p = byId.get(a);
      const q = byId.get(b);
      if (p && q && p.ring === 1 && q.ring === 2) parentAngles.set(q.id, [...(parentAngles.get(q.id) || []), p.a]);
    }
    for (const n of ring2) {
      const angles = parentAngles.get(n.id) || [0];
      n.a = Math.atan2(
        angles.reduce((s, a) => s + Math.sin(a), 0),
        angles.reduce((s, a) => s + Math.cos(a), 0),
      );
    }
    spread(ring2, Math.min((2 * Math.PI) / Math.max(ring2.length, 1), 0.3));
    ring2.forEach((n) => place(n, 255));

    // Fit the view to the drawn nodes, leaving room for side labels.
    const xs = [...byId.values()].map((n) => n.x);
    const ys = [...byId.values()].map((n) => n.y);
    let left = Math.min(...xs) - 150;
    let right = Math.max(...xs) + 150;
    const top = Math.min(...ys) - 40;
    const bottom = Math.max(...ys) + 50;
    if (right - left < 560) {
      const grow = (560 - (right - left)) / 2;
      left -= grow;
      right += grow;
    }
    const svg = svgEl("svg", {
      viewBox: `${left} ${top} ${right - left} ${bottom - top}`,
      class: "map",
      role: "img",
      "aria-label": `Connections of ${e.display}`,
    });
    const lines = svgEl("g", { class: "edges" });
    for (const [a, b] of edges) {
      const p = byId.get(a);
      const q = byId.get(b);
      if (!p || !q) continue;
      const cls = p.ring === 0 || q.ring === 0 ? "edge e1" : "edge e2";
      lines.append(svgEl("line", { x1: p.x, y1: p.y, x2: q.x, y2: q.y, class: cls }));
    }
    svg.append(lines);
    const showRing = { 0: true, 1: ring1.length <= 12, 2: ring2.length <= 14 };
    for (const n of [...ring2, ...ring1, center]) {
      const group =
        n.ring === 0
          ? svgEl("g", { class: `node center k-${n.kind}` })
          : svgEl("a", { href: href(n.id), class: `node k-${n.kind}` });
      group.append(svgEl("title", {}, `${n.label} (${KIND[n.kind] || n.kind})`), shape(n), nodeLabel(n, showRing[n.ring]));
      svg.append(group);
    }
    const legend = el(
      "figcaption",
      { class: "legend" },
      el("span", { class: "sw sw-person" }, "●"),
      " Person   ",
      el("span", { class: "sw sw-company" }, "■"),
      " Company   ",
      el("span", { class: "sw sw-organization" }, "◆"),
      " Fund or organization",
      leftOut ? ` · ${plural(leftOut, "more connection")} not drawn` : null,
      showRing[1] && showRing[2] ? null : " · Hover a shape for its name",
    );
    return section(
      "Connections",
      "Each line is an insider relationship reported in the loaded filings. Click a shape to go to that company or person.",
      el("figure", { class: "map-wrap" }, svg, legend),
    );
  }

  // ---------- downloads ----------

  // Null when `edgar-graph downloads` hasn't been run for this site.
  async function downloadsSection() {
    const d = await getJSON("downloads/index.json").catch(() => null);
    if (!d) return null;
    const size = (bytes) => (bytes < 1e6 ? `${Math.ceil(bytes / 1e3)} KB` : `${(bytes / 1e6).toFixed(1)} MB`);
    const file = ({ name, bytes }, text) =>
      el("a", { href: `downloads/${encodeURIComponent(name)}`, download: true }, `${text} (${size(bytes)})`);
    const period = (p) => `${p.quarters.join(", ")}, filed ${p.first_filed} to ${p.last_filed}`;
    return el(
      "section",
      { id: "downloads" },
      el("h2", {}, "Download the data"),
      el(
        "p",
        {},
        `Built ${d.generated.slice(0, 10)}. Insider filings: ${period(d)}. ` +
          `${d.form_d ? `Form D notices: ${period(d.form_d)}. ` : ""}${d.license}`,
      ),
      el(
        "ul",
        {},
        el("li", {}, file(d.database, "SQLite, all tables")),
        el("li", {}, file(d.readme, "README, every column described")),
      ),
      d.tables.map((t) =>
        el(
          "details",
          {},
          el("summary", {}, el("b", {}, t.name), ` · ${plural(t.rows, "row")} · `, file(t.csv, "CSV")),
          el("p", {}, t.about),
          el("ul", {}, Object.entries(t.columns).map(([name, text]) => el("li", {}, el("b", {}, name), `: ${text}`))),
        ),
      ),
      el("p", {}, "Known limits of these files:"),
      el("ul", {}, d.limits.map((limit) => el("li", {}, limit))),
    );
  }

  // ---------- about ----------

  async function renderAbout() {
    const meta = await getJSON("data/meta.json");
    const downloads = await downloadsSection();
    document.title = "About · EDGAR Graph";
    const li = (...parts) => el("li", {}, ...parts);
    setView(
      el(
        "article",
        { class: "about" },
        el("h1", {}, "About this site"),
        el(
          "p",
          {},
          "Directors, officers and anyone owning more than 10% of a US public company are its insiders. They must " +
            "tell the SEC when they buy, sell, receive or give away the company's stock, on Forms 3, 4 and 5, which " +
            "the SEC publishes on EDGAR. This site links those filings into one graph: companies, the people and funds " +
            "who report as their insiders, and what each of them reported." +
            (meta.formd?.quarters ? " It adds the private fundraises that companies and funds report on Form D." : ""),
        ),
        el("h2", {}, "Where the data comes from"),
        el(
          "p",
          {},
          "The SEC's ",
          external(
            "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets",
            "insider transactions data sets",
          ),
          `, which hold every Form 3, 4 and 5 as filed. Loaded here: ${meta.quarters.join(", ")} (filed ` +
            `${meta.first_filed} to ${meta.last_filed}). Each transaction links to its filing on sec.gov.`,
        ),
        meta.formd?.quarters
          ? el(
              "p",
              {},
              "Private offerings come from the SEC's ",
              external("https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets", "Form D data sets"),
              `. Loaded here: ${meta.formd.quarters.join(", ")} (${plural(meta.formd.notices, "notice")}). An amended ` +
                "notice is shown in place of the ones it amends, which stay linked under it.",
            )
          : null,
        el(
          "p",
          {},
          "A company's industry, listed tickers and former names, where shown, come from the SEC's nightly bulk file of ",
          external("https://www.sec.gov/search-filings/edgar-application-programming-interfaces", "company submissions"),
          ". The industry is the Standard Industrial Classification (SIC) code the SEC lists for the company.",
        ),
        meta.events?.items
          ? [
              el(
                "p",
                {},
                `Company events come from the same bulk file (${plural(meta.events.filings, "filing")}, filed ` +
                  `${meta.events.first_filed} to ${meta.events.last_filed}). A company reports certain events on ` +
                  "Form 8-K under numbered items. Only the item numbers are read, not the text, so an event here " +
                  "doesn't say who or what was involved. These items are shown:",
              ),
              el(
                "ul",
                {},
                Object.entries(meta.events.items)
                  .sort(([a], [b]) => a.localeCompare(b))
                  .map(([item, { label, title }]) => li(el("b", {}, item), ` ${label}. The form's title: “${title}”.`)),
              ),
            ]
          : null,
        el(
          "p",
          {},
          "Annual revenue, net income and shares outstanding, where shown, come from the SEC's nightly bulk file of " +
            "the XBRL data in annual reports. Quarterly reports are not used. Share counts are for the date shown and " +
            "are not adjusted for later stock splits. Two companies' revenue may not be measured the same way, and " +
            "a figure is left out when a company reports no total for it.",
        ),
        meta.outside?.wikidata
          ? el(
              "p",
              {},
              "Some facts come from outside the SEC and are labeled so. Wikidata item IDs and legal entity IDs (LEIs) come from ",
              external("https://www.wikidata.org/", "Wikidata"),
              `, loaded ${meta.outside.wikidata}, for entries that give the same SEC CIK. An LEI is shown only when Wikidata ` +
                "cites a source for it. For people, only the item ID is shown.",
              meta.outside.gleif
                ? [
                    " Parent companies come from the relationship records of the Global Legal Entity Identifier Foundation (",
                    external("https://www.gleif.org/", "GLEIF"),
                    `), loaded ${meta.outside.gleif}. A parent is one that includes the company in its consolidated accounts.`,
                  ]
                : null,
              " The data is published under ",
              external("https://creativecommons.org/publicdomain/zero/1.0/", "CC0"),
              ". Its publishers don't endorse this site.",
            )
          : null,
        downloads,
        el("h2", {}, "Reading the tables"),
        el(
          "ul",
          {},
          li(
            "A purchase (code P) or sale (code S) is a trade on the market or in a private deal. Grants (A), shares " +
              "withheld for taxes (F), option and RSU exercises (M) and gifts (G) are routine and labeled as such.",
          ),
          li("Since April 2023, filers tick a box when a trade was made under a pre-arranged Rule 10b5-1 trading plan. Those trades are marked “10b5-1 plan”."),
          li("“Indirect” means the shares are held through a trust, family member, fund or similar arrangement."),
          li("Value is shares times the reported price. Filers often report a weighted average across several trades."),
          li("A line on a connections map means the filer reported as an insider of that company in at least one loaded filing."),
        ),
        el("h2", {}, "Transaction codes"),
        el(
          "div",
          { class: "table-wrap" },
          el(
            "table",
            {},
            el("thead", {}, el("tr", {}, ["Code", "Short name", "Meaning"].map((h) => el("th", { scope: "col" }, h)))),
            el(
              "tbody",
              {},
              Object.entries(codes).map(([code, info]) =>
                el("tr", {}, el("td", {}, el("b", {}, code)), el("td", {}, info.label), el("td", {}, info.description)),
              ),
            ),
          ),
        ),
        el("h2", {}, "Limits"),
        el(
          "ul",
          {},
          li("Facts are shown as filed. Filings can contain mistakes, and this site doesn't correct or interpret them. A transaction listed here is not evidence of wrongdoing."),
          li(
            "People and organizations are identified only by their SEC ID (CIK), never by matching names. Readable " +
              "names such as “Timothy D Cook” are generated from the filed name (“COOK TIMOTHY D”), which each page also shows.",
          ),
          li("Amended filings are marked “amended” and listed as well as the filing they correct, so an entity page can show both versions of a trade. The largest-trade lists use the amended figures and drop the version they replace."),
          li(
            "Prices are typed by hand, and a total typed into the price box can turn a small sale into a billion-dollar " +
              "one. The largest-trade lists only include trades priced within 3× of the median price at least three " +
              "other filers at the same company reported. Trades far outside that range are marked “unusual price” " +
              "everywhere else on the site. Trades at one company with the same date, shares and price are listed once, with every filer, since they are usually one block reported several times.",
          ),
          meta.formd?.quarters
            ? li("Form D notices name people without an SEC ID, so those names are plain text on the offering and are not linked to anyone's page.")
            : null,
          meta.events?.items
            ? li("Company events and transactions are listed together by date only. This site doesn't know of, or suggest, any connection between an event and a trade near it.")
            : null,
          li("Only the loaded quarters are covered. Someone who filed nothing in that period doesn't appear."),
          li("The SEC's files include street addresses, and some include phone numbers. This site never stores or shows them."),
          li("Nothing here is investment advice."),
        ),
        correctionsHelp(),
      ),
    );
  }

  // ---------- corrections ----------

  const REPO = "https://github.com/grffn9/edgar-graph";

  // Prefill the page address only on a published (https) site, and only from the site's own
  // routes, so nothing else in the address bar ends up in a public report.
  function reportUrl({ protocol, origin, pathname, hash }) {
    const form = `${REPO}/issues/new?template=data-error.yml`;
    if (protocol !== "https:") return form;
    const page = /^#\/(about|e\/\d+)$/.test(hash) ? hash : "#/";
    return `${form}&page=${encodeURIComponent(origin + pathname + page)}`;
  }

  function correctionsHelp() {
    return [
      el("h2", {}, "Errors and corrections"),
      el(
        "p",
        {},
        "Use “Report an error” at the bottom of any page. Reports are public and need a GitHub account, so leave out " +
          "private details such as home addresses, phone numbers and email addresses.",
      ),
      el(
        "ul",
        {},
        el(
          "li",
          {},
          "Can be fixed here: values read wrongly from a filing, filings or trades that are missing, repeated or " +
            "matched to the wrong page, and names generated wrongly.",
        ),
        el(
          "li",
          {},
          "Needs an amended SEC filing: anything the filing itself says. Only the person or company that filed it can " +
            "correct it, by filing an amendment with the SEC.",
        ),
      ),
      el("p", {}, "Fixes to published data are listed in the ", external(`${REPO}/blob/main/CORRECTIONS.md`, "corrections log"), "."),
    ];
  }

  // ---------- search ----------

  const words = (text) => text.toLowerCase().split(/[^\p{L}\p{N}.&'-]+/u).filter(Boolean);
  const matches = (terms, list) => terms.every((t) => list.some((w) => w.startsWith(t)));

  async function loadIndex() {
    if (!index) {
      const [rows, renamed] = await Promise.all([
        getJSON("data/search.json"),
        getJSON("data/former.json").catch(() => []), // without it, current names still work
      ]);
      const former = new Map(renamed.map(([cik, ...names]) => [cik, names.map((name) => ({ name, words: words(name) }))]));
      index = rows.map(([cik, display, kind, ticker]) => ({
        cik,
        display,
        kind,
        ticker,
        words: words(`${display} ${ticker || ""}`),
        former: former.get(cik) || [],
      }));
    }
    return index;
  }

  async function onSearch() {
    const query = input.value.trim().toLowerCase();
    if (query.length < 2) {
      closeResults();
      return;
    }
    const list = await loadIndex();
    if (input.value.trim().toLowerCase() !== query) return; // the user kept typing
    const terms = query.split(/\s+/);
    const exact = list.filter(
      (x) => String(x.cik) === query || (x.ticker && x.ticker.toLowerCase().split(/[\s,/]+/).includes(query)),
    );
    const rest = [];
    for (const x of list) {
      if (rest.length >= 12) break;
      if (!exact.includes(x) && matches(terms, x.words)) rest.push(x);
    }
    // Companies that match only by a former name come after those that match by a current one.
    for (const x of list) {
      if (rest.length >= 12) break;
      if (exact.includes(x) || rest.includes(x)) continue;
      const was = x.former.find((f) => matches(terms, f.words));
      if (was) rest.push({ ...x, was: was.name });
    }
    shown = [...exact, ...rest].slice(0, 12);
    active = shown.length ? 0 : -1;
    renderResults();
  }

  function renderResults() {
    const items = shown.length
      ? shown.map((x, i) =>
          el(
            "li",
            {
              id: `opt-${i}`,
              role: "option",
              "aria-selected": String(i === active),
              onmousedown: (event) => {
                event.preventDefault();
                go(x.cik);
              },
            },
            el("span", { class: "r-name" }, x.display),
            x.ticker ? el("span", { class: "tick" }, x.ticker) : null,
            x.was ? el("span", { class: "r-was" }, `formerly ${x.was}`) : null,
            el("span", { class: "r-kind" }, KIND[x.kind] || x.kind),
          ),
        )
      : [el("li", { class: "muted", role: "option", "aria-disabled": "true" }, "No matches")];
    results.replaceChildren(...items);
    results.hidden = false;
    input.setAttribute("aria-expanded", "true");
    if (active >= 0) input.setAttribute("aria-activedescendant", `opt-${active}`);
    else input.removeAttribute("aria-activedescendant");
  }

  function closeResults() {
    results.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    shown = [];
    active = -1;
  }

  function go(cik) {
    closeResults();
    input.value = "";
    input.blur();
    location.hash = href(cik);
  }

  function onKey(event) {
    if (results.hidden || !shown.length) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      active = (active + (event.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length;
      renderResults();
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (active >= 0) go(shown[active].cik);
    } else if (event.key === "Escape") {
      closeResults();
    }
  }

  // ---------- routing ----------

  async function route() {
    const hash = location.hash || "#/";
    const match = hash.match(/^#\/e\/(\d+)$/);
    setFeedLink(null);
    document.getElementById("report-link").href = reportUrl(location);
    try {
      if (match) await renderEntity(Number(match[1]));
      else if (hash === "#/about") await renderAbout();
      else await renderHome();
    } catch (err) {
      console.error(err);
      setView(
        el(
          "section",
          { class: "block" },
          el("h1", {}, "Couldn't load this page"),
          el(
            "p",
            {},
            match
              ? "That company or person isn't in this export."
              : "The site's data didn't load. If you opened index.html straight from disk, serve the folder instead: edgar-graph serve public",
          ),
          el("p", {}, el("a", { href: "#/" }, "Back to the start")),
        ),
      );
    }
  }

  async function init() {
    input.addEventListener("input", onSearch);
    input.addEventListener("keydown", onKey);
    input.addEventListener("blur", closeResults);
    window.addEventListener("hashchange", route);
    try {
      codes = await getJSON("data/codes.json");
      const meta = await getJSON("data/meta.json");
      document.getElementById("meta-line").textContent =
        `Data: SEC insider data sets ${meta.quarters.join(", ")}; built ${meta.generated.slice(0, 10)}.`;
    } catch (err) {
      console.error(err);
    }
    route();
  }

  init();
})();
