// Runs the site's own app.js on an exported site with just enough of a browser to read the pages:
//   node render_page.mjs <site folder> <hash> [<hash> ...]
// Prints one JSON object per hash: the page's title, text and link targets.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import vm from "node:vm";

const [site, ...hashes] = process.argv.slice(2);

class Node {
  constructor(text = "") {
    Object.assign(this, { text, children: [], attrs: {}, listeners: {}, hidden: false });
  }
  append(...items) {
    this.children.push(...items.map((x) => (x instanceof Node ? x : new Node(String(x)))));
  }
  replaceChildren(...items) {
    this.children = [];
    this.append(...items);
  }
  setAttribute(name, value) {
    this.attrs[name] = value;
  }
  addEventListener(name, run) {
    this.listeners[name] = run;
  }
  set textContent(value) {
    this.replaceChildren(value);
  }
  get textContent() {
    return this.text + this.children.map((x) => x.textContent).join("");
  }
  get all() {
    return [this, ...this.children.flatMap((x) => x.all)];
  }
  querySelector() {
    return null;
  }
  focus() {}
}

const byId = new Map();
const document = {
  title: "",
  head: new Node(),
  createElement: () => new Node(),
  createElementNS: () => new Node(),
  getElementById: (id) => byId.get(id) || byId.set(id, new Node()).get(id),
};
const listeners = {};
const window = { addEventListener: (name, run) => (listeners[name] = run), scrollTo() {} };
const location = { protocol: "https:", origin: "https://example.org", pathname: "/", hash: hashes[0] };
const fetch = async (path) => {
  try {
    const body = readFileSync(join(site, path), "utf8");
    return { ok: true, json: async () => JSON.parse(body) };
  } catch {
    return { ok: false, status: 404 };
  }
};
const settle = () => new Promise((done) => setTimeout(done, 50));

const code = readFileSync(join(site, "app.js"), "utf8");
vm.runInNewContext(code, { Node, document, window, location, fetch, console, URLSearchParams, Intl });
await settle();
for (const hash of hashes) {
  location.hash = hash;
  listeners.hashchange();
  await settle();
  const app = byId.get("app");
  const links = app.all.map((x) => x.attrs.href).filter(Boolean);
  const report = byId.get("report-link").href;
  console.log(JSON.stringify({ title: document.title, text: app.textContent, links, report }));
}
